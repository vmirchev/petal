"""Exercise the running API, workers, database, and configured R2 bucket.

From backend/ with the stack running:
    docker compose exec -T -e RUN_LIVE_R2_LIFECYCLE=1 api1 python - < tests/live_r2_lifecycle.py

Creates one isolated test user and image. It deletes them only after verifying
that the photo row, deletion tombstone, and both R2 objects are gone.
"""

import asyncio
import io
import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from PIL import Image
from sqlalchemy import text

from app.api.auth import token_hash
from app.core.config import settings
from app.infrastructure.database import AsyncSessionLocal, engine
from app.services.image_urls import image_signature
from app.services.object_storage import object_exists


BASE_URL = os.getenv("LIFECYCLE_API_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = int(os.getenv("R2_LIFECYCLE_TIMEOUT_SECONDS", "240"))
POLL_SECONDS = 2


def request(method: str, path: str, token: str | None = None, body: bytes | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, dict]:
    request_headers = {"Accept": "application/json", "X-Device-Id": "r2-lifecycle-test"}
    if token:
        request_headers["Authorization"] = f"Bearer {token}"
    request_headers.update(headers or {})
    outgoing = Request(BASE_URL + path, data=body, headers=request_headers, method=method)
    try:
        with urlopen(outgoing, timeout=15) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except HTTPError as error:
        raw = error.read()
        return error.code, json.loads(raw) if raw else {}


def sample_image() -> bytes:
    image = Image.new("RGB", (96, 72), (75, 140, 70))
    output = io.BytesIO()
    image.save(output, format="JPEG")
    return output.getvalue()


def local_preview(url: str) -> tuple[int, str]:
    # The public demo URL uses the host's loopback address. This test runs
    # inside an API container, so send the same path and query through nginx.
    parts = urlsplit(url)
    target = urlunsplit(("http", "nginx", parts.path, parts.query, ""))
    try:
        with urlopen(target, timeout=10) as response:
            if not response.read():
                raise AssertionError("Signed image response is empty")
            return response.status, response.headers.get_content_type()
    except HTTPError as error:
        return error.code, error.headers.get_content_type()


def upload(token: str) -> tuple[int, dict]:
    boundary = "flower-lifecycle-" + uuid4().hex
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="lifecycle.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode() + sample_image() + f"\r\n--{boundary}--\r\n".encode()
    return request("POST", "/photos", token, body, {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Idempotency-Key": uuid4().hex,
    })


async def create_test_user() -> tuple[int, str]:
    token = uuid4().hex
    email = f"r2-lifecycle-{uuid4().hex}@example.invalid"
    async with AsyncSessionLocal() as db:
        user_id = (await db.execute(text(
            "INSERT INTO users (u_email) VALUES (:email) RETURNING u_id"
        ), {"email": email})).scalar_one()
        await db.execute(text("""
            INSERT INTO user_sessions (us_user_id, us_token_hash, us_device_id)
            VALUES (:user_id, :token_hash, 'r2-lifecycle-test')
        """), {"user_id": user_id, "token_hash": token_hash(token)})
        await db.commit()
    return user_id, token


async def photo_row(user_id: int, photo_id: int) -> dict | None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("""
            SELECT up_object_key, up_thumbnail_object_key, up_status
            FROM users_photos WHERE up_user_id = :user_id AND up_id = :photo_id
        """), {"user_id": user_id, "photo_id": photo_id})
        row = result.mappings().one_or_none()
        return dict(row) if row else None


async def test_photos(user_id: int) -> list[int]:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text(
            "SELECT up_id FROM users_photos WHERE up_user_id = :user_id"
        ), {"user_id": user_id})
        return list(result.scalars())


async def tombstone_exists(photo_id: int) -> bool:
    async with AsyncSessionLocal() as db:
        result = await db.execute(text(
            "SELECT 1 FROM photo_deletion_jobs WHERE pdj_photo_id = :photo_id"
        ), {"photo_id": photo_id})
        return result.scalar_one_or_none() is not None


async def wait_for(label: str, check, timeout: int = TIMEOUT):
    deadline = time.monotonic() + timeout
    while True:
        value = await check()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"Timed out waiting for {label} after {timeout}s")
        await asyncio.sleep(POLL_SECONDS)


async def cleanup(user_id: int, token: str) -> None:
    photo_ids = await test_photos(user_id)
    keys = set()
    for photo_id in photo_ids:
        row = await photo_row(user_id, photo_id)
        if row:
            keys.add(row["up_object_key"])
            keys.add(row["up_object_key"].rsplit(".", 1)[0] + ".thumbnail.webp")
            if row["up_thumbnail_object_key"]:
                keys.add(row["up_thumbnail_object_key"])
        if row and row["up_status"] != "deleting":
            status, _ = request("DELETE", f"/photos/{photo_id}", token)
            if status != 202:
                raise RuntimeError(f"Cleanup could not queue deletion for photo {photo_id}: HTTP {status}")

    async def all_removed() -> bool:
        if await test_photos(user_id):
            return False
        for photo_id in photo_ids:
            if await tombstone_exists(photo_id):
                return False
        for key in keys:
            if await object_exists(key):
                return False
        return True

    await wait_for("test photo and tombstone cleanup", all_removed)
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM users WHERE u_id = :user_id"), {"user_id": user_id})
        await db.commit()


async def main() -> None:
    if os.getenv("RUN_LIVE_R2_LIFECYCLE") != "1":
        raise RuntimeError("Set RUN_LIVE_R2_LIFECYCLE=1 to run against the configured R2 bucket")
    if not all((settings.r2_endpoint_url, settings.r2_access_key_id,
                settings.r2_secret_access_key, settings.r2_bucket,
                settings.image_cdn_base_url, settings.image_cdn_signing_key)):
        raise RuntimeError("R2 and private image delivery must be configured")
    status, health = request("GET", "/health")
    if status != 200 or health.get("status") != "ok":
        raise RuntimeError(f"API is not healthy: HTTP {status}")

    user_id, token = await create_test_user()
    photo_id = None
    original_key = None
    thumbnail_key = None
    print(f"Created isolated lifecycle test user {user_id}")
    try:
        status, body = upload(token)
        if status != 201:
            raise AssertionError(f"Upload failed: HTTP {status}: {body.get('detail', '')}")
        photo_id = int(body["photo_id"])

        async def thumbnail_ready():
            row = await photo_row(user_id, photo_id)
            return row if row and row["up_status"] == "uploaded" and row["up_thumbnail_object_key"] else None

        row = await wait_for("thumbnail upload", thumbnail_ready)
        original_key = row["up_object_key"]
        thumbnail_key = row["up_thumbnail_object_key"]
        if not await object_exists(original_key) or not await object_exists(thumbnail_key):
            raise AssertionError("Original or thumbnail is missing from R2 before deletion")

        async def classification_ready():
            code, result = request("GET", f"/photos/{photo_id}/classification", token)
            if code != 200:
                raise AssertionError(f"Classification endpoint returned HTTP {code}")
            if result["classification_status"] == "failed":
                raise AssertionError("Classification worker reached terminal failure")
            return result if result["classification_status"] == "completed" else None

        classification = await wait_for("classification", classification_ready)
        if classification["recognition_status"] not in ("recognized", "unknown"):
            raise AssertionError("Classification did not include an evaluated recognition status")
        if (classification["recognition_status"] == "unknown") != (classification["predictions"] == []):
            raise AssertionError("Unknown result and predictions disagree")

        status, listing = request("GET", "/photos?limit=10", token)
        if status != 200:
            raise AssertionError(f"Photo list returned HTTP {status}")
        listed = next((item for item in listing["photos"] if item["photo_id"] == photo_id), None)
        if not listed or not listed["thumbnail_url"] or listed["classification_status"] != "completed":
            raise AssertionError("Completed photo or thumbnail is missing from the list")

        if settings.local_image_delivery:
            assert local_preview(listed["image_url"]) == (200, "image/jpeg")
            assert local_preview(listed["thumbnail_url"]) == (200, "image/webp")
            assert local_preview(listed["thumbnail_url"] + "x")[0] == 403
            preview = urlsplit(listed["thumbnail_url"])
            expired = int(time.time()) - 1
            expired_query = urlencode({
                "expires": expired,
                "signature": image_signature(thumbnail_key, expired, settings.image_cdn_signing_key),
            })
            assert local_preview(urlunsplit(preview._replace(query=expired_query)))[0] == 403

        status, _ = request("DELETE", f"/photos/{photo_id}", token)
        if status != 202:
            raise AssertionError(f"Delete returned HTTP {status}")
        if request("GET", f"/photos/{photo_id}/classification", token)[0] != 404:
            raise AssertionError("Deleted photo remains visible through classification endpoint")
        status, listing = request("GET", "/photos?limit=10", token)
        if status != 200 or any(item["photo_id"] == photo_id for item in listing["photos"]):
            raise AssertionError("Deleted photo remains visible in the list")

        async def removal_complete() -> bool:
            return (await photo_row(user_id, photo_id) is None
                    and not await tombstone_exists(photo_id)
                    and not await object_exists(original_key)
                    and not await object_exists(thumbnail_key))

        await wait_for("R2 deletion and tombstone closure", removal_complete)
        if settings.local_image_delivery:
            assert local_preview(listed["image_url"])[0] == 404
            assert local_preview(listed["thumbnail_url"])[0] == 404
    finally:
        try:
            await cleanup(user_id, token)
            print("Removed isolated test account")
        except Exception as error:
            print(f"Cleanup incomplete for test user {user_id}, photo {photo_id}: {error}")
            raise
        finally:
            await engine.dispose()
    print("PASS: upload → thumbnail → classification → list → delete → R2 absence")


if __name__ == "__main__":
    asyncio.run(main())
