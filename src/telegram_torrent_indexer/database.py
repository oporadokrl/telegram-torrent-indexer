"""SQLite + FTS5 storage backend for indexed torrents."""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .torrent_parser import TorrentFileEntry, TorrentMetadata

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class TorrentRecord:
    """A persisted torrent record from the index database."""

    id: int
    info_hash: str
    name: str
    total_size: int
    file_count: int
    files: list[TorrentFileEntry]
    trackers: list[str]
    comment: str | None
    created_by: str | None
    creation_date: int | None
    is_private: bool
    magnet_link: str
    torrent_file_path: str | None
    telegram_file_id: str | None
    cover_file_id: str | None
    cover_path: str | None
    tags: list[str]
    indexed_by_user_id: int | None
    indexed_by_username: str | None
    source_chat_id: int | None
    created_at: str


@dataclass(frozen=True, slots=True)
class IndexStats:
    """Aggregated statistics about the torrent index."""

    total_torrents: int
    total_size_bytes: int
    total_files: int
    with_torrent_file: int


def _build_fts_query(raw_query: str) -> str:
    tokens = _TOKEN_RE.findall(raw_query)
    if not tokens:
        return ""
    return " ".join(f'"{token}"*' for token in tokens[:12])


def _normalize_for_fuzzy(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _fuzzy_score_row(q_tokens: list[str], row: sqlite3.Row) -> float:
    """Compute a fuzzy match score in [0, 1+] for query tokens against a torrent row."""
    name_tokens = _TOKEN_RE.findall(_normalize_for_fuzzy(row["name"] or ""))
    tag_tokens = _TOKEN_RE.findall(_normalize_for_fuzzy(row["tags"] or ""))
    other_tokens = _TOKEN_RE.findall(
        _normalize_for_fuzzy(f"{row['comment'] or ''} {(row['files_text'] or '')[:500]}")
    )

    weighted_pools: list[tuple[list[str], float]] = [
        (name_tokens, 1.15),
        (tag_tokens, 1.10),
        (other_tokens, 0.95),
    ]

    best_per_q: list[float] = []
    for q_tok in q_tokens:
        best = 0.0
        for pool, weight in weighted_pools:
            for c_tok in pool:
                if abs(len(q_tok) - len(c_tok)) > max(3, len(q_tok)):
                    continue
                if c_tok.startswith(q_tok):
                    sim = 0.95
                else:
                    sim = difflib.SequenceMatcher(None, q_tok, c_tok).ratio()
                score = sim * weight
                if score > best:
                    best = score
        best_per_q.append(best)

    if not best_per_q:
        return 0.0
    if min(best_per_q) < 0.45:
        return 0.0
    avg = sum(best_per_q) / len(best_per_q)
    return avg if avg >= 0.58 else 0.0


def _row_to_record(row: sqlite3.Row) -> TorrentRecord:
    raw_files = json.loads(row["files_json"])
    files = [TorrentFileEntry(path=item["path"], size=int(item["size"])) for item in raw_files]
    trackers = json.loads(row["trackers_json"])
    tags = [t for t in (row["tags"] or "").split(",") if t]
    return TorrentRecord(
        id=int(row["id"]),
        info_hash=row["info_hash"],
        name=row["name"],
        total_size=int(row["total_size"]),
        file_count=int(row["file_count"]),
        files=files,
        trackers=trackers,
        comment=row["comment"],
        created_by=row["created_by"],
        creation_date=row["creation_date"],
        is_private=bool(row["is_private"]),
        magnet_link=row["magnet_link"],
        torrent_file_path=row["torrent_file_path"],
        telegram_file_id=row["telegram_file_id"],
        cover_file_id=row["cover_file_id"],
        cover_path=row["cover_path"],
        tags=tags,
        indexed_by_user_id=row["indexed_by_user_id"],
        indexed_by_username=row["indexed_by_username"],
        source_chat_id=row["source_chat_id"],
        created_at=row["created_at"],
    )


class TorrentDatabase:
    """Manages SQLite persistence and FTS5 full-text search for torrents."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS torrents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    info_hash TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    total_size INTEGER NOT NULL DEFAULT 0,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    files_json TEXT NOT NULL DEFAULT '[]',
                    files_text TEXT NOT NULL DEFAULT '',
                    trackers_json TEXT NOT NULL DEFAULT '[]',
                    comment TEXT,
                    created_by TEXT,
                    creation_date INTEGER,
                    is_private INTEGER NOT NULL DEFAULT 0,
                    magnet_link TEXT NOT NULL,
                    torrent_file_path TEXT,
                    telegram_file_id TEXT,
                    cover_file_id TEXT,
                    cover_path TEXT,
                    tags TEXT NOT NULL DEFAULT '',
                    indexed_by_user_id INTEGER,
                    indexed_by_username TEXT,
                    source_chat_id INTEGER,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE INDEX IF NOT EXISTS idx_torrents_created_at
                    ON torrents (created_at DESC, id DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS torrents_fts USING fts5(
                    name,
                    comment,
                    tags,
                    files_text,
                    content='torrents',
                    content_rowid='id',
                    tokenize='unicode61 remove_diacritics 2'
                );

                CREATE TRIGGER IF NOT EXISTS torrents_ai AFTER INSERT ON torrents BEGIN
                    INSERT INTO torrents_fts(rowid, name, comment, tags, files_text)
                    VALUES (new.id, new.name, COALESCE(new.comment, ''), new.tags, new.files_text);
                END;

                CREATE TRIGGER IF NOT EXISTS torrents_ad AFTER DELETE ON torrents BEGIN
                    INSERT INTO torrents_fts(torrents_fts, rowid, name, comment, tags, files_text)
                    VALUES ('delete', old.id, old.name, COALESCE(old.comment, ''), old.tags, old.files_text);
                END;

                CREATE TRIGGER IF NOT EXISTS torrents_au AFTER UPDATE ON torrents BEGIN
                    INSERT INTO torrents_fts(torrents_fts, rowid, name, comment, tags, files_text)
                    VALUES ('delete', old.id, old.name, COALESCE(old.comment, ''), old.tags, old.files_text);
                    INSERT INTO torrents_fts(rowid, name, comment, tags, files_text)
                    VALUES (new.id, new.name, COALESCE(new.comment, ''), new.tags, new.files_text);
                END;

                CREATE TABLE IF NOT EXISTS user_downloads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    torrent_id INTEGER NOT NULL REFERENCES torrents(id) ON DELETE CASCADE,
                    action TEXT NOT NULL DEFAULT 'torrent',
                    downloaded_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE INDEX IF NOT EXISTS idx_user_downloads_user
                    ON user_downloads (user_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_user_downloads_torrent
                    ON user_downloads (torrent_id);
                """
            )
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(torrents)").fetchall()
            }
            if "cover_file_id" not in existing_cols:
                conn.execute("ALTER TABLE torrents ADD COLUMN cover_file_id TEXT")
            if "cover_path" not in existing_cols:
                conn.execute("ALTER TABLE torrents ADD COLUMN cover_path TEXT")

    def upsert_torrent(
        self,
        metadata: TorrentMetadata,
        *,
        torrent_file_path: str | None = None,
        telegram_file_id: str | None = None,
        tags: list[str] | None = None,
        indexed_by_user_id: int | None = None,
        indexed_by_username: str | None = None,
        source_chat_id: int | None = None,
    ) -> tuple[TorrentRecord, bool]:
        """Insert a new torrent or update metadata if info_hash already exists.

        Returns (record, is_new).
        """
        files_json = json.dumps(
            [{"path": f.path, "size": f.size} for f in metadata.files],
            ensure_ascii=False,
        )
        files_text = "\n".join(f.path for f in metadata.files[:500])
        trackers_json = json.dumps(metadata.trackers, ensure_ascii=False)
        normalized_tags = ",".join(
            sorted({t.strip().lower() for t in (tags or []) if t.strip()})
        )

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM torrents WHERE info_hash = ?",
                (metadata.info_hash,),
            ).fetchone()

            if existing is None:
                cursor = conn.execute(
                    """
                    INSERT INTO torrents (
                        info_hash, name, total_size, file_count, files_json, files_text,
                        trackers_json, comment, created_by, creation_date, is_private,
                        magnet_link, torrent_file_path, telegram_file_id, tags,
                        indexed_by_user_id, indexed_by_username, source_chat_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        metadata.info_hash,
                        metadata.name,
                        metadata.total_size,
                        len(metadata.files),
                        files_json,
                        files_text,
                        trackers_json,
                        metadata.comment,
                        metadata.created_by,
                        metadata.creation_date,
                        int(metadata.is_private),
                        metadata.magnet_link,
                        torrent_file_path,
                        telegram_file_id,
                        normalized_tags,
                        indexed_by_user_id,
                        indexed_by_username,
                        source_chat_id,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM torrents WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
                assert row is not None
                return _row_to_record(row), True

            # Merge tags & preserve existing file path/telegram_file_id if new one is None
            existing_tags = {t for t in (existing["tags"] or "").split(",") if t}
            new_tags = {t.strip().lower() for t in (tags or []) if t.strip()}
            merged_tags = ",".join(sorted(existing_tags | new_tags))

            merged_file_path = torrent_file_path or existing["torrent_file_path"]
            merged_tg_id = telegram_file_id or existing["telegram_file_id"]
            merged_total_size = metadata.total_size or int(existing["total_size"])
            merged_file_count = len(metadata.files) or int(existing["file_count"])
            merged_files_json = files_json if metadata.files else existing["files_json"]
            merged_files_text = files_text if metadata.files else existing["files_text"]

            conn.execute(
                """
                UPDATE torrents
                SET name = ?,
                    total_size = ?,
                    file_count = ?,
                    files_json = ?,
                    files_text = ?,
                    trackers_json = ?,
                    comment = COALESCE(?, comment),
                    created_by = COALESCE(?, created_by),
                    creation_date = COALESCE(?, creation_date),
                    magnet_link = ?,
                    torrent_file_path = ?,
                    telegram_file_id = ?,
                    tags = ?
                WHERE id = ?
                """,
                (
                    metadata.name,
                    merged_total_size,
                    merged_file_count,
                    merged_files_json,
                    merged_files_text,
                    trackers_json,
                    metadata.comment,
                    metadata.created_by,
                    metadata.creation_date,
                    metadata.magnet_link,
                    merged_file_path,
                    merged_tg_id,
                    merged_tags,
                    existing["id"],
                ),
            )
            row = conn.execute(
                "SELECT * FROM torrents WHERE id = ?",
                (existing["id"],),
            ).fetchone()
            assert row is not None
            return _row_to_record(row), False

    def get_torrent(self, torrent_id: int) -> TorrentRecord | None:
        """Fetch a torrent by its numeric ID."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM torrents WHERE id = ?", (torrent_id,)).fetchone()
        return _row_to_record(row) if row is not None else None

    def get_by_info_hash(self, info_hash: str) -> TorrentRecord | None:
        """Fetch a torrent by its SHA-1 info_hash."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM torrents WHERE info_hash = ?",
                (info_hash.lower(),),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    def search(self, query: str, limit: int = 5, offset: int = 0) -> tuple[list[TorrentRecord], int]:
        """Search torrents using FTS5 full-text search with fuzzy fallback.

        Returns (records, total_count).
        """
        fts_query = _build_fts_query(query)
        if not fts_query:
            return self.list_recent(limit=limit, offset=offset)

        with self._connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM torrents_fts WHERE torrents_fts MATCH ?",
                (fts_query,),
            ).fetchone()[0]

            if total > 0:
                rows = conn.execute(
                    """
                    SELECT t.*
                    FROM torrents_fts f
                    JOIN torrents t ON t.id = f.rowid
                    WHERE torrents_fts MATCH ?
                    ORDER BY bm25(torrents_fts, 10.0, 3.0, 5.0, 1.0), t.id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (fts_query, limit, offset),
                ).fetchall()
                return [_row_to_record(row) for row in rows], int(total)

            return self._fuzzy_search(conn, query, limit=limit, offset=offset)

    @staticmethod
    def _fuzzy_search(
        conn: sqlite3.Connection,
        query: str,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[TorrentRecord], int]:
        q_tokens = _TOKEN_RE.findall(_normalize_for_fuzzy(query))[:8]
        if not q_tokens:
            return [], 0

        rows = conn.execute(
            "SELECT * FROM torrents ORDER BY id DESC LIMIT 2000"
        ).fetchall()

        scored: list[tuple[float, int, sqlite3.Row]] = []
        for row in rows:
            score = _fuzzy_score_row(q_tokens, row)
            if score > 0.0:
                scored.append((score, int(row["id"]), row))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        total = len(scored)
        page = [_row_to_record(item[2]) for item in scored[offset : offset + limit]]
        return page, total

    def list_recent(self, limit: int = 5, offset: int = 0) -> tuple[list[TorrentRecord], int]:
        """List most recently indexed torrents with pagination."""
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM torrents").fetchone()[0]
            rows = conn.execute(
                """
                SELECT * FROM torrents
                ORDER BY id DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [_row_to_record(row) for row in rows], int(total)

    def add_tags(self, torrent_id: int, new_tags: list[str]) -> TorrentRecord | None:
        """Append normalized tags to an existing torrent."""
        cleaned = {t.strip().lower() for t in new_tags if t.strip()}
        if not cleaned:
            return self.get_torrent(torrent_id)

        with self._connect() as conn:
            row = conn.execute("SELECT tags FROM torrents WHERE id = ?", (torrent_id,)).fetchone()
            if row is None:
                return None
            existing = {t for t in (row["tags"] or "").split(",") if t}
            merged = ",".join(sorted(existing | cleaned))
            conn.execute("UPDATE torrents SET tags = ? WHERE id = ?", (merged, torrent_id))
            updated = conn.execute("SELECT * FROM torrents WHERE id = ?", (torrent_id,)).fetchone()
        return _row_to_record(updated) if updated is not None else None

    def set_cover(
        self,
        torrent_id: int,
        *,
        cover_file_id: str | None = None,
        cover_path: str | None = None,
    ) -> TorrentRecord | None:
        """Attach or update a cover image for an existing torrent."""
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM torrents WHERE id = ?", (torrent_id,)).fetchone()
            if row is None:
                return None
            conn.execute(
                """
                UPDATE torrents
                SET cover_file_id = COALESCE(?, cover_file_id),
                    cover_path = COALESCE(?, cover_path)
                WHERE id = ?
                """,
                (cover_file_id, cover_path, torrent_id),
            )
            updated = conn.execute("SELECT * FROM torrents WHERE id = ?", (torrent_id,)).fetchone()
        return _row_to_record(updated) if updated is not None else None

    def delete_torrent(self, torrent_id: int) -> TorrentRecord | None:
        """Delete a torrent by ID and return the removed record, if it existed."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM torrents WHERE id = ?", (torrent_id,)).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM torrents WHERE id = ?", (torrent_id,))
        return _row_to_record(row)

    def get_stats(self) -> IndexStats:
        """Return aggregate statistics for the index."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_torrents,
                    COALESCE(SUM(total_size), 0) AS total_size_bytes,
                    COALESCE(SUM(file_count), 0) AS total_files,
                    SUM(CASE WHEN torrent_file_path IS NOT NULL OR telegram_file_id IS NOT NULL THEN 1 ELSE 0 END) AS with_torrent_file
                FROM torrents
                """
            ).fetchone()
        return IndexStats(
            total_torrents=int(row["total_torrents"]),
            total_size_bytes=int(row["total_size_bytes"]),
            total_files=int(row["total_files"]),
            with_torrent_file=int(row["with_torrent_file"] or 0),
        )

    def record_download(self, user_id: int, torrent_id: int, action: str = "torrent") -> None:
        """Record a user download/magnet action for recommendation history."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_downloads (user_id, torrent_id, action)
                VALUES (?, ?, ?)
                """,
                (user_id, torrent_id, action),
            )

    def get_user_download_history(self, user_id: int, limit: int = 50) -> list[TorrentRecord]:
        """Return unique torrents downloaded by a user, ordered from most recent to oldest."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.*
                FROM (
                    SELECT torrent_id, MAX(id) AS last_dl_id
                    FROM user_downloads
                    WHERE user_id = ?
                    GROUP BY torrent_id
                    ORDER BY last_dl_id DESC
                    LIMIT ?
                ) d
                JOIN torrents t ON t.id = d.torrent_id
                ORDER BY d.last_dl_id DESC
                """,
                (user_id, limit),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def get_all_torrents(self, limit: int = 2000) -> list[TorrentRecord]:
        """Return catalog torrents ordered by most recent."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM torrents ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def get_all_user_download_sets(self) -> dict[int, set[int]]:
        """Return mapping of user_id -> set of downloaded torrent_ids."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT user_id, torrent_id FROM user_downloads"
            ).fetchall()
        mapping: dict[int, set[int]] = {}
        for row in rows:
            uid = int(row["user_id"])
            tid = int(row["torrent_id"])
            mapping.setdefault(uid, set()).add(tid)
        return mapping

    def get_popular_torrents(
        self,
        *,
        exclude_ids: set[int] | None = None,
        limit: int = 10,
    ) -> list[tuple[TorrentRecord, int]]:
        """Return most downloaded torrents with their unique-user download counts."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.*, COUNT(DISTINCT d.user_id) AS dl_count
                FROM torrents t
                LEFT JOIN user_downloads d ON d.torrent_id = t.id
                GROUP BY t.id
                ORDER BY dl_count DESC, t.id DESC
                """
            ).fetchall()
        results: list[tuple[TorrentRecord, int]] = []
        excluded = exclude_ids or set()
        for row in rows:
            tid = int(row["id"])
            if tid in excluded:
                continue
            results.append((_row_to_record(row), int(row["dl_count"])))
            if len(results) >= limit:
                break
        return results
