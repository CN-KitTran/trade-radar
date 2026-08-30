#!/usr/bin/env python3
"""雷达下一帧时刻计算——窗口规则的唯一执行版（LLM 不再手算调度表）。

用法:
  python3 radar_next.py <HHMM> [--mode low|high]

规则源：SKILL.md 窗口表 + 调度双模段（references/scheduling.md）。本脚本为唯一裁决点。
休市日（周末/节假日）判定由调用方负责——脚本无节假日日历，仅输出时刻。

输出:
  NEXT=<HHMM>   下一帧时刻（创建后台定时器）
  NEXT=NONE     当日收尾（≥14:55 不创建定时器，走收盘归档）
  附命中窗口说明行。
"""
import sys


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}{m % 60:02d}"


def next_frame(now: str, mode: str) -> tuple:
    """返回 (next_hhmm | None, 说明)。None = 当日收尾。"""
    if mode not in ("low", "high"):
        raise ValueError(f"mode 应为 low|high: {mode!r}")
    try:
        if len(now) != 4 or not now.isdigit():
            raise ValueError
        hh, mm = int(now[:2]), int(now[2:])
        if hh > 23 or mm > 59:
            raise ValueError
        m = hh * 60 + mm
    except ValueError:
        raise ValueError(f"时刻格式应为 HHMM: {now!r}")

    if m < 555:  # 09:15 前 → 锚点
        return "0915", "开盘前（<09:15）→ 09:15 竞价锚点"

    if mode == "low":
        # 竞价段：每分钟一帧至定盘
        if 555 <= m < 565:
            return _hhmm(m + 1), "竞价段（09:15-09:25）→ +1 分钟"
        if 565 <= m < 570:
            return "0931", "定盘后无成交（09:25-09:30）→ 09:31 开盘首帧"
        if 570 <= m < 585:
            return _hhmm(m + 3), "开盘密集段（09:30-09:45）→ +3 分钟"
        if 585 <= m < 690:
            nxt = m + 3
            if 690 <= nxt < 780:
                nxt = 780
            return _hhmm(nxt), "上午盘中（09:45-11:30）→ +3 分钟（落午休顺延 13:00）"
        if 690 <= m < 780:
            return "1300", "午休衔接（11:30-13:00）→ 13:00 基线帧"
        if 780 <= m < 895:
            nxt = m + 3
            if nxt > 895:
                return None, "下一帧越过 14:55 收尾边界 → 当日收尾"
            return _hhmm(nxt), "下午盘中（13:00-14:55）→ +3 分钟"
        return None, "≥14:55 → 当日收尾（不创建定时器，走收盘归档）"

    # high：交易时段每分钟一帧
    if 555 <= m < 565:
        return _hhmm(m + 1), "竞价段（09:15-09:25）→ +1 分钟"
    if 565 <= m < 570:
        return "0930", "冻结段跳过（09:25-09:30 数据不更新）→ 09:30 开盘瞬间帧"
    if 570 <= m < 585:
        return _hhmm(m + 1), "开盘密集段（09:30-09:45）→ +1 分钟"
    if 585 <= m < 690:
        nxt = m + 1
        if 690 <= nxt < 780:
            nxt = 780
        return _hhmm(nxt), "上午盘中（09:45-11:30）→ +1 分钟（落午休顺延 13:00）"
    if 690 <= m < 780:
        return "1300", "午休衔接（11:30-13:00）→ 13:00 基线帧"
    if 780 <= m < 895:
        nxt = m + 1
        if nxt > 895:
            return None, "下一帧越过 14:55 收尾边界 → 当日收尾"
        return _hhmm(nxt), "下午盘中（13:00-14:55）→ +1 分钟"
    return None, "≥14:55 → 当日收尾（不创建定时器，走收盘归档）"


def main():
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    now = sys.argv[1]
    mode = "low"
    if len(sys.argv) >= 4 and sys.argv[2] == "--mode":
        mode = sys.argv[3]
    elif len(sys.argv) >= 3:
        if sys.argv[2].startswith("--mode="):
            mode = sys.argv[2].split("=", 1)[1]
        elif sys.argv[2] in ("low", "high"):
            mode = sys.argv[2]
    try:
        nxt, desc = next_frame(now, mode)
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(1)
    print(f"mode={mode} now={now}")
    if nxt is None:
        print("NEXT=NONE")
    else:
        print(f"NEXT={nxt}")
    print(f"→ {desc}")


if __name__ == "__main__":
    main()
