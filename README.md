# subgate

Paid subscription access for **Telegram channels** (paid in Telegram Stars) and **Discord servers** (paid through Stripe), run from one shared subscription engine.

> **Rebuild note:** this is a clean re-implementation of Telegram and Discord subscription bots I built earlier. The original code wasn't kept. It was rewritten from scratch (2026) with a shared core, tests and test-mode-only defaults.

## What it does

| | Telegram | Discord |
|---|---|---|
| Payment | Telegram Stars invoice (`XTR`) | Stripe Checkout link |
| Access granted | Single-use invite link to a private channel | A "paid" role |
| On expiry | Removed from the channel | Role removed |
| Commands | `/plans` `/status` `/paysupport` | `/plans` `/subscribe` `/status` |

- Paying again before expiry **stacks** on the remaining time. Paying after expiry starts from now.
- Members get a renewal reminder before their access ends (`REMINDER_DAYS`, default 3).
- Prices come from [`plans.toml`](plans.toml). Each plan has a Stars price and a USD price.

Telegram requires digital goods and services, including bot subscriptions, to be sold for Telegram Stars ([docs](https://core.telegram.org/bots/payments-stars)), so Stars is the only payment method on Telegram.

## Architecture

```
 Telegram ──► telegram_bot.py ─┐                        ┌─► models.py (SQLAlchemy / SQLite)
                               ├─► service.py (core) ───┤
 Stripe ──► web.py (webhook) ──┤   no platform code     └─► plans.py (plans.toml)
 Discord ──► discord_bot.py ───┘
                     ▲
 __main__.py: one asyncio process running both bots, the webhook server
 and a scheduler that expires access and sends reminders.
```

- **`service.py`** holds all the money and time logic: validating the price, extending access, expiry and reminders. It has no Telegram, Discord or Stripe imports, so it's fully unit-tested without network access. Adapters run it via `asyncio.to_thread` so database calls don't block the event loop.
- **Idempotent payments:** each payment is stored with a unique `(provider, provider_payment_id)`. A redelivered Stripe webhook or a duplicate Telegram update can't grant access twice.
- **Never trust the client:** Telegram pre-checkout checks the plan, the price, the currency and that the invoice belongs to the user paying. The Stripe webhook verifies the HMAC signature (with a 5-minute replay window) and checks `amount_total` against the plan before granting anything.
- **Test mode by default:** the app refuses to start with a live Stripe key, or with Telegram's production payment environment, unless `ALLOW_LIVE_PAYMENTS=true` is set.

## Quick start (test mode, no real money)

Requires Python 3.12 or 3.13 (both tested).

```bash
git clone https://github.com/<your-username>/subgate.git
cd subgate
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q                          # runs offline
cp .env.example .env               # then fill in the values below
python -m subgate
```

Each platform runs only if its token is set in `.env`, so you can try just one.

### Telegram (Stars, test environment)

1. Telegram's test environment is a separate server with its own accounts. Create a test account, then create a bot with the test server's `@BotFather` (see [Telegram's payments docs](https://core.telegram.org/bots/payments-stars) for the test environment).
2. Create a private channel, add the bot as an admin with "Invite users" and "Ban users" rights, and put its id (`-100…`) in `TELEGRAM_CHANNEL_ID`.
3. Keep `TELEGRAM_TEST_ENV=true`. Message the bot `/plans` and pay. Stars in the test environment aren't real.

### Discord (Stripe test mode)

1. In the [Discord Developer Portal](https://discord.com/developers/applications), create an application and a bot, and copy the token. Invite the bot with the `bot` and `applications.commands` scopes and the **Manage Roles** permission.
2. Create a "Subscriber" role and drag the bot's role **above** it (otherwise Discord refuses the role change). Put the server id and role id in `.env` (Developer Mode → right-click → Copy ID).
3. In the Stripe Dashboard, in **test mode**, copy the `sk_test_…` key. For local webhooks, install the [Stripe CLI](https://docs.stripe.com/stripe-cli) and run:
   ```bash
   stripe listen --forward-to localhost:8000/stripe/webhook
   ```
   Put the `whsec_…` it prints in `STRIPE_WEBHOOK_SECRET`.
4. Run `/subscribe` in your server and pay with Stripe's test card `4242 4242 4242 4242` (any future expiry date, any CVC).

### Docker

```bash
docker build -t subgate .
docker run --env-file .env -v subgate-data:/data -p 8000:8000 subgate
```

## Tests

`pytest -q` runs 33 offline tests:

- **Core:** first payment, early renewal stacking, renewal after expiry, duplicate payment ids, wrong amount/currency/plan rejected, platform isolation, expiry runs once, one reminder per period.
- **Stripe webhook** (real HMAC signatures): valid payment granted exactly once on redelivery; bad signature, tampered body and stale timestamp rejected; wrong amount acknowledged but not granted; delayed payment handled through the async-success event.
- **Adapters and config:** Telegram pre-checkout validation, Stripe Checkout parameters, the scheduler (with fake gateways), and the refusal to start on live keys.

CI runs lint, a format check and the tests on every push, and builds the Docker image.

## Known limitations

- **Prepaid periods, not auto-renewing subscriptions.** Each payment buys a fixed number of days. Auto-renewal (Stripe Subscriptions, Telegram Stars subscriptions) isn't implemented.
- **No automated refunds.** `/paysupport` replies with a support message (Telegram's Stars terms require the command); refunds are handled manually.
- **Discord users must be in the server when they pay.** If not, the payment is recorded but no role is given. Handling joins later would need the privileged Server Members intent.
- **Failed grants aren't retried.** If adding the role or creating the invite link fails after a payment is recorded, it's logged for manual follow-up.
- **SQLite with a single process.** Fine for small communities. Running several instances would need Postgres and a separate scheduler.
- **Reminders are sent at most once.** If the process crashes right after claiming a reminder, that reminder is skipped rather than sent twice.

## Built with

python-telegram-bot 22.8 · discord.py 2.7.1 · FastAPI 0.165 · SQLAlchemy 2.1 · stripe-python 17.1. Exact versions are in [`requirements.txt`](requirements.txt).

## License

MIT
