#!/usr/bin/env python3
"""Deterministic V2 HTML rendering from validated structured evaluations."""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any, Iterable


_TEMPERATURE = {"ATTACK": "进攻", "NEUTRAL": "中性", "DEFEND": "防守", "UNKNOWN": "未知"}
_CYCLE = {"START": "启动", "GROW": "发酵", "RUSH": "加速", "FADE": "分歧", "EBB": "退潮"}
_STRUCTURE = {"UP": "上行", "RANGE": "震荡", "DOWN": "下行", "UNKNOWN": "未知"}
_SENTIMENT = {"HOT": "拥挤", "NORMAL": "常态", "ICE": "冰点", "UNKNOWN": "未知"}
_CONFIDENCE = {"HIGH": "高", "MEDIUM": "中", "LOW": "低", "INVALID": "不可判"}
_TRADABILITY = {"TRADABLE": "可交易", "LIMITED": "受限", "NO_ENTRY": "无上车点", "UNKNOWN": "未知"}
_FLAT = {"WATCH": "观察", "PROBE": "条件试错", "PARTICIPATE": "条件参与", "AVOID": "回避", "UNKNOWN": "未知"}
_HOLDER = {"HOLD": "持有观察", "REDUCE": "减仓倾向", "EXIT": "退出倾向", "WATCH": "等待", "UNKNOWN": "未知"}
_ACTION = {
    "ENTRY_WATCH": "开仓观察", "ENTRY_READY": "开仓条件完备", "HOLD": "持有",
    "REDUCE": "减仓倾向", "EXIT": "退出倾向", "LOCKED_RISK": "T+1 锁定风险",
}
_MODE = {"low": "低频（3 分钟）", "high": "高频（30/60 秒）"}
_INTENT = {"ACCUMULATION": "吸筹／持续承接", "TESTING": "试盘", "MARKUP": "拉升／加速", "DISTRIBUTION": "派发／出货", "EXIT": "撤退／砸盘", "UNKNOWN": "无法判断"}
_INTENT_CHANGE = {"NEW": "新出现", "STRENGTHENING": "增强", "WEAKENING": "减弱", "REVERSAL": "反转", "INVALIDATED": "失效", "UNCHANGED": "无实质变化"}
_INTENT_STAGE = {"EARLY": "早期", "DEVELOPING": "发展", "ACCELERATING": "加速", "OVEREXTENDED": "过度延伸", "EXHAUSTED": "衰竭", "UNKNOWN": "未知"}
_REALIZATION = {"EARLY": "早期", "PARTIAL": "部分兑现", "FULL": "充分兑现", "UNKNOWN": "未知"}
_SECTOR_STATE = {"ENTERING": "资金进入", "EXPANDING": "资金扩散", "DIVERGING": "资金分化", "EXITING": "资金撤离", "UNKNOWN": "无法判断"}
_BASELINE = {"CONFIRMS": "符合盘前推演", "STRONGER_THAN_EXPECTED": "强于盘前预期", "WEAKER_THAN_EXPECTED": "弱于盘前预期", "DIVERGES": "与盘前推演背离", "INVALIDATES": "盘前推演失效", "NEW": "盘中新出现", "UNAVAILABLE": "未加载盘前基线"}
_BEHAVIOR = {"PULL_UP": "拉高", "HOLDING_HIGH": "维持高位", "ROTATION": "震荡换手", "DOWN_PRESS": "下压", "BREAKDOWN": "破位", "UNKNOWN": "未知"}
_ENV_RELATION = {"MARKET_FOLLOWING": "市场被动跟随", "SECTOR_CONFIRMED": "板块共振确认", "STOCK_SPECIFIC": "个股独立增强", "COUNTER_TREND_SUPPORT": "逆环境承接", "COUNTER_TREND_HOLDING_HIGH": "逆环境维持高位", "UNKNOWN": "环境关系不明"}
_ENTRY = {"BUY_NOW": "无持仓：当前可买", "WAIT_TRIGGER": "无持仓：等待买入触发", "NO_CHASE": "无持仓：不追涨", "AVOID": "无持仓：回避", "UNKNOWN_ACTION": "无持仓：无法判断"}
_HOLDER_V4 = {"HOLD": "持有者：继续持有", "HOLD_TIGHT": "持有者：收紧退出条件", "REDUCE": "持有者：减仓", "EXIT": "持有者：退出", "UNKNOWN_ACTION": "持有者：无法判断"}


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _health_block(health: dict[str, Any]) -> str:
    if health.get("status") == "VALID":
        optional = health.get("optional_missing") or []
        return f'<div class="quality">数据有效{(" · 可选缺失: " + _e("、".join(optional))) if optional else ""}</div>'
    missing = "、".join(health.get("missing_groups") or []) or "未说明"
    age = health.get("evidence_age_minutes")
    last = health.get("last_valid_at") or "无"
    return (
        f'<div class="quality quality-{_e(str(health.get("status", "UNKNOWN")).lower())}">'
        f'数据{_e(health.get("status", "UNKNOWN"))} · 缺失: {_e(missing)} · 最后有效: {_e(last)}'
        f'{(" · 证据年龄 " + _e(age) + " 分钟") if age is not None else ""}</div>'
    )


def _runtime_block(runtime_state: dict[str, Any] | None) -> str:
    if not runtime_state:
        return ""
    mode = runtime_state.get("frequency_mode", "unknown")
    sections = [
        '<section class="runtime-status"><h2>运行状态</h2><div class="runtime-grid">',
        f'<div class="runtime-card"><strong>频率模式</strong><span>{_e(_MODE.get(mode, mode))}</span></div>',
    ]
    budget = runtime_state.get("query_budget") or {}
    for pool, label in (("normal", "普通池"), ("dark_pool", "L2 暗盘池")):
        values = budget.get(pool) or {}
        level = str(values.get("warning_level", "UNKNOWN")).upper()
        css_level = level.lower() if level in {"OK", "WARN", "CRITICAL", "EXHAUSTED"} else "unknown"
        sections.append(
            f'<div class="runtime-card budget-{_e(css_level)}"><strong>{_e(label)}</strong>'
            f'<span>成功 {_e(values.get("successful_queries", 0))}</span>'
            f'<span>实际尝试 {_e(values.get("provider_attempts", 0))}</span>'
            f'<span>容量 {_e(values.get("estimated_capacity", 0))}</span>'
            f'<span>剩余 {_e(values.get("estimated_remaining", 0))}</span>'
            f'<span class="budget-level">{_e(level)}</span></div>'
        )
    background = runtime_state.get("background_cache") or {}
    if background:
        sections.append(
            '<div class="runtime-card"><strong>背景缓存</strong>'
            f'<span>覆盖 {_e(background.get("coverage_count", 0))}</span>'
            f'<span>尝试 {_e(background.get("attempt_count", 0))}</span>'
            f'<span>失败 {_e(background.get("failure_count", 0))}</span></div>'
        )
    coverage = runtime_state.get("evaluation_coverage") or {}
    if coverage:
        current = coverage.get("current") or {}
        metrics = coverage.get("metrics") or {}
        sections.append(
            '<div class="runtime-card"><strong>评估覆盖</strong>'
            f'<span>采集 {_e(coverage.get("captured_frames", 0))} 帧</span>'
            f'<span>已提交 {_e(coverage.get("committed_evaluations", 0))} 次</span>'
            f'<span>排队 {_e(metrics.get("enqueued", 0))} / 合并 {_e(metrics.get("coalesced", 0))}</span>'
            f'<span>{_e("待评估: " + str(current.get("latest_at")) if current else "无待评估任务")}</span></div>'
        )
    auction = runtime_state.get("auction_preview") or {}
    if auction:
        sections.append(
            '<div class="runtime-card"><strong>集合竞价预览</strong>'
            f'<span>{_e(auction.get("at"))}</span>'
            f'<span>候选 {_e(auction.get("leaders", 0))}</span>'
            f'<span>竞价涨停候选 {_e(auction.get("limit_candidates", 0))}</span>'
            '<span>仅预警，09:30 后确认</span></div>'
        )
    sections.append('</div></section>')
    return "".join(sections)


def _render_v3_entry(evaluation: dict[str, Any], health: dict[str, Any]) -> str:
    environment = evaluation.get("environment", {})
    temperature = environment.get("temperature", "UNKNOWN")
    sections = [
        f'<article class="radar-entry" data-frame-id="{_e(evaluation.get("frame_id"))}">',
        '<header class="entry-header">',
        f'<time>{_e(evaluation.get("frame_time", ""))}</time>',
        f'<span class="health health-{_e(evaluation.get("health_status", "UNKNOWN").lower())}">{_e(evaluation.get("health_status"))}</span>',
        f'<span class="temperature temp-{_e(str(temperature).lower())}">{_e(_TEMPERATURE.get(temperature, temperature))}</span>',
        f'<strong>{_e(environment.get("summary", ""))}</strong>',
        '</header>',
    ]
    if health.get("status") == "INVALID":
        sections.extend([_health_block(health), '</article>'])
        return "".join(sections)
    sections.append(f'<section class="baseline"><h2>盘前基线关系</h2><p>{_e(_BASELINE.get(environment.get("baseline_relation"), environment.get("baseline_relation")))}</p></section>')
    changes = evaluation.get("changes") or []
    if changes:
        sections.append('<section><h2>本轮重要变化</h2><ul>')
        sections.extend(f'<li>{_e(item.get("summary", ""))}</li>' for item in changes)
        sections.append('</ul></section>')
    sectors = evaluation.get("sector_states") or []
    if sectors:
        sections.append('<section><h2>板块资金状态</h2><div class="direction-list">')
        for sector in sectors:
            counter = sector.get("counter_evidence_note") or "、".join(sector.get("counter_evidence_refs") or [])
            sections.extend([
                '<div class="direction-row">',
                f'<h3>{_e(sector.get("display_name") or sector.get("sector_id"))}</h3>',
                f'<div class="axes"><span>{_e(_SECTOR_STATE.get(sector.get("funding_state"), sector.get("funding_state")))}</span><span>置信: {_e(_CONFIDENCE.get(sector.get("confidence"), sector.get("confidence")))}</span><span>{_e(_BASELINE.get(sector.get("baseline_relation"), sector.get("baseline_relation")))}</span></div>',
                f'<p>{_e(sector.get("summary", ""))}</p>',
                f'<p class="limitations">警惕: {_e(counter)}</p>',
                '</div>',
            ])
        sections.append('</div></section>')
    intents = evaluation.get("stock_intents") or []
    if intents:
        sections.append('<section><h2>个股主力意图</h2><div class="intent-list">')
        for item in intents:
            counter = item.get("counter_evidence_note") or "、".join(item.get("counter_evidence_refs") or [])
            sections.extend([
                '<div class="intent-row">',
                f'<h3>{_e(item.get("name", ""))} {_e(item.get("code", ""))}</h3>',
                '<div class="axes">',
                f'<span>{_e(_INTENT.get(item.get("intent"), item.get("intent")))}</span>',
                f'<span>{_e(_INTENT_CHANGE.get(item.get("change"), item.get("change")))}</span>',
                f'<span>阶段: {_e(_INTENT_STAGE.get(item.get("stage"), item.get("stage")))}</span>',
                f'<span>兑现: {_e(_REALIZATION.get(item.get("price_realization"), item.get("price_realization")))}</span>',
                f'<span>置信: {_e(_CONFIDENCE.get(item.get("confidence"), item.get("confidence")))}</span>',
                f'<span>{_e(_BEHAVIOR.get(item.get("price_behavior"), item.get("price_behavior", "")))}</span>' if item.get("price_behavior") else '',
                f'<span>{_e(_ENV_RELATION.get(item.get("environment_relation"), item.get("environment_relation", "")))}</span>' if item.get("environment_relation") else '',
                '</div>',
                f'<p>{_e(item.get("summary", ""))}</p>',
                f'<p class="stances">{_e(_ENTRY.get(item.get("entry_stance"), item.get("entry_stance", "")))}　{_e(_HOLDER_V4.get(item.get("holder_stance"), item.get("holder_stance", "")))}</p>' if item.get("entry_stance") else '',
                f'<p>主要假设: {_e((item.get("leading_hypothesis") or {}).get("summary", ""))}</p>' if item.get("leading_hypothesis") else '',
                f'<p>首次识别: {_e(item.get("first_detected_at", ""))}；后续观察: {_e(item.get("next_observation", ""))}</p>',
                f'<p class="limitations">警惕: {_e(counter)}；失效条件: {_e(item.get("invalidation", ""))}</p>',
                '</div>',
            ])
        sections.append('</div></section>')
    if not sectors and not intents and not changes:
        sections.append('<section><p class="empty">本轮无需要新增展示的实质变化</p></section>')
    sections.extend([_health_block(health), '</article>'])
    return "".join(sections)


def render_entry(
    evaluation: dict[str, Any],
    health: dict[str, Any],
    committed_decisions: Iterable[dict[str, Any]] | None = None,
) -> str:
    if evaluation.get("evaluation_schema_version") in {3, 4}:
        return _render_v3_entry(evaluation, health)
    environment = evaluation.get("environment", {})
    temperature = environment.get("temperature", "UNKNOWN")
    frame_time = evaluation.get("frame_time", "")
    sections = [
        f'<article class="radar-entry" data-frame-id="{_e(evaluation.get("frame_id"))}">',
        '<header class="entry-header">',
        f'<time>{_e(frame_time)}</time><span class="health health-{_e(evaluation.get("health_status", "UNKNOWN").lower())}">{_e(evaluation.get("health_status"))}</span>',
        f'<span class="temperature temp-{_e(str(temperature).lower())}">{_e(_TEMPERATURE.get(temperature, temperature))}</span>',
        f'<strong>{_e(environment.get("summary", ""))}</strong>',
        '</header>',
    ]
    if health.get("status") == "INVALID":
        sections.append(_health_block(health))
        sections.append('</article>')
        return "".join(sections)

    changes = evaluation.get("changes", [])
    if changes:
        sections.append('<section><h2>变盘发现</h2><ul>')
        sections.extend(f'<li>{_e(item.get("summary", item.get("event_id", "")))}</li>' for item in changes)
        sections.append('</ul></section>')
    sections.append('<section><h2>方向评估</h2>')
    if not evaluation.get("directions"):
        sections.append('<p class="empty">暂无需要重判的方向</p>')
    else:
        sections.append('<div class="direction-list">')
        for direction in evaluation["directions"]:
            limitations = "、".join(direction.get("limitations", []))
            sections.extend([
                '<div class="direction-row">',
                f'<h3>{_e(direction.get("display_name") or direction.get("direction_id"))}</h3>',
                '<div class="axes">',
                f'<span>周期: {_e(_CYCLE.get(direction.get("cycle_phase"), direction.get("cycle_phase")))}</span>',
                f'<span>结构: {_e(_STRUCTURE.get(direction.get("structure"), direction.get("structure")))}</span>',
                f'<span>情绪: {_e(_SENTIMENT.get(direction.get("sentiment"), direction.get("sentiment")))}</span>',
                f'<span>置信: {_e(_CONFIDENCE.get(direction.get("confidence"), direction.get("confidence")))}</span>',
                f'<span>可交易性: {_e(_TRADABILITY.get(direction.get("tradability"), direction.get("tradability")))}</span>',
                '</div>',
                f'<p>{_e(direction.get("summary", ""))}</p>',
                f'<p class="stances">空仓: {_e(_FLAT.get(direction.get("flat_stance"), direction.get("flat_stance")))} · 持有: {_e(_HOLDER.get(direction.get("holder_stance"), direction.get("holder_stance")))}</p>',
                f'<p class="limitations">限制: {_e(limitations)}</p>' if limitations else '',
                '</div>',
            ])
        sections.append('</div>')
    sections.append('</section>')

    decisions = list(committed_decisions or [])
    if decisions:
        sections.append('<section><h2>个股决策</h2><div class="decision-list">')
        for decision in decisions:
            sections.append(
                f'<div class="decision-row"><strong>{_e(decision.get("code"))} {_e(decision.get("name", ""))}</strong>'
                f'<span>{_e(_ACTION.get(decision.get("action"), decision.get("action")))}</span>'
                f'<p>{_e(decision.get("summary", ""))}</p></div>'
            )
        sections.append('</div></section>')
    review_signals = list(evaluation.get("review_signals", []))
    if review_signals:
        sections.append('<section><h2>无行动观察信号</h2><ul>')
        for signal in review_signals:
            deadline = signal.get("deadline")
            deadline_text = (
                f'{deadline.get("value", "")} {deadline.get("type", "")}'
                if isinstance(deadline, dict) else (deadline or "")
            )
            sections.append(
                f'<li>{_e(signal.get("direction_id"))}：{_e(signal.get("summary", ""))}'
                f'（截至 {_e(deadline_text)}）</li>'
            )
        sections.append('</ul></section>')
    sections.append(_health_block(health))
    sections.append('</article>')
    return "".join(sections)


def _page(title: str, entries: str, runtime_state: dict[str, Any] | None = None) -> str:
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(title)}</title><style>
:root{{--bg:#f5f6f8;--surface:#fff;--text:#202329;--muted:#68707c;--line:#d9dde4;--risk:#16835f;--op:#c83b36;--blue:#2267a8}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
main{{max-width:1080px;margin:0 auto;padding:18px}}h1{{font-size:20px;margin:0 0 14px}}h2{{font-size:14px;margin:0 0 8px}}h3{{font-size:14px;margin:0}}.radar-entry{{background:var(--surface);border:1px solid var(--line);border-radius:6px;margin-bottom:10px}}
.runtime-status{{background:var(--surface);border:1px solid var(--line);border-radius:6px;margin-bottom:10px}}.runtime-grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}}
.runtime-card{{display:flex;flex-wrap:wrap;gap:4px 8px;padding:8px;border:1px solid var(--line);border-radius:4px}}.runtime-card strong{{width:100%}}.budget-warn{{border-color:#c99622}}.budget-critical,.budget-exhausted{{border-color:#c83b36;color:#922}}.budget-level{{font-weight:700}}
.entry-header{{display:grid;grid-template-columns:auto auto auto 1fr;gap:8px;align-items:center;padding:10px 12px;border-bottom:1px solid var(--line)}}
.entry-header time,.quality,.limitations{{color:var(--muted)}}.health,.temperature,.axes span,.decision-row>span{{border:1px solid var(--line);border-radius:4px;padding:1px 6px}}
.temp-attack{{color:var(--op)}}.temp-defend{{color:var(--risk)}}section{{padding:10px 12px;border-bottom:1px solid var(--line)}}section:last-of-type{{border-bottom:0}}
.direction-row,.decision-row,.intent-row{{display:grid;grid-template-columns:160px 1fr;gap:4px 12px;padding:8px 0;border-top:1px solid #edf0f3}}.direction-row:first-child,.decision-row:first-child,.intent-row:first-child{{border-top:0}}
.direction-row p,.decision-row p,.intent-row p{{margin:0;grid-column:2}}.axes{{display:flex;gap:5px;flex-wrap:wrap}}.stances{{font-weight:600}}.quality{{padding:7px 12px;background:#f0f2f5}}.baseline p{{margin:0;font-weight:600}}
.quality-invalid{{color:#a22}}ul{{margin:0;padding-left:18px}}.empty{{margin:0;color:var(--muted)}}
@media(max-width:680px){{main{{padding:8px}}.runtime-grid{{grid-template-columns:1fr}}.entry-header{{grid-template-columns:auto auto auto}}.entry-header strong{{grid-column:1/-1}}.direction-row,.decision-row,.intent-row{{grid-template-columns:1fr}}.direction-row p,.decision-row p,.intent-row p{{grid-column:1}}}}
</style></head><body><main><h1>{_e(title)}</h1>{_runtime_block(runtime_state)}<!-- RADAR_V2_ENTRIES -->{entries}</main></body></html>'''


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    with partial.open("w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, path)


def rebuild_html(
    output: Path | str,
    evaluations: Iterable[
        tuple[dict[str, Any], dict[str, Any]]
        | tuple[dict[str, Any], dict[str, Any], Iterable[dict[str, Any]]]
    ],
    *,
    title: str,
    runtime_state: dict[str, Any] | None = None,
) -> Path:
    normalized = [
        (item[0], item[1], item[2] if len(item) == 3 else [])
        for item in evaluations
    ]
    ordered = sorted(
        normalized,
        key=lambda item: (item[0].get("frame_time", ""), item[0].get("evaluation_id", "")),
        reverse=True,
    )
    entries = "".join(
        render_entry(evaluation, health, committed_decisions)
        for evaluation, health, committed_decisions in ordered
    )
    path = Path(output)
    _atomic_write_text(path, _page(title, entries, runtime_state))
    return path
