"""Settings from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    pass


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal .env loader: KEY=VALUE lines, # comments. Real env vars win."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as e:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from e


@dataclass(frozen=True)
class Settings:
    database_url: str
    plans_file: str
    support_text: str
    reminder_days: int
    check_interval_seconds: int

    telegram_token: str | None
    telegram_channel_id: int | None
    telegram_test_env: bool

    discord_token: str | None
    discord_guild_id: int | None
    discord_role_id: int | None

    stripe_secret_key: str | None
    stripe_webhook_secret: str | None
    public_base_url: str
    web_host: str
    web_port: int
    allow_live_payments: bool

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_token)

    @property
    def discord_enabled(self) -> bool:
        return bool(self.discord_token)

    @classmethod
    def from_env(cls) -> Settings:
        s = cls(
            database_url=os.environ.get("DATABASE_URL", "sqlite:///subgate.db"),
            plans_file=os.environ.get("PLANS_FILE", "plans.toml"),
            support_text=os.environ.get(
                "SUPPORT_TEXT", "For payment issues, contact the server admin."
            ),
            reminder_days=_int("REMINDER_DAYS") or 3,
            check_interval_seconds=_int("CHECK_INTERVAL_SECONDS") or 300,
            telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN") or None,
            telegram_channel_id=_int("TELEGRAM_CHANNEL_ID"),
            telegram_test_env=_bool("TELEGRAM_TEST_ENV", True),
            discord_token=os.environ.get("DISCORD_BOT_TOKEN") or None,
            discord_guild_id=_int("DISCORD_GUILD_ID"),
            discord_role_id=_int("DISCORD_ROLE_ID"),
            stripe_secret_key=os.environ.get("STRIPE_SECRET_KEY") or None,
            stripe_webhook_secret=os.environ.get("STRIPE_WEBHOOK_SECRET") or None,
            public_base_url=os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
            web_host=os.environ.get("WEB_HOST", "0.0.0.0"),
            web_port=_int("WEB_PORT") or 8000,
            allow_live_payments=_bool("ALLOW_LIVE_PAYMENTS", False),
        )
        s.validate()
        return s

    def validate(self) -> None:
        if not (self.telegram_enabled or self.discord_enabled):
            raise ConfigError("Set TELEGRAM_BOT_TOKEN and/or DISCORD_BOT_TOKEN.")
        if self.telegram_enabled and self.telegram_channel_id is None:
            raise ConfigError("TELEGRAM_CHANNEL_ID is required when Telegram is enabled.")
        if self.discord_enabled:
            missing = [
                n
                for n, v in [
                    ("DISCORD_GUILD_ID", self.discord_guild_id),
                    ("DISCORD_ROLE_ID", self.discord_role_id),
                    ("STRIPE_SECRET_KEY", self.stripe_secret_key),
                    ("STRIPE_WEBHOOK_SECRET", self.stripe_webhook_secret),
                ]
                if not v
            ]
            if missing:
                raise ConfigError(f"Discord is enabled but missing: {', '.join(missing)}")
            if (
                self.stripe_secret_key.startswith(("sk_live_", "rk_live_"))
                and not self.allow_live_payments
            ):
                raise ConfigError(
                    "Refusing to start with a live Stripe key. Use a test key (sk_test_...) "
                    "or set ALLOW_LIVE_PAYMENTS=true deliberately."
                )
        if self.telegram_enabled and not self.telegram_test_env and not self.allow_live_payments:
            raise ConfigError(
                "TELEGRAM_TEST_ENV=false means real Stars payments. "
                "Set ALLOW_LIVE_PAYMENTS=true deliberately to allow that."
            )
