"""Torrent file and magnet link parser."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlparse

from .bencode import BencodeError, bdecode, extract_info_raw

_BTIH_HEX_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_BTIH_BASE32_RE = re.compile(r"^[A-Z2-7]{32}$", re.IGNORECASE)


class TorrentParseError(ValueError):
    """Raised when a .torrent file or magnet URI cannot be parsed."""


@dataclass(frozen=True, slots=True)
class TorrentFileEntry:
    """Represents a single file inside a torrent."""

    path: str
    size: int


@dataclass(frozen=True, slots=True)
class TorrentMetadata:
    """Extracted metadata from a .torrent file or magnet URI."""

    info_hash: str
    name: str
    total_size: int
    files: list[TorrentFileEntry]
    trackers: list[str]
    comment: str | None
    created_by: str | None
    creation_date: int | None
    is_private: bool
    magnet_link: str


def _decode_str(value: object, encoding: str = "utf-8") -> str | None:
    if isinstance(value, bytes):
        return value.decode(encoding, errors="replace").strip() or None
    if isinstance(value, str):
        return value.strip() or None
    return None


def build_magnet_link(
    info_hash: str,
    name: str | None = None,
    trackers: list[str] | None = None,
) -> str:
    """Build a standard BitTorrent magnet URI."""
    parts = [f"magnet:?xt=urn:btih:{info_hash.lower()}"]
    if name:
        parts.append(f"dn={quote(name)}")
    if trackers:
        for tracker in trackers[:10]:
            parts.append(f"tr={quote(tracker, safe='')}")
    return "&".join(parts)


def parse_torrent_bytes(data: bytes) -> TorrentMetadata:
    """Parse raw .torrent file bytes and extract metadata + exact SHA-1 info_hash."""
    try:
        root = bdecode(data)
    except BencodeError as exc:
        raise TorrentParseError(f"Arquivo .torrent inválido: {exc}") from exc

    if not isinstance(root, dict):
        raise TorrentParseError("Estrutura raiz do .torrent deve ser um dicionário.")

    info = root.get(b"info")
    if not isinstance(info, dict):
        raise TorrentParseError("Arquivo .torrent não contém o dicionário 'info'.")

    info_raw = extract_info_raw(data)
    if info_raw is None:
        raise TorrentParseError("Não foi possível extrair os bytes brutos de 'info'.")

    info_hash = hashlib.sha1(info_raw).hexdigest().lower()

    encoding = _decode_str(root.get(b"encoding")) or "utf-8"
    name = (
        _decode_str(info.get(b"name.utf-8"), "utf-8")
        or _decode_str(info.get(b"name"), encoding)
        or f"torrent-{info_hash[:8]}"
    )

    files: list[TorrentFileEntry] = []
    raw_files = info.get(b"files")
    if isinstance(raw_files, list):
        total_size = 0
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            size = int(item.get(b"length", 0))
            path_parts_raw = item.get(b"path.utf-8") or item.get(b"path") or []
            path_parts = [
                _decode_str(part, "utf-8") or ""
                for part in path_parts_raw
                if isinstance(part, (bytes, str))
            ]
            rel_path = "/".join(p for p in path_parts if p) or "arquivo"
            files.append(TorrentFileEntry(path=rel_path, size=size))
            total_size += size
    else:
        total_size = int(info.get(b"length", 0))
        files.append(TorrentFileEntry(path=name, size=total_size))

    trackers: list[str] = []
    seen_trackers: set[str] = set()

    def _add_tracker(raw_url: object) -> None:
        url = _decode_str(raw_url, encoding)
        if url and url not in seen_trackers:
            seen_trackers.add(url)
            trackers.append(url)

    if b"announce" in root:
        _add_tracker(root.get(b"announce"))

    announce_list = root.get(b"announce-list")
    if isinstance(announce_list, list):
        for tier in announce_list:
            if isinstance(tier, list):
                for url in tier:
                    _add_tracker(url)
            else:
                _add_tracker(tier)

    comment = _decode_str(root.get(b"comment.utf-8"), "utf-8") or _decode_str(
        root.get(b"comment"), encoding
    )
    created_by = _decode_str(root.get(b"created by"), encoding)
    creation_date_raw = root.get(b"creation date")
    creation_date = int(creation_date_raw) if isinstance(creation_date_raw, int) else None
    is_private = bool(info.get(b"private", 0))

    magnet_link = build_magnet_link(info_hash=info_hash, name=name, trackers=trackers)

    return TorrentMetadata(
        info_hash=info_hash,
        name=name,
        total_size=total_size,
        files=files,
        trackers=trackers,
        comment=comment,
        created_by=created_by,
        creation_date=creation_date,
        is_private=is_private,
        magnet_link=magnet_link,
    )


def parse_magnet_link(uri: str) -> TorrentMetadata:
    """Parse a magnet:? URI into TorrentMetadata."""
    cleaned = uri.strip()
    if not cleaned.lower().startswith("magnet:?"):
        raise TorrentParseError("URI magnet inválida.")

    parsed = urlparse(cleaned)
    params = parse_qs(parsed.query)

    info_hash: str | None = None
    for xt in params.get("xt", []):
        if xt.lower().startswith("urn:btih:"):
            candidate = xt[9:].strip()
            if _BTIH_HEX_RE.match(candidate):
                info_hash = candidate.lower()
                break
            if _BTIH_BASE32_RE.match(candidate):
                import base64

                info_hash = base64.b32decode(candidate.upper()).hex().lower()
                break

    if not info_hash:
        raise TorrentParseError("Link magnet não possui um info_hash btih válido.")

    dn_list = params.get("dn", [])
    name = unquote(dn_list[0]).strip() if dn_list and dn_list[0].strip() else f"magnet-{info_hash[:8]}"
    trackers = [unquote(t).strip() for t in params.get("tr", []) if t.strip()]
    total_size = 0
    if "xl" in params:
        try:
            total_size = max(0, int(params["xl"][0]))
        except ValueError:
            total_size = 0

    magnet_link = build_magnet_link(info_hash=info_hash, name=name, trackers=trackers)

    return TorrentMetadata(
        info_hash=info_hash,
        name=name,
        total_size=total_size,
        files=[],
        trackers=trackers,
        comment=None,
        created_by=None,
        creation_date=None,
        is_private=False,
        magnet_link=magnet_link,
    )


def format_size(num_bytes: int) -> str:
    """Format byte counts into a human-readable string."""
    if num_bytes <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"
