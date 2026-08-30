#!/usr/bin/env python3
"""Archive-first storage, stable IDs, and A-share session phases."""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import re
from datetime import date, datetime, time
from pathlib import Path
from typing import Any


DEFAULT_ARCHIVE_ROOT = Path.home() / "Projects" / "radar-data"
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


class IntegrityError(RuntimeError):
    pass


class ArchiveConflictError(RuntimeError):
    pass


def _parse_day(value: str | date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def archive_root(day: str | date | datetime, root: Path | str | None = None) -> Path:
    trading_day = _parse_day(day)
    base = Path(root).expanduser() if root is not None else DEFAULT_ARCHIVE_ROOT
    result = base / trading_day.strftime("%Y-%m") / trading_day.isoformat()
    result.mkdir(parents=True, exist_ok=True)
    return result


def canonical_json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_and_sync(path: Path, content: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _checksum_path(path: Path) -> Path:
    return path.with_name(path.name + ".sha256")


def _commit_bytes(path: Path, content: bytes, *, overwrite: bool) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not overwrite:
        raise ArchiveConflictError(f"formal archive already exists: {path}")

    partial = path.with_name(path.name + ".partial")
    checksum = _checksum_path(path)
    checksum_partial = checksum.with_name(checksum.name + ".partial")
    for work_file in (partial, checksum_partial):
        try:
            work_file.unlink()
        except FileNotFoundError:
            pass

    digest = hashlib.sha256(content).hexdigest()
    try:
        _write_and_sync(partial, content)
        _write_and_sync(checksum_partial, (digest + "\n").encode("ascii"))
        if path.exists() and not overwrite:
            raise ArchiveConflictError(f"formal archive already exists: {path}")
        os.replace(partial, path)
        os.replace(checksum_partial, checksum)
        _fsync_directory(path.parent)
    finally:
        for work_file in (partial, checksum_partial):
            try:
                work_file.unlink()
            except FileNotFoundError:
                pass
    return {"path": str(path), "sha256": digest, "bytes": len(content)}


def atomic_write_json(path: Path | str, value: Any, *, overwrite: bool = False) -> dict[str, Any]:
    return _commit_bytes(Path(path), canonical_json_bytes(value), overwrite=overwrite)


def atomic_write_bytes(path: Path | str, content: bytes, *, overwrite: bool = False) -> dict[str, Any]:
    return _commit_bytes(Path(path), content, overwrite=overwrite)


def atomic_write_gzip_json(path: Path | str, value: Any, *, overwrite: bool = False) -> dict[str, Any]:
    content = gzip.compress(canonical_json_bytes(value), compresslevel=6, mtime=0)
    return atomic_write_bytes(path, content, overwrite=overwrite)


def atomic_append_jsonl(path: Path | str, value: Any) -> dict[str, Any]:
    return atomic_append_jsonl_many(path, [value])


def atomic_append_jsonl_many(path: Path | str, values: list[Any]) -> dict[str, Any]:
    target = Path(path)
    records = list(values)
    if not records:
        return {"path": str(target), "records_appended": 0}
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        existing = target.read_bytes() if target.exists() else b""
        if existing and not existing.endswith(b"\n"):
            raise IntegrityError(f"JSONL archive has an incomplete last record: {target}")
        appended = b"".join(canonical_json_bytes(value) for value in records)
        result = _commit_bytes(target, existing + appended, overwrite=target.exists())
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        return result | {"records_appended": len(records)}


def read_verified_json(path: Path | str) -> Any:
    target = Path(path)
    content = read_verified_bytes(target)
    try:
        return json.loads(content)
    except json.JSONDecodeError as exc:
        raise IntegrityError(f"invalid JSON archive: {target}: {exc}") from exc


def read_verified_bytes(path: Path | str) -> bytes:
    target = Path(path)
    content = target.read_bytes()
    checksum_path = _checksum_path(target)
    if not checksum_path.exists():
        raise IntegrityError(f"checksum missing: {checksum_path}")
    expected = checksum_path.read_text(encoding="ascii").strip()
    actual = hashlib.sha256(content).hexdigest()
    if not expected or expected != actual:
        raise IntegrityError(f"checksum mismatch: {target}")
    return content


def read_verified_gzip_json(path: Path | str) -> Any:
    target = Path(path)
    try:
        return json.loads(gzip.decompress(read_verified_bytes(target)))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntegrityError(f"invalid gzip JSON archive: {target}: {exc}") from exc


def make_id(kind: str, observed_at: datetime, sequence: int, subject: str | None = None) -> str:
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    if sequence < 0 or sequence > 9999:
        raise ValueError("sequence must be between 0 and 9999")
    parts = [kind, observed_at.strftime("%Y%m%d"), observed_at.strftime("%H%M%S")]
    if subject:
        parts.append(subject)
    parts.append(f"{sequence:04d}")
    if any(not _SAFE_ID.fullmatch(part) for part in parts):
        raise ValueError("ID components may contain only letters, digits, dot, underscore, and hyphen")
    return "-".join(parts)


def market_phase(at: datetime) -> str:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("market phase requires a timezone-aware datetime")
    current = at.timetz().replace(tzinfo=None)
    boundaries = (
        (time(9, 15), "PRE_OPEN"),
        (time(9, 25), "CALL_AUCTION"),
        (time(9, 30), "AUCTION_FREEZE"),
        (time(10, 0), "OPEN_DISCOVERY"),
        (time(11, 0), "MORNING_CONFIRMATION"),
        (time(11, 30), "PRE_LUNCH"),
        (time(13, 0), "MIDDAY_BREAK"),
        (time(13, 30), "AFTERNOON_REOPEN"),
        (time(14, 30), "AFTERNOON_CONFIRMATION"),
        (time(14, 57), "PRE_CLOSE"),
        (time(15, 0), "CLOSE_CALL_AUCTION"),
        (time.max, "CLOSED"),
    )
    for until, phase in boundaries:
        if current < until:
            return phase
    return "CLOSED"
