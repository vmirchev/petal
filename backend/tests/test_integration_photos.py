"""Photo API and worker state transitions against isolated PostgreSQL."""

import os
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from sqlalchemy import text

from app.api import photos
from app.infrastructure.database import AsyncSessionLocal, engine
from app.workers import photo_deletion, thumbnail_worker
from integration_support import create_photo, create_user, reset_database


@skipUnless(os.getenv("RUN_DB_INTEGRATION_TESTS") == "1", "needs isolated flower_test PostgreSQL")
class PhotoIntegrationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await reset_database()

    async def asyncTearDown(self) -> None:
        await engine.dispose()

    async def test_owner_can_hide_photo_but_another_account_cannot_delete_it(self) -> None:
        owner_id, owner_token = await create_user()
        _, other_token = await create_user()
        photo_id, _ = await create_photo(owner_id)
        with self.assertRaises(HTTPException) as error:
            async with AsyncSessionLocal() as db:
                await photos.delete_photo(photo_id, f"Bearer {other_token}", db)
        self.assertEqual(error.exception.status_code, 404)

        async with AsyncSessionLocal() as db:
            response = await photos.list_photos(f"Bearer {owner_token}", 50, None, db)
        self.assertEqual([item.photo_id for item in response.photos], [photo_id])
        async with AsyncSessionLocal() as db:
            response = await photos.delete_photo(photo_id, f"Bearer {owner_token}", db)
        self.assertEqual(response.status, "deleting")
        async with AsyncSessionLocal() as db:
            response = await photos.list_photos(f"Bearer {owner_token}", 50, None, db)
        self.assertEqual(response.photos, [])
        with self.assertRaises(HTTPException) as error:
            async with AsyncSessionLocal() as db:
                await photos.get_classification(photo_id, f"Bearer {owner_token}", db)
        self.assertEqual(error.exception.status_code, 404)

    async def test_photo_pages_are_stable_and_account_scoped(self) -> None:
        owner_id, owner_token = await create_user()
        _, other_token = await create_user()
        expected = [await create_photo(owner_id) for _ in range(5)]
        seen: list[int] = []
        cursor = None
        while True:
            async with AsyncSessionLocal() as db:
                page = await photos.list_photos(f"Bearer {owner_token}", 2, cursor, db)
            seen.extend(item.photo_id for item in page.photos)
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
        self.assertEqual(seen, [item[0] for item in reversed(expected)])
        self.assertEqual(len(set(seen)), 5)
        async with AsyncSessionLocal() as db:
            other_page = await photos.list_photos(f"Bearer {other_token}", 50, None, db)
        self.assertEqual(other_page.photos, [])

    async def test_deletion_backoff_and_stale_lease_reclaim(self) -> None:
        owner_id, token = await create_user()
        photo_id, _ = await create_photo(owner_id)
        async with AsyncSessionLocal() as db:
            await photos.delete_photo(photo_id, f"Bearer {token}", db)
        claimed = await photo_deletion.claim_photo()
        self.assertEqual(claimed["pdj_photo_id"], photo_id)
        await photo_deletion.reschedule_deletion(photo_id, claimed["pdj_attempts"])
        async with AsyncSessionLocal() as db:
            row = (await db.execute(text("""
                SELECT pdj_attempts,
                       pdj_next_attempt_at > CURRENT_TIMESTAMP AS retry_is_future
                FROM photo_deletion_jobs WHERE pdj_photo_id = :id
            """), {"id": photo_id})).one()
        self.assertEqual(row.pdj_attempts, 1)
        self.assertTrue(row.retry_is_future)
        self.assertIsNone(await photo_deletion.claim_photo())
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE photo_deletion_jobs SET pdj_next_attempt_at = CURRENT_TIMESTAMP - INTERVAL '1 second'
                WHERE pdj_photo_id = :id
            """), {"id": photo_id})
            await db.commit()
        self.assertEqual((await photo_deletion.claim_photo())["pdj_photo_id"], photo_id)
        self.assertIsNone(await photo_deletion.claim_photo())
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE photo_deletion_jobs SET pdj_started_at = CURRENT_TIMESTAMP - INTERVAL '1 day'
                WHERE pdj_photo_id = :id
            """), {"id": photo_id})
            await db.commit()
        self.assertEqual((await photo_deletion.claim_photo())["pdj_photo_id"], photo_id)
        with patch.object(photo_deletion, "delete_object", new_callable=AsyncMock):
            await photo_deletion.process_job(claimed)
        async with AsyncSessionLocal() as db:
            row = (await db.execute(text("""
                SELECT (SELECT count(*) FROM users_photos WHERE up_id = :id) AS photos,
                       (SELECT pdj_phase FROM photo_deletion_jobs WHERE pdj_photo_id = :id) AS phase
            """), {"id": photo_id})).one()
        self.assertEqual((row.photos, row.phase), (0, "verify"))

    async def test_late_thumbnail_is_reconciled_and_tombstone_expires(self) -> None:
        owner_id, token = await create_user()
        photo_id, original_key = await create_photo(owner_id, "pending", with_job=True)
        attempt = await thumbnail_worker.claim_photo()
        self.assertEqual(attempt["up_id"], photo_id)
        async with AsyncSessionLocal() as db:
            await photos.delete_photo(photo_id, f"Bearer {token}", db)
        store = {original_key}
        async def delete(key: str) -> None:
            store.discard(key)
        async def exists(key: str) -> bool:
            return key in store
        with (patch.object(photo_deletion, "delete_object", side_effect=delete),
              patch.object(photo_deletion, "object_exists", side_effect=exists)):
            await photo_deletion.process_job(await photo_deletion.claim_photo())
            self.assertFalse(await thumbnail_worker.mark_uploaded(
                photo_id, thumbnail_worker.thumbnail_key(original_key), attempt["up_thumbnail_claim_id"]))
            store.add(thumbnail_worker.thumbnail_key(original_key))
            await self._make_deletion_due(photo_id)
            await photo_deletion.process_job(await photo_deletion.claim_photo())
            self.assertIn(thumbnail_worker.thumbnail_key(original_key), store)
            await thumbnail_worker.finish_attempt(attempt["up_thumbnail_claim_id"])
            await self._make_deletion_due(photo_id)
            await photo_deletion.process_job(await photo_deletion.claim_photo())
        self.assertEqual(store, set())
        async with AsyncSessionLocal() as db:
            remaining = (await db.execute(text("SELECT count(*) FROM photo_deletion_jobs WHERE pdj_photo_id = :id"), {"id": photo_id})).scalar_one()
        self.assertEqual(remaining, 0)

    async def test_uploading_original_keeps_tombstone_until_settled(self) -> None:
        owner_id, token = await create_user()
        photo_id, original_key = await create_photo(owner_id, "uploading")
        async with AsyncSessionLocal() as db:
            await photos.delete_photo(photo_id, f"Bearer {token}", db)
        store: set[str] = set()
        async def delete(key: str) -> None:
            store.discard(key)
        async def exists(key: str) -> bool:
            return key in store
        with (patch.object(photo_deletion, "delete_object", side_effect=delete),
              patch.object(photo_deletion, "object_exists", side_effect=exists)):
            await photo_deletion.process_job(await photo_deletion.claim_photo())
            store.add(original_key)  # The original PUT finishes after first deletion.
            await self._make_deletion_due(photo_id)
            await photo_deletion.process_job(await photo_deletion.claim_photo())
            self.assertIn(original_key, store)
            async with AsyncSessionLocal() as db:
                await db.execute(text("""
                    UPDATE photo_deletion_jobs
                    SET pdj_upload_settle_until = CURRENT_TIMESTAMP - INTERVAL '1 second'
                    WHERE pdj_photo_id = :id
                """), {"id": photo_id})
                await db.commit()
            await self._make_deletion_due(photo_id)
            await photo_deletion.process_job(await photo_deletion.claim_photo())
        self.assertEqual(store, set())
        async with AsyncSessionLocal() as db:
            count = (await db.execute(text("SELECT count(*) FROM photo_deletion_jobs WHERE pdj_photo_id = :id"), {"id": photo_id})).scalar_one()
        self.assertEqual(count, 0)

    async def _make_deletion_due(self, photo_id: int) -> None:
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE photo_deletion_jobs
                SET pdj_started_at = NULL, pdj_next_attempt_at = CURRENT_TIMESTAMP - INTERVAL '1 second'
                WHERE pdj_photo_id = :id
            """), {"id": photo_id})
            await db.commit()

    async def test_stale_thumbnail_work_is_reclaimed(self) -> None:
        owner_id, _ = await create_user()
        photo_id, _ = await create_photo(owner_id, "pending")
        first = await thumbnail_worker.claim_photo()
        self.assertEqual(first["up_id"], photo_id)
        self.assertIsNone(await thumbnail_worker.claim_photo())
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE users_photos SET up_processing_started_at = CURRENT_TIMESTAMP - INTERVAL '1 day'
                WHERE up_id = :id
            """), {"id": photo_id})
            await db.commit()
        second = await thumbnail_worker.claim_photo()
        self.assertEqual(second["up_id"], photo_id)
        self.assertNotEqual(first["up_thumbnail_claim_id"], second["up_thumbnail_claim_id"])
        self.assertFalse(await thumbnail_worker.mark_uploaded(
            photo_id, "stale.webp", first["up_thumbnail_claim_id"]))
        self.assertTrue(await thumbnail_worker.mark_uploaded(
            photo_id, "current.webp", second["up_thumbnail_claim_id"]))
