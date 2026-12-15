"""Versioned envelope encryption for durable email payloads.

Production should inject EMAIL_PAYLOAD_ENCRYPTION_KEYS from a secret manager.
The first key encrypts new jobs; retained keys decrypt older jobs during rotation.
"""

import base64
import binascii
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings
from app.domain.email import OutgoingEmail


class EmailPayloadCryptoError(Exception):
    pass


@dataclass(frozen=True)
class EncryptedEmailPayload:
    ciphertext: str
    nonce: str
    wrapped_key: str
    wrapped_key_nonce: str
    key_version: str


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii")


def _b64decode(value: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(value.encode("ascii"))
    except (ValueError, UnicodeEncodeError, binascii.Error) as error:
        raise EmailPayloadCryptoError("Email payload encryption data is malformed") from error


def configured_keys() -> dict[str, bytes]:
    raw = settings.email_payload_encryption_keys
    if not raw:
        raise EmailPayloadCryptoError("EMAIL_PAYLOAD_ENCRYPTION_KEYS is not configured")
    keys: dict[str, bytes] = {}
    for entry in raw.split(","):
        version, separator, encoded_key = entry.strip().partition(":")
        if not separator or not version or version in keys:
            raise EmailPayloadCryptoError("Email payload key ring is invalid")
        key = _b64decode(encoded_key)
        if len(key) != 32:
            raise EmailPayloadCryptoError("Email payload keys must be 256-bit base64 values")
        keys[version] = key
    return keys


def encrypt_email_payload(email: OutgoingEmail) -> EncryptedEmailPayload:
    keys = configured_keys()
    key_version, wrapping_key = next(iter(keys.items()))
    payload_key = AESGCM.generate_key(bit_length=256)
    payload_nonce = os.urandom(12)
    plaintext = json.dumps(
        {"recipient": email.recipient, "subject": email.subject, "body": email.body},
        separators=(",", ":"),
    ).encode("utf-8")
    ciphertext = AESGCM(payload_key).encrypt(payload_nonce, plaintext, None)
    wrapped_key_nonce = os.urandom(12)
    wrapped_key = AESGCM(wrapping_key).encrypt(
        wrapped_key_nonce, payload_key, key_version.encode("utf-8")
    )
    return EncryptedEmailPayload(
        ciphertext=_b64encode(ciphertext), nonce=_b64encode(payload_nonce),
        wrapped_key=_b64encode(wrapped_key), wrapped_key_nonce=_b64encode(wrapped_key_nonce),
        key_version=key_version,
    )


def decrypt_email_payload(job: dict[str, object]) -> OutgoingEmail:
    try:
        version = str(job["ej_payload_key_version"])
        wrapping_key = configured_keys()[version]
        payload_key = AESGCM(wrapping_key).decrypt(
            _b64decode(str(job["ej_wrapped_key_nonce"])),
            _b64decode(str(job["ej_wrapped_key"])), version.encode("utf-8"),
        )
        plaintext = AESGCM(payload_key).decrypt(
            _b64decode(str(job["ej_payload_nonce"])),
            _b64decode(str(job["ej_encrypted_payload"])), None,
        )
        payload = json.loads(plaintext)
        return OutgoingEmail(str(payload["recipient"]), str(payload["subject"]), str(payload["body"]))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, InvalidTag) as error:
        raise EmailPayloadCryptoError("Email payload cannot be decrypted") from error
