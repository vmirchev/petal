"""Fixtures restricted to the isolated flower_test database."""

import hashlib
from uuid import uuid4

from sqlalchemy import text

from app.api.auth import token_hash
from app.infrastructure.database import AsyncSessionLocal, engine


async def reset_database() -> None:
    async with engine.begin() as connection:
        name = (await connection.execute(text("SELECT current_database()"))).scalar_one()
        if name != "flower_test":
            raise RuntimeError(f"Refusing to reset non-test database: {name}")
        rows = await connection.execute(text("""
            SELECT tablename FROM pg_tables
            WHERE schemaname = 'public' AND tablename <> 'alembic_version'
        """))
        tables = [f'"{row[0]}"' for row in rows]
        if tables:
            await connection.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))


async def create_user(email: str | None = None, device_id: str | None = None) -> tuple[int, str]:
    token = uuid4().hex
    email = email or f"test-{uuid4().hex}@example.com"
    async with AsyncSessionLocal() as db:
        user_id = (await db.execute(text("""
            INSERT INTO users (u_email) VALUES (:email) RETURNING u_id
        """), {"email": email})).scalar_one()
        await db.execute(text("""
            INSERT INTO user_sessions (us_user_id, us_token_hash, us_device_id)
            VALUES (:user_id, :token_hash, :device_id)
        """), {"user_id": user_id, "token_hash": token_hash(token), "device_id": device_id})
        await db.commit()
    return user_id, token


async def create_photo(user_id: int, status: str = "uploaded", with_job: bool = False) -> tuple[int, str]:
    key = f"users/{user_id}/photos/{uuid4().hex}.jpg"
    async with AsyncSessionLocal() as db:
        photo_id = (await db.execute(text("""
            INSERT INTO users_photos
                (up_user_id, up_object_key, up_content_type, up_size_bytes,
                 up_width, up_height, up_status, up_content_sha256)
            VALUES (:user_id, :key, 'image/jpeg', 100, 10, 10, :status, :sha256)
            RETURNING up_id
        """), {"user_id": user_id, "key": key, "status": status,
               "sha256": hashlib.sha256(key.encode()).hexdigest()})).scalar_one()
        if with_job:
            await db.execute(text("INSERT INTO classification_jobs (cj_photo_id) VALUES (:id)"), {"id": photo_id})
        await db.commit()
    return photo_id, key


def recognized_result(name: str = "aloe vera") -> dict:
    return {
        "model": {"architecture": "siglip2", "source_run_name": "test-run"},
        "recognition_status": "recognized",
        "energy_score": 4.0,
        "energy_threshold": 3.391984993585834,
        "predictions": [{"class_name": name, "confidence": 0.9}],
    }


def unknown_result() -> dict:
    return {
        "model": {"architecture": "siglip2", "source_run_name": "test-run"},
        "recognition_status": "unknown",
        "energy_score": 2.0,
        "energy_threshold": 3.391984993585834,
        "predictions": [],
    }
