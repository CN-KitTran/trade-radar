#!/usr/bin/env python3
"""Build complete, reproducible radar system-version fingerprints."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from radar_storage import atomic_write_json, read_verified_json


REQUIRED_COMPONENTS = (
    "skill_hash",
    "script_bundle_hash",
    "evaluation_schema_version",
    "model_id",
    "prompt_hash",
    "inference_config_hash",
    "gateway_version",
    "adapter_versions",
    "source_config_hash",
    "security_master_version",
    "membership_snapshot_version",
    "trading_calendar_version",
    "threshold_set_version",
    "signal_risk_policy_ref",
    "sentinel_match_version",
    "feature_flags_hash",
)

_BUNDLE_REFERENCES = (
    "SKILL.md",
    "references/main-intent-evaluation-v4.md",
    "references/runtime.md",
    "references/review.md",
    "references/replay.md",
)


def build_system_version(components: Mapping[str, Any], *, created_at: datetime) -> dict[str, Any]:
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware")
    missing = [name for name in REQUIRED_COMPONENTS if name not in components or components[name] in (None, "")]
    if missing:
        raise ValueError("missing system version components: " + ", ".join(missing))

    normalized = dict(components)
    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fingerprint = "sha256:" + hashlib.sha256(encoded).hexdigest()
    return {
        "system_version_id": f"radar-system-{created_at:%Y%m%d}-{fingerprint[7:19]}",
        "created_at": created_at.isoformat(),
        "fingerprint": fingerprint,
        "components": normalized,
    }


def freeze_system_bundle(
    day_dir: Path | str,
    system_version: Mapping[str, Any],
    *,
    skill_root: Path | str | None = None,
) -> Path:
    """Freeze exact executable text, not just hashes, for later reproduction."""
    root = Path(skill_root) if skill_root is not None else Path(__file__).resolve().parents[1]
    files = [root / relative for relative in _BUNDLE_REFERENCES]
    files.extend(sorted((root / "scripts").glob("*.py")))
    sources = {}
    for path in files:
        if not path.exists() or not path.is_file():
            continue
        content = path.read_text(encoding="utf-8")
        relative = str(path.relative_to(root))
        sources[relative] = {
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "content": content,
        }
    bundle = {
        "bundle_schema_version": 1,
        "system_version_id": system_version.get("system_version_id"),
        "system_version": dict(system_version),
        "source_files": sources,
    }
    target = Path(day_dir) / "system-version-bundles" / f"{system_version['system_version_id']}.json"
    if target.exists():
        if read_verified_json(target) != bundle:
            raise ValueError(
                "runtime implementation changed without a new system_version_id: "
                + str(system_version["system_version_id"])
            )
    else:
        atomic_write_json(target, bundle)
    return target


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build a complete immutable Radar V2 system version")
    parser.add_argument("--components-json", required=True)
    parser.add_argument("--created-at", required=True, help="timezone-aware ISO-8601 timestamp")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    components = json.loads(Path(args.components_json).read_text(encoding="utf-8"))
    version = build_system_version(components, created_at=datetime.fromisoformat(args.created_at))
    atomic_write_json(args.output, version)
    print(json.dumps({"status": "WRITTEN", "system_version_id": version["system_version_id"],
                      "output": args.output}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
