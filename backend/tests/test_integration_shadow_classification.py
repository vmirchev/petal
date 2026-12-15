"""Exercise shadow classification and the private review flow."""

import os
from datetime import datetime, timezone
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch
from urllib.error import HTTPError

from fastapi import HTTPException
from fastapi.security import HTTPBasicCredentials
from sqlalchemy import text

from app.api import photos
from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.services import shadow_classification as jobs
from app.shadow_review import case, require_operator, review, thumbnail
from app.workers import classification, shadow_classification as worker
from integration_support import create_photo, create_user, recognized_result, reset_database, unknown_result


class ShadowSamplingTests(IsolatedAsyncioTestCase):
    async def test_disabled_admission_skips_database(self):
        with patch.object(settings, "shadow_sample_percent", 0), patch.object(jobs, "enqueue") as enqueue:
            await jobs.enqueue_sampled(1, recognized_result())
            enqueue.assert_not_called()
        sampled = [number for number in range(1000) if jobs.in_sample(number, 10)]
        self.assertTrue(70 < len(sampled) < 130)
        self.assertTrue(all(jobs.in_sample(number, 100) for number in sampled))

    async def test_admission_failure_is_counted(self):
        with (
            patch.object(settings, "shadow_sample_percent", 100),
            patch.object(settings, "shadow_challenger_run", "candidate"),
            patch.object(jobs, "enqueue", side_effect=TimeoutError),
            patch.object(jobs, "record_operational_failure") as count,
            self.assertLogs(jobs.logger, level="ERROR"),
        ):
            await jobs.enqueue_sampled(1, recognized_result())
        count.assert_awaited_once_with("shadow", "enqueue")

    async def test_review_credentials_are_separate(self):
        with patch.object(settings, "shadow_review_username", "operator"), patch.object(settings, "shadow_review_password", "secret"):
            with self.assertRaises(HTTPException) as failure:
                require_operator(None)
            self.assertEqual(failure.exception.status_code, 401)
            require_operator(HTTPBasicCredentials(username="operator", password="secret"))
        with patch.object(settings, "shadow_review_password", ""):
            with self.assertRaises(HTTPException) as failure:
                require_operator(None)
            self.assertEqual(failure.exception.status_code, 503)


@skipUnless(os.getenv("RUN_DB_INTEGRATION_TESTS") == "1", "needs isolated flower_test PostgreSQL")
class ShadowIntegrationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await reset_database()
        user, self.token = await create_user()
        self.photo_id, self.key = await create_photo(user, with_job=True)
        self.champion = {**recognized_result(), "inference_time_ms": 14.5}
        self.challenger = {**unknown_result(), "model": {"architecture": "siglip2", "source_run_name": "candidate"},
                           "inference_time_ms": 18.5}

    async def asyncTearDown(self):
        await engine.dispose()

    async def test_shadow_jobs_keep_public_result_and_can_be_reviewed(self):
        champion_job = await classification.claim_photo()
        self.assertTrue(await classification.complete_photo(self.photo_id, champion_job["lease_token"], self.champion))
        await jobs.enqueue(self.photo_id, self.champion, "candidate")
        await jobs.enqueue(self.photo_id, self.champion, "candidate")
        self.assertIsNone(await jobs.claim("another-candidate"))
        shadow_job = await jobs.claim("candidate")
        self.assertIsNone(await jobs.claim("candidate"))

        async with AsyncSessionLocal() as db:
            response = await photos.get_classification(self.photo_id, f"Bearer {self.token}", db)
            self.assertEqual(response.classification_model, "test-run")
            self.assertEqual(response.predictions[0]["class_name"], "aloe vera")

        with patch.object(worker, "download_object", return_value=b"same-original"), patch.object(worker, "predict_sync", return_value=self.challenger) as predict:
            await worker.process(shadow_job, "candidate")
        predict.assert_called_once_with(b"same-original", "image/jpeg", api_url=settings.shadow_classifier_url, timeout=45)

        async with AsyncSessionLocal() as db:
            response = await photos.get_classification(self.photo_id, f"Bearer {self.token}", db)
            self.assertEqual(response.recognition_status, "recognized")
            today = datetime.now(timezone.utc).date()
            markup = await review(db, "test-run", "candidate", today, today, "recognition")
            self.assertIn("Different recognition decisions</td>", markup)
            self.assertNotIn("/thumbnail", markup)
            detail = await case(shadow_job["id"], db)
            self.assertIn("18.5 ms", detail)
            self.assertIn("Thumbnail unavailable.", detail)
            await db.execute(text("UPDATE users_photos SET up_thumbnail_object_key = 'private.webp'"))
            await db.commit()
        with patch("app.shadow_review.download_object", return_value=b"thumbnail") as download:
            async with AsyncSessionLocal() as db:
                image = await thumbnail(shadow_job["id"], db)
            download.assert_awaited_once_with("private.webp")
            self.assertEqual(image.body, b"thumbnail")

    async def test_retry_expired_lease_wrong_run_and_deletion(self):
        await jobs.enqueue(self.photo_id, self.champion, "candidate")
        first = await jobs.claim("candidate")
        with (
            patch.object(worker, "download_object", return_value=b"original"),
            patch.object(worker, "predict_sync", side_effect=HTTPError("", 503, "", {}, None)),
            self.assertLogs(worker.logger, level="WARNING"),
        ):
            await worker.process(first, "candidate")
        self.assertIsNone(await jobs.claim("candidate"))
        async with AsyncSessionLocal() as db:
            await db.execute(text("UPDATE shadow_classification_jobs SET next_attempt_at = now()"))
            await db.commit()
        second = await jobs.claim("candidate")
        self.assertEqual(second["attempts"], 2)
        self.assertFalse(await jobs.finish(first, result=self.challenger))
        with (
            patch.object(worker, "download_object", return_value=b"original"),
            patch.object(worker, "predict_sync", return_value=self.champion),
            self.assertLogs(worker.logger, level="ERROR"),
        ):
            await worker.process(second, "candidate")
        async with AsyncSessionLocal() as db:
            row = (await db.execute(text("SELECT status, challenger_result, error_reason FROM shadow_classification_jobs"))).one()
            self.assertEqual(tuple(row), ("failed", None, "Unexpected challenger model run"))

        await jobs.enqueue(self.photo_id, self.champion, "second-candidate")
        in_flight = await jobs.claim("second-candidate")
        async with AsyncSessionLocal() as db:
            await photos.delete_photo(self.photo_id, f"Bearer {self.token}", db)
        self.assertFalse(await jobs.finish(in_flight, result=self.challenger))
        async with AsyncSessionLocal() as db:
            with self.assertRaises(HTTPException) as failure:
                await thumbnail(in_flight["id"], db)
            self.assertEqual(failure.exception.status_code, 404)
            await db.execute(text("DELETE FROM users_photos WHERE up_id = :id"), {"id": self.photo_id})
            self.assertEqual((await db.execute(text("SELECT count(*) FROM shadow_classification_jobs"))).scalar_one(), 0)
            await db.commit()

    async def test_expired_jobs_and_cancellation(self):
        await jobs.enqueue(self.photo_id, self.champion, "old-candidate")
        await jobs.enqueue(self.photo_id, self.champion, "retired-candidate")
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE shadow_classification_jobs SET created_at = now() - INTERVAL '25 hours'
                WHERE challenger_run = 'old-candidate'
            """))
            await db.commit()
        self.assertIsNone(await jobs.claim("old-candidate"))
        self.assertEqual(await jobs.cancel_run("retired-candidate"), 1)
        self.assertIsNone(await jobs.claim("retired-candidate"))
