"""Immutable snapshots on disk, and the rule that a bad fetch cannot destroy a good one.

A refresh writes into ``snapshots/_staging``, proves the result is usable, and
only then renames it into place and moves the ``CURRENT`` pointer. If anything
raises before that, the previous snapshot is still the one the site reads.

``snapshot_id`` identifies our fetch. It is not a claim that the upstream
release was atomic; ``upstream_lastupdated`` carries whatever the API said about
that, and nothing infers it.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PIPELINE_VERSION = "0.1.0"
RULESET_VERSION = "policy-2026-12-23"
METADATA_VERSION = "wdi-v2-source2"

REPO_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_ROOT = REPO_ROOT / "snapshots"
STAGING = SNAPSHOT_ROOT / "_staging"
CURRENT_POINTER = SNAPSHOT_ROOT / "CURRENT"

MODE_REAL = "real"
MODE_FIXTURE = "fixture"


@dataclass
class FileRecord:
    name: str
    urls: list[str]
    kind: str
    key: str
    rows: int
    sha256: str


@dataclass
class Manifest:
    snapshot_id: str
    mode: str
    source_id: str
    retrieved_utc: str
    upstream_lastupdated: str | None
    pipeline_version: str
    metadata_version: str
    ruleset_version: str
    period: list[int]
    files: list[FileRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["files"] = [asdict(f) if not isinstance(f, dict) else f for f in self.files]
        return payload


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_snapshot_id(mode: str, when: str | None = None) -> str:
    stamp = (when or utc_now_iso()).replace("-", "").replace(":", "").replace("Z", "")
    return f"{'wdi' if mode == MODE_REAL else 'fixture'}-{stamp}"


def digest(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def reset_staging() -> Path:
    if STAGING.exists():
        shutil.rmtree(STAGING)
    STAGING.mkdir(parents=True)
    return STAGING


def write_payload(directory: Path, name: str, payload: Any) -> str:
    path = directory / f"{name}.json"
    path.write_text(
        json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    return digest(payload)


def promote(staging: Path, snapshot_id: str) -> Path:
    """Rename staging into its final home and repoint CURRENT. Last step, always."""
    target = SNAPSHOT_ROOT / snapshot_id
    if target.exists():
        shutil.rmtree(target)
    staging.rename(target)
    CURRENT_POINTER.write_text(snapshot_id + "\n", encoding="utf-8")
    return target


def list_snapshots() -> list[str]:
    if not SNAPSHOT_ROOT.exists():
        return []
    names = [
        p.name
        for p in SNAPSHOT_ROOT.iterdir()
        if p.is_dir() and not p.name.startswith("_") and (p / "manifest.json").exists()
    ]
    return sorted(names)


def current_snapshot_id() -> str | None:
    if CURRENT_POINTER.exists():
        name = CURRENT_POINTER.read_text(encoding="utf-8").strip()
        if name and (SNAPSHOT_ROOT / name / "manifest.json").exists():
            return name
    available = list_snapshots()
    return available[-1] if available else None


def snapshot_dir(snapshot_id: str | None = None) -> Path | None:
    name = snapshot_id or current_snapshot_id()
    if not name:
        return None
    path = SNAPSHOT_ROOT / name
    return path if (path / "manifest.json").exists() else None


def load_manifest(snapshot_id: str | None = None) -> dict[str, Any] | None:
    path = snapshot_dir(snapshot_id)
    if path is None:
        return None
    return json.loads((path / "manifest.json").read_text(encoding="utf-8"))


def load_payload(snapshot_id: str | None, name: str) -> Any:
    path = snapshot_dir(snapshot_id)
    if path is None:
        raise FileNotFoundError("no snapshot available")
    return json.loads((path / f"{name}.json").read_text(encoding="utf-8"))


def revert_to(snapshot_id: str) -> str:
    """Point CURRENT at an older snapshot without deleting anything."""
    if snapshot_dir(snapshot_id) is None:
        raise FileNotFoundError(f"unknown snapshot: {snapshot_id}")
    CURRENT_POINTER.write_text(snapshot_id + "\n", encoding="utf-8")
    return snapshot_id


def age_days(manifest: dict[str, Any], now: datetime | None = None) -> float:
    retrieved = datetime.strptime(manifest["retrieved_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    return ((now or datetime.now(timezone.utc)) - retrieved).total_seconds() / 86400.0
