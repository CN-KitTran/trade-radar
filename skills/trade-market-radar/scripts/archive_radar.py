#!/usr/bin/env python3
"""Verify archive-first V2 data; retain the old /tmp copier behind --legacy-v1."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from radar_storage import IntegrityError, read_verified_bytes


RAW_RE = re.compile(r"^radar_(\d{4})\.json$")
COMPACT_RE = re.compile(r"^radar_compact_(\d{4})\.json$")
FORMAL_SUFFIXES = (".json", ".jsonl", ".json.gz")


def file_date(path: str) -> str | None:
    """Return V1 file ownership date, preferring meta.date over mtime."""
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        if isinstance(value, dict):
            day = (value.get("meta") or {}).get("date")
            if isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                return day
    except (OSError, ValueError):
        pass
    return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path)))


def verify_archive_day(day_dir: Path | str) -> dict[str, Any]:
    root = Path(day_dir).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"archive day does not exist: {root}")
    partials = sorted(
        str(path.relative_to(root)) for path in root.rglob("*.partial") if path.is_file()
    )
    verified = 0
    errors = []
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = str(path.relative_to(root))
        if relative.endswith((".sha256", ".partial", ".lock")):
            continue
        if not relative.endswith(FORMAL_SUFFIXES):
            continue
        try:
            read_verified_bytes(path)
            verified += 1
        except (OSError, IntegrityError) as exc:
            errors.append({"path": relative, "error": str(exc)})
    if errors:
        status = "CORRUPT"
    elif partials:
        status = "INCOMPLETE"
    elif verified:
        status = "VERIFIED"
    else:
        status = "EMPTY"
    return {
        "status": status,
        "day_dir": str(root),
        "verified_files": verified,
        "partial_files": partials,
        "integrity_errors": errors,
        "automatic_deletion": False,
    }


def copy_legacy_v1(day: str, src: Path | str, dest_root: Path | str) -> dict[str, Any]:
    source = Path(src).expanduser()
    dest = Path(dest_root).expanduser() / day[:7] / day
    raw_dir = dest / "raw"
    compact_dir = dest / "compact"
    raw_dir.mkdir(parents=True, exist_ok=True)
    compact_dir.mkdir(parents=True, exist_ok=True)
    names = sorted(path.name for path in source.iterdir())
    raw_n = compact_n = cache_n = 0
    frames = set()
    for name in names:
        raw_match = RAW_RE.match(name)
        compact_match = COMPACT_RE.match(name)
        source_path = source / name
        if raw_match and file_date(str(source_path)) == day:
            shutil.copy2(source_path, raw_dir / name)
            raw_n += 1
            frames.add(raw_match.group(1))
        elif compact_match and file_date(str(source_path)) == day:
            shutil.copy2(source_path, compact_dir / name)
            compact_n += 1
            frames.add(compact_match.group(1))
        elif name in (f"radar_5d_{day}.json", f"radar_windows_{day}.json"):
            shutil.copy2(source_path, dest / name)
            cache_n += 1
    return {
        "status": "LEGACY_V1_COPIED",
        "day_dir": str(dest),
        "raw_files": raw_n,
        "compact_files": compact_n,
        "background_files": cache_n,
        "frames": sorted(frames),
        "automatic_deletion": False,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Verify directly archived Radar V2 data; /tmp copy requires --legacy-v1"
    )
    parser.add_argument("date", help="YYYY-MM-DD")
    parser.add_argument("--dest-root", default=os.path.expanduser("~/Projects/radar-data"))
    parser.add_argument("--legacy-v1", action="store_true", help="explicitly copy old V1 /tmp files")
    parser.add_argument("--src", default="/tmp", help="V1 source, used only with --legacy-v1")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        parser.error(f"date must be YYYY-MM-DD: {args.date!r}")
    try:
        if args.legacy_v1:
            report = copy_legacy_v1(args.date, args.src, args.dest_root)
        else:
            day_dir = Path(args.dest_root).expanduser() / args.date[:7] / args.date
            report = verify_archive_day(day_dir)
    except (OSError, IntegrityError) as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    if report["status"] in {"CORRUPT", "INCOMPLETE", "EMPTY"}:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
