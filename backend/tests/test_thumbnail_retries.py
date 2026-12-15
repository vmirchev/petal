"""Tests for thumbnail retry scheduling."""

import asyncio
from unittest import TestCase
from unittest.mock import patch

from app.core.config import settings
from app.workers.thumbnail_worker import retry_delay_seconds, schedule_thumbnail_retry


class _Result:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalar_one_or_none(self) -> object:
        return self.value


class _Session:
    def __init__(self, attempt: int) -> None:
        self.attempt = attempt
        self.calls: list[dict[str, object]] = []

    async def execute(self, _statement: object, parameters: dict[str, object]) -> _Result:
        self.calls.append(parameters)
        return _Result(self.attempt if len(self.calls) == 1 else 42)

    async def commit(self) -> None:
        pass


class _SessionContext:
    def __init__(self, session: _Session) -> None:
        self.session = session

    async def __aenter__(self) -> _Session:
        return self.session

    async def __aexit__(self, *_args: object) -> None:
        pass


class ThumbnailRetryTests(TestCase):
    def test_retry_delay_is_exponential_and_capped(self) -> None:
        with patch.multiple(settings, image_thumbnail_retry_base_seconds=30, image_thumbnail_retry_max_seconds=3600):
            self.assertEqual([retry_delay_seconds(attempt) for attempt in range(1, 9)], [30, 60, 120, 240, 480, 960, 1920, 3600])

    def test_failure_before_attempt_cap_returns_to_pending_with_delay(self) -> None:
        session = _Session(attempt=2)
        with (
            patch("app.workers.thumbnail_worker.AsyncSessionLocal", return_value=_SessionContext(session)),
            patch.multiple(settings, image_thumbnail_retry_base_seconds=30, image_thumbnail_retry_max_seconds=3600, image_thumbnail_max_attempts=5),
        ):
            outcome = asyncio.run(schedule_thumbnail_retry(42, RuntimeError("R2 temporarily unavailable")))

        self.assertEqual(outcome, (2, False))
        self.assertEqual(session.calls[1]["status"], "pending")
        self.assertEqual(session.calls[1]["delay_seconds"], 60)

    def test_failure_at_attempt_cap_becomes_terminal(self) -> None:
        session = _Session(attempt=5)
        with (
            patch("app.workers.thumbnail_worker.AsyncSessionLocal", return_value=_SessionContext(session)),
            patch.object(settings, "image_thumbnail_max_attempts", 5),
        ):
            outcome = asyncio.run(schedule_thumbnail_retry(42, RuntimeError("unsupported image")))

        self.assertEqual(outcome, (5, True))
        self.assertEqual(session.calls[1]["status"], "thumbnail_failed")
        self.assertEqual(session.calls[1]["delay_seconds"], 0)
