"""Authentication and email-queue behavior against isolated PostgreSQL."""

import asyncio
import os
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException, Request
from sqlalchemy import text

from app.api import auth
from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.workers import email_delivery
from integration_support import create_user, reset_database


def request(ip: str = "127.0.0.1") -> Request:
    return Request({"type": "http", "method": "POST", "path": "/auth/request-code",
                    "headers": [], "client": (ip, 1234), "server": ("test", 80),
                    "scheme": "http", "query_string": b""})


@skipUnless(os.getenv("RUN_DB_INTEGRATION_TESTS") == "1", "needs isolated flower_test PostgreSQL")
class AuthIntegrationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await reset_database()

    async def asyncTearDown(self) -> None:
        await engine.dispose()

    async def test_concurrent_code_requests_create_one_job_and_rate_limit_the_other(self) -> None:
        email = f"parallel-{uuid4().hex}@example.com"

        async def issue() -> int:
            async with AsyncSessionLocal() as db:
                try:
                    await auth.request_login_code(auth.RequestLoginCode(email=email), request(), "same-device", db)
                    return 202
                except HTTPException as error:
                    return error.status_code

        with patch.object(settings, "login_code_requests_per_email_hour", 1):
            self.assertCountEqual(await asyncio.gather(issue(), issue()), [202, 429])
        async with AsyncSessionLocal() as db:
            jobs = (await db.execute(text("SELECT count(*) FROM email_jobs"))).scalar_one()
            events = (await db.execute(text("SELECT count(*) FROM auth_rate_limit_events WHERE arle_kind = 'code_requested'"))).scalar_one()
        self.assertEqual((jobs, events), (1, 1))

    async def test_ip_and_device_code_request_limits(self) -> None:
        async def issue(ip: str, device: str) -> int:
            email = f"limit-{uuid4().hex}@example.com"
            async with AsyncSessionLocal() as db:
                try:
                    await auth.request_login_code(auth.RequestLoginCode(email=email), request(ip), device, db)
                    return 202
                except HTTPException as error:
                    return error.status_code

        with patch.object(settings, "login_code_requests_per_ip_hour", 1):
            self.assertEqual(await issue("10.0.0.1", "device-a"), 202)
            self.assertEqual(await issue("10.0.0.1", "device-b"), 429)
        with patch.object(settings, "login_code_requests_per_device_hour", 1):
            self.assertEqual(await issue("10.0.0.2", "device-c"), 202)
            self.assertEqual(await issue("10.0.0.3", "device-c"), 429)

    async def test_invalid_code_locks_account_and_blocks_valid_code(self) -> None:
        email = f"lockout-{uuid4().hex}@example.com"
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                INSERT INTO users (u_email, u_verification_code, u_verification_code_expiration_time)
                VALUES (:email, :code_hash, CURRENT_TIMESTAMP + INTERVAL '10 minutes')
            """), {"email": email, "code_hash": auth.token_hash("123456")})
            await db.commit()

        async def verify(code: str) -> int:
            async with AsyncSessionLocal() as db:
                try:
                    await auth.verify_login_code(auth.VerifyLoginCode(email=email, code=code), request(), "lock-device", db)
                    return 200
                except HTTPException as error:
                    return error.status_code

        with patch.object(settings, "login_code_verify_attempts_per_code", 2):
            self.assertEqual(await verify("000000"), 401)
            self.assertEqual(await verify("000000"), 429)
            self.assertEqual(await verify("123456"), 429)
        async with AsyncSessionLocal() as db:
            count = (await db.execute(text("SELECT count(*) FROM user_sessions"))).scalar_one()
        self.assertEqual(count, 0)

    async def test_concurrent_verification_consumes_code_once(self) -> None:
        email = f"verify-{uuid4().hex}@example.com"
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                INSERT INTO users (u_email, u_verification_code, u_verification_code_expiration_time)
                VALUES (:email, :code_hash, CURRENT_TIMESTAMP + INTERVAL '10 minutes')
            """), {"email": email, "code_hash": auth.token_hash("123456")})
            await db.commit()

        async def verify() -> int:
            async with AsyncSessionLocal() as db:
                try:
                    await auth.verify_login_code(auth.VerifyLoginCode(email=email, code="123456"), request(), "parallel-device", db)
                    return 200
                except HTTPException as error:
                    return error.status_code

        self.assertCountEqual(await asyncio.gather(verify(), verify()), [200, 401])
        async with AsyncSessionLocal() as db:
            count = (await db.execute(text("SELECT count(*) FROM user_sessions WHERE us_revoked_at IS NULL"))).scalar_one()
        self.assertEqual(count, 1)

    async def test_session_expiry_and_selected_revocation(self) -> None:
        owner_id, owner_token = await create_user()
        other_id, other_token = await create_user()
        async with AsyncSessionLocal() as db:
            session_id = (await db.execute(text("SELECT us_id FROM user_sessions WHERE us_user_id = :id"), {"id": owner_id})).scalar_one()
            await db.execute(text("UPDATE user_sessions SET us_last_used_at = CURRENT_TIMESTAMP - INTERVAL '2 days' WHERE us_id = :id"), {"id": session_id})
            await db.commit()
        with patch.object(settings, "session_idle_days", 1):
            with self.assertRaises(HTTPException) as error:
                async with AsyncSessionLocal() as db:
                    await auth.authenticated_user(owner_token, db)
            self.assertEqual(error.exception.status_code, 401)

        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE user_sessions SET us_last_used_at = CURRENT_TIMESTAMP,
                    us_created_at = CURRENT_TIMESTAMP - INTERVAL '3 days'
                WHERE us_id = :id
            """), {"id": session_id})
            await db.commit()
        with patch.object(settings, "session_max_lifetime_days", 2):
            with self.assertRaises(HTTPException) as error:
                async with AsyncSessionLocal() as db:
                    await auth.authenticated_user(owner_token, db)
            self.assertEqual(error.exception.status_code, 401)

        async with AsyncSessionLocal() as db:
            await db.execute(text("UPDATE user_sessions SET us_created_at = CURRENT_TIMESTAMP WHERE us_id = :id"), {"id": session_id})
            await db.commit()
        with self.assertRaises(HTTPException) as error:
            async with AsyncSessionLocal() as db:
                await auth.revoke_session(session_id, f"Bearer {other_token}", db)
        self.assertEqual(error.exception.status_code, 404)
        async with AsyncSessionLocal() as db:
            await auth.revoke_session(session_id, f"Bearer {owner_token}", db)
        with self.assertRaises(HTTPException) as error:
            async with AsyncSessionLocal() as db:
                await auth.authenticated_user(owner_token, db)
        self.assertEqual(error.exception.status_code, 401)

    async def test_expired_email_lease_recovers_without_old_attempt_completing(self) -> None:
        email = f"mail-{uuid4().hex}@example.com"
        async with AsyncSessionLocal() as db:
            await auth.request_login_code(auth.RequestLoginCode(email=email), request(), "mail-device", db)
        first = await email_delivery.claim_next_job()
        self.assertIsNotNone(first)
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                UPDATE email_jobs SET ej_lease_expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second'
                WHERE ej_id = :id
            """), {"id": first["ej_id"]})
            await db.commit()
        self.assertTrue(await email_delivery.recover_one_stalled_job())
        second = await email_delivery.claim_next_job()
        self.assertIsNotNone(second)
        self.assertNotEqual(first["ej_attempt_id"], second["ej_attempt_id"])
        self.assertFalse(await email_delivery.complete_job(first["ej_id"], first["ej_attempt_id"]))
        self.assertTrue(await email_delivery.complete_job(second["ej_id"], second["ej_attempt_id"]))
        async with AsyncSessionLocal() as db:
            row = (await db.execute(text("SELECT ej_status, ej_encrypted_payload FROM email_jobs WHERE ej_id = :id"), {"id": first["ej_id"]})).one()
        self.assertEqual(row.ej_status, "succeeded")
        self.assertIsNone(row.ej_encrypted_payload)
