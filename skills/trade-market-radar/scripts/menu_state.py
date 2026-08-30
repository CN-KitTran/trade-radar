#!/usr/bin/env python3
"""
催化问询菜单状态 — vault 外硬状态（问询是对话层机制，不进雷达 HTML）。

状态文件: ~/.claude/skills/trade-market-radar/state/ask_menu_<YYYY-MM-DD>.json
结构:
  {"date": "2026-08-19",
   "menu": [{"n": 1, "type": "catalyst", "target": "存储方向", "asked_at": "14:32"}],
   "answered": [{"key": "存储方向|catalyst", "answered_at": "14:35", "declined": false}]}

语义:
- menu 覆盖式重建（每帧 menu-set），answered 当日只增不减
- 编号解析与已答复去重全靠本文件——LLM 零历史查询，会话重启可恢复
- 目标名沿用上帧菜单（勿重起名）→ 已答集键 目标|类型 稳定
- 类型: catalyst 📰 催化查证 / leaders 🏆 龙头查证 / news 📰 消息查证
"""
import json
import os
from datetime import datetime

STATE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state")
VALID_TYPES = {"catalyst", "leaders", "news"}
TYPE_ICON = {"catalyst": "📰 催化查证", "leaders": "🏆 龙头查证", "news": "📰 消息查证"}


def state_path(date_str: str) -> str:
    return os.path.join(STATE_DIR, f"ask_menu_{date_str}.json")


def load(date_str: str) -> dict:
    try:
        with open(state_path(date_str), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"date": date_str, "menu": [], "answered": []}


def save(st: dict) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(state_path(st["date"]), "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)


def key_of(item: dict) -> str:
    return f"{item['target']}|{item['type']}"


def set_menu(date_str: str, items: list) -> dict:
    """覆盖式重建菜单。items: [{"type","target"}]，脚本编号 1..n 并盖 asked_at。"""
    menu = []
    for i, it in enumerate(items, 1):
        if it.get("type") not in VALID_TYPES:
            raise ValueError(f"条目类型非法: {it.get('type')!r}（合法: {sorted(VALID_TYPES)}）")
        menu.append({"n": i, "type": it["type"], "target": it["target"],
                     "asked_at": datetime.now().strftime("%H:%M")})
    st = load(date_str)
    st["menu"] = menu
    save(st)
    return st


def answer_item(date_str: str, n: int, declined: bool = False) -> dict:
    """移除菜单条目 #n 并记入已答集（其余条目重编号）。条目不存在 → ValueError。返回被移除条目。"""
    st = load(date_str)
    menu = st.get("menu") or []
    item = next((it for it in menu if it.get("n") == n), None)
    if item is None:
        raise ValueError(f"菜单条目 #{n} 不存在（当前菜单: {menu or '空'}）")
    st["menu"] = [it for it in menu if it.get("n") != n]
    for i, it in enumerate(st["menu"], 1):
        it["n"] = i
    st.setdefault("answered", []).append({
        "key": key_of(item), "answered_at": datetime.now().strftime("%H:%M"),
        "declined": bool(declined)})
    save(st)
    return item


def fmt_menu(st: dict) -> list:
    return [f"{it['n']}. {TYPE_ICON.get(it['type'], '?')} {it['target']}（{it.get('asked_at', '')} 提出）"
            for it in (st.get("menu") or [])]


def fmt_answered(st: dict) -> list:
    out = []
    for a in st.get("answered") or []:
        tag = " · 不查" if a.get("declined") else ""
        out.append(f"{a['key']}（{a.get('answered_at', '')}{tag}）")
    return out
