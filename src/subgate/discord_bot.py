"""Discord adapter: slash commands, Stripe Checkout links, and a paid role."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import discord
import stripe
from discord import app_commands

from .config import Settings
from .service import SubscriptionService, utcnow

log = logging.getLogger(__name__)


def fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def checkout_params(*, plan, user_id: int, base_url: str) -> dict:
    """Stripe Checkout Session parameters. Metadata ties the payment back to the user."""
    return {
        "mode": "payment",
        "line_items": [
            {
                "quantity": 1,
                "price_data": {
                    "currency": "usd",
                    "unit_amount": plan.usd_cents,
                    "product_data": {"name": plan.name},
                },
            }
        ],
        "client_reference_id": str(user_id),
        "metadata": {"platform": "discord", "user_id": str(user_id), "plan_id": plan.id},
        "success_url": f"{base_url}/paid",
        "cancel_url": f"{base_url}/cancelled",
    }


class DiscordGateway:
    platform = "discord"

    def __init__(self, settings: Settings, service: SubscriptionService) -> None:
        self.settings = settings
        self.service = service
        self.stripe = stripe.StripeClient(settings.stripe_secret_key)
        self.client = discord.Client(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self.client)
        self._register_commands()
        self.client.setup_hook = self._setup_hook

    async def _setup_hook(self) -> None:
        guild = discord.Object(id=self.settings.discord_guild_id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)  # guild sync is instant; global sync can take an hour

    async def start(self) -> None:
        await self.client.start(self.settings.discord_token)

    async def close(self) -> None:
        await self.client.close()

    # -- AccessGateway -----------------------------------------------------------------

    async def _member(self, external_id: str) -> discord.Member | None:
        await self.client.wait_until_ready()
        guild = self.client.get_guild(self.settings.discord_guild_id)
        if guild is None:
            log.error("bot is not in guild %s", self.settings.discord_guild_id)
            return None
        try:
            return await guild.fetch_member(int(external_id))
        except discord.NotFound:
            return None

    async def grant(self, external_id: str, expires_at: datetime) -> None:
        member = await self._member(external_id)
        if member is None:
            log.warning("paid user %s is not in the server", external_id)
            return
        await member.add_roles(
            discord.Object(id=self.settings.discord_role_id), reason="subscription paid"
        )
        await self.notify(
            external_id, f"Payment received. Your access runs until {fmt(expires_at)}."
        )

    async def revoke(self, external_id: str) -> None:
        member = await self._member(external_id)
        if member is not None:
            await member.remove_roles(
                discord.Object(id=self.settings.discord_role_id), reason="subscription expired"
            )
        await self.notify(external_id, "Your subscription has expired. Use /subscribe to renew.")

    async def notify(self, external_id: str, text: str) -> None:
        try:
            user = await self.client.fetch_user(int(external_id))
            await user.send(text)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as e:
            log.info("could not DM discord user %s: %s", external_id, e)

    # -- slash commands ----------------------------------------------------------------

    def _register_commands(self) -> None:
        catalog = self.service.catalog
        choices = [app_commands.Choice(name=p.name, value=p.id) for p in catalog]

        @self.tree.command(name="plans", description="Show subscription plans")
        async def plans(interaction: discord.Interaction) -> None:
            lines = [f"**{p.name}**: ${p.usd_cents / 100:.2f} for {p.days} days" for p in catalog]
            await interaction.response.send_message("\n".join(lines), ephemeral=True)

        @self.tree.command(name="subscribe", description="Get a checkout link for a plan")
        @app_commands.choices(plan=choices)
        async def subscribe(
            interaction: discord.Interaction, plan: app_commands.Choice[str]
        ) -> None:
            p = catalog.get(plan.value)
            await interaction.response.defer(ephemeral=True, thinking=True)
            params = checkout_params(
                plan=p, user_id=interaction.user.id, base_url=self.settings.public_base_url
            )
            try:
                session = await asyncio.to_thread(self.stripe.v1.checkout.sessions.create, params)
            except stripe.StripeError:
                log.exception("Stripe checkout creation failed")
                await interaction.followup.send("Couldn't create a checkout link. Try again later.")
                return
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label=f"Pay ${p.usd_cents / 100:.2f}", url=session.url))
            await interaction.followup.send(
                f"{p.name}: {p.days} days. The link is only for you.", view=view
            )

        @self.tree.command(name="status", description="Check your subscription")
        async def status(interaction: discord.Interaction) -> None:
            sub = await asyncio.to_thread(
                self.service.get_subscription, "discord", str(interaction.user.id)
            )
            if sub is None or sub.status != "active" or sub.expires_at <= utcnow():
                msg = "You don't have an active subscription. Use /subscribe."
            else:
                msg = f"Active until {fmt(sub.expires_at)}."
            await interaction.response.send_message(msg, ephemeral=True)
