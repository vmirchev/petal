"""Tests for image sanitization performed before an original reaches R2."""

import asyncio
from io import BytesIO
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, UploadFile
from PIL import Image

from app.api.photos import enforce_photo_quotas, read_valid_image, upload_photo
from app.core.config import settings


class _Result:
    def __init__(self, value: object) -> None:
        self.value = value

    def mappings(self) -> "_Result":
        return self

    def one_or_none(self) -> object:
        return self.value

    def one(self) -> object:
        return self.value

    def scalar_one_or_none(self) -> object:
        return self.value


class _Database:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object] | None]] = []

    async def commit(self) -> None:
        pass

    async def execute(self, statement: object, parameters: dict[str, object] | None = None) -> _Result:
        self.calls.append((str(statement), parameters))
        if "SELECT u_id FROM users" in str(statement):
            return _Result(1)
        if "WHERE up_user_id = :user_id AND up_idempotency_key" in str(statement):
            return _Result(None)
        if "AS photo_count" in str(statement):
            return _Result({"photo_count": 0, "storage_bytes": 0, "uploads_today": 0, "concurrent_work": 0})
        if "INSERT INTO users_photos" in str(statement):
            return _Result({
                "up_id": 4, "up_object_key": "users/1/photos/photo.jpg",
                "up_content_type": "image/jpeg", "up_width": 3, "up_height": 2,
                "up_status": "uploading", "up_content_sha256": "hash",
            })
        return _Result((4, "pending"))


class PhotoUploadTests(TestCase):
    def test_stored_original_has_no_exif_and_keeps_its_display_orientation(self) -> None:
        source = Image.new("RGB", (2, 3), "red")
        exif = Image.Exif()
        exif[274] = 6  # Rotate 90 degrees clockwise when displayed.
        exif[270] = "private camera description"
        raw = BytesIO()
        source.save(raw, format="JPEG", exif=exif)
        with Image.open(BytesIO(raw.getvalue())) as uploaded:
            self.assertEqual(uploaded.getexif()[274], 6)
            self.assertEqual(uploaded.getexif()[270], "private camera description")

        content, content_type, extension, width, height = asyncio.run(
            read_valid_image(UploadFile(filename="photo.jpg", file=BytesIO(raw.getvalue())))
        )

        self.assertEqual((content_type, extension), ("image/jpeg", "jpg"))
        self.assertEqual((width, height), (3, 2))
        with Image.open(BytesIO(content)) as stored:
            self.assertEqual(stored.size, (3, 2))
            self.assertEqual(dict(stored.getexif()), {})

    def test_upload_persists_only_sanitized_operational_image_metadata(self) -> None:
        source = Image.new("RGB", (2, 3), "red")
        exif = Image.Exif()
        exif[274] = 6
        raw = BytesIO()
        source.save(raw, format="JPEG", exif=exif)
        db = _Database()
        upload = UploadFile(filename="Ada Lovelace's private photo.jpg", file=BytesIO(raw.getvalue()))

        with (
            patch("app.api.photos.authenticated_user", new=AsyncMock(return_value={"u_id": 1})),
            patch("app.api.photos.bearer_token", return_value="token"),
            patch("app.api.photos.upload_image", new=AsyncMock()) as upload_image,
        ):
            response = asyncio.run(upload_photo(upload, "Bearer token", "key-1", db))

        insert_sql, parameters = next(call for call in db.calls if "INSERT INTO users_photos" in call[0])
        self.assertNotIn("up_original_filename", insert_sql)
        self.assertNotIn("filename", parameters)
        self.assertEqual(parameters["content_type"], "image/jpeg")
        self.assertEqual((parameters["width"], parameters["height"]), (3, 2))
        stored_content = upload_image.await_args.args[1]
        self.assertEqual(parameters["size_bytes"], len(stored_content))
        self.assertEqual(response.status, "pending")

    def test_each_quota_rejects_a_new_reservation(self) -> None:
        cases = [
            ("photo_count", {"photo_count": 1, "storage_bytes": 0, "uploads_today": 0, "concurrent_work": 0}, "Photo count"),
            ("storage", {"photo_count": 0, "storage_bytes": 100, "uploads_today": 0, "concurrent_work": 0}, "Photo storage"),
            ("daily", {"photo_count": 0, "storage_bytes": 0, "uploads_today": 1, "concurrent_work": 0}, "Daily upload"),
            ("work", {"photo_count": 0, "storage_bytes": 0, "uploads_today": 0, "concurrent_work": 1}, "Concurrent image-work"),
        ]
        for _, usage, expected_detail in cases:
            with self.subTest(expected_detail=expected_detail), patch.multiple(
                settings,
                image_user_max_photo_count=1,
                image_user_max_storage_bytes=100,
                image_user_max_uploads_per_day=1,
                image_user_max_concurrent_work=1,
            ):
                database = _Database()
                database.execute = AsyncMock(return_value=_Result(usage))
                with self.assertRaisesRegex(HTTPException, expected_detail) as error:
                    asyncio.run(enforce_photo_quotas(database, 1, 1))
                self.assertEqual(error.exception.status_code, 429)
