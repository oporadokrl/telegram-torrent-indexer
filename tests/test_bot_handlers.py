"""Integration tests for BotApp handlers using mocked Telegram updates."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from telegram_torrent_indexer.bencode import bencode
from telegram_torrent_indexer.bot import BotApp
from telegram_torrent_indexer.config import Settings
from telegram_torrent_indexer.database import TorrentDatabase


@pytest.mark.asyncio
async def test_handle_torrent_document_and_search(tmp_path: Path) -> None:
    settings = Settings(
        bot_token="123:test",
        db_path=tmp_path / "torrents.db",
        torrents_dir=tmp_path / "torrents",
    )
    db = TorrentDatabase(settings.db_path)
    app = BotApp(settings=settings, db=db)

    raw_torrent = bencode(
        {
            b"announce": b"https://tracker.example.com/announce",
            b"info": {
                b"length": 4096,
                b"name": b"fedora-workstation.iso",
                b"piece length": 262144,
                b"pieces": b"\x00" * 20,
            },
        }
    )

    tg_file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(raw_torrent)))
    document = SimpleNamespace(
        file_name="fedora-workstation.iso.torrent",
        mime_type="application/x-bittorrent",
        file_size=len(raw_torrent),
        file_id="file_id_123",
        get_file=AsyncMock(return_value=tg_file),
    )
    message = SimpleNamespace(
        document=document,
        caption="#linux #fedora",
        chat_id=999,
        reply_text=AsyncMock(),
    )
    update = SimpleNamespace(
        effective_message=message,
        effective_chat=SimpleNamespace(id=999, type="private"),
        effective_user=SimpleNamespace(id=42, username="yato"),
    )

    await app.handle_torrent_document(update, context=SimpleNamespace())

    assert message.reply_text.await_count == 1
    reply_args = message.reply_text.await_args
    assert "Torrent indexado!" in reply_args.args[0]
    assert "fedora-workstation.iso" in reply_args.args[0]
    assert (settings.torrents_dir / f"{db.list_recent()[0][0].info_hash}.torrent").is_file()

    # Now test /buscar command
    search_msg = SimpleNamespace(reply_text=AsyncMock(), chat_id=999)
    search_update = SimpleNamespace(
        effective_message=search_msg,
        effective_chat=SimpleNamespace(id=999, type="private"),
        effective_user=SimpleNamespace(id=42, username="yato"),
    )
    await app.cmd_search(search_update, context=SimpleNamespace(args=["fedora"]))

    assert search_msg.reply_text.await_count == 1
    search_text = search_msg.reply_text.await_args.args[0]
    assert "fedora-workstation.iso" in search_text


@pytest.mark.asyncio
async def test_attach_cover_and_display_with_photo(tmp_path: Path) -> None:
    settings = Settings(
        bot_token="123:test",
        db_path=tmp_path / "torrents.db",
        torrents_dir=tmp_path / "torrents",
        covers_dir=tmp_path / "covers",
    )
    db = TorrentDatabase(settings.db_path)
    app = BotApp(settings=settings, db=db)

    raw_torrent = bencode(
        {
            b"announce": b"https://tracker.example.com/announce",
            b"info": {
                b"length": 2048,
                b"name": b"arch-linux.iso",
                b"piece length": 262144,
                b"pieces": b"\x00" * 20,
            },
        }
    )
    from telegram_torrent_indexer.torrent_parser import parse_torrent_bytes

    rec, _ = db.upsert_torrent(parse_torrent_bytes(raw_torrent))

    fake_jpg = b"\xff\xd8\xff\xe0FAKE_JPEG"
    tg_photo = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(fake_jpg)))
    photo_size = SimpleNamespace(file_id="photo_file_999", get_file=AsyncMock(return_value=tg_photo))
    photo_msg = SimpleNamespace(
        photo=[photo_size],
        caption=f"/capa {rec.id}",
        chat_id=999,
        reply_photo=AsyncMock(),
        reply_text=AsyncMock(),
    )
    photo_update = SimpleNamespace(
        effective_message=photo_msg,
        effective_chat=SimpleNamespace(id=999, type="private"),
        effective_user=SimpleNamespace(id=42, username="yato"),
    )

    await app.handle_photo_cover(photo_update, context=SimpleNamespace())

    cover_file = settings.covers_dir / f"{rec.info_hash}.jpg"
    assert cover_file.is_file()
    assert cover_file.read_bytes() == fake_jpg
    assert photo_msg.reply_photo.await_count == 1
    assert "Capa atualizada!" in photo_msg.reply_photo.await_args.kwargs["caption"]

    # /info should now reply with photo
    info_msg = SimpleNamespace(reply_photo=AsyncMock(), reply_text=AsyncMock())
    info_update = SimpleNamespace(
        effective_message=info_msg,
        effective_chat=SimpleNamespace(id=999, type="private"),
        effective_user=SimpleNamespace(id=42),
    )
    await app.cmd_info(info_update, context=SimpleNamespace(args=[str(rec.id)]))
    assert info_msg.reply_photo.await_count == 1
    assert info_msg.reply_photo.await_args.kwargs["photo"] == "photo_file_999"

    # /deletar should clean up local cover file
    del_msg = SimpleNamespace(reply_text=AsyncMock())
    del_update = SimpleNamespace(
        effective_message=del_msg,
        effective_chat=SimpleNamespace(id=999, type="private"),
        effective_user=SimpleNamespace(id=42),
    )
    await app.cmd_delete(del_update, context=SimpleNamespace(args=[str(rec.id)]))
    assert not cover_file.exists()
