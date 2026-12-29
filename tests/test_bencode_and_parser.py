"""Tests for bencode and torrent_parser modules."""

from __future__ import annotations

import hashlib

import pytest

from telegram_torrent_indexer.bencode import BencodeError, bdecode, bencode, extract_info_raw
from telegram_torrent_indexer.torrent_parser import (
    TorrentParseError,
    format_size,
    parse_magnet_link,
    parse_torrent_bytes,
)


def test_bencode_roundtrip() -> None:
    payload = {
        b"announce": b"https://tracker.example.com/announce",
        b"creation date": 1700000000,
        b"info": {
            b"length": 1024,
            b"name": b"ubuntu.iso",
            b"piece length": 262144,
            b"pieces": b"\x00" * 20,
        },
    }
    encoded = bencode(payload)
    decoded = bdecode(encoded)
    assert decoded == payload
    assert extract_info_raw(encoded) == bencode(payload[b"info"])


def test_bencode_invalid_raises() -> None:
    with pytest.raises(BencodeError):
        bdecode(b"i01e")
    with pytest.raises(BencodeError):
        bdecode(b"5:abc")


def test_parse_single_file_torrent() -> None:
    info = {
        b"length": 2048,
        b"name": b"debian-12.iso",
        b"piece length": 262144,
        b"pieces": b"\x11" * 20,
    }
    raw = bencode(
        {
            b"announce": b"udp://tracker.opentrackr.org:1337/announce",
            b"comment": b"Official ISO",
            b"info": info,
        }
    )
    expected_hash = hashlib.sha1(bencode(info)).hexdigest()

    meta = parse_torrent_bytes(raw)
    assert meta.info_hash == expected_hash
    assert meta.name == "debian-12.iso"
    assert meta.total_size == 2048
    assert len(meta.files) == 1
    assert meta.files[0].path == "debian-12.iso"
    assert meta.trackers == ["udp://tracker.opentrackr.org:1337/announce"]
    assert meta.comment == "Official ISO"
    assert f"xt=urn:btih:{expected_hash}" in meta.magnet_link


def test_parse_multi_file_torrent() -> None:
    info = {
        b"name": b"Projeto Python",
        b"piece length": 16384,
        b"pieces": b"\x22" * 20,
        b"files": [
            {b"length": 100, b"path": [b"README.md"]},
            {b"length": 400, b"path": [b"src", b"main.py"]},
        ],
    }
    raw = bencode(
        {
            b"announce-list": [
                [b"https://t1.example.com/announce"],
                [b"https://t2.example.com/announce"],
            ],
            b"info": info,
        }
    )

    meta = parse_torrent_bytes(raw)
    assert meta.name == "Projeto Python"
    assert meta.total_size == 500
    assert [f.path for f in meta.files] == ["README.md", "src/main.py"]
    assert meta.trackers == [
        "https://t1.example.com/announce",
        "https://t2.example.com/announce",
    ]


def test_parse_magnet_hex_and_base32() -> None:
    hex_uri = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Arch%20Linux&xl=900000"
    meta_hex = parse_magnet_link(hex_uri)
    assert meta_hex.info_hash == "0123456789abcdef0123456789abcdef01234567"
    assert meta_hex.name == "Arch Linux"
    assert meta_hex.total_size == 900000

    # Base32 for 20 zero bytes is 32 'A's
    b32_uri = "magnet:?xt=urn:btih:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA&dn=Zero"
    meta_b32 = parse_magnet_link(b32_uri)
    assert meta_b32.info_hash == "0" * 40
    assert meta_b32.name == "Zero"

    with pytest.raises(TorrentParseError):
        parse_magnet_link("https://example.com")


def test_format_size() -> None:
    assert format_size(0) == "0 B"
    assert format_size(512) == "512 B"
    assert format_size(1024) == "1.00 KB"
    assert format_size(5 * 1024 * 1024) == "5.00 MB"
