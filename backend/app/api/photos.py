"""Authenticated image upload endpoints."""

from io import BytesIO
import base64
import binascii
from datetime import datetime
import hashlib
import hmac
import json
import logging
from time import time
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import authenticated_user, bearer_token
from app.core.config import settings
from app.infrastructure.database import get_db
from app.services.object_storage import ObjectStorageConfigurationError, upload_image
from app.services.toxicity import toxicity_for_result

router = APIRouter(prefix="/photos", tags=["photos"])
logger = logging.getLogger("uvicorn.error")

IMAGE_FORMATS = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
}


class PhotoUploadResponse(BaseModel):
    photo_id: int
    status: str
    content_type: str
    width: int
    height: int


class PhotoListItem(BaseModel):
    photo_id: int
    content_type: str
    width: int
    height: int
    status: str
    created_at: str
    image_url: str
    thumbnail_url: str | None
    classification_status: str
    classification_model: str | None = None
    recognition_status: str | None = None
    energy_score: float | None = None
    energy_threshold: float | None = None
    predictions: list[dict] | None = None
    cat_toxicity: dict | None = None


class PhotoListResponse(BaseModel):
    photos: list[PhotoListItem]
    next_cursor: str | None = None


class PhotoDeleteResponse(BaseModel):
    photo_id: int
    status: str


class ClassificationResponse(BaseModel):
    photo_id: int
    classification_status: str
    classification_model: str | None = None
    recognition_status: str | None = None
    energy_score: float | None = None
    energy_threshold: float | None = None
    predictions: list[dict] | None = None
    cat_toxicity: dict | None = None


def private_cdn_url(object_key: str) -> str:
    """Create the URL contract enforced by the private CDN/edge worker.

    The CDN receives a percent-encoded object key and only serves it when the
    `expires` and `signature` query parameters validate HMAC-SHA256(key + "\\n" +
    expires) with IMAGE_CDN_SIGNING_KEY.
    """
    if not settings.image_cdn_base_url or not settings.image_cdn_signing_key:
        raise ObjectStorageConfigurationError("Private image CDN is not configured.")
    expires = int(time()) + settings.image_cdn_url_ttl_seconds
    payload = f"{object_key}\n{expires}".encode()
    signature = base64.urlsafe_b64encode(
        hmac.new(settings.image_cdn_signing_key.encode(), payload, hashlib.sha256).digest()
    ).rstrip(b"=").decode()
    encoded_key = quote(object_key, safe="/")
    return f"{settings.image_cdn_base_url.rstrip('/')}/{encoded_key}?expires={expires}&signature={signature}"


def encode_photo_cursor(created_at: datetime, photo_id: int) -> str:
    """Encode the final row of a page for stable descending keyset pagination."""
    payload = json.dumps({"created_at": created_at.isoformat(), "photo_id": photo_id}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode()


def decode_photo_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode())
        created_at = datetime.fromisoformat(payload["created_at"])
        photo_id = payload["photo_id"]
        if created_at.tzinfo is None or not isinstance(photo_id, int) or photo_id < 1:
            raise ValueError
        return created_at, photo_id
    except (binascii.Error, KeyError, TypeError, ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid photo page cursor.") from None


async def read_valid_image(upload: UploadFile) -> tuple[bytes, str, str, int, int]:
    content = bytearray()
    while chunk := await upload.read(64 * 1024):
        content.extend(chunk)
        if len(content) > settings.image_max_upload_bytes:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Image is too large.")
    if not content:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose an image to upload.")
    try:
        with Image.open(BytesIO(content)) as image:
            image.verify()
        with Image.open(BytesIO(content)) as image:
            image_format = image.format
            if image_format not in IMAGE_FORMATS:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Use a JPEG, PNG, or WebP image.")
            # Do not retain location or other camera metadata in R2. Applying
            # the EXIF orientation before re-encoding preserves the intended view.
            image = ImageOps.exif_transpose(image)
            width, height = image.size
            sanitized = BytesIO()
            image.save(sanitized, format=image_format)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The upload is not a valid image.") from None
    if width * height > settings.image_max_pixels:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Image dimensions are too large.")
    content_type, extension = IMAGE_FORMATS[image_format]
    return sanitized.getvalue(), content_type, extension, width, height


async def enforce_photo_quotas(db: AsyncSession, user_id: int, new_size_bytes: int) -> None:
    """Enforce quotas while the caller holds the user's row lock."""
    result = await db.execute(text("""
        SELECT
            COUNT(*) FILTER (WHERE up_status <> 'deleted') AS photo_count,
            COALESCE(SUM(up_size_bytes) FILTER (WHERE up_status <> 'deleted'), 0) AS storage_bytes,
            COUNT(*) FILTER (
                WHERE up_created_at >= (date_trunc('day', CURRENT_TIMESTAMP AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
            ) AS uploads_today,
            COUNT(*) FILTER (WHERE up_status IN ('uploading', 'pending', 'processing')) AS concurrent_work
        FROM users_photos
        WHERE up_user_id = :user_id
    """), {"user_id": user_id})
    usage = result.mappings().one()
    if usage["photo_count"] >= settings.image_user_max_photo_count:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Photo count limit reached.")
    if int(usage["storage_bytes"]) + new_size_bytes > settings.image_user_max_storage_bytes:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Photo storage limit reached.")
    if usage["uploads_today"] >= settings.image_user_max_uploads_per_day:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Daily upload limit reached.")
    if usage["concurrent_work"] >= settings.image_user_max_concurrent_work:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Concurrent image-work limit reached.")


@router.post("", response_model=PhotoUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_photo(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> PhotoUploadResponse:
    user = await authenticated_user(bearer_token(authorization), db)
    await db.commit()
    if idempotency_key is None or not 1 <= len(idempotency_key) <= 128:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Send an Idempotency-Key header of up to 128 characters.")
    content, content_type, extension, width, height = await read_valid_image(file)
    content_sha256 = hashlib.sha256(content).hexdigest()
    object_key = f"users/{user['u_id']}/photos/{uuid4().hex}.{extension}"
    try:
        # Serialize reservations for this user. Quota checks and the insert below
        # therefore observe every in-flight upload from every API replica.
        lock = await db.execute(text("""
            SELECT u_id FROM users WHERE u_id = :user_id FOR UPDATE
        """), {"user_id": user["u_id"]})
        if lock.scalar_one_or_none() is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session.")
        existing = await db.execute(text("""
            SELECT up_id, up_object_key, up_content_type, up_width, up_height, up_status, up_content_sha256
            FROM users_photos
            WHERE up_user_id = :user_id AND up_idempotency_key = :idempotency_key
        """), {"user_id": user["u_id"], "idempotency_key": idempotency_key})
        photo = existing.mappings().one_or_none()
        if photo is not None:
            if photo["up_content_sha256"] != content_sha256:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This Idempotency-Key was already used for a different image.")
            if photo["up_status"] != "uploading":
                return PhotoUploadResponse(photo_id=photo["up_id"], status=photo["up_status"], content_type=photo["up_content_type"], width=photo["up_width"], height=photo["up_height"])
        if photo is None:
            await enforce_photo_quotas(db, user["u_id"], len(content))
            reservation = await db.execute(text("""
                INSERT INTO users_photos (
                    up_user_id, up_object_key, up_content_type,
                    up_size_bytes, up_width, up_height, up_status, up_idempotency_key, up_content_sha256
                ) VALUES (
                    :user_id, :object_key, :content_type,
                    :size_bytes, :width, :height, 'uploading', :idempotency_key, :content_sha256
                )
                RETURNING up_id, up_object_key, up_content_type, up_width, up_height, up_status, up_content_sha256
            """), {
                "user_id": user["u_id"], "object_key": object_key,
                "content_type": content_type,
                "size_bytes": len(content), "width": width, "height": height,
                "idempotency_key": idempotency_key, "content_sha256": content_sha256,
            })
            photo = reservation.mappings().one()
            await db.execute(text("""
                INSERT INTO classification_jobs (cj_photo_id) VALUES (:photo_id)
            """), {"photo_id": photo["up_id"]})
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        logger.exception("Could not reserve image upload for user_id=%s", user["u_id"])
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Image upload is temporarily unavailable.") from None
    try:
        await upload_image(photo["up_object_key"], content, content_type)
        result = await db.execute(text("""
            UPDATE users_photos SET up_status = 'pending'
            WHERE up_id = :photo_id AND up_status = 'uploading'
            RETURNING up_id, up_status
        """), {"photo_id": photo["up_id"]})
        photo_id, photo_status = result.one_or_none() or (photo["up_id"], "pending")
        await db.commit()
    except ObjectStorageConfigurationError as error:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Image storage is not configured.") from error
    except Exception:
        await db.rollback()
        logger.exception("R2 upload failed for user_id=%s photo_id=%s", user["u_id"], photo["up_id"])
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Image upload is temporarily unavailable; retry with the same Idempotency-Key.") from None
    return PhotoUploadResponse(photo_id=photo_id, status=photo_status, content_type=photo["up_content_type"], width=photo["up_width"], height=photo["up_height"])


@router.get("", response_model=PhotoListResponse)
async def list_photos(
    authorization: str | None = Header(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> PhotoListResponse:
    user = await authenticated_user(bearer_token(authorization), db)
    cursor_created_at, cursor_photo_id = decode_photo_cursor(cursor) if cursor else (None, None)
    result = await db.execute(text("""
        SELECT photo.up_id, photo.up_object_key, photo.up_thumbnail_object_key,
               photo.up_content_type, photo.up_width, photo.up_height, photo.up_status,
               photo.up_created_at, job.cj_status, result.pc_model_architecture,
               result.pc_model_run_name, result.pc_recognition_status,
               result.pc_energy_score, result.pc_energy_threshold, result.pc_predictions
        FROM users_photos photo
        LEFT JOIN classification_jobs job ON job.cj_photo_id = photo.up_id
        LEFT JOIN photo_classifications result ON result.pc_photo_id = photo.up_id
        WHERE photo.up_user_id = :user_id AND photo.up_status NOT IN ('deleted', 'deleting')
          AND (CAST(:cursor_created_at AS TIMESTAMPTZ) IS NULL
               OR (photo.up_created_at, photo.up_id) < (CAST(:cursor_created_at AS TIMESTAMPTZ), :cursor_photo_id))
        ORDER BY photo.up_created_at DESC, photo.up_id DESC
        LIMIT :page_size
    """), {
        "user_id": user["u_id"], "cursor_created_at": cursor_created_at,
        "cursor_photo_id": cursor_photo_id, "page_size": limit + 1,
    })
    try:
        rows = list(result)
        has_next_page = len(rows) > limit
        page_rows = rows[:limit]
        photos = [
            PhotoListItem(
                photo_id=row.up_id,
                content_type=row.up_content_type,
                width=row.up_width,
                height=row.up_height,
                status=row.up_status,
                created_at=row.up_created_at.isoformat(),
                image_url=private_cdn_url(row.up_object_key),
                thumbnail_url=private_cdn_url(row.up_thumbnail_object_key) if row.up_thumbnail_object_key else None,
                classification_status=(
                    "upload_failed" if row.up_status == "failed" else
                    "not_classified" if row.cj_status is None else row.cj_status
                ),
                classification_model=(row.pc_model_run_name or row.pc_model_architecture) if row.pc_model_architecture else None,
                recognition_status=row.pc_recognition_status,
                energy_score=row.pc_energy_score,
                energy_threshold=row.pc_energy_threshold,
                predictions=row.pc_predictions,
                cat_toxicity=toxicity_for_result(row.cj_status, row.pc_recognition_status, row.pc_predictions),
            )
            for row in page_rows
        ]
    except ObjectStorageConfigurationError as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Private image delivery is not configured.") from error
    next_cursor = encode_photo_cursor(page_rows[-1].up_created_at, page_rows[-1].up_id) if has_next_page else None
    return PhotoListResponse(photos=photos, next_cursor=next_cursor)


@router.get("/{photo_id}/classification", response_model=ClassificationResponse)
async def get_classification(
    photo_id: int,
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> ClassificationResponse:
    user = await authenticated_user(bearer_token(authorization), db)
    result = await db.execute(text("""
        SELECT photo.up_status, job.cj_status, classification.pc_model_architecture,
               classification.pc_model_run_name, classification.pc_recognition_status,
               classification.pc_energy_score, classification.pc_energy_threshold,
               classification.pc_predictions
        FROM users_photos photo
        LEFT JOIN classification_jobs job ON job.cj_photo_id = photo.up_id
        LEFT JOIN photo_classifications classification ON classification.pc_photo_id = photo.up_id
        WHERE photo.up_id = :photo_id AND photo.up_user_id = :user_id
          AND photo.up_status NOT IN ('deleted', 'deleting')
    """), {"photo_id": photo_id, "user_id": user["u_id"]})
    row = result.one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found.")
    return ClassificationResponse(
        photo_id=photo_id,
        classification_status="upload_failed" if row.up_status == "failed" else (row.cj_status or "not_classified"),
        classification_model=(row.pc_model_run_name or row.pc_model_architecture) if row.pc_model_architecture else None,
        recognition_status=row.pc_recognition_status,
        energy_score=row.pc_energy_score,
        energy_threshold=row.pc_energy_threshold,
        predictions=row.pc_predictions,
        cat_toxicity=toxicity_for_result(row.cj_status, row.pc_recognition_status, row.pc_predictions),
    )


@router.post("/{photo_id}/classification/retry", response_model=PhotoDeleteResponse, status_code=status.HTTP_202_ACCEPTED)
async def retry_classification(
    photo_id: int,
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> PhotoDeleteResponse:
    user = await authenticated_user(bearer_token(authorization), db)
    result = await db.execute(text("""
        UPDATE classification_jobs job
        SET cj_status = 'queued', cj_attempts = 0,
            cj_next_attempt_at = CURRENT_TIMESTAMP, cj_last_error = NULL,
            cj_lease_token = NULL, cj_lease_until = NULL
        FROM users_photos photo
        WHERE job.cj_photo_id = photo.up_id
          AND photo.up_id = :photo_id AND photo.up_user_id = :user_id
          AND photo.up_status IN ('uploaded', 'thumbnail_failed')
          AND job.cj_status = 'failed'
        RETURNING job.cj_photo_id
    """), {"photo_id": photo_id, "user_id": user["u_id"]})
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Classification cannot be retried for this image.")
    await db.commit()
    return PhotoDeleteResponse(photo_id=photo_id, status="queued")


@router.delete("/{photo_id}", response_model=PhotoDeleteResponse, status_code=status.HTTP_202_ACCEPTED)
async def delete_photo(
    photo_id: int,
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> PhotoDeleteResponse:
    """Durably queue a user's image for irreversible object-storage deletion."""
    user = await authenticated_user(bearer_token(authorization), db)
    # Snapshot the upload state before changing it to 'deleting'. An in-flight
    # original PUT needs the same late-write reconciliation as a thumbnail.
    await db.execute(text("""
        INSERT INTO photo_deletion_jobs
            (pdj_photo_id, pdj_original_key, pdj_thumbnail_key,
             pdj_recorded_thumbnail_key, pdj_upload_settle_until)
        SELECT up_id, up_object_key,
               regexp_replace(up_object_key, '\\.[^.]+$', '') || '.thumbnail.webp',
               up_thumbnail_object_key,
               CASE WHEN up_status = 'uploading' THEN CURRENT_TIMESTAMP +
                   (CAST(:settle AS DOUBLE PRECISION) * INTERVAL '1 second') END
        FROM users_photos
        WHERE up_id = :photo_id AND up_user_id = :user_id
        ON CONFLICT (pdj_photo_id) DO NOTHING
    """), {"photo_id": photo_id, "user_id": user["u_id"],
           "settle": settings.image_thumbnail_attempt_settle_seconds})
    result = await db.execute(text("""
        UPDATE users_photos
        SET up_status = 'deleting', up_deletion_started_at = NULL,
            up_deletion_attempts = 0, up_deletion_next_attempt_at = CURRENT_TIMESTAMP
        WHERE up_id = :photo_id AND up_user_id = :user_id
          AND up_status <> 'deleting'
        RETURNING up_id
    """), {"photo_id": photo_id, "user_id": user["u_id"]})
    queued = result.scalar_one_or_none()
    if queued is None:
        existing = await db.execute(text("""
            SELECT up_status FROM users_photos
            WHERE up_id = :photo_id AND up_user_id = :user_id
        """), {"photo_id": photo_id, "user_id": user["u_id"]})
        if existing.scalar_one_or_none() != "deleting":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found.")
    await db.commit()
    return PhotoDeleteResponse(photo_id=photo_id, status="deleting")
