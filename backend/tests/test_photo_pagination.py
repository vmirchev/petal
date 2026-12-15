"""Tests for stable photo-list cursor pagination."""

from datetime import UTC, datetime
from unittest import TestCase

from fastapi import HTTPException

from app.api.photos import decode_photo_cursor, encode_photo_cursor


class PhotoPaginationTests(TestCase):
    def test_cursor_round_trip_preserves_timestamp_and_id(self) -> None:
        created_at = datetime(2026, 9, 21, 12, 34, 56, tzinfo=UTC)
        cursor = encode_photo_cursor(created_at, 42)

        self.assertEqual(decode_photo_cursor(cursor), (created_at, 42))

    def test_invalid_cursor_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as error:
            decode_photo_cursor("not-a-cursor")

        self.assertEqual(error.exception.status_code, 400)
