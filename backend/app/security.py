import asyncio
import hashlib
import hmac
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet

from app.config import settings

TokenKind = Literal["access", "second_step"]

_hasher = PasswordHasher()
_fernet = Fernet(settings.encryption_key)
_UNKNOWN_USER_HASH = _hasher.hash(secrets.token_urlsafe(16))
_TOTP_STEP_SECONDS = 30
# Each takes 64 MB for a moment, so a flood of sign-ins must not run them all together.
_hashing = asyncio.Semaphore(4)


def now() -> datetime:
    return datetime.now(UTC)


async def hash_password(password: str) -> str:
    async with _hashing:
        return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password: str, password_hash: str | None) -> bool:
    """An unknown user costs the same time as a wrong password, so timing does not reveal accounts."""

    def verify() -> bool:
        try:
            return _hasher.verify(password_hash or _UNKNOWN_USER_HASH, password)
        except (VerificationError, InvalidHashError):
            return False

    async with _hashing:
        matches = await asyncio.to_thread(verify)
    return matches and password_hash is not None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_jwt(kind: TokenKind, subject: uuid.UUID, lifetime: timedelta) -> str:
    return jwt.encode(
        {"sub": str(subject), "kind": kind, "exp": now() + lifetime},
        settings.jwt_secret,
        algorithm="HS256",
    )


def read_jwt(kind: TokenKind, token: str) -> uuid.UUID | None:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=["HS256"],
            options={"require": ["exp", "sub", "kind"]},
        )
        return uuid.UUID(claims["sub"]) if claims["kind"] == kind else None
    except (jwt.InvalidTokenError, ValueError):
        return None


def new_totp_secret() -> tuple[str, str]:
    secret = pyotp.random_base32()
    return secret, _fernet.encrypt(secret.encode()).decode()


def totp_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="EduSmart AI")


def match_totp_step(secret_encrypted: str, code: str, last_step: int | None) -> int | None:
    """Return the time step the code belongs to, or None. A step already used is refused."""
    totp = pyotp.TOTP(_fernet.decrypt(secret_encrypted.encode()).decode())
    current = int(time.time()) // _TOTP_STEP_SECONDS
    for step in (current - 1, current, current + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(totp.at(step * _TOTP_STEP_SECONDS).encode(), code.encode()):
            return step
    return None


def new_recovery_codes() -> list[str]:
    raw = [secrets.token_hex(8) for _ in range(10)]
    return ["-".join(code[i : i + 4] for i in range(0, 16, 4)) for code in raw]


def hash_recovery_code(code: str) -> str:
    return hash_token(code.strip().lower().replace("-", ""))
