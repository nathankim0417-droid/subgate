from datetime import timedelta

import pytest

from subgate.service import PaymentMismatch

from .conftest import NOW


def pay(
    service,
    *,
    pid="pay_1",
    platform="telegram",
    user="42",
    plan="monthly",
    amount=250,
    currency="XTR",
    now=NOW,
    provider="telegram_stars",
):
    return service.record_payment(
        platform=platform,
        external_id=user,
        provider=provider,
        provider_payment_id=pid,
        plan_id=plan,
        amount=amount,
        currency=currency,
        now=now,
    )


def test_first_payment_starts_now(service):
    r = pay(service)
    assert r.newly_recorded
    assert r.expires_at == NOW + timedelta(days=30)
    assert service.is_active("telegram", "42", now=NOW)


def test_early_renewal_stacks_on_remaining_time(service):
    pay(service, pid="a")
    r = pay(service, pid="b", now=NOW + timedelta(days=10))
    assert r.expires_at == NOW + timedelta(days=60)


def test_renewal_after_expiry_starts_from_payment_time(service):
    pay(service, pid="a")
    later = NOW + timedelta(days=45)
    service.expire_due(now=later)
    r = pay(service, pid="b", now=later)
    assert r.expires_at == later + timedelta(days=30)


def test_duplicate_payment_id_is_ignored(service):
    first = pay(service)
    again = pay(service, now=NOW + timedelta(days=1))
    assert not again.newly_recorded
    assert again.expires_at == first.expires_at


def test_same_payment_id_on_different_providers_is_distinct(service):
    pay(service, pid="x")
    r = pay(
        service,
        pid="x",
        platform="discord",
        user="7",
        provider="stripe",
        amount=500,
        currency="usd",
    )
    assert r.newly_recorded


@pytest.mark.parametrize(
    "kwargs",
    [
        {"amount": 1},  # underpaid
        {"currency": "usd"},  # 250 cents != 500
        {"currency": "eur"},  # unsupported
        {"plan": "lifetime"},  # unknown plan
    ],
)
def test_mismatched_payments_are_rejected(service, kwargs):
    with pytest.raises(PaymentMismatch):
        pay(service, **kwargs)
    assert not service.is_active("telegram", "42", now=NOW)


def test_unknown_platform_rejected(service):
    with pytest.raises(ValueError):
        pay(service, platform="slack")


def test_expire_due_returns_lapsed_members_once(service):
    pay(service, user="1", pid="a")
    pay(service, user="2", pid="b", plan="quarterly", amount=650)
    t = NOW + timedelta(days=31)
    expired = service.expire_due(now=t)
    assert [(m.platform, m.external_id) for m in expired] == [("telegram", "1")]
    assert service.expire_due(now=t) == []
    assert not service.is_active("telegram", "1", now=t)
    assert service.is_active("telegram", "2", now=t)


def test_reminders_sent_once_per_period(service):
    pay(service)
    window = timedelta(days=3)
    assert service.claim_due_reminders(window, now=NOW + timedelta(days=20)) == []
    t = NOW + timedelta(days=28)
    refs = service.claim_due_reminders(window, now=t)
    assert [m.external_id for m in refs] == ["42"]
    assert service.claim_due_reminders(window, now=t) == []
    # Renewing resets the reminder for the next period.
    pay(service, pid="renew", now=t)
    assert service.claim_due_reminders(window, now=NOW + timedelta(days=58)) != []


def test_platforms_are_isolated(service):
    pay(service, user="42")
    assert not service.is_active("discord", "42", now=NOW)
