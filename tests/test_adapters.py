"""Platform-adapter logic that doesn't need a live Telegram/Discord connection."""

import asyncio
from datetime import timedelta

import pytest

from subgate.__main__ import run_scheduler_once
from subgate.config import ConfigError, Settings
from subgate.discord_bot import checkout_params
from subgate.service import utcnow
from subgate.telegram_bot import make_payload, validate_precheckout

# -- Telegram pre-checkout validation -----------------------------------------------------


def test_precheckout_accepts_matching_invoice(catalog):
    assert validate_precheckout(make_payload("monthly", 5), "XTR", 250, 5, catalog) is None


@pytest.mark.parametrize(
    "payload,currency,amount,user",
    [
        ("monthly:5", "XTR", 249, 5),  # price changed
        ("monthly:5", "USD", 250, 5),  # not Stars
        ("monthly:5", "XTR", 250, 6),  # someone else's invoice
        ("gone:5", "XTR", 250, 5),  # plan removed
        ("garbage", "XTR", 250, 5),  # malformed
    ],
)
def test_precheckout_rejects(catalog, payload, currency, amount, user):
    assert validate_precheckout(payload, currency, amount, user, catalog) is not None


# -- Stripe checkout parameters -------------------------------------------------------------


def test_checkout_params_carry_user_and_plan(catalog):
    p = checkout_params(plan=catalog.get("monthly"), user_id=123, base_url="https://x.test")
    assert p["metadata"] == {"platform": "discord", "user_id": "123", "plan_id": "monthly"}
    assert p["line_items"][0]["price_data"]["unit_amount"] == 500
    assert p["success_url"] == "https://x.test/paid"


# -- Scheduler ----------------------------------------------------------------------------


class FakeGateway:
    def __init__(self, platform):
        self.platform = platform
        self.revoked, self.messages = [], []

    async def grant(self, external_id, expires_at):
        pass

    async def revoke(self, external_id):
        self.revoked.append(external_id)

    async def notify(self, external_id, text):
        self.messages.append((external_id, text))


def test_scheduler_revokes_expired_and_reminds(service):
    now = utcnow()
    common = dict(provider="telegram_stars", plan_id="monthly", amount=250, currency="XTR")
    # Expired 1 day ago, and expiring in 2 days.
    service.record_payment(
        platform="telegram",
        external_id="old",
        provider_payment_id="a",
        now=now - timedelta(days=31),
        **common,
    )
    service.record_payment(
        platform="telegram",
        external_id="soon",
        provider_payment_id="b",
        now=now - timedelta(days=28),
        **common,
    )
    gw = FakeGateway("telegram")
    asyncio.run(run_scheduler_once(service, {"telegram": gw}, timedelta(days=3)))
    assert gw.revoked == ["old"]
    assert [m[0] for m in gw.messages] == ["soon"]


# -- Config safety ------------------------------------------------------------------------

BASE_ENV = {
    "DISCORD_BOT_TOKEN": "x",
    "DISCORD_GUILD_ID": "1",
    "DISCORD_ROLE_ID": "2",
    "STRIPE_SECRET_KEY": "sk_test_abc",
    "STRIPE_WEBHOOK_SECRET": "whsec_x",
}


def _env(monkeypatch, **overrides):
    for k in list(BASE_ENV) + [
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHANNEL_ID",
        "TELEGRAM_TEST_ENV",
        "ALLOW_LIVE_PAYMENTS",
    ]:
        monkeypatch.delenv(k, raising=False)
    for k, v in {**BASE_ENV, **overrides}.items():
        if v is not None:
            monkeypatch.setenv(k, v)


def test_config_ok_with_test_key(monkeypatch):
    _env(monkeypatch)
    assert Settings.from_env().discord_enabled


def test_config_refuses_live_stripe_key(monkeypatch):
    _env(monkeypatch, STRIPE_SECRET_KEY="sk_live_abc")
    with pytest.raises(ConfigError, match="live Stripe key"):
        Settings.from_env()


def test_config_refuses_real_stars_without_opt_in(monkeypatch):
    _env(monkeypatch, TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHANNEL_ID="-100", TELEGRAM_TEST_ENV="false")
    with pytest.raises(ConfigError, match="real Stars"):
        Settings.from_env()


def test_config_requires_a_platform(monkeypatch):
    _env(monkeypatch, DISCORD_BOT_TOKEN=None)
    with pytest.raises(ConfigError):
        Settings.from_env()
