import json
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.core.config import settings
from app.domain.email import (
    EmailDeliveryError,
    OutgoingEmail,
    PermanentDeliveryError,
    ProviderQuotaExceededError,
)


class ResendProvider:
    name = "resend"

    @staticmethod
    def _retry_after_seconds(value: str | None) -> int:
        if value:
            try:
                return max(1, int(value))
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(value)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    return max(1, math.ceil((retry_at - datetime.now(timezone.utc)).total_seconds()))
                except (TypeError, ValueError, IndexError, OverflowError):
                    pass
        return settings.email_provider_rate_limit_default_seconds

    def send(self, email: OutgoingEmail, *, idempotency_key: str) -> None:
        """Deliver one plain-text email using Resend's HTTPS API."""
        if not settings.resend_api_key or not settings.resend_from:
            raise EmailDeliveryError("Resend fallback is not configured")
        payload = json.dumps(
            {
                "from": settings.resend_from,
                "to": [email.recipient],
                "subject": email.subject,
                "text": email.body,
            }
        ).encode("utf-8")
        request = Request(
            "https://api.resend.com/emails",
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {settings.resend_api_key}",
                "Content-Type": "application/json",
                "Idempotency-Key": idempotency_key,
                "User-Agent": "ml-flower-email-worker/1.0",
            },
        )
        try:
            with urlopen(request, timeout=10) as response:
                if not 200 <= response.status < 300:
                    raise EmailDeliveryError(
                        f"Resend returned unexpected HTTP status {response.status}"
                    )
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:1000]
            if error.code == 429:
                raise ProviderQuotaExceededError(
                    f"Resend rate limited: {detail}",
                    self._retry_after_seconds(error.headers.get("Retry-After")),
                ) from error
            if 400 <= error.code < 500 and error.code not in {408, 425}:
                raise PermanentDeliveryError(
                    f"Resend permanently rejected the request with HTTP status {error.code}: {detail}"
                ) from error
            raise EmailDeliveryError(
                f"Resend returned HTTP status {error.code}: {detail}"
            ) from error
        except URLError as error:
            raise EmailDeliveryError(f"Resend network error: {error.reason}") from error
        except OSError as error:
            raise EmailDeliveryError(f"Resend network error: {error}") from error
