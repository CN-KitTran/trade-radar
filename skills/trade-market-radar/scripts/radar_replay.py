#!/usr/bin/env python3
"""Historical replay manifests and lookahead guards."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from radar_storage import atomic_write_json, read_verified_json


REPLAY_MODES = {"FULL_CHAIN", "EVALUATION_ONLY"}
CLOCKS = {"JUDGMENT_ONLY", "END_TO_END"}
FORBIDDEN_INPUT_TYPES = {"OUTCOME_SENTINEL", "D1_SETTLEMENT", "OUTCOME_ATTRIBUTION", "FUTURE_NEWS"}


def _time(value: str | datetime) -> datetime:
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("replay timestamps must be timezone-aware")
    return result


def build_replay_manifest(day_dir: Path | str, mode: str, clock: str,
                          system_version: dict[str, Any], *, cutoff_at: datetime) -> dict[str, Any]:
    if mode not in REPLAY_MODES:
        raise ValueError(f"unknown replay mode: {mode}")
    if clock not in CLOCKS:
        raise ValueError(f"unknown replay clock: {clock}")
    if not system_version.get("system_version_id"):
        raise ValueError("system_version_id is required")
    return {
        "replay_schema_version": 2,
        "mode": mode,
        "clock": clock,
        "archive_root": str(Path(day_dir).resolve()),
        "cutoff_at": _time(cutoff_at).isoformat(),
        "system_version_id": system_version["system_version_id"],
        "allowed_input_types": ["RAW_FRAME", "COMPACT_FRAME", "EVENT", "EVALUATION_PACKET", "PORTFOLIO_SNAPSHOT"],
        "forbidden_input_types": sorted(FORBIDDEN_INPUT_TYPES),
        "lookahead_policy": "effective-at-cutoff-v1",
    }


def assert_no_lookahead(manifest: dict[str, Any], artifact: dict[str, Any]) -> None:
    artifact_type = artifact.get("artifact_type")
    if artifact_type in set(manifest.get("forbidden_input_types", [])):
        raise ValueError(f"forbidden replay artifact type: {artifact_type}")
    if artifact_type not in set(manifest.get("allowed_input_types", [])):
        raise ValueError(f"forbidden or unknown replay artifact type: {artifact_type}")
    cutoff = _time(manifest["cutoff_at"])
    observed = artifact.get("observed_at") or artifact.get("generated_at") or artifact.get("effective_at")
    if not observed or _time(observed) > cutoff:
        raise ValueError(f"lookahead artifact after cutoff: {artifact.get('artifact_id')}")


def compare_versions(current: dict[str, Any], candidate: dict[str, Any], clock: str) -> dict[str, Any]:
    if clock not in CLOCKS:
        raise ValueError(f"unknown replay clock: {clock}")
    if clock == "JUDGMENT_ONLY" and current.get("source_packet_hash") != candidate.get("source_packet_hash"):
        raise ValueError("JUDGMENT_ONLY comparison requires the same frozen packet")
    return {
        "clock": clock,
        "current_system_version_id": current.get("system_version_id"),
        "candidate_system_version_id": candidate.get("system_version_id"),
        "source_packet_hash": current.get("source_packet_hash") if clock == "JUDGMENT_ONLY" else None,
        "action_changed": current.get("action") != candidate.get("action"),
        "current_action": current.get("action"),
        "candidate_action": candidate.get("action"),
        "latency_delta_ms": candidate.get("latency_ms", 0) - current.get("latency_ms", 0),
    }


def _load_json(path: str) -> Any:
    target = Path(path)
    if target.with_name(target.name + ".sha256").exists():
        return read_verified_json(target)
    return json.loads(target.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Radar V2 replay manifests and lookahead guards")
    sub = parser.add_subparsers(dest="command", required=True)
    manifest = sub.add_parser("manifest", help="create a replay manifest")
    manifest.add_argument("--day-dir", required=True)
    manifest.add_argument("--mode", choices=sorted(REPLAY_MODES), required=True)
    manifest.add_argument("--clock", choices=sorted(CLOCKS), required=True)
    manifest.add_argument("--system-version-json", required=True)
    manifest.add_argument("--cutoff-at", required=True)
    manifest.add_argument("--output", required=True)
    guard = sub.add_parser("guard", help="reject one artifact if it leaks future data")
    guard.add_argument("--manifest-json", required=True)
    guard.add_argument("--artifact-json", required=True)
    compare = sub.add_parser("compare", help="compare current and candidate outputs")
    compare.add_argument("--current-json", required=True)
    compare.add_argument("--candidate-json", required=True)
    compare.add_argument("--clock", choices=sorted(CLOCKS), required=True)
    compare.add_argument("--output", required=True)
    args = parser.parse_args(argv)

    if args.command == "manifest":
        result = build_replay_manifest(
            args.day_dir, args.mode, args.clock, _load_json(args.system_version_json),
            cutoff_at=datetime.fromisoformat(args.cutoff_at),
        )
        atomic_write_json(args.output, result)
        print(json.dumps({"status": "WRITTEN", "output": args.output}, ensure_ascii=False, sort_keys=True))
    elif args.command == "guard":
        assert_no_lookahead(_load_json(args.manifest_json), _load_json(args.artifact_json))
        print(json.dumps({"status": "NO_LOOKAHEAD"}, ensure_ascii=False, sort_keys=True))
    else:
        result = compare_versions(
            _load_json(args.current_json), _load_json(args.candidate_json), args.clock
        )
        atomic_write_json(args.output, result)
        print(json.dumps({"status": "WRITTEN", "output": args.output}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
