import errno
import hashlib
import smtplib
from email.message import EmailMessage
from email.utils import parseaddr

from app.core.config import settings
from app.domain.email import (
    ConnectionRefusedDeliveryError,
    EmailDeliveryError,
    OutgoingEmail,
    PermanentDeliveryError,
)


class SmtpProvider:
    name = "smtp"

    def send(self, email: OutgoingEmail, *, idempotency_key: str) -> None:
        try:
            self._send(email, idempotency_key)
        except (OSError, smtplib.SMTPException) as error:
            if self._is_connection_refused(error):
                raise ConnectionRefusedDeliveryError(str(error)) from error
            if self._is_permanent_rejection(error):
                raise PermanentDeliveryError(str(error)) from error
            raise EmailDeliveryError(str(error)) from error

    @staticmethod
    def _is_connection_refused(error: BaseException) -> bool:
        current: BaseException | None = error
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, OSError) and current.errno == errno.ECONNREFUSED:
                return True
            current = current.__cause__ or current.__context__
        return "connection refused" in str(error).lower()

    @staticmethod
    def _is_permanent_rejection(error: BaseException) -> bool:
        if isinstance(error, smtplib.SMTPRecipientsRefused):
            codes = [code for code, _ in error.recipients.values()]
            return bool(codes) and all(500 <= code < 600 for code in codes)
        if isinstance(error, smtplib.SMTPResponseException):
            return 500 <= error.smtp_code < 600
        return False

    @staticmethod
    def _send(email: OutgoingEmail, idempotency_key: str) -> None:
        """Deliver one plain-text email through the configured SMTP server."""
        message = EmailMessage()
        message["Subject"] = email.subject
        message["From"] = settings.smtp_from
        message["To"] = email.recipient
        sender_address = parseaddr(settings.smtp_from)[1]
        sender_domain = (
            sender_address.rsplit("@", 1)[-1] if "@" in sender_address else None
        )
        # SMTP has no provider-enforced idempotency header.  A stable Message-ID
        # gives compatible relays and clients a deduplication signal; deployments
        # needing a hard guarantee should use an idempotent HTTP provider.
        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        message["Message-ID"] = f"<{key_digest}@{sender_domain or 'ml-flower.local'}>"
        message.set_content(email.body)

        smtp_class = smtplib.SMTP_SSL if settings.smtp_ssl else smtplib.SMTP
        with smtp_class(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.ehlo()
            if settings.smtp_starttls and not settings.smtp_ssl:
                smtp.starttls()
                smtp.ehlo()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password or "")
            smtp.send_message(message)
