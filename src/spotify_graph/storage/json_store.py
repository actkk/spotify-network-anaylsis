from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from spotify_graph.config import PROJECT_ROOT
from spotify_graph.ids import canonical_profile_id
from spotify_graph.logging import get_logger
from spotify_graph.models.profile import Profile, Relationship, utcnow

LOGGER = get_logger(__name__)

_FLAGS = (
    "followers_fetch_attempted", "followers_fetched", "followers_oversized", "is_private",
    "following_fetched", "read_signed_in",
)


class StoreError(RuntimeError):
    """Raised when stored data cannot be read. Nothing is overwritten."""


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:  # e.g. filesystems without POSIX permissions
        pass


def write_json_atomic(path: Path, payload: Any) -> None:
    """Write JSON so that a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, indent=1, ensure_ascii=False)
            fp.flush()
            os.fsync(fp.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _merge_profile_dicts(old: dict, new: dict) -> dict:
    """Merge two records of the same person without losing known values."""
    merged = dict(old)
    for key, value in new.items():
        if key in _FLAGS:
            merged[key] = bool(merged.get(key)) or bool(value)
        elif value is not None:
            merged[key] = value
    return merged


@dataclass
class JsonGraphStore:
    """One master copy of profiles and edges under ``data/master``."""

    base_path: Path = field(default_factory=lambda: PROJECT_ROOT / "data")
    master_subdir: str = "master"
    archive_subdir: str = "archive"

    def __post_init__(self) -> None:
        self.base_path = Path(self.base_path)
        _private_dir(self.base_path)
        self.master_path = self.base_path / self.master_subdir
        self.archive_path = self.base_path / self.archive_subdir

    @property
    def profiles_path(self) -> Path:
        return self.master_path / "profiles.json"

    @property
    def edges_path(self) -> Path:
        return self.master_path / "edges.json"

    # Older versions also wrote data/current/ and flat files in data/.
    def _existing(self, name: str) -> Path | None:
        for candidate in (self.master_path / name, self.base_path / "current" / name, self.base_path / name):
            if candidate.exists():
                return candidate
        return None

    def _read(self, name: str, default: Any) -> Any:
        path = self._existing(name)
        if path is None:
            return default
        try:
            with path.open("r", encoding="utf-8") as fp:
                payload = json.load(fp)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise StoreError(
                f"{path} is damaged ({exc}). Restore it from data/archive/ or move it aside, then retry."
            ) from exc
        if not isinstance(payload, type(default)):
            raise StoreError(f"{path} does not contain the expected JSON structure.")
        return payload

    def load_profiles(self) -> Dict[str, Profile]:
        payload = self._read("profiles.json", {})
        merged: Dict[str, dict] = {}
        for raw_id, data in payload.items():
            pid = canonical_profile_id(raw_id)
            if not pid or not isinstance(data, dict):
                continue
            data = {**data, "id": pid}
            merged[pid] = _merge_profile_dicts(merged[pid], data) if pid in merged else data
        if len(merged) != len(payload):
            LOGGER.info("Merged %d duplicate profile records on load", len(payload) - len(merged))
        return {pid: Profile(**data) for pid, data in merged.items()}

    def load_edges(self) -> List[Relationship]:
        payload = self._read("edges.json", [])
        unique: Dict[Tuple[str, str], Relationship] = {}
        for entry in payload:
            source = canonical_profile_id(entry.get("source_id"))
            target = canonical_profile_id(entry.get("target_id"))
            if not source or not target or source == target:
                continue
            key = (source, target)
            if key not in unique:
                unique[key] = Relationship(
                    source_id=source,
                    target_id=target,
                    discovered_at=entry.get("discovered_at") or utcnow(),
                )
        if len(unique) != len(payload):
            LOGGER.info("Dropped %d duplicate or invalid edges on load", len(payload) - len(unique))
        return list(unique.values())

    def save(self, profiles: Dict[str, Profile], edges: List[Relationship]) -> None:
        _private_dir(self.master_path)
        write_json_atomic(
            self.profiles_path,
            {pid: profile.model_dump(mode="json") for pid, profile in profiles.items()},
        )
        write_json_atomic(self.edges_path, [edge.model_dump(mode="json") for edge in edges])
        LOGGER.debug("Saved %d profiles and %d edges to %s", len(profiles), len(edges), self.master_path)

    def archive_snapshot(self, timestamp: datetime | None = None) -> Path | None:
        if not self.profiles_path.exists():
            return None
        stamp = (timestamp or utcnow()).strftime("%Y%m%d-%H%M%S")
        dest = self.archive_path / stamp
        _private_dir(dest)
        for path in (self.profiles_path, self.edges_path):
            if path.exists():
                shutil.copy2(path, dest / path.name)
        LOGGER.info("Archived data snapshot to %s", dest)
        return dest


__all__ = ["JsonGraphStore", "StoreError", "write_json_atomic"]
