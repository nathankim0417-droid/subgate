"""Platform-independent subscription logic.

This module knows nothing about Telegram, Discord or Stripe. Adapters call it with
already-verified payment data and act on the plain results it returns (grant a role,
kick from a channel, send a reminder). That keeps all money/time logic in one place
and testable without network access.

The service is synchronous (SQLAlchemy + SQLite). Async adapters call it through
``asyncio.to_thread`` so database work never blocks the event loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from .models import Member, Payment, Subscription
from .plans import Plan, PlanCatalog

PLATFORMS = ("telegram", "discord")


def utcnow() -> datetime:
    """Naive UTC 'now'. SQLite drops tzinfo, so everything is stored naive UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


class PaymentMismatch(ValueError):
    """The paid amount/currency doesn't match the plan. Never grant access on this."""


@dataclass(frozen=True)
class PaymentResult:
    platform: str
    external_id: str
    plan_id: str
    expires_at: datetime
    newly_recorded: bool  # False if this payment id was already processed (retry)


@dataclass(frozen=True)
class MemberRef:
    platform: str
    external_id: str
    expires_at: datetime


def expected_price(plan: Plan, currency: str) -> int:
    if currency == "XTR":
        return plan.stars
    if currency == "usd":
        return plan.usd_cents
    raise PaymentMismatch(f"unsupported currency {currency!r}")


class SubscriptionService:
    def __init__(self, session_factory: sessionmaker[Session], catalog: PlanCatalog) -> None:
        self._sessions = session_factory
        self.catalog = catalog

    # -- payments --------------------------------------------------------------------

    def record_payment(
        self,
        *,
        platform: str,
        external_id: str,
        provider: str,
        provider_payment_id: str,
        plan_id: str,
        amount: int,
        currency: str,
        now: datetime | None = None,
    ) -> PaymentResult:
        """Record a confirmed payment and extend access. Safe to call twice for one payment."""
        if platform not in PLATFORMS:
            raise ValueError(f"unknown platform {platform!r}")
        plan = self.catalog.get(plan_id)
        if plan is None:
            raise PaymentMismatch(f"unknown plan {plan_id!r}")
        if amount != expected_price(plan, currency):
            raise PaymentMismatch(
                f"plan {plan_id} costs {expected_price(plan, currency)} {currency}, got {amount}"
            )
        now = now or utcnow()

        with self._sessions() as s:
            existing = s.scalar(
                select(Payment).where(
                    Payment.provider == provider,
                    Payment.provider_payment_id == provider_payment_id,
                )
            )
            if existing is not None:
                return self._duplicate_result(s, existing)

            member = self._get_or_create_member(s, platform, external_id, now)
            sub = member.subscription
            if sub is None:
                sub = Subscription(member=member, plan_id=plan.id, status="active", expires_at=now)
                s.add(sub)
            # Paying early stacks on top of remaining time; paying after expiry starts now.
            start = sub.expires_at if sub.status == "active" and sub.expires_at > now else now
            sub.expires_at = start + timedelta(days=plan.days)
            sub.status = "active"
            sub.plan_id = plan.id
            sub.reminder_sent_at = None

            s.add(
                Payment(
                    member_id=member.id,
                    provider=provider,
                    provider_payment_id=provider_payment_id,
                    plan_id=plan.id,
                    amount=amount,
                    currency=currency,
                    created_at=now,
                )
            )
            try:
                s.commit()
            except IntegrityError:
                # A concurrent delivery of the same webhook won the race.
                s.rollback()
                existing = s.scalar(
                    select(Payment).where(
                        Payment.provider == provider,
                        Payment.provider_payment_id == provider_payment_id,
                    )
                )
                if existing is None:
                    raise
                return self._duplicate_result(s, existing)

            return PaymentResult(platform, external_id, plan.id, sub.expires_at, True)

    # -- queries ---------------------------------------------------------------------

    def get_subscription(self, platform: str, external_id: str) -> Subscription | None:
        with self._sessions() as s:
            return s.scalar(
                select(Subscription)
                .join(Member)
                .where(Member.platform == platform, Member.external_id == str(external_id))
            )

    def is_active(self, platform: str, external_id: str, now: datetime | None = None) -> bool:
        sub = self.get_subscription(platform, external_id)
        return sub is not None and sub.status == "active" and sub.expires_at > (now or utcnow())

    # -- scheduled jobs ----------------------------------------------------------------

    def claim_due_reminders(
        self, within: timedelta, now: datetime | None = None
    ) -> list[MemberRef]:
        """Active subscriptions expiring within `within` that haven't been reminded.

        Marks them reminded in the same transaction (at-most-once delivery: a crash
        between this call and sending the message skips that reminder rather than
        sending it twice).
        """
        now = now or utcnow()
        with self._sessions() as s:
            subs = s.scalars(
                select(Subscription)
                .join(Member)
                .where(
                    Subscription.status == "active",
                    Subscription.reminder_sent_at.is_(None),
                    Subscription.expires_at > now,
                    Subscription.expires_at <= now + within,
                )
            ).all()
            refs = [MemberRef(x.member.platform, x.member.external_id, x.expires_at) for x in subs]
            for x in subs:
                x.reminder_sent_at = now
            s.commit()
            return refs

    def expire_due(self, now: datetime | None = None) -> list[MemberRef]:
        """Mark lapsed subscriptions expired and return who should lose access."""
        now = now or utcnow()
        with self._sessions() as s:
            subs = s.scalars(
                select(Subscription)
                .join(Member)
                .where(Subscription.status == "active", Subscription.expires_at <= now)
            ).all()
            refs = [MemberRef(x.member.platform, x.member.external_id, x.expires_at) for x in subs]
            for x in subs:
                x.status = "expired"
            s.commit()
            return refs

    # -- helpers -----------------------------------------------------------------------

    @staticmethod
    def _get_or_create_member(s: Session, platform: str, external_id: str, now: datetime) -> Member:
        member = s.scalar(
            select(Member).where(Member.platform == platform, Member.external_id == external_id)
        )
        if member is None:
            member = Member(platform=platform, external_id=external_id, created_at=now)
            s.add(member)
            s.flush()
        return member

    @staticmethod
    def _duplicate_result(s: Session, payment: Payment) -> PaymentResult:
        member = s.get(Member, payment.member_id)
        sub = member.subscription
        return PaymentResult(
            member.platform, member.external_id, payment.plan_id, sub.expires_at, False
        )
