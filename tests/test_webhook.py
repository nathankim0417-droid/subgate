"""Stripe webhook tests using real HMAC signatures (no network)."""

import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from subgate.web import create_app

SECRET = "whsec_test_secret"


def sign(payload: bytes, secret: str = SECRET, ts: int | None = None) -> str:
    ts = ts or int(time.time())
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def event(
    session_id="cs_test_1",
    amount=500,
    currency="usd",
    status="paid",
    etype="checkout.session.completed",
    meta=None,
):
    meta = {"platform": "discord", "user_id": "99", "plan_id": "monthly"} if meta is None else meta
    return json.dumps(
        {
            "id": "evt_1",
            "type": etype,
            "data": {
                "object": {
                    "id": session_id,
                    "amount_total": amount,
                    "currency": currency,
                    "payment_status": status,
                    "metadata": meta,
                }
            },
        }
    ).encode()


@pytest.fixture
def ctx(service):
    granted = []

    async def on_paid(result):
        granted.append(result)

    client = TestClient(create_app(service, SECRET, on_paid))
    return client, granted, service


def post(client, payload, sig=None):
    return client.post(
        "/stripe/webhook", content=payload, headers={"stripe-signature": sig or sign(payload)}
    )


def test_valid_payment_grants_once_even_if_redelivered(ctx):
    client, granted, service = ctx
    payload = event()
    assert post(client, payload).json() == {"status": "ok"}
    assert post(client, payload).json() == {"status": "ok"}
    assert len(granted) == 1
    assert service.is_active("discord", "99")


def test_bad_signature_rejected(ctx):
    client, granted, _ = ctx
    payload = event()
    r = post(client, payload, sig=sign(payload, secret="whsec_wrong"))
    assert r.status_code == 400
    assert granted == []


def test_tampered_body_rejected(ctx):
    client, granted, _ = ctx
    sig = sign(event(amount=500))
    r = post(client, event(amount=1), sig=sig)
    assert r.status_code == 400
    assert granted == []


def test_stale_timestamp_rejected(ctx):
    client, _, _ = ctx
    payload = event()
    r = post(client, payload, sig=sign(payload, ts=int(time.time()) - 3600))
    assert r.status_code == 400


def test_wrong_amount_acknowledged_but_not_granted(ctx):
    client, granted, service = ctx
    assert post(client, event(amount=100)).json() == {"status": "rejected"}
    assert granted == []
    assert not service.is_active("discord", "99")


def test_unpaid_session_waits_for_async_event(ctx):
    client, granted, _ = ctx
    assert post(client, event(status="unpaid")).json() == {"status": "pending"}
    assert post(client, event(etype="checkout.session.async_payment_succeeded")).json() == {
        "status": "ok"
    }
    assert len(granted) == 1


def test_unrelated_events_ignored(ctx):
    client, granted, _ = ctx
    assert post(client, event(etype="customer.created")).json() == {"status": "ignored"}
    assert post(client, event(meta={})).json() == {"status": "ignored"}
    assert granted == []


def test_health(ctx):
    client, _, _ = ctx
    assert client.get("/health").json() == {"status": "ok"}
