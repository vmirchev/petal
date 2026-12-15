from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class OutgoingEmail:
    recipient: str
    subject: str
    body: str


class EmailDeliveryError(Exception):
    """A provider could not accept an email for delivery."""


class ConnectionRefusedDeliveryError(EmailDeliveryError):
    """The provider's server explicitly refused a connection."""


class PermanentDeliveryError(EmailDeliveryError):
    """The recipient, sender, or request was rejected permanently."""


class RetryAfterDeliveryError(EmailDeliveryError):
    """The provider requested that this job not be retried before a deadline."""

    def __init__(self, message: str, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, retry_after_seconds)


class ProviderQuotaExceededError(RetryAfterDeliveryError):
    """The provider is rate limited or has exhausted its quota."""


class EmailProvider(Protocol):
    """Contract every email provider must satisfy."""

    name: str

    def send(self, email: OutgoingEmail, *, idempotency_key: str) -> None:
        """Synchronously submit an email or raise EmailDeliveryError."""
