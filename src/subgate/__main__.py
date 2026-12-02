"""Run everything in one process: Telegram bot, Discord bot, webhook server, scheduler."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys
from datetime import timedelta

from .config import ConfigError, Settings, load_dotenv
from .db import make_session_factory
from .gateway import AccessGateway
from .plans import PlanCatalog
from .service import SubscriptionService

log = logging.getLogger("subgate")


async def run_scheduler(
    service: SubscriptionService,
    gateways: dict[str, AccessGateway],
    interval: int,
    reminder_window: timedelta,
    stop: asyncio.Event,
) -> None:
    """Periodically revoke expired access and send renewal reminders."""
    while not stop.is_set():
        try:
            await run_scheduler_once(service, gateways, reminder_window)
        except Exception:
            log.exception("scheduler pass failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)


async def run_scheduler_once(
    service: SubscriptionService, gateways: dict[str, AccessGateway], reminder_window: timedelta
) -> None:
    for ref in await asyncio.to_thread(service.expire_due):
        gw = gateways.get(ref.platform)
        if gw is None:
            continue
        try:
            await gw.revoke(ref.external_id)
        except Exception:
            log.exception("revoking %s:%s failed", ref.platform, ref.external_id)

    for ref in await asyncio.to_thread(service.claim_due_reminders, reminder_window):
        gw = gateways.get(ref.platform)
        if gw is not None:
            await gw.notify(
                ref.external_id,
                f"Your subscription ends {ref.expires_at:%Y-%m-%d %H:%M} UTC. "
                "Renew to keep access.",
            )


async def amain(settings: Settings) -> None:
    catalog = PlanCatalog.from_file(settings.plans_file)
    service = SubscriptionService(make_session_factory(settings.database_url), catalog)
    gateways: dict[str, AccessGateway] = {}
    tasks: list[asyncio.Task] = []
    stop = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows
            loop.add_signal_handler(sig, stop.set)

    telegram = discord = None
    if settings.telegram_enabled:
        from .telegram_bot import TelegramGateway

        telegram = TelegramGateway(settings, service)
        gateways["telegram"] = telegram
        await telegram.start()
        log.info("telegram bot polling (test env: %s)", settings.telegram_test_env)

    server = None
    if settings.discord_enabled:
        import uvicorn

        from .discord_bot import DiscordGateway
        from .web import create_app

        discord = DiscordGateway(settings, service)
        gateways["discord"] = discord

        async def on_paid(result):
            await discord.grant(result.external_id, result.expires_at)

        app = create_app(service, settings.stripe_webhook_secret, on_paid)
        server = uvicorn.Server(
            uvicorn.Config(app, host=settings.web_host, port=settings.web_port, log_level="info")
        )
        server.install_signal_handlers = lambda: None  # we handle signals ourselves
        tasks.append(asyncio.create_task(discord.start(), name="discord"))
        tasks.append(asyncio.create_task(server.serve(), name="web"))
        log.info("discord bot starting; webhook on :%s/stripe/webhook", settings.web_port)

    tasks.append(
        asyncio.create_task(
            run_scheduler(
                service,
                gateways,
                settings.check_interval_seconds,
                timedelta(days=settings.reminder_days),
                stop,
            ),
            name="scheduler",
        )
    )

    # Stop on signal, or as soon as any long-running task dies (e.g. bad Discord token).
    stop_task = asyncio.create_task(stop.wait())
    done, _ = await asyncio.wait([stop_task, *tasks], return_when=asyncio.FIRST_COMPLETED)
    for t in done:
        if t is not stop_task and t.exception():
            log.error("task %s crashed", t.get_name(), exc_info=t.exception())
    stop.set()

    log.info("shutting down")
    if server is not None:
        server.should_exit = True
    if discord is not None:
        await discord.close()
    if telegram is not None:
        await telegram.close()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    load_dotenv()
    try:
        settings = Settings.from_env()
    except ConfigError as e:
        sys.exit(f"config error: {e}")
    asyncio.run(amain(settings))


if __name__ == "__main__":
    main()
