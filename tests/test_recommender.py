"""Tests for the hybrid torrent recommendation engine and bot commands."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram_torrent_indexer.bot import BotApp
from telegram_torrent_indexer.config import Settings
from telegram_torrent_indexer.database import TorrentDatabase
from telegram_torrent_indexer.recommender import TorrentRecommender
from telegram_torrent_indexer.torrent_parser import TorrentFileEntry, TorrentMetadata


def _meta(
    idx: str,
    name: str,
    *,
    filename: str,
    comment: str | None = None,
) -> TorrentMetadata:
    info_hash = idx * 40
    return TorrentMetadata(
        info_hash=info_hash,
        name=name,
        total_size=1024,
        files=[TorrentFileEntry(path=filename, size=1024)],
        trackers=["udp://tracker.example.com:80/announce"],
        comment=comment,
        created_by="pytest",
        creation_date=1700000000,
        is_private=False,
        magnet_link=f"magnet:?xt=urn:btih:{info_hash}&dn={name}",
    )


def test_content_based_and_collaborative_recommendations(tmp_path: Path) -> None:
    db = TorrentDatabase(tmp_path / "torrents.db")
    rec_ubuntu, _ = db.upsert_torrent(
        _meta("1", "Ubuntu 24.04 LTS", filename="ubuntu-24.04.iso", comment="Linux Desktop"),
        tags=["linux", "iso"],
    )
    rec_debian, _ = db.upsert_torrent(
        _meta("2", "Debian 12 Netinst", filename="debian-12.iso", comment="Linux Server"),
        tags=["linux", "iso"],
    )
    rec_music, _ = db.upsert_torrent(
        _meta("3", "Beethoven Symphony 9", filename="symphony9.flac"),
        tags=["musica", "flac"],
    )
    rec_python, _ = db.upsert_torrent(
        _meta("4", "Curso Python Avançado", filename="curso_python.pdf"),
        tags=["programacao", "pdf"],
    )

    # User 100 downloaded Ubuntu
    db.record_download(100, rec_ubuntu.id, action="torrent")
    # User 200 also downloaded Ubuntu and Python course (collaborative signal)
    db.record_download(200, rec_ubuntu.id, action="torrent")
    db.record_download(200, rec_python.id, action="magnet")

    recommender = TorrentRecommender(db)
    recs = recommender.recommend_for_user(100, limit=5)

    rec_ids = [r.record.id for r in recs]
    assert rec_ubuntu.id not in rec_ids
    # Debian matches both tags (#linux, #iso), extension (.iso), and token (linux) -> #1
    assert rec_ids[0] == rec_debian.id
    assert any("tags:" in reason for reason in recs[0].reasons)
    # Python course gets collaborative signal from user 200
    assert rec_python.id in rec_ids
    python_rec = next(r for r in recs if r.record.id == rec_python.id)
    assert python_rec.collab_score > 0.0
    assert "usuários similares também baixaram" in python_rec.reasons
    # Unrelated music torrent shouldn't rank above Debian or get content-matched
    assert rec_music.id not in rec_ids


def test_cold_start_returns_popular_torrents(tmp_path: Path) -> None:
    db = TorrentDatabase(tmp_path / "torrents.db")
    t1, _ = db.upsert_torrent(_meta("a", "Arch Linux", filename="arch.iso"), tags=["linux"])
    t2, _ = db.upsert_torrent(_meta("b", "Fedora Linux", filename="fedora.iso"), tags=["linux"])

    db.record_download(999, t2.id, action="torrent")
    db.record_download(998, t2.id, action="magnet")

    recommender = TorrentRecommender(db)
    recs = recommender.recommend_for_user(12345, limit=5)

    assert len(recs) == 2
    assert recs[0].record.id == t2.id
    assert "popular (2 download(s))" in recs[0].reasons


@pytest.mark.asyncio
async def test_bot_callback_records_download_and_recommend_command(tmp_path: Path) -> None:
    settings = Settings(
        bot_token="123:test",
        db_path=tmp_path / "torrents.db",
        torrents_dir=tmp_path / "torrents",
    )
    db = TorrentDatabase(settings.db_path)
    app = BotApp(settings=settings, db=db)

    t1, _ = db.upsert_torrent(
        _meta("1", "Linux Mint 22", filename="mint.iso"),
        tags=["linux", "iso"],
    )
    t2, _ = db.upsert_torrent(
        _meta("2", "Pop OS 24", filename="popos.iso"),
        tags=["linux", "iso"],
    )

    # Simulate clicking Magnet button on t1
    cb_msg = SimpleNamespace(reply_text=AsyncMock())
    cb_query = SimpleNamespace(
        data=f"m:{t1.id}",
        from_user=SimpleNamespace(id=77),
        message=cb_msg,
        answer=AsyncMock(),
    )
    await app.handle_callback(SimpleNamespace(callback_query=cb_query), context=SimpleNamespace())

    history = db.get_user_download_history(77)
    assert [r.id for r in history] == [t1.id]

    # Now run /recomendar for user 77
    rec_msg = SimpleNamespace(reply_text=AsyncMock(), chat_id=77)
    rec_update = SimpleNamespace(
        effective_message=rec_msg,
        effective_chat=SimpleNamespace(id=77, type="private"),
        effective_user=SimpleNamespace(id=77),
    )
    await app.cmd_recommend(rec_update, context=SimpleNamespace())

    assert rec_msg.reply_text.await_count == 1
    text = rec_msg.reply_text.await_args.args[0]
    assert "Recomendados para você" in text
    assert "Pop OS 24" in text

    # And run /historico for user 77
    hist_msg = SimpleNamespace(reply_text=AsyncMock(), chat_id=77)
    hist_update = SimpleNamespace(
        effective_message=hist_msg,
        effective_chat=SimpleNamespace(id=77, type="private"),
        effective_user=SimpleNamespace(id=77),
    )
    await app.cmd_history(hist_update, context=SimpleNamespace())
    assert "Linux Mint 22" in hist_msg.reply_text.await_args.args[0]
