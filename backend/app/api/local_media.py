"""Serve signed images when the local demo enables the media route."""

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Response

from app.services.image_urls import valid_image_signature
from app.services.object_storage import ObjectStorageConfigurationError, download_image


router = APIRouter(include_in_schema=False)
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


@router.get("/media/{object_key:path}")
async def local_image(object_key: str, expires: int, signature: str) -> Response:
    if not valid_image_signature(object_key, expires, signature):
        raise HTTPException(403, "Invalid or expired image URL.")
    try:
        content, content_type = await download_image(object_key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            raise HTTPException(404, "Image unavailable.") from error
        raise HTTPException(502, "Image storage unavailable.") from error
    except (BotoCoreError, ObjectStorageConfigurationError) as error:
        raise HTTPException(502, "Image storage unavailable.") from error
    if content_type not in IMAGE_TYPES:
        raise HTTPException(404, "Image unavailable.")
    return Response(
        content=content,
        media_type=content_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
