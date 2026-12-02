"""Database models. All timestamps are naive UTC."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Member(Base):
    """A user on one platform. The same person on Telegram and Discord is two members."""

    __tablename__ = "members"
    __table_args__ = (UniqueConstraint("platform", "external_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(16))  # "telegram" | "discord"
    external_id: Mapped[str] = mapped_column(String(64))  # platform user id
    created_at: Mapped[datetime] = mapped_column(DateTime)

    subscription: Mapped[Subscription | None] = relationship(back_populates="member")


class Subscription(Base):
    """One access window per member. Paying again extends it."""

    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"), unique=True)
    plan_id: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))  # "active" | "expired"
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    member: Mapped[Member] = relationship(back_populates="subscription")


class Payment(Base):
    """Every confirmed payment. The unique constraint makes webhook retries harmless."""

    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("provider", "provider_payment_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    provider: Mapped[str] = mapped_column(String(16))  # "telegram_stars" | "stripe"
    provider_payment_id: Mapped[str] = mapped_column(String(255))
    plan_id: Mapped[str] = mapped_column(String(32))
    amount: Mapped[int] = mapped_column(Integer)  # Stars or cents
    currency: Mapped[str] = mapped_column(String(8))  # "XTR" | "usd"
    status: Mapped[str] = mapped_column(String(16), default="paid")  # "paid" | "refunded"
    created_at: Mapped[datetime] = mapped_column(DateTime)
