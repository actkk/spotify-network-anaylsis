from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from spotify_graph.config import PROJECT_ROOT
from spotify_graph.logging import get_logger
from spotify_graph.models.profile import Profile, Relationship, utcnow
from spotify_graph.storage.json_store import JsonGraphStore, StoreError, _private_dir

LOGGER = get_logger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    display_name TEXT,
    followers INTEGER,
    following INTEGER,
    profile_url TEXT,
    avatar_url TEXT,
    is_private INTEGER NOT NULL DEFAULT 0,
    last_seen_at TEXT,
    followers_fetch_attempted INTEGER NOT NULL DEFAULT 0,
    followers_fetched INTEGER NOT NULL DEFAULT 0,
    followers_oversized INTEGER NOT NULL DEFAULT 0,
    followers_collected INTEGER,
    following_fetched INTEGER NOT NULL DEFAULT 0,
    read_signed_in INTEGER NOT NULL DEFAULT 0
);
-- One row means "source follows target". The primary key makes a duplicate
-- link impossible and serves lookups by follower; the index serves lookups
-- by the person being followed.
CREATE TABLE IF NOT EXISTS edges (
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    discovered_at TEXT,
    PRIMARY KEY (source_id, target_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS edges_by_target ON edges (target_id, source_id);
-- Your own verdicts, which overrule the automatic bot guess:
-- is_bot 1 = "this is a bot", 0 = "this is a real person".
CREATE TABLE IF NOT EXISTS bot_marks (
    profile_id TEXT PRIMARY KEY,
    is_bot INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS profiles_by_name ON profiles (display_name COLLATE NOCASE);
"""

_COLUMNS = (
    "id", "display_name", "followers", "following", "profile_url", "avatar_url", "is_private",
    "last_seen_at", "followers_fetch_attempted", "followers_fetched", "followers_oversized",
    "followers_collected", "following_fetched", "read_signed_in",
)
_UPSERT_PROFILE = (
    f"INSERT INTO profiles ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))}) "
    "ON CONFLICT(id) DO UPDATE SET " + ", ".join(f"{c} = excluded.{c}" for c in _COLUMNS[1:])
)
_INSERT_EDGE = "INSERT OR IGNORE INTO edges (source_id, target_id, discovered_at) VALUES (?, ?, ?)"


def _profile_row(profile: Profile) -> tuple:
    data = profile.model_dump(mode="json")
    return tuple(int(v) if isinstance(v, bool) else v for v in (data[c] for c in _COLUMNS))


class SqliteGraphStore:
    """Profiles and follow links in one SQLite file, ``data/graph.db``.

    Saving writes only what changed, in one transaction, so a crawl of any
    size saves in milliseconds and a crash can never leave half a save
    behind. The file can also be queried directly with any SQLite tool.
    """

    def __init__(self, base_path: Optional[Path] = None, filename: str = "graph.db") -> None:
        self.base_path = Path(base_path) if base_path else PROJECT_ROOT / "data"
        _private_dir(self.base_path)
        self.path = self.base_path / filename
        self.archive_path = self.base_path / "archive"
        existed = self.path.exists()
        try:
            with closing(self._connect()) as db, db:
                db.executescript(SCHEMA)
        except sqlite3.DatabaseError as exc:
            raise StoreError(f"{self.path} is damaged ({exc}). Restore it from data/archive/ or move it aside.") from exc
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        if not existed:
            self._import_json()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA synchronous = NORMAL")
        return db

    def _import_json(self) -> None:
        """Carry over data written by earlier versions as JSON files."""
        legacy = JsonGraphStore(base_path=self.base_path)
        if not legacy._existing("profiles.json") and not legacy._existing("edges.json"):
            return
        profiles, edges = legacy.load_profiles(), legacy.load_edges()
        self.save_changes(profiles.values(), edges)
        LOGGER.info(
            "Moved %d people and %d follow links from the JSON files into %s. The JSON files are kept as a backup.",
            len(profiles), len(edges), self.path,
        )

    # ------------------------------------------------------------------

    def load_profiles(self) -> Dict[str, Profile]:
        try:
            with closing(self._connect()) as db:
                rows = db.execute(f"SELECT {', '.join(_COLUMNS)} FROM profiles").fetchall()
        except sqlite3.DatabaseError as exc:
            raise StoreError(f"Could not read {self.path}: {exc}") from exc
        profiles: Dict[str, Profile] = {}
        for row in rows:
            data = dict(zip(_COLUMNS, row))
            if data["last_seen_at"] is None:
                data.pop("last_seen_at")
            profiles[data["id"]] = Profile(**data)
        return profiles

    def load_edges(self) -> List[Relationship]:
        try:
            with closing(self._connect()) as db:
                rows = db.execute("SELECT source_id, target_id, discovered_at FROM edges").fetchall()
        except sqlite3.DatabaseError as exc:
            raise StoreError(f"Could not read {self.path}: {exc}") from exc
        return [
            Relationship(source_id=s, target_id=t, discovered_at=at or utcnow())
            for s, t, at in rows
        ]

    def save_changes(self, profiles: Iterable[Profile], edges: Iterable[Relationship]) -> None:
        """Write the given people and links; everything else is left as it is."""
        profile_rows = [_profile_row(p) for p in profiles]
        edge_rows = [
            (e.source_id, e.target_id, e.discovered_at.isoformat())
            for e in edges if e.source_id != e.target_id
        ]
        if not profile_rows and not edge_rows:
            return
        with closing(self._connect()) as db, db:  # one transaction: all or nothing
            db.executemany(_UPSERT_PROFILE, profile_rows)
            db.executemany(_INSERT_EDGE, edge_rows)

    def load_bot_marks(self) -> Dict[str, bool]:
        with closing(self._connect()) as db:
            return {pid: bool(flag) for pid, flag in db.execute("SELECT profile_id, is_bot FROM bot_marks")}

    def set_bot_mark(self, profile_id: str, is_bot: Optional[bool]) -> None:
        """Record a verdict by hand; ``None`` goes back to the automatic guess."""
        with closing(self._connect()) as db, db:
            if is_bot is None:
                db.execute("DELETE FROM bot_marks WHERE profile_id = ?", (profile_id,))
            else:
                db.execute(
                    "INSERT INTO bot_marks (profile_id, is_bot) VALUES (?, ?) "
                    "ON CONFLICT(profile_id) DO UPDATE SET is_bot = excluded.is_bot",
                    (profile_id, int(is_bot)),
                )

    def save(self, profiles: Dict[str, Profile], edges: List[Relationship]) -> None:
        self.save_changes(profiles.values(), edges)

    def archive_snapshot(self, timestamp: Optional[datetime] = None) -> Optional[Path]:
        if not self.path.exists():
            return None
        dest_dir = self.archive_path / (timestamp or utcnow()).strftime("%Y%m%d-%H%M%S")
        _private_dir(dest_dir)
        dest = dest_dir / self.path.name
        with closing(self._connect()) as source, closing(sqlite3.connect(dest)) as copy:
            source.backup(copy)
        dest.chmod(0o600)
        self._prune_archives()
        return dest

    def _prune_archives(self, keep: int = 5) -> None:
        """Each snapshot is a full copy, so only the newest few are kept."""
        snapshots = sorted(p for p in self.archive_path.iterdir() if (p / self.path.name).exists())
        for old in snapshots[:-keep]:
            (old / self.path.name).unlink(missing_ok=True)
            try:
                old.rmdir()
            except OSError:
                pass


__all__ = ["SqliteGraphStore"]
