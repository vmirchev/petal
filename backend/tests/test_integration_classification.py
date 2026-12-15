"""Classification leases, retries, deletion races, and results in PostgreSQL."""

import asyncio
import os
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch

from sqlalchemy import text

from app.api import photos
from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.workers import classification
from integration_support import create_photo, create_user, recognized_result, reset_database, unknown_result


@skipUnless(os.getenv("RUN_DB_INTEGRATION_TESTS") == "1", "needs isolated flower_test PostgreSQL")
class ClassificationIntegrationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await reset_database()

    async def asyncTearDown(self) -> None:
        await engine.dispose()

    async def test_concurrent_workers_claim_distinct_ready_photos(self) -> None:
        user_id, _ = await create_user()
        first_id, _ = await create_photo(user_id, "uploaded", with_job=True)
        second_id, _ = await create_photo(user_id, "thumbnail_failed", with_job=True)
        await create_photo(user_id, "pending", with_job=True)
        claimed = await asyncio.gather(classification.claim_photo(), classification.claim_photo())
        self.assertEqual({job["cj_photo_id"] for job in claimed}, {first_id, second_id})
        self.assertIsNone(await classification.claim_photo())

    async def test_failure_retries_then_persists_recognized_result(self) -> None:
        user_id, token = await create_user()
        photo_id, _ = await create_photo(user_id, "uploaded", with_job=True)
        first = await classification.claim_photo()
        await classification.fail_photo(photo_id, first["lease_token"], first["cj_attempts"], RuntimeError("ML service unavailable"))
        async with AsyncSessionLocal() as db:
            row = (await db.execute(text("""
                SELECT cj_status, cj_attempts,
                       cj_next_attempt_at > CURRENT_TIMESTAMP AS retry_is_future
                FROM classification_jobs WHERE cj_photo_id = :id
            """), {"id": photo_id})).one()
        self.assertEqual((row.cj_status, row.cj_attempts), ("queued", 1))
        self.assertTrue(row.retry_is_future)
        self.assertIsNone(await classification.claim_photo())
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE classification_jobs SET cj_next_attempt_at = CURRENT_TIMESTAMP - INTERVAL '1 second'
                WHERE cj_photo_id = :id
            """), {"id": photo_id})
            await db.commit()
        second = await classification.claim_photo()
        self.assertEqual(second["cj_attempts"], 2)
        self.assertTrue(await classification.complete_photo(photo_id, second["lease_token"], recognized_result()))
        async with AsyncSessionLocal() as db:
            response = await photos.get_classification(photo_id, f"Bearer {token}", db)
        self.assertEqual(response.classification_status, "completed")
        self.assertEqual(response.predictions[0]["class_name"], "aloe vera")
        self.assertEqual(response.cat_toxicity["finding"], "known_risk")
        self.assertEqual(response.energy_score, 4.0)

    async def test_expired_lease_reclaims_and_rejects_stale_completion(self) -> None:
        user_id, _ = await create_user()
        photo_id, _ = await create_photo(user_id, "uploaded", with_job=True)
        old = await classification.claim_photo()
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE classification_jobs SET cj_lease_until = CURRENT_TIMESTAMP - INTERVAL '1 second'
                WHERE cj_photo_id = :id
            """), {"id": photo_id})
            await db.commit()
        new = await classification.claim_photo()
        self.assertNotEqual(old["lease_token"], new["lease_token"])
        self.assertFalse(await classification.complete_photo(photo_id, old["lease_token"], recognized_result()))
        self.assertTrue(await classification.complete_photo(photo_id, new["lease_token"], recognized_result()))
        async with AsyncSessionLocal() as db:
            count = (await db.execute(text("SELECT count(*) FROM photo_classifications WHERE pc_photo_id = :id"), {"id": photo_id})).scalar_one()
        self.assertEqual(count, 1)

    async def test_deletion_cancels_result_persistence(self) -> None:
        user_id, token = await create_user()
        photo_id, _ = await create_photo(user_id, "uploaded", with_job=True)
        job = await classification.claim_photo()
        async with AsyncSessionLocal() as db:
            await photos.delete_photo(photo_id, f"Bearer {token}", db)
        self.assertFalse(await classification.complete_photo(photo_id, job["lease_token"], recognized_result()))
        self.assertIsNone(await classification.claim_photo())
        async with AsyncSessionLocal() as db:
            count = (await db.execute(text("SELECT count(*) FROM photo_classifications WHERE pc_photo_id = :id"), {"id": photo_id})).scalar_one()
        self.assertEqual(count, 0)

    async def test_unknown_result_is_persisted_without_species_or_toxicity(self) -> None:
        user_id, token = await create_user()
        photo_id, _ = await create_photo(user_id, "uploaded", with_job=True)
        job = await classification.claim_photo()
        self.assertTrue(await classification.complete_photo(photo_id, job["lease_token"], unknown_result()))
        async with AsyncSessionLocal() as db:
            response = await photos.get_classification(photo_id, f"Bearer {token}", db)
        self.assertEqual(response.recognition_status, "unknown")
        self.assertEqual(response.predictions, [])
        self.assertIsNone(response.cat_toxicity)
        self.assertEqual(response.energy_score, 2.0)

    async def test_terminal_failure_can_be_requeued_by_owner(self) -> None:
        user_id, token = await create_user()
        photo_id, _ = await create_photo(user_id, "uploaded", with_job=True)
        job = await classification.claim_photo()
        with patch.object(settings, "classification_max_attempts", 1):
            await classification.fail_photo(photo_id, job["lease_token"], job["cj_attempts"], RuntimeError("model down"))
        async with AsyncSessionLocal() as db:
            row = (await db.execute(text("SELECT cj_status FROM classification_jobs WHERE cj_photo_id = :id"), {"id": photo_id})).scalar_one()
        self.assertEqual(row, "failed")
        async with AsyncSessionLocal() as db:
            retry = await photos.retry_classification(photo_id, f"Bearer {token}", db)
        self.assertEqual(retry.status, "queued")
        retry_job = await classification.claim_photo()
        self.assertEqual(retry_job["cj_attempts"], 1)
        self.assertTrue(await classification.complete_photo(photo_id, retry_job["lease_token"], recognized_result()))
