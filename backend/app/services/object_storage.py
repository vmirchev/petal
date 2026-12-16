"""Cloudflare R2 access through its S3-compatible API."""

import asyncio
from contextlib import closing
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import settings
from app.observability import record_operational_failure


class ObjectStorageConfigurationError(RuntimeError):
    pass


@lru_cache
def r2_client():
    if not all((settings.r2_endpoint_url, settings.r2_access_key_id, settings.r2_secret_access_key, settings.r2_bucket)):
        raise ObjectStorageConfigurationError("Cloudflare R2 is not configured.")
    return boto3.client(
        "s3",
        endpoint_url=settings.r2_endpoint_url,
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            connect_timeout=10,
            read_timeout=60,
            retries={"mode": "standard", "max_attempts": 3},
        ),
    )


async def upload_image(object_key: str, content: bytes, content_type: str) -> None:
    try:
        client = r2_client()
        await asyncio.to_thread(
            client.put_object,
            Bucket=settings.r2_bucket,
            Key=object_key,
            Body=content,
            ContentType=content_type,
        )
    except Exception:
        await record_operational_failure("r2", "upload")
        raise


async def delete_object(object_key: str) -> None:
    try:
        client = r2_client()
        await asyncio.to_thread(client.delete_object, Bucket=settings.r2_bucket, Key=object_key)
    except Exception:
        await record_operational_failure("r2", "delete")
        raise


async def object_exists(object_key: str) -> bool:
    """Return whether R2 has an object, preserving real storage failures."""
    try:
        client = r2_client()
        await asyncio.to_thread(client.head_object, Bucket=settings.r2_bucket, Key=object_key)
        return True
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in {"404", "NoSuchKey", "NotFound"}:
            return False
        await record_operational_failure("r2", "head")
        raise
    except Exception:
        await record_operational_failure("r2", "head")
        raise


def _read_object(object_key: str) -> tuple[bytes, str | None]:
    response = r2_client().get_object(Bucket=settings.r2_bucket, Key=object_key)
    with closing(response["Body"]) as body:
        return body.read(), response.get("ContentType")


async def download_image(object_key: str) -> tuple[bytes, str | None]:
    try:
        return await asyncio.to_thread(_read_object, object_key)
    except Exception:
        await record_operational_failure("r2", "download")
        raise


async def download_object(object_key: str) -> bytes:
    content, _ = await download_image(object_key)
    return content
