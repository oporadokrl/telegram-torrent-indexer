"""Configuration management for the Telegram Torrent Indexer bot."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _parse_int_set(raw: str | None) -> set[int]:
    if not raw:
        return set()
    result: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            result.add(int(cleaned))
    return result


@dataclass(frozen=True, slots=True)
class Settings:
    """Application settings loaded from environment variables."""

    bot_token: str
    db_path: Path = Path("data/torrents.db")
    torrents_dir: Path = Path("data/torrents")
    covers_dir: Path = Path("data/covers")
    admin_ids: set[int] = field(default_factory=set)
    allowed_chat_ids: set[int] = field(default_factory=set)
    page_size: int = 5
    max_torrent_size_bytes: int = 20 * 1024 * 1024

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> Settings:
        """Load settings from environment variables and an optional .env file."""
        if env_file is not None:
            load_dotenv(env_file)
        else:
            load_dotenv()

        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise ValueError("BOT_TOKEN não configurado. Defina BOT_TOKEN no arquivo .env ou no ambiente.")

        db_path = Path(os.getenv("DB_PATH", "data/torrents.db"))
        torrents_dir = Path(os.getenv("TORRENTS_DIR", "data/torrents"))
        covers_dir = Path(os.getenv("COVERS_DIR", "data/covers"))
        admin_ids = _parse_int_set(os.getenv("ADMIN_IDS"))
        allowed_chat_ids = _parse_int_set(os.getenv("ALLOWED_CHAT_IDS"))
        page_size = max(1, min(10, int(os.getenv("PAGE_SIZE", "5"))))
        max_mb = max(1, int(os.getenv("MAX_TORRENT_SIZE_MB", "20")))

        return cls(
            bot_token=bot_token,
            db_path=db_path,
            torrents_dir=torrents_dir,
            covers_dir=covers_dir,
            admin_ids=admin_ids,
            allowed_chat_ids=allowed_chat_ids,
            page_size=page_size,
            max_torrent_size_bytes=max_mb * 1024 * 1024,
        )
