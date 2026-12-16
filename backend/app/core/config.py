from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://ml_flower:change-me@postgres:5432/ml_flower"
    smtp_host: str = "mailpit"
    smtp_port: int = 1025
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = False
    smtp_ssl: bool = False
    smtp_from: str = "no-reply@ml-flower.local"
    verification_code_ttl_minutes: int = 10
    verification_code_secret: str = "development-only-change-this-secret"
    session_idle_days: int = 90
    session_max_lifetime_days: int = 365
    login_code_cooldown_seconds: int = 60
    login_code_requests_per_email_hour: int = 5
    login_code_requests_per_ip_hour: int = 20
    login_code_requests_per_device_hour: int = 10
    login_code_verify_attempts_per_code: int = 5
    login_code_verify_failures_per_hour: int = 15
    login_code_lockout_minutes: int = 15
    email_worker_poll_seconds: float = 1.0
    email_job_lease_seconds: int = 60
    email_job_lease_renewal_seconds: int = 15
    worker_health_max_age_seconds: int = 120
    email_delivery_max_queue_age_seconds: int = 300
    email_job_max_delivery_rounds: int = 3
    email_job_retry_base_seconds: int = 30
    email_job_retry_backoff_multiplier: int = 2
    email_provider_rate_limit_default_seconds: int = 60
    email_cleanup_interval_seconds: int = 3600
    email_succeeded_job_retention_days: int = 30
    email_dead_job_retention_days: int = 90
    email_cancelled_job_retention_days: int = 7
    email_payload_encryption_keys: str | None = None
    resend_api_key: str | None = None
    resend_from: str | None = None
    metrics_token: str | None = None
    r2_endpoint_url: str | None = None
    r2_access_key_id: str | None = None
    r2_secret_access_key: str | None = None
    r2_bucket: str | None = None
    local_image_delivery: bool = False
    # This CDN must validate the HMAC signature before serving an R2 object.
    image_cdn_base_url: str | None = None
    image_cdn_signing_key: str | None = None
    image_cdn_url_ttl_seconds: int = 300
    image_max_upload_bytes: int = 10 * 1024 * 1024
    image_max_pixels: int = 20_000_000
    image_user_max_photo_count: int = 100
    image_user_max_storage_bytes: int = 500 * 1024 * 1024
    image_user_max_uploads_per_day: int = 20
    image_user_max_concurrent_work: int = 3
    image_upload_stale_after_seconds: int = 900
    image_upload_recovery_poll_seconds: int = 60
    image_thumbnail_max_dimension: int = 320
    image_thumbnail_webp_quality: int = 82
    image_thumbnail_processing_stale_after_seconds: int = 900
    image_thumbnail_worker_poll_seconds: int = 1
    image_thumbnail_retry_base_seconds: int = 30
    image_thumbnail_retry_max_seconds: int = 3600
    image_thumbnail_max_attempts: int = 5
    image_thumbnail_attempt_settle_seconds: int = 3600
    image_deletion_processing_stale_after_seconds: int = 900
    image_deletion_verification_delay_seconds: int = 60
    image_deletion_worker_poll_seconds: float = 1.0
    image_deletion_retry_base_seconds: int = 30
    image_deletion_retry_max_seconds: int = 3600
    classification_api_url: str = "http://ml-api:8000"
    classification_worker_poll_seconds: float = 1.0
    classification_lease_seconds: int = 180
    classification_max_attempts: int = 5
    classification_retry_base_seconds: int = 30
    classification_retry_max_seconds: int = 3600
    shadow_sample_percent: int = Field(default=0, ge=0, le=100)
    shadow_challenger_run: str = ""
    shadow_classifier_url: str = "http://ml-api-challenger:8000"
    shadow_review_username: str = ""
    shadow_review_password: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
