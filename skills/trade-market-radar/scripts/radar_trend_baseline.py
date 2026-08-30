#!/usr/bin/env python3
"""Read one current-day trend report as a compact, read-only radar baseline."""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any


_SECTIONS = (
    ("market_judgment", "市场判断", 900),
    ("core_opportunities", "核心机会", 700),
    ("core_risks", "核心风险", 700),
    ("day_scenario", "本交易日推演", 900),
)


def _focus_mainlines(section: str, role: str) -> list[dict[str, str]]:
    """Extract compact, human-authored focus lines without building an ontology."""
    lines: list[dict[str, str]] = []
    blocks = re.split(r"(?=^###\s+)", section, flags=re.MULTILINE)
    for block in blocks:
        match = re.match(r"^###\s+(?:\d+[.、]\s*)?(.+?)\s*$", block, flags=re.MULTILINE)
        if not match:
            continue
        heading = match.group(1).strip()
        name = re.split(r"[｜|]", heading, maxsplit=1)[0].strip()
        if not name:
            continue
        text = re.sub(r"^###.*$", "", block, count=1, flags=re.MULTILINE).strip()[:500]
        lines.append({"name": name, "role": role, "context": text})
    # Older trend reports list confirmed/observed mainlines as bullets rather
    # than level-three headings.  Keep this compatibility bridge bounded so a
    # historical replay and a current report use the same focus mechanism.
    known = {item["name"] for item in lines}
    for match in re.finditer(r"^-\s+([^｜|\n]+?)\s*[｜|]\s*(.+)$", section, flags=re.MULTILINE):
        name = match.group(1).strip()
        if name and name not in known:
            lines.append({"name": name, "role": role, "context": match.group(2).strip()[:500]})
            known.add(name)
    return lines[:6]


def _section(markdown: str, heading: str, limit: int) -> str:
    pattern = rf"^## {re.escape(heading)}\s*$\n(.*?)(?=^## |\Z)"
    match = re.search(pattern, markdown, flags=re.MULTILINE | re.DOTALL)
    if not match:
        return ""
    value = re.sub(r"\n{3,}", "\n\n", match.group(1)).strip()
    return value[:limit].strip()


def baseline_path(vault_root: Path | str, decision_day: date) -> Path:
    week = f"W{decision_day.isocalendar().week:02d}"
    return (Path(vault_root) / "investment" / "trend" / decision_day.strftime("%Y-%m")
            / week / f"{decision_day.isoformat()}-盘前板块研判.md")


def load_trend_baseline(vault_root: Path | str | None, decision_day: date) -> dict[str, Any]:
    """Return a bounded baseline; absence or an unusable report never blocks radar."""
    if vault_root is None:
        return {"status": "UNAVAILABLE", "reason": "VAULT_ROOT_NOT_CONFIGURED"}
    path = baseline_path(vault_root, decision_day)
    if not path.exists():
        legacy = path.with_name(f"{decision_day.isoformat()}-板块扫描.md")
        if not legacy.exists():
            return {"status": "UNAVAILABLE", "reason": "REPORT_NOT_FOUND", "source_path": str(path)}
        path = legacy
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"status": "UNAVAILABLE", "reason": f"REPORT_UNREADABLE:{type(exc).__name__}", "source_path": str(path)}
    values = {key: _section(content, heading, limit) for key, heading, limit in _SECTIONS}
    # V4 reports use the section names above.  The older daily trend report is
    # still a valid baseline, with semantically equivalent section names.
    if not values["market_judgment"]:
        values["market_judgment"] = _section(content, "今日结论", 900)
        values["core_opportunities"] = _section(content, "重点机会", 700)
        values["core_risks"] = _section(content, "重点风险", 700)
        values["day_scenario"] = _section(content, "继续观察", 900)
    if not values["market_judgment"]:
        return {"status": "UNAVAILABLE", "reason": "MARKET_JUDGMENT_MISSING", "source_path": str(path)}
    focus_mainlines = (
        _focus_mainlines(values["core_opportunities"], "OPPORTUNITY")
        + _focus_mainlines(values["core_risks"], "RISK")
        + _focus_mainlines(values["day_scenario"], "OPPORTUNITY")
    )
    return {
        "status": "AVAILABLE",
        "decision_date": decision_day.isoformat(),
        "source_path": str(path),
        "source_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "market_judgment": values["market_judgment"],
        "core_opportunities": values["core_opportunities"],
        "core_risks": values["core_risks"],
        "day_scenario": values["day_scenario"],
        "focus_mainlines": focus_mainlines,
    }
