"""Short-lived image URLs shared by the API and local image delivery."""

import base64
import hmac
from time import time
from urllib.parse import quote

from app.core.config import settings
from app.services.object_storage import ObjectStorageConfigurationError


def image_signature(object_key: str, expires: int, signing_key: str) -> str:
    payload = f"{object_key}\n{expires}".encode()
    digest = hmac.digest(signing_key.encode(), payload, "sha256")
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def private_cdn_url(object_key: str) -> str:
    base_url = settings.image_cdn_base_url
    signing_key = settings.image_cdn_signing_key
    if not base_url or not signing_key:
        raise ObjectStorageConfigurationError("Private image CDN is not configured.")
    expires = int(time()) + settings.image_cdn_url_ttl_seconds
    signature = image_signature(object_key, expires, signing_key)
    encoded_key = quote(object_key, safe="/")
    return f"{base_url.rstrip('/')}/{encoded_key}?expires={expires}&signature={signature}"


def valid_image_signature(object_key: str, expires: int, signature: str) -> bool:
    signing_key = settings.image_cdn_signing_key
    if not signing_key or expires <= int(time()):
        return False
    expected = image_signature(object_key, expires, signing_key)
    return hmac.compare_digest(expected.encode(), signature.encode())
