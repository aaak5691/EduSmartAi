import base64
from typing import Literal, Self

from cryptography.fernet import Fernet
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EDUSMART_",
        env_file=".env",
        extra="ignore",
        # A wrong setting stops the start with an error, and the values around it are secrets.
        hide_input_in_errors=True,
    )

    environment: Literal["development", "production"] = "development"

    database_url: str
    migration_database_url: str | None = None

    jwt_secret: str = Field(min_length=32)
    encryption_key: str
    app_url: str = "http://localhost:5173"

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    mail_from: str = "EduSmart AI <no-reply@localhost>"

    # Left out, it is NVIDIA in development and Claude in production.
    ai_provider: Literal["claude", "nvidia"] | None = None
    anthropic_api_key: str | None = None
    claude_model: str = "claude-opus-5-6"
    nvidia_api_key: str | None = None
    nvidia_model: str = "nvidia/nemotron-3-ultra-550b-a55b"

    # Who hears of errors, failed work and missing backups.
    alert_email: str | None = None
    # How many proxies of the hosting pass a request on. Each adds an address to X-Forwarded-For,
    # and anything before those can be made up by the visitor.
    trusted_proxies: int = Field(default=0, ge=0)

    # Only for the machine that makes backups. See docs/operations.md.
    backup_dir: str | None = None
    backup_key: str | None = None
    backup_keep_days: int = Field(default=35, ge=7)
    restore_database_url: str | None = None

    access_token_minutes: int = 15
    challenge_minutes: int = 10
    session_days: int = 30
    max_failed_sign_ins: int = 5
    lock_minutes: int = 15
    invite_days: int = 7
    reset_minutes: int = 60

    @model_validator(mode="after")
    def check(self) -> Self:
        Fernet(self.encryption_key)
        if self.backup_key and len(base64.urlsafe_b64decode(self.backup_key)) != 32:
            raise ValueError("EDUSMART_BACKUP_KEY must be 32 bytes in base64")
        if self.environment == "production":
            if not self.smtp_host:
                raise ValueError("EDUSMART_SMTP_HOST is required in production")
            if not self.alert_email:
                raise ValueError("EDUSMART_ALERT_EMAIL is required in production")
            if not self.app_url.startswith("https://"):
                raise ValueError("EDUSMART_APP_URL must use https in production")
            if self.ai_provider == "nvidia":
                raise ValueError("EDUSMART_AI_PROVIDER must be claude in production")
        if self.ai_provider is None:
            self.ai_provider = "claude" if self.environment == "production" else "nvidia"
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.app_url.startswith("https://")


settings = Settings()
