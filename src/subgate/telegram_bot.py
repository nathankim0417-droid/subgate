"""Telegram adapter: Telegram Stars invoices and access to a private channel.

Telegram requires digital goods and services, including bot subscriptions, to be sold
for Telegram Stars (currency "XTR"). No external payment provider is involved.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PreCheckoutQueryHandler,
    filters,
)

from .config import Settings
from .plans import PlanCatalog
from .service import PaymentMismatch, SubscriptionService, utcnow

log = logging.getLogger(__name__)

TEST_ENV_BASE_URL = "https://api.telegram.org/bot{token}/test"


def fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def make_payload(plan_id: str, user_id: int) -> str:
    return f"{plan_id}:{user_id}"


def validate_precheckout(
    payload: str, currency: str, total_amount: int, from_user_id: int, catalog: PlanCatalog
) -> str | None:
    """Return an error message to show the user, or None if the checkout may proceed."""
    plan_id, sep, user_id = payload.partition(":")
    plan = catalog.get(plan_id)
    if not sep or plan is None:
        return "This plan is no longer available."
    if user_id != str(from_user_id):
        return "This invoice was issued to a different user."
    if currency != "XTR" or total_amount != plan.stars:
        return "The price has changed. Please request a new invoice."
    return None


class TelegramGateway:
    platform = "telegram"

    def __init__(self, settings: Settings, service: SubscriptionService) -> None:
        self.settings = settings
        self.service = service
        builder = ApplicationBuilder().token(settings.telegram_token)
        if settings.telegram_test_env:
            builder = builder.base_url(TEST_ENV_BASE_URL)
        self.app: Application = builder.build()
        self._register_handlers()

    async def start(self) -> None:
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling(allowed_updates=Update.ALL_TYPES)

    async def close(self) -> None:
        if self.app.updater.running:
            await self.app.updater.stop()
        if self.app.running:
            await self.app.stop()
        await self.app.shutdown()

    # -- AccessGateway -----------------------------------------------------------------

    async def grant(self, external_id: str, expires_at: datetime) -> None:
        bot = self.app.bot
        chat_id = self.settings.telegram_channel_id
        # Clear any ban left over from an earlier expiry, then issue a single-use link.
        await bot.unban_chat_member(chat_id, int(external_id), only_if_banned=True)
        link = await bot.create_chat_invite_link(
            chat_id,
            member_limit=1,
            expire_date=datetime.now(UTC) + timedelta(days=1),
            name=f"sub-{external_id}"[:32],
        )
        await self.notify(
            external_id,
            f"Payment received. Your access runs until {fmt(expires_at)}.\n"
            f"Join here (single use, valid 24h): {link.invite_link}",
        )

    async def revoke(self, external_id: str) -> None:
        bot = self.app.bot
        chat_id = self.settings.telegram_channel_id
        try:
            # Ban + unban = remove from the channel without a permanent ban.
            await bot.ban_chat_member(chat_id, int(external_id))
            await bot.unban_chat_member(chat_id, int(external_id), only_if_banned=True)
        except TelegramError as e:
            log.warning("could not remove telegram user %s: %s", external_id, e)
        await self.notify(external_id, "Your subscription has expired. Send /plans to renew.")

    async def notify(self, external_id: str, text: str) -> None:
        try:
            await self.app.bot.send_message(int(external_id), text)
        except TelegramError as e:
            log.info("could not message telegram user %s: %s", external_id, e)

    # -- handlers ------------------------------------------------------------------------

    def _register_handlers(self) -> None:
        a = self.app
        a.add_handler(CommandHandler(["start", "plans"], self._plans))
        a.add_handler(CommandHandler("status", self._status))
        a.add_handler(CommandHandler("paysupport", self._paysupport))  # required by Stars ToS
        a.add_handler(CallbackQueryHandler(self._buy, pattern=r"^buy:"))
        a.add_handler(PreCheckoutQueryHandler(self._precheckout))
        a.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, self._paid))

    async def _plans(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        buttons = [
            [InlineKeyboardButton(f"{p.name}: {p.stars} ⭐", callback_data=f"buy:{p.id}")]
            for p in self.service.catalog
        ]
        await update.effective_message.reply_text(
            "Choose a plan:", reply_markup=InlineKeyboardMarkup(buttons)
        )

    async def _buy(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        await query.answer()
        plan = self.service.catalog.get(query.data.removeprefix("buy:"))
        if plan is None:
            await query.message.reply_text("That plan is no longer available.")
            return
        await context.bot.send_invoice(
            chat_id=query.message.chat.id,
            title=plan.name,
            description=f"{plan.days} days of access to the private channel.",
            payload=make_payload(plan.id, query.from_user.id),
            currency="XTR",
            prices=[LabeledPrice(plan.name, plan.stars)],
        )

    async def _precheckout(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.pre_checkout_query
        error = validate_precheckout(
            q.invoice_payload, q.currency, q.total_amount, q.from_user.id, self.service.catalog
        )
        if error:
            await q.answer(ok=False, error_message=error)
        else:
            await q.answer(ok=True)

    async def _paid(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        sp = update.effective_message.successful_payment
        user_id = update.effective_user.id
        plan_id = sp.invoice_payload.partition(":")[0]
        try:
            result = await asyncio.to_thread(
                self.service.record_payment,
                platform="telegram",
                external_id=str(user_id),
                provider="telegram_stars",
                provider_payment_id=sp.telegram_payment_charge_id,
                plan_id=plan_id,
                amount=sp.total_amount,
                currency=sp.currency,
            )
        except PaymentMismatch:
            # Shouldn't happen after pre-checkout validation. Keep the charge id for a refund.
            log.exception("stars payment %s rejected", sp.telegram_payment_charge_id)
            await update.effective_message.reply_text(
                f"Something went wrong with this payment. {self.settings.support_text}"
            )
            return
        if result.newly_recorded:
            await self.grant(str(user_id), result.expires_at)

    async def _status(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        sub = await asyncio.to_thread(
            self.service.get_subscription, "telegram", str(update.effective_user.id)
        )
        if sub is None or sub.status != "active" or sub.expires_at <= utcnow():
            msg = "You don't have an active subscription. Send /plans."
        else:
            msg = f"Active until {fmt(sub.expires_at)}."
        await update.effective_message.reply_text(msg)

    async def _paysupport(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(self.settings.support_text)
