"""Metrics must work after migration and avoid private labels."""

import os
import unittest
from unittest.mock import patch

from app.core.config import settings
from app.main import metrics
from app.observability import observe_request, record_operational_failure, render_request_metrics
from integration_support import create_photo, create_user, reset_database


class RequestMetricsTests(unittest.TestCase):
    def test_request_metrics_use_route_templates_and_fixed_outcomes(self) -> None:
        observe_request("POST", "/auth/request-code", 429, 0.2)
        content = "\n".join(render_request_metrics())
        self.assertIn('ml_flower_auth_events_total{route="/auth/request-code",outcome="rate_limited"}', content)
        self.assertIn('ml_flower_rate_limit_events_total{route="/auth/request-code"}', content)
        self.assertIn('ml_flower_http_request_duration_seconds_bucket{method="POST",route="/auth/request-code",le="0.25"}', content)


@unittest.skipUnless(os.getenv("RUN_DB_INTEGRATION_TESTS") == "1", "requires isolated test database")
class DatabaseMetricsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await reset_database()

    async def test_metrics_include_image_work_and_r2_failures_without_private_values(self) -> None:
        user_id, _ = await create_user("private-test@example.com")
        _, object_key = await create_photo(user_id, status="uploading")
        await record_operational_failure("r2", "upload")
        with patch.object(settings, "metrics_token", "test-monitor-token"):
            response = await metrics(authorization="Bearer test-monitor-token")
        content = response.body.decode()
        self.assertIn("ml_flower_database_up 1", content)
        self.assertIn('ml_flower_photos{status="uploading"} 1', content)
        self.assertIn('ml_flower_operational_failures_total{area="r2",operation="upload"} 1', content)
        self.assertIn('ml_flower_worker_heartbeat_age_seconds{worker="thumbnail"} -1', content)
        self.assertNotIn("private-test@example.com", content)
        self.assertNotIn(object_key, content)
