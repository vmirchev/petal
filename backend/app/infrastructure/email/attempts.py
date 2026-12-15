from sqlalchemy import text

from app.domain.email import ProviderQuotaExceededError
from app.infrastructure.database import AsyncSessionLocal


async def record_delivery_attempt(
    *,
    job_id: int,
    attempt_id: str,
    delivery_round: int,
    provider: str,
    outcome: str,
    error: Exception | None = None,
) -> None:
    """Append one immutable provider-attempt record."""
    async with AsyncSessionLocal() as db:
        await db.execute(
            text(
                """
                INSERT INTO email_delivery_attempts (
                    eda_job_id,
                    eda_attempt_id,
                    eda_delivery_round,
                    eda_provider,
                    eda_outcome,
                    eda_error_type,
                    eda_error_message
                ) VALUES (
                    :job_id,
                    :attempt_id,
                    :delivery_round,
                    :provider,
                    :outcome,
                    :error_type,
                    :error_message
                )
                """
            ),
            {
                "job_id": job_id,
                "attempt_id": attempt_id,
                "delivery_round": delivery_round,
                "provider": provider,
                "outcome": outcome,
                "error_type": type(error).__name__ if error else None,
                "error_message": str(error)[:2000] if error else None,
            },
        )
        await db.execute(
            text("""
                INSERT INTO email_delivery_counters (edc_provider, edc_outcome, edc_total)
                VALUES (:provider, :outcome, 1)
                ON CONFLICT (edc_provider, edc_outcome) DO UPDATE
                SET edc_total = email_delivery_counters.edc_total + 1
            """),
            {"provider": provider, "outcome": outcome},
        )
        if isinstance(error, ProviderQuotaExceededError):
            await db.execute(
                text("""
                    INSERT INTO email_provider_rate_limit_counters (eprlc_provider, eprlc_total)
                    VALUES (:provider, 1)
                    ON CONFLICT (eprlc_provider) DO UPDATE
                    SET eprlc_total = email_provider_rate_limit_counters.eprlc_total + 1
                """),
                {"provider": provider},
            )
        await db.commit()
