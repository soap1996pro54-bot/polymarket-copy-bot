# Polymarket Copy Bot

A copy-trading bot for [Polymarket](https://polymarket.com) that mirrors
another trader's positions in near real-time, with configurable filters
and risk management.

Default target is [@climatologist](https://polymarket.com/@climatologist)
— a weather-model-driven trader who places ~300 trades/day on
short-dated weather markets. You can point the bot at any other public
Polymarket wallet by editing `config.yaml`.

> ⚠️ **Disclaimer.** This is research / hobbyist software. Copy-trading
> on a prediction market is **not a low-risk strategy** — the target
> trader can be wrong, you'll always be slightly behind their fills, and
> Polymarket is unavailable to U.S. residents. Read the code, run in
> `LIVE_TRADING=false` mode for at least a day before risking real
> money, and only allocate capital you can afford to lose.

---

## How it works

1. Polls the Polymarket Data API (`GET /activity`) every few seconds
   for the target wallet's trades.
2. Diffs against a local SQLite database, identifies new TRADE events.
3. Applies user-configured filters (min/max trade size, max slippage,
   max age, daily-spend cap, max open positions, etc).
4. For each surviving trade, sizes a copy order (match / scale / fixed)
   and submits a FOK market order through the [Polymarket CLOB
   v2](https://github.com/Polymarket/py-clob-client-v2) — or simulates
   it in dry-run mode.
5. Records everything in SQLite. Optionally pings a Telegram chat with
   per-trade alerts and a daily summary.
6. Detects when the target redeems a winning market and closes our
   local position accordingly.

```
┌──────────────┐    ┌────────────┐    ┌──────────┐    ┌──────────┐
│ Polymarket   │───▶│  Poller    │───▶│ Filters/ │───▶│ Executor │
│ Data API     │    │ (asyncio)  │    │ Sizing   │    │ live/dry │
└──────────────┘    └─────┬──────┘    └──────────┘    └────┬─────┘
                          │                                 │
                          ▼                                 ▼
                    ┌──────────┐                      ┌───────────┐
                    │ SQLite   │◀─────────────────────│ Polymarket│
                    │ state    │                      │  CLOB v2  │
                    └──────────┘                      └───────────┘
                          │
                          ▼
                    ┌──────────┐
                    │ Telegram │ (optional)
                    └──────────┘
```

---

## Requirements

- Python ≥ 3.10
- A wallet funded with USDC on **Polygon** (chain id 137) — only
  required for `LIVE_TRADING=true`
- The wallet must be onboarded on polymarket.com (creates a
  proxy / safe wallet that holds your USDC)
- Optionally: a Telegram bot ([@BotFather](https://t.me/BotFather)) for
  alerts

---

## Quick start

```bash
git clone https://github.com/<your-user>/polymarket-copy-bot.git
cd polymarket-copy-bot

# Recommended: isolated venv
python -m venv .venv
source .venv/bin/activate

pip install -e ".[dev]"

# Copy templates
cp config.example.yaml config.yaml
cp .env.example .env

# Edit config.yaml (strategy / risk knobs) and .env (secrets)
$EDITOR config.yaml .env

# First run — always dry-run!
copybot --dry-run
```

`copybot` will start polling immediately. You'll see one log line per
new source trade, one per copy decision (skipped or executed), and a
summary at every UTC midnight.

### CLI flags

| Flag             | Purpose                                                                 |
| ---------------- | ----------------------------------------------------------------------- |
| `--config PATH`  | YAML strategy file (default `config.yaml`)                              |
| `--env-file PATH`| Secrets file (default `.env`)                                            |
| `--log-file PATH`| Also write a rotating log file (5 × 5 MB)                                |
| `--dry-run`      | Force simulation mode regardless of `LIVE_TRADING` in `.env`             |
| `--once`         | Run a single polling tick and exit (smoke testing)                      |

### Going live

When you're satisfied with what dry-run is producing:

1. Fill in your private key and proxy/funder address in `.env`
2. Set `LIVE_TRADING=true`
3. Restart the bot

```env
PRIVATE_KEY=0xabc...        # signing key — keep on disk only, chmod 600
FUNDER_ADDRESS=0x...        # your Polymarket proxy wallet
SIGNATURE_TYPE=1            # 1 for Polymarket proxy / email wallets
LIVE_TRADING=true
```

If you're unsure whether you have a proxy wallet, log into
polymarket.com, go to your profile, and copy the address there —
**that's the funder.** The EOA address you derive from `PRIVATE_KEY`
might be different from the funder; this is normal for the Magic /
email-based onboarding flow.

---

## Configuration reference

All strategy and risk knobs live in `config.yaml` (versioned, safe to
commit). Secrets live in `.env` (gitignored). Annotated defaults in
`config.example.yaml` walk through every option, but in brief:

```yaml
target:
  username: climatologist
  wallet: "0xd06f9b9147113082f59289e8c0354a08fa306719"

polling:
  interval_seconds: 8

filters:
  min_trade_usdc: 1.0        # skip his micro-trades
  max_trade_usdc: 50.0
  sides: ["BUY"]             # mirror entries only
  max_slippage: 0.05         # 5¢ vs his fill price
  max_age_seconds: 300

sizing:
  mode: match                # match | scale | fixed
  scale_factor: 1.0
  fixed_usdc: 2.0

risk:
  max_open_positions: 50
  max_daily_spend_usdc: 200.0
  max_total_exposure_usdc: 1500.0
  min_balance_buffer_usdc: 50.0
```

---

## Deployment

### systemd (Linux)

```bash
sudo cp deploy/polymarket-copy-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now polymarket-copy-bot
journalctl -u polymarket-copy-bot -f
```

Edit the unit file to point at your install directory and user.

### Docker

```bash
docker compose -f docker/docker-compose.yml up -d
docker compose -f docker/docker-compose.yml logs -f
```

The compose file mounts `./config.yaml`, `./.env`, and `./data` into
the container so state survives restarts.

---

## Development

```bash
pip install -e ".[dev]"
pytest                # run unit tests
ruff check src/ tests/
mypy src/             # optional, types are best-effort
```

The bot is **fully usable in dry-run mode without the CLOB SDK or any
wallet credentials** — only `httpx` + `pydantic` + stdlib SQLite are
needed for the simulation path.

### Project layout

```
src/copybot/
  config.py            # pydantic models for YAML/.env
  data_api.py          # Polymarket Data API (read-only)
  clob.py              # Polymarket CLOB v2 wrapper (write)
  db.py                # SQLite persistence
  models.py            # SourceTrade / CopyDecision / CopyResult
  filters.py           # Pure-function filter pipeline
  sizing.py            # Position sizing helpers
  executor.py          # DryRunExecutor / LiveExecutor
  notify.py            # Telegram notifications
  poller.py            # Main asyncio loop
  main.py              # CLI entry point
tests/
  test_filters.py      # ~16 tests, no I/O
  test_sizing.py       # ~6 tests, pure
  test_db.py           # round-trips against a tmp sqlite file
```

---

## Operational notes

- **First run seeds, doesn't act.** On startup the bot inserts every
  trade it can currently see from the target into the DB *without*
  copying any of them. This avoids replaying a backlog of stale trades
  every time you restart.
- **All filters are evaluated against a single snapshot per tick.** That
  means caps stay honest even if the target dumps 20 trades at once.
- **SQLite uses WAL mode.** You can safely run `sqlite3 data/copybot.sqlite`
  on the live DB to inspect state while the bot is running.
- **The dry-run executor uses the live order book.** Simulated fills
  approximate what the live executor would have paid — useful for
  validating expected P/L before flipping the switch.
- **REDEEMs.** When the target redeems a market we already hold, the
  bot marks our position closed in the DB and notifies you. On-chain
  redemption (the SDK doesn't expose a one-liner for it) needs to be
  done via polymarket.com in the current version.

---

## License

MIT.
