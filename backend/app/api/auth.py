import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.email import OutgoingEmail
from app.infrastructure.database import get_db
from app.infrastructure.email.payload_crypto import EmailPayloadCryptoError, encrypt_email_payload

router = APIRouter(prefix="/auth", tags=["authentication"])
logger = logging.getLogger("uvicorn.error")


class RequestLoginCode(BaseModel):
    email: EmailStr


class VerifyLoginCode(BaseModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")


class LoginResponse(BaseModel):
    u_id: int
    u_email: EmailStr
    u_full_name: str | None
    remember_token: str
    token_type: str = "bearer"


class UserProfile(BaseModel):
    u_id: int
    u_email: EmailStr
    u_full_name: str | None


class SessionInfo(BaseModel):
    session_id: int
    device_id: str | None
    created_at: datetime
    last_used_at: datetime
    is_current: bool


class SessionListResponse(BaseModel):
    sessions: list[SessionInfo]


class UpdateProfile(BaseModel):
    full_name: str = Field(min_length=1, max_length=255)


def token_hash(value: str) -> str:
    return hmac.new(
        settings.verification_code_secret.encode("utf-8"),
        value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def request_metadata(request: Request, device_id: str | None) -> tuple[str, str | None]:
    """Use nginx's overwritten X-Real-IP; device ID is only an abuse signal."""
    client_ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")
    safe_device_id = device_id.strip() if device_id else None
    if safe_device_id and (len(safe_device_id) > 128 or not safe_device_id.isascii()):
        safe_device_id = None
    return client_ip[:64], safe_device_id


def retry_headers(retry_after: int, limit: int) -> dict[str, str]:
    seconds = max(1, retry_after)
    return {
        "Retry-After": str(seconds),
        "RateLimit-Limit": str(limit),
        "RateLimit-Remaining": "0",
        "RateLimit-Reset": str(seconds),
    }


def rate_limited(retry_after: int, limit: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many sign-in attempts. Please try again later.",
        headers=retry_headers(retry_after, limit),
    )


async def acquire_rate_locks(db: AsyncSession, *keys: str) -> None:
    for key in sorted(set(keys)):
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})


async def event_count(
    db: AsyncSession, kind: str, column: str, value: str, window_seconds: int
) -> tuple[int, int]:
    result = await db.execute(text(f"""
        SELECT COUNT(*) AS count,
               COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(arle_created_at))), 0) AS oldest_age
        FROM auth_rate_limit_events
        WHERE arle_kind = :kind AND {column} = :value
          AND arle_created_at > CURRENT_TIMESTAMP -
              (CAST(:window_seconds AS DOUBLE PRECISION) * INTERVAL '1 second')
    """), {"kind": kind, "value": value, "window_seconds": window_seconds})
    count, oldest_age = result.one()
    return int(count), int(oldest_age)


async def enforce_window(
    db: AsyncSession, kind: str, column: str, value: str | None, limit: int, window_seconds: int
) -> None:
    if not value:
        return
    count, oldest_age = await event_count(db, kind, column, value, window_seconds)
    if count >= limit:
        logger.warning("Authentication rate limit triggered: kind=%s scope=%s", kind, column)
        raise rate_limited(window_seconds - oldest_age, limit)


async def enforce_request_code_limits(
    db: AsyncSession, email: str, client_ip: str, device_id: str | None
) -> None:
    """Fetch all request-code windows in one round trip.

    The enclosing advisory locks keep the count-and-insert decision atomic across
    API replicas; this query is deliberately limited to the one-hour maximum
    window so it can use the event indexes efficiently.
    """
    row = (await db.execute(text("""
        SELECT
            COUNT(*) FILTER (WHERE arle_email = :email
                AND arle_created_at > CURRENT_TIMESTAMP - INTERVAL '60 seconds') AS email_cooldown_count,
            COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(arle_created_at) FILTER (
                WHERE arle_email = :email
                AND arle_created_at > CURRENT_TIMESTAMP - INTERVAL '60 seconds'
            ))), 0) AS email_cooldown_oldest_age,
            COUNT(*) FILTER (WHERE arle_email = :email) AS email_hour_count,
            COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(arle_created_at) FILTER (
                WHERE arle_email = :email
            ))), 0) AS email_hour_oldest_age,
            COUNT(*) FILTER (WHERE arle_ip = :client_ip) AS ip_hour_count,
            COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(arle_created_at) FILTER (
                WHERE arle_ip = :client_ip
            ))), 0) AS ip_hour_oldest_age,
            COUNT(*) FILTER (WHERE CAST(:device_id AS VARCHAR(128)) IS NOT NULL
                AND arle_device_id = CAST(:device_id AS VARCHAR(128))) AS device_hour_count,
            COALESCE(EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - MIN(arle_created_at) FILTER (
                WHERE CAST(:device_id AS VARCHAR(128)) IS NOT NULL
                AND arle_device_id = CAST(:device_id AS VARCHAR(128))
            ))), 0) AS device_hour_oldest_age
        FROM auth_rate_limit_events
        WHERE arle_kind = 'code_requested'
          AND arle_created_at > CURRENT_TIMESTAMP - INTERVAL '1 hour'
          AND (arle_email = :email OR arle_ip = :client_ip
               OR (CAST(:device_id AS VARCHAR(128)) IS NOT NULL
                   AND arle_device_id = CAST(:device_id AS VARCHAR(128))))
    """), {"email": email, "client_ip": client_ip, "device_id": device_id})).mappings().one()

    rules = (
        ("email cooldown", row["email_cooldown_count"], row["email_cooldown_oldest_age"], 1, settings.login_code_cooldown_seconds),
        ("email hourly", row["email_hour_count"], row["email_hour_oldest_age"], settings.login_code_requests_per_email_hour, 3600),
        ("IP hourly", row["ip_hour_count"], row["ip_hour_oldest_age"], settings.login_code_requests_per_ip_hour, 3600),
    )
    for scope, count, oldest_age, limit, window_seconds in rules:
        if count >= limit:
            logger.warning("Authentication rate limit triggered: kind=code_requested scope=%s", scope)
            raise rate_limited(window_seconds - int(oldest_age), limit)
    if device_id and row["device_hour_count"] >= settings.login_code_requests_per_device_hour:
        logger.warning("Authentication rate limit triggered: kind=code_requested scope=device hourly")
        raise rate_limited(
            3600 - int(row["device_hour_oldest_age"]),
            settings.login_code_requests_per_device_hour,
        )


async def enforce_email_lock(db: AsyncSession, email: str) -> None:
    result = await db.execute(text("""
        SELECT EXTRACT(EPOCH FROM (all_locked_until - CURRENT_TIMESTAMP))
        FROM auth_login_locks
        WHERE all_email = :email AND all_locked_until > CURRENT_TIMESTAMP
    """), {"email": email})
    remaining = result.scalar_one_or_none()
    if remaining is not None:
        logger.warning("Authentication lockout triggered")
        raise rate_limited(int(remaining), settings.login_code_verify_failures_per_hour)


async def record_event(
    db: AsyncSession, kind: str, email: str, client_ip: str, device_id: str | None
) -> None:
    await db.execute(text("""
        INSERT INTO auth_rate_limit_events (arle_kind, arle_email, arle_ip, arle_device_id)
        VALUES (:kind, :email, :client_ip, :device_id)
    """), {"kind": kind, "email": email, "client_ip": client_ip, "device_id": device_id})


@router.post("/request-code", status_code=status.HTTP_202_ACCEPTED)
async def request_login_code(
    payload: RequestLoginCode,
    request: Request,
    x_device_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    email = str(payload.email).lower()
    client_ip, device_id = request_metadata(request, x_device_id)
    lock_keys = [f"email:{email}", f"ip:{client_ip}"]
    if device_id:
        lock_keys.append(f"device:{device_id}")
    await acquire_rate_locks(db, *lock_keys)
    await enforce_email_lock(db, email)
    await enforce_request_code_limits(db, email, client_ip, device_id)
    code = f"{secrets.randbelow(1_000_000):06d}"
    expires_at = datetime.now(timezone.utc) + timedelta(
        minutes=settings.verification_code_ttl_minutes
    )
    try:
        encrypted_email = encrypt_email_payload(OutgoingEmail(
            recipient=email,
            subject="Your ML Flower sign-in code",
            body=(
                f"Your sign-in code is {code}. It expires in "
                f"{settings.verification_code_ttl_minutes} minutes."
            ),
        ))
    except EmailPayloadCryptoError as error:
        logger.error("Unable to encrypt verification email payload: %s", error)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Email delivery is temporarily unavailable.",
        ) from error

    user_result = await db.execute(
        text(
            """
            INSERT INTO users (
                u_email,
                u_verification_code,
                u_verification_code_expiration_time,
                u_verification_code_version,
                u_remember_token
            ) VALUES (
                :email,
                :verification_code,
                :expires_at,
                1,
                NULL
            )
            ON CONFLICT (u_email) DO UPDATE SET
                u_verification_code = EXCLUDED.u_verification_code,
                u_verification_code_expiration_time = EXCLUDED.u_verification_code_expiration_time,
                u_verification_attempts = 0,
                u_verification_code_version = users.u_verification_code_version + 1
            RETURNING u_id, u_verification_code_version
            """
        ),
        {
            "email": email,
            "verification_code": token_hash(code),
            "expires_at": expires_at,
        },
    )
    user = user_result.mappings().one()
    await db.execute(text("""
        UPDATE email_jobs
        SET ej_status = 'cancelled', ej_attempt_id = NULL, ej_lease_expires_at = NULL,
            ej_cancelled_at = CURRENT_TIMESTAMP,
            ej_last_error = 'superseded by a newer authentication code',
            ej_recipient = NULL, ej_subject = NULL, ej_body = NULL,
            ej_encrypted_payload = NULL, ej_payload_nonce = NULL,
            ej_wrapped_key = NULL, ej_wrapped_key_nonce = NULL,
            ej_payload_key_version = NULL
        WHERE ej_user_id = :user_id
          AND ej_auth_code_version < :code_version
          AND ej_status IN ('queued', 'retryable_failed', 'running')
    """), {"user_id": user["u_id"], "code_version": user["u_verification_code_version"]})
    job_result = await db.execute(
        text(
            """
            INSERT INTO email_jobs (
                ej_idempotency_key, ej_user_id, ej_auth_code_version, ej_expires_at,
                ej_encrypted_payload, ej_payload_nonce, ej_wrapped_key,
                ej_wrapped_key_nonce, ej_payload_key_version
            ) VALUES (
                :idempotency_key, :user_id, :code_version, :expires_at,
                :encrypted_payload, :payload_nonce, :wrapped_key,
                :wrapped_key_nonce, :payload_key_version
            )
            RETURNING ej_id
            """
        ),
        {
            "idempotency_key": f"email-{secrets.token_urlsafe(24)}",
            "user_id": user["u_id"],
            "code_version": user["u_verification_code_version"],
            "expires_at": expires_at,
            "encrypted_payload": encrypted_email.ciphertext,
            "payload_nonce": encrypted_email.nonce,
            "wrapped_key": encrypted_email.wrapped_key,
            "wrapped_key_nonce": encrypted_email.wrapped_key_nonce,
            "payload_key_version": encrypted_email.key_version,
        },
    )
    job_result.scalar_one()
    await record_event(db, "code_requested", email, client_ip, device_id)
    
    await db.commit()

    logger.info("Verification email queued")

    return {"message": "Verification code queued."}


@router.post("/verify-code", response_model=LoginResponse)
async def verify_login_code(
    payload: VerifyLoginCode,
    request: Request,
    x_device_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:

    email = str(payload.email).lower()
    client_ip, device_id = request_metadata(request, x_device_id)
    lock_keys = [f"email:{email}", f"ip:{client_ip}"]
    if device_id:
        lock_keys.append(f"device:{device_id}")
    await acquire_rate_locks(db, *lock_keys)
    await enforce_email_lock(db, email)
    await enforce_window(db, "verify_failed", "arle_email", email, settings.login_code_verify_failures_per_hour, 3600)
    await enforce_window(db, "verify_failed", "arle_ip", client_ip, settings.login_code_verify_failures_per_hour, 3600)
    await enforce_window(db, "verify_failed", "arle_device_id", device_id, settings.login_code_verify_failures_per_hour, 3600)

    remember_token = secrets.token_urlsafe(32)

    result = await db.execute(
        text(
            """
            UPDATE users
            SET
                u_verification_code = NULL,
                u_verification_code_expiration_time = NULL
            WHERE u_email = :email
              AND u_verification_code = :verification_code
              AND u_verification_code_expiration_time > CURRENT_TIMESTAMP
              AND u_verification_attempts < :max_attempts
            RETURNING u_id, u_email, u_full_name
            """
        ),
        {
            "email": email,
            "verification_code": token_hash(payload.code),
            "max_attempts": settings.login_code_verify_attempts_per_code,
        },
    )
    user = result.mappings().one_or_none()
    if user is None:
        attempts_result = await db.execute(text("""
            UPDATE users
            SET u_verification_attempts = u_verification_attempts + 1
            WHERE u_email = :email
              AND u_verification_code IS NOT NULL
              AND u_verification_code_expiration_time > CURRENT_TIMESTAMP
            RETURNING u_verification_attempts
        """), {"email": email})
        attempts = attempts_result.scalar_one_or_none()
        await record_event(db, "verify_failed", email, client_ip, device_id)
        if attempts is not None and attempts >= settings.login_code_verify_attempts_per_code:
            await db.execute(text("""
                UPDATE users SET u_verification_code = NULL, u_verification_code_expiration_time = NULL
                WHERE u_email = :email
            """), {"email": email})
            await db.execute(text("""
                INSERT INTO auth_login_locks (all_email, all_locked_until, all_reason)
                VALUES (:email, CURRENT_TIMESTAMP +
                    (CAST(:minutes AS DOUBLE PRECISION) * INTERVAL '1 minute'), 'verification_attempts')
                ON CONFLICT (all_email) DO UPDATE SET
                    all_locked_until = GREATEST(auth_login_locks.all_locked_until, EXCLUDED.all_locked_until),
                    all_reason = EXCLUDED.all_reason,
                    all_updated_at = CURRENT_TIMESTAMP
            """), {"email": email, "minutes": settings.login_code_lockout_minutes})
            await db.commit()
            logger.warning("Login verification locked")
            raise rate_limited(settings.login_code_lockout_minutes * 60, settings.login_code_verify_attempts_per_code)
        await db.commit()
        logger.info("Login verification failed")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The verification code is invalid or expired.",
        )

    # A fresh code rotates this device's token. Keep other devices signed in.
    # The user row above is locked by UPDATE, so concurrent verifications for
    # this account cannot leave two active sessions for the same device ID.
    if device_id is not None:
        await db.execute(text("""
            UPDATE user_sessions
            SET us_revoked_at = CURRENT_TIMESTAMP
            WHERE us_user_id = :user_id AND us_device_id = :device_id
              AND us_revoked_at IS NULL
        """), {"user_id": user["u_id"], "device_id": device_id})

    await db.execute(text("""
        INSERT INTO user_sessions (us_user_id, us_token_hash, us_device_id)
        VALUES (:user_id, :token_hash, :device_id)
    """), {
        "user_id": user["u_id"],
        "token_hash": token_hash(remember_token),
        "device_id": device_id,
    })
    await db.commit()

    return LoginResponse(
        u_id=user["u_id"],
        u_email=user["u_email"],
        u_full_name=user["u_full_name"],
        remember_token=remember_token,
    )


async def authenticated_user(remember_token: str, db: AsyncSession) -> dict[str, object]:
    result = await db.execute(
        text(
            """
            UPDATE user_sessions session
            SET us_last_used_at = CURRENT_TIMESTAMP
            FROM users
            WHERE session.us_user_id = users.u_id
              AND session.us_token_hash = :remember_token
              AND session.us_revoked_at IS NULL
              AND session.us_last_used_at > CURRENT_TIMESTAMP -
                  (CAST(:idle_days AS DOUBLE PRECISION) * INTERVAL '1 day')
              AND session.us_created_at > CURRENT_TIMESTAMP -
                  (CAST(:max_lifetime_days AS DOUBLE PRECISION) * INTERVAL '1 day')
            RETURNING users.u_id, users.u_email, users.u_full_name
            """
        ),
        {
            "remember_token": token_hash(remember_token),
            "idle_days": settings.session_idle_days,
            "max_lifetime_days": settings.session_max_lifetime_days,
        },
    )
    user = result.mappings().one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="You are not signed in.",
        )
    return dict(user)


def bearer_token(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="You are not signed in.",
        )
    return authorization.removeprefix("Bearer ").strip()


@router.get("/me", response_model=UserProfile)
async def get_profile(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> UserProfile:
    user = await authenticated_user(bearer_token(authorization), db)
    # authenticated_user updates the session's last-used timestamp.
    await db.commit()
    return UserProfile(**user)


@router.get("/sessions", response_model=SessionListResponse)
async def list_sessions(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> SessionListResponse:
    token = bearer_token(authorization)
    user = await authenticated_user(token, db)
    result = await db.execute(text("""
        SELECT us_id, us_device_id, us_created_at, us_last_used_at,
               us_token_hash = :current_token_hash AS is_current
        FROM user_sessions
        WHERE us_user_id = :user_id
          AND us_revoked_at IS NULL
          AND us_last_used_at > CURRENT_TIMESTAMP -
              (CAST(:idle_days AS DOUBLE PRECISION) * INTERVAL '1 day')
          AND us_created_at > CURRENT_TIMESTAMP -
              (CAST(:max_lifetime_days AS DOUBLE PRECISION) * INTERVAL '1 day')
        ORDER BY us_last_used_at DESC, us_id DESC
    """), {
        "user_id": user["u_id"],
        "current_token_hash": token_hash(token),
        "idle_days": settings.session_idle_days,
        "max_lifetime_days": settings.session_max_lifetime_days,
    })
    sessions = [
        SessionInfo(
            session_id=row["us_id"],
            device_id=row["us_device_id"],
            created_at=row["us_created_at"],
            last_used_at=row["us_last_used_at"],
            is_current=row["is_current"],
        )
        for row in result.mappings()
    ]
    await db.commit()
    return SessionListResponse(sessions=sessions)


@router.post("/sessions/revoke-others", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_other_sessions(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> None:
    token = bearer_token(authorization)
    user = await authenticated_user(token, db)
    await db.execute(text("""
        UPDATE user_sessions SET us_revoked_at = CURRENT_TIMESTAMP
        WHERE us_user_id = :user_id AND us_token_hash <> :current_token_hash
          AND us_revoked_at IS NULL
    """), {"user_id": user["u_id"], "current_token_hash": token_hash(token)})
    await db.commit()


@router.post("/sessions/{session_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    session_id: int,
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> None:
    token = bearer_token(authorization)
    user = await authenticated_user(token, db)
    result = await db.execute(text("""
        UPDATE user_sessions SET us_revoked_at = CURRENT_TIMESTAMP
        WHERE us_id = :session_id AND us_user_id = :user_id
          AND us_revoked_at IS NULL
        RETURNING us_token_hash
    """), {"session_id": session_id, "user_id": user["u_id"]})
    revoked_token_hash = result.scalar_one_or_none()
    if revoked_token_hash is None:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    await db.commit()


@router.put("/me", response_model=UserProfile)
async def update_profile(
    payload: UpdateProfile,
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> UserProfile:
    token = bearer_token(authorization)
    full_name = payload.full_name.strip()
    if not full_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter your name.",
        )

    result = await db.execute(
        text(
            """
            UPDATE users
            SET u_full_name = :full_name
            FROM user_sessions session
            WHERE users.u_id = session.us_user_id
              AND session.us_token_hash = :remember_token
              AND session.us_revoked_at IS NULL
              AND session.us_last_used_at > CURRENT_TIMESTAMP -
                  (CAST(:idle_days AS DOUBLE PRECISION) * INTERVAL '1 day')
              AND session.us_created_at > CURRENT_TIMESTAMP -
                  (CAST(:max_lifetime_days AS DOUBLE PRECISION) * INTERVAL '1 day')
            RETURNING u_id, u_email, u_full_name
            """
        ),
        {
            "full_name": full_name,
            "remember_token": token_hash(token),
            "idle_days": settings.session_idle_days,
            "max_lifetime_days": settings.session_max_lifetime_days,
        },
    )
    user = result.mappings().one_or_none()
    if user is None:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="You are not signed in.",
        )
    await db.commit()
    return UserProfile(**dict(user))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> None:
    token = bearer_token(authorization)
    await db.execute(
        text(
            "UPDATE user_sessions SET us_revoked_at = CURRENT_TIMESTAMP "
            "WHERE us_token_hash = :remember_token AND us_revoked_at IS NULL"
        ),
        {"remember_token": token_hash(token)},
    )
    await db.commit()


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> None:
    user = await authenticated_user(bearer_token(authorization), db)
    await db.execute(
        text("""
            UPDATE user_sessions
            SET us_revoked_at = CURRENT_TIMESTAMP
            WHERE us_user_id = :user_id AND us_revoked_at IS NULL
        """),
        {"user_id": user["u_id"]},
    )
    await db.commit()
