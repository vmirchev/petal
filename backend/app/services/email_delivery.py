import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from app.domain.email import (
    ConnectionRefusedDeliveryError,
    EmailDeliveryError,
    EmailProvider,
    OutgoingEmail,
    PermanentDeliveryError,
    RetryAfterDeliveryError,
)

logger = logging.getLogger(__name__)
AttemptObserver = Callable[[str, EmailDeliveryError | None], Awaitable[None]]


class EmailDeliveryService:
    """Applies provider-independent retry and failover rules."""

    def __init__(
        self,
        providers: Sequence[EmailProvider],
        provider_retry_delays_seconds: tuple[int, ...] = (2, 4),
    ) -> None:
        if not providers:
            raise ValueError("At least one email provider is required")
        self.providers = providers
        self.provider_retry_delays_seconds = provider_retry_delays_seconds

    async def deliver(
        self,
        email: OutgoingEmail,
        *,
        idempotency_key: str,
        on_attempt: AttemptObserver | None = None,
    ) -> str:
        """Try every provider in order; each gets the configured retry budget."""
        last_error: EmailDeliveryError | None = None
        for provider in self.providers:
            error = await self._deliver_provider(
                provider, email, idempotency_key, on_attempt
            )
            if error is None:
                return provider.name
            last_error = error
            logger.warning("Email provider %s failed; trying next fallback", provider.name)

        raise last_error or EmailDeliveryError("No email provider was available")

    async def _deliver_provider(
        self,
        provider: EmailProvider,
        email: OutgoingEmail,
        idempotency_key: str,
        on_attempt: AttemptObserver | None,
    ) -> EmailDeliveryError | None:
        for attempt in range(len(self.provider_retry_delays_seconds) + 1):
            try:
                await asyncio.to_thread(provider.send, email, idempotency_key=idempotency_key)
                await self._notify_attempt(on_attempt, provider.name, None)
                return None
            except ConnectionRefusedDeliveryError as error:
                await self._notify_attempt(on_attempt, provider.name, error)
                logger.warning("Email provider %s refused the connection", provider.name)
                return error
            except (PermanentDeliveryError, RetryAfterDeliveryError) as error:
                await self._notify_attempt(on_attempt, provider.name, error)
                raise
            except EmailDeliveryError as error:
                await self._notify_attempt(on_attempt, provider.name, error)
                if attempt == len(self.provider_retry_delays_seconds):
                    return error
                delay = self.provider_retry_delays_seconds[attempt]
                logger.warning(
                    "Email provider %s failed; retrying in %s seconds (attempt %s of %s)",
                    provider.name,
                    delay,
                    attempt + 1,
                    len(self.provider_retry_delays_seconds) + 1,
                )
                await asyncio.sleep(delay)
            except Exception as error:
                delivery_error = EmailDeliveryError(str(error))
                await self._notify_attempt(on_attempt, provider.name, delivery_error)
                return delivery_error
        raise AssertionError("unreachable")

    @staticmethod
    async def _notify_attempt(
        on_attempt: AttemptObserver | None,
        provider: str,
        error: EmailDeliveryError | None,
    ) -> None:
        if on_attempt is None:
            return
        try:
            await on_attempt(provider, error)
        except Exception:
            logger.exception("Unable to record email attempt for provider %s", provider)
