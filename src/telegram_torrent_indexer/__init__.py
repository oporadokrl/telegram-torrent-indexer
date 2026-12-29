"""Telegram Torrent Indexer Bot package."""

from __future__ import annotations

import logging

from .bot import build_application
from .config import Settings


def main() -> None:
    """Entry point for running the Telegram torrent indexer bot."""
    logging.basicConfig(
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        level=logging.INFO,
    )
    settings = Settings.from_env()
    application = build_application(settings)
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
