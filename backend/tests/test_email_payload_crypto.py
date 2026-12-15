import base64
from unittest import TestCase
from unittest.mock import patch

from app.core.config import settings
from app.domain.email import OutgoingEmail
from app.infrastructure.email.payload_crypto import decrypt_email_payload, encrypt_email_payload


def key(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii")


class EmailPayloadCryptoTests(TestCase):
    def test_envelope_round_trip_uses_the_first_versioned_key(self) -> None:
        key_ring = f"v2:{key(b'2' * 32)},v1:{key(b'1' * 32)}"
        email = OutgoingEmail("person@example.com", "A subject", "A secret code: 123456")
        with patch.object(settings, "email_payload_encryption_keys", key_ring):
            encrypted = encrypt_email_payload(email)
            decrypted = decrypt_email_payload({
                "ej_encrypted_payload": encrypted.ciphertext,
                "ej_payload_nonce": encrypted.nonce,
                "ej_wrapped_key": encrypted.wrapped_key,
                "ej_wrapped_key_nonce": encrypted.wrapped_key_nonce,
                "ej_payload_key_version": encrypted.key_version,
            })

        self.assertEqual("v2", encrypted.key_version)
        self.assertEqual(email, decrypted)
        self.assertNotIn("123456", encrypted.ciphertext)

    def test_retained_previous_key_decrypts_a_job_after_rotation(self) -> None:
        old_key = key(b"1" * 32)
        email = OutgoingEmail("person@example.com", "A subject", "A secret code: 654321")
        with patch.object(settings, "email_payload_encryption_keys", f"v1:{old_key}"):
            encrypted = encrypt_email_payload(email)
        with patch.object(
            settings, "email_payload_encryption_keys", f"v2:{key(b'2' * 32)},v1:{old_key}"
        ):
            decrypted = decrypt_email_payload({
                "ej_encrypted_payload": encrypted.ciphertext,
                "ej_payload_nonce": encrypted.nonce,
                "ej_wrapped_key": encrypted.wrapped_key,
                "ej_wrapped_key_nonce": encrypted.wrapped_key_nonce,
                "ej_payload_key_version": encrypted.key_version,
            })

        self.assertEqual(email, decrypted)
