from app.core.config import settings
from app.domain.email import EmailProvider
from app.infrastructure.email.resend import ResendProvider
from app.infrastructure.email.smtp import SmtpProvider


def configured_email_providers() -> list[EmailProvider]:
    """Build providers in delivery order: primary first, then fallbacks."""
    providers: list[EmailProvider] = [SmtpProvider()]
    if settings.resend_api_key and settings.resend_from:
        providers.append(ResendProvider())
    return providers
