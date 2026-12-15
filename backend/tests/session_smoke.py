"""Run inside an API container to check live session rotation and revocation.

Usage: docker compose exec -T api1 python - < tests/session_smoke.py
Creates a temporary account and removes it in a finally block.
"""

import asyncio
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from sqlalchemy import text

from app.api.auth import token_hash
from app.infrastructure.database import AsyncSessionLocal


BASE = "http://127.0.0.1:8000"
EMAIL = f"session-smoke-{uuid4().hex}@example.com"
DEVICE = f"session-smoke-{uuid4().hex}"
OLD_TOKENS = [uuid4().hex, uuid4().hex]
OTHER_TOKEN = uuid4().hex


async def seed() -> tuple[int, int]:
    async with AsyncSessionLocal() as db:
        user_id = (await db.execute(text("""
            INSERT INTO users (u_email, u_verification_code, u_verification_code_expiration_time)
            VALUES (:email, :code_hash, CURRENT_TIMESTAMP + INTERVAL '10 minutes')
            RETURNING u_id
        """), {"email": EMAIL, "code_hash": token_hash("654321")})).scalar_one()
        for token in OLD_TOKENS:
            await db.execute(text("""
                INSERT INTO user_sessions (us_user_id, us_token_hash, us_device_id)
                VALUES (:user_id, :token_hash, :device_id)
            """), {"user_id": user_id, "token_hash": token_hash(token), "device_id": DEVICE})
        other_id = (await db.execute(text("""
            INSERT INTO user_sessions (us_user_id, us_token_hash, us_device_id)
            VALUES (:user_id, :token_hash, 'another-device') RETURNING us_id
        """), {"user_id": user_id, "token_hash": token_hash(OTHER_TOKEN)})).scalar_one()
        await db.commit()
    return user_id, other_id


async def cleanup(user_id: int) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM users WHERE u_id = :user_id"), {"user_id": user_id})
        await db.commit()


def call(method: str, path: str, token: str | None = None, data: dict | None = None, device: str | None = None) -> tuple[int, dict]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if device:
        headers["X-Device-Id"] = device
    body = json.dumps(data).encode() if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=10) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except HTTPError as error:
        return error.code, {}


async def main() -> None:
    user_id, other_id = await seed()
    try:
        code, result = call("POST", "/auth/verify-code", data={"email": EMAIL, "code": "654321"}, device=DEVICE)
        assert code == 200, code
        current = result["remember_token"]
        for old in OLD_TOKENS:
            assert call("GET", "/auth/sessions", token=old)[0] == 401
        code, result = call("GET", "/auth/sessions", token=current)
        assert code == 200 and len(result["sessions"]) == 2, result
        assert sum(item["device_id"] == DEVICE for item in result["sessions"]) == 1
        assert call("POST", f"/auth/sessions/{other_id}/revoke", token=current)[0] == 204
        assert len(call("GET", "/auth/sessions", token=current)[1]["sessions"]) == 1
        async with AsyncSessionLocal() as db:
            await db.execute(text("""
                INSERT INTO user_sessions (us_user_id, us_token_hash, us_device_id)
                VALUES (:user_id, :token_hash, 'third-device')
            """), {"user_id": user_id, "token_hash": token_hash(uuid4().hex)})
            await db.commit()
        assert call("POST", "/auth/sessions/revoke-others", token=current)[0] == 204
        assert len(call("GET", "/auth/sessions", token=current)[1]["sessions"]) == 1
        print("Session rotation and revocation smoke test passed")
    finally:
        await cleanup(user_id)


asyncio.run(main())
