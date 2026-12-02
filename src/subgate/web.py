"""HTTP server: Stripe webhook plus the pages Stripe Checkout redirects to."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

import stripe
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from .service import PaymentMismatch, PaymentResult, SubscriptionService

log = logging.getLogger(__name__)

OnPaid = Callable[[PaymentResult], Awaitable[None]]

# Checkout can complete with payment still pending (delayed methods); the async
# event fires once it actually succeeds. Card payments arrive as "paid" immediately.
HANDLED_EVENTS = {"checkout.session.completed", "checkout.session.async_payment_succeeded"}


def create_app(service: SubscriptionService, webhook_secret: str, on_paid: OnPaid) -> FastAPI:
    app = FastAPI(title="subgate", docs_url=None, redoc_url=None)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/paid", response_class=HTMLResponse)
    async def paid() -> str:
        return "<h1>Payment received</h1><p>You can close this tab and return to Discord.</p>"

    @app.get("/cancelled", response_class=HTMLResponse)
    async def cancelled() -> str:
        return "<h1>Checkout cancelled</h1><p>No payment was taken.</p>"

    @app.post("/stripe/webhook")
    async def stripe_webhook(request: Request) -> dict[str, str]:
        payload = await request.body()
        try:
            stripe.WebhookSignature.verify_header(
                payload.decode("utf-8"),
                request.headers.get("stripe-signature"),
                webhook_secret,
                tolerance=300,
            )
        except (stripe.SignatureVerificationError, UnicodeDecodeError) as e:
            log.warning("rejected Stripe webhook: %s", e)
            raise HTTPException(status_code=400, detail="invalid signature") from e

        event = json.loads(payload)
        if event.get("type") not in HANDLED_EVENTS:
            return {"status": "ignored"}

        session = event["data"]["object"]
        if session.get("payment_status") != "paid":
            return {"status": "pending"}

        meta = session.get("metadata") or {}
        if meta.get("platform") != "discord" or not meta.get("user_id") or not meta.get("plan_id"):
            log.error("checkout session %s has no subgate metadata", session.get("id"))
            return {"status": "ignored"}

        try:
            result = await asyncio.to_thread(
                service.record_payment,
                platform="discord",
                external_id=meta["user_id"],
                provider="stripe",
                provider_payment_id=session["id"],
                plan_id=meta["plan_id"],
                amount=int(session.get("amount_total") or 0),
                currency=str(session.get("currency") or ""),
            )
        except PaymentMismatch as e:
            # Acknowledge so Stripe stops retrying, but never grant access.
            log.error("payment %s rejected: %s", session.get("id"), e)
            return {"status": "rejected"}

        if result.newly_recorded:
            try:
                await on_paid(result)
            except Exception:
                # Payment is recorded; the scheduled sync will not re-grant, so log loudly.
                log.exception("granting access failed for discord user %s", result.external_id)
        return {"status": "ok"}

    return app
