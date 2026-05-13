"""CLI entry-point for the bot."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

from .clob import PolymarketCLOB
from .config import BotConfig, Secrets
from .data_api import PolymarketDataAPI
from .db import DB
from .executor import DryRunExecutor, Executor, LiveExecutor
from .logging_setup import configure_logging
from .notify import Notifier
from .poller import Poller

log = logging.getLogger("copybot")


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="copybot",
        description="Copy-trade a target Polymarket account.",
    )
    p.add_argument(
        "--config",
        "-c",
        default="config.yaml",
        help="Path to the YAML strategy config (default: config.yaml).",
    )
    p.add_argument(
        "--env-file",
        default=".env",
        help="Path to the secrets / env file (default: .env).",
    )
    p.add_argument(
        "--log-file",
        default=None,
        help="Optional path for a rotating file log (in addition to stdout).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Force dry-run mode (overrides LIVE_TRADING=true in the env).",
    )
    p.add_argument(
        "--once",
        action="store_true",
        help="Run a single polling tick and exit. Useful for smoke testing.",
    )
    return p


async def _async_main(args: argparse.Namespace) -> int:
    cfg = BotConfig.from_yaml(args.config)

    # Override .env path if user passed --env-file
    if args.env_file and Path(args.env_file).exists() and args.env_file != ".env":
        import os

        from dotenv import load_dotenv  # type: ignore

        load_dotenv(args.env_file, override=True)
        # Ensure pydantic-settings picks up the override.
        os.environ.setdefault("ENV_FILE_OVERRIDDEN", "1")

    secrets = Secrets()
    if args.dry_run:
        secrets.live_trading = False
    secrets.require_live_creds()

    configure_logging(secrets.log_level, log_file=args.log_file)

    log.info(
        "config: target=%s dry_run=%s db=%s telegram=%s",
        cfg.target.username,
        not secrets.live_trading,
        cfg.database.path,
        secrets.telegram_enabled,
    )

    db = DB(cfg.database.path)
    data_api = PolymarketDataAPI(cfg.hosts.data_api)
    notifier = Notifier(
        bot_token=secrets.telegram_bot_token,
        chat_id=secrets.telegram_chat_id,
    )

    executor: Executor
    clob: PolymarketCLOB | None = None
    if secrets.live_trading:
        clob = PolymarketCLOB(
            host=cfg.hosts.clob_api,
            chain_id=secrets.chain_id,
            private_key=secrets.private_key,
            funder_address=secrets.funder_address,
            signature_type=secrets.signature_type,
        )
        await clob.ensure_ready()
        executor = LiveExecutor(clob)
    else:
        executor = DryRunExecutor(data_api)

    poller = Poller(
        cfg=cfg,
        secrets=secrets,
        db=db,
        data_api=data_api,
        executor=executor,
        notifier=notifier,
    )

    loop = asyncio.get_running_loop()

    def _request_stop() -> None:
        log.info("received signal — shutting down")
        poller.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except NotImplementedError:
            # Windows / environments without signal support
            pass

    try:
        if args.once:
            log.info("--once: running a single tick and exiting")
            await poller._seed_initial_state()  # one explicit seed
            await poller._tick()
        else:
            await poller.run()
    finally:
        await executor.aclose()
        await notifier.aclose()
        await data_api.aclose()
        db.close()

    return 0


def cli() -> None:
    args = _build_arg_parser().parse_args()
    try:
        exit_code = asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        exit_code = 130
    sys.exit(exit_code)


if __name__ == "__main__":
    cli()
