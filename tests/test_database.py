"""Tests for SQLite + FTS5 TorrentDatabase."""

from __future__ import annotations

from pathlib import Path

from telegram_torrent_indexer.database import TorrentDatabase
from telegram_torrent_indexer.torrent_parser import TorrentFileEntry, TorrentMetadata


def _make_metadata(
    info_hash: str,
    name: str,
    *,
    size: int = 1024,
    files: list[TorrentFileEntry] | None = None,
    comment: str | None = None,
) -> TorrentMetadata:
    file_entries = files or [TorrentFileEntry(path=name, size=size)]
    return TorrentMetadata(
        info_hash=info_hash,
        name=name,
        total_size=size,
        files=file_entries,
        trackers=["udp://tracker.example.com:80/announce"],
        comment=comment,
        created_by="pytest",
        creation_date=1700000000,
        is_private=False,
        magnet_link=f"magnet:?xt=urn:btih:{info_hash}&dn={name}",
    )


def test_upsert_search_and_dedup(tmp_path: Path) -> None:
    db = TorrentDatabase(tmp_path / "torrents.db")

    m1 = _make_metadata(
        "a" * 40,
        "Ubuntu 24.04 Desktop",
        size=4_000_000_000,
        files=[TorrentFileEntry(path="ubuntu-24.04-desktop-amd64.iso", size=4_000_000_000)],
        comment="Distribuição Linux",
    )
    m2 = _make_metadata(
        "b" * 40,
        "Coleção Música Clássica",
        size=500_000_000,
        files=[
            TorrentFileEntry(path="Beethoven/Sinfonia_9.flac", size=300_000_000),
            TorrentFileEntry(path="Mozart/Requiem.flac", size=200_000_000),
        ],
    )

    rec1, is_new1 = db.upsert_torrent(m1, tags=["linux", "iso"])
    assert is_new1 is True
    assert rec1.tags == ["iso", "linux"]

    # Upserting same info_hash merges tags without creating a duplicate
    rec1_dup, is_new_dup = db.upsert_torrent(m1, tags=["ubuntu"])
    assert is_new_dup is False
    assert rec1_dup.id == rec1.id
    assert rec1_dup.tags == ["iso", "linux", "ubuntu"]

    db.upsert_torrent(m2, tags=["musica"])

    # Search by prefix and diacritic-insensitive match
    results, total = db.search("colecao")
    assert total == 1
    assert results[0].info_hash == "b" * 40

    # Search inside internal file paths
    results_file, total_file = db.search("Sinfonia")
    assert total_file == 1
    assert results_file[0].name == "Coleção Música Clássica"

    # Search by partial name
    results_ubu, total_ubu = db.search("ubunt")
    assert total_ubu == 1
    assert results_ubu[0].id == rec1.id


def test_tags_delete_and_stats(tmp_path: Path) -> None:
    db = TorrentDatabase(tmp_path / "torrents.db")
    rec, _ = db.upsert_torrent(_make_metadata("c" * 40, "Blender 4.2", size=300_000))

    updated = db.add_tags(rec.id, ["3d", "OpenSource"])
    assert updated is not None
    assert updated.tags == ["3d", "opensource"]

    stats = db.get_stats()
    assert stats.total_torrents == 1
    assert stats.total_size_bytes == 300_000
    assert stats.total_files == 1

    deleted = db.delete_torrent(rec.id)
    assert deleted is not None
    assert db.get_torrent(rec.id) is None
    assert db.get_stats().total_torrents == 0


def test_fuzzy_search_fallback(tmp_path: Path) -> None:
    db = TorrentDatabase(tmp_path / "torrents.db")
    rec_ubu, _ = db.upsert_torrent(
        _make_metadata("d" * 40, "Ubuntu 24.04 Desktop", comment="Distribuição Linux"),
        tags=["linux", "ubuntu"],
    )
    db.upsert_torrent(
        _make_metadata("e" * 40, "Blender 4.2 LTS"),
        tags=["3d", "modelagem"],
    )

    # Typos that FTS5 alone does not match
    res1, total1 = db.search("ubnutu desktpo")
    assert total1 >= 1
    assert res1[0].id == rec_ubu.id

    res2, total2 = db.search("blnder")
    assert total2 == 1
    assert res2[0].name == "Blender 4.2 LTS"

    # Unrelated gibberish should return empty
    res3, total3 = db.search("xyzqwerty")
    assert total3 == 0
    assert res3 == []
