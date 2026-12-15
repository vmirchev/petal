import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.domain.email import OutgoingEmail
from app.workers import email_delivery


class RenewableEmailLeaseTests(IsolatedAsyncioTestCase):
    async def test_slow_delivery_renews_its_lease_before_completion(self) -> None:
        """A provider call may outlive the original lease without being reclaimed."""
        job = {
            "ej_id": 42,
            "ej_attempt_id": "attempt-42",
            "ej_attempts": 1,
            "ej_recipient": "person@example.com",
            "ej_subject": "Test",
            "ej_body": "Test body",
            "ej_idempotency_key": "test-key",
        }
        renew = AsyncMock(return_value=True)

        async def slow_delivery(*_: object, **__: object) -> str:
            await asyncio.sleep(0.05)
            return "fake-provider"

        fake_delivery_service = SimpleNamespace(deliver=slow_delivery)
        with (
            patch.object(email_delivery, "delivery_service", fake_delivery_service),
            patch.object(email_delivery, "job_is_deliverable", AsyncMock(return_value=True)),
            patch.object(email_delivery, "renew_job_lease", renew),
            patch.object(email_delivery, "lease_renewal_interval_seconds", return_value=0.01),
            patch.object(email_delivery, "complete_job", AsyncMock(return_value=True)),
            patch.object(
                email_delivery, "decrypt_email_payload",
                return_value=OutgoingEmail("person@example.com", "Test", "Test body"),
            ),
        ):
            await email_delivery.process_job(job)

        self.assertGreaterEqual(renew.await_count, 3)
        renew.assert_awaited_with(42, "attempt-42")

    async def test_superseded_job_never_calls_a_provider(self) -> None:
        job = {
            "ej_id": 43,
            "ej_attempt_id": "attempt-43",
            "ej_attempts": 1,
            "ej_recipient": "person@example.com",
            "ej_subject": "Test",
            "ej_body": "Test body",
            "ej_idempotency_key": "test-key",
        }
        deliver = AsyncMock(return_value="fake-provider")
        with (
            patch.object(email_delivery, "job_is_deliverable", AsyncMock(return_value=False)),
            patch.object(email_delivery, "delivery_service", SimpleNamespace(deliver=deliver)),
        ):
            await email_delivery.process_job(job)

        deliver.assert_not_awaited()
