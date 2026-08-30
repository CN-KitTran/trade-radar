#!/usr/bin/env python3
"""
雷达状态读取 — 当日跨帧硬状态 + 上轮 entry 全文 + 催化问询菜单（vault 外）。

用法:
  python3 radar_state.py get [--date YYYY-MM-DD] [--html <path>] [--full]
  python3 radar_state.py menu-set [--date YYYY-MM-DD] --items "存储方向|catalyst,存储方向|leaders"
  python3 radar_state.py menu-answer [--date YYYY-MM-DD] --n 1 [--declined]

默认从当前工作目录（vault root）按日期推导 HTML 路径:
  investment/radar/YYYY-MM/Wxx/YYYY-MM-DD-radar.html

get 输出（默认摘要模式，评估层消费口径）:
  - 📊 事实轨迹摘要行（主线成分/峰值/当前值/增量/宽度——与 append 后打印口径一致）
  - 更新时刻 + 板块斜率榜（近帧增量 · 同向连帧，流入/流出加速双侧 TOP3）
  - 催化问询菜单 + 已答集（vault 外状态文件，与 HTML 存在与否无关）
  - 上轮 entry 摘要（signal 环境评估行 + 机会/风险/下轮验证段——上轮评估/条件句的恢复通道；
    答复段 entry-answer 跳过，不干扰评估恢复）
  --full 调试模式 → 全量 radar-state JSON（含 sector_track 原始轨迹，评估不需要，不上送）
  当日 HTML 不存在 → 打印「当日首轮扫描」并正常退出（exit 0）。

menu-set: 覆盖式重建催化问询菜单（条目 目标|类型，类型: catalyst/leaders/news）
menu-answer: 移除条目 #n 并记入已答集（--declined = 用户不查；答复段追加路径在 radar_append --kind answer）
"""

import argparse, json, os, re, sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import menu_state
from render_radar import load_state, state_summary_line


def default_html_path(date_str: str) -> str:
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    week = f"W{dt.isocalendar().week:02d}"
    return f"investment/radar/{date_str[:7]}/{week}/{date_str}-radar.html"


def extract_first_entry(html: str):
    """提取 scan-list 下第一段评估 entry（跳过 entry-answer 答复段——评估恢复通道只认评估帧）。

    div 深度计数配对（非贪婪正则会提前截断）；答复段是催化问询的答复，不含
    上轮评估/条件句，混入会污染「上轮 entry 摘要」恢复通道。
    """
    m = re.search(r'<div id="scan-list">', html)
    if not m:
        return None
    pos = m.end()
    while True:
        mo = re.search(r'<div class="entry[^"]*">', html[pos:])
        if not mo:
            return None
        start = pos + mo.start()
        cls = mo.group(0)
        i, depth = start, 0
        closed = False
        while i < len(html):
            if html.startswith('<div', i):
                depth += 1
                i += 4
            elif html.startswith('</div>', i):
                depth -= 1
                i += 6
                if depth == 0:
                    closed = True
                    if 'entry-answer' not in cls:
                        return html[start:i]
                    pos = i  # 答复段 → 继续找下一段
                    break
            else:
                i += 1
        if not closed:
            return None


def compress_entry(entry: str) -> str:
    """上轮 entry 压缩：signal 行（环境评估）+ body 除 ⚠️ 外的全部段落（机会/风险/下轮验证）。
    ⚠️ 段不上送——本帧数据重扫、轨迹由 radar-state 承载。"""
    out = []
    m = re.search(
        r'<div class="entry-time">(.*?)</div>\s*<div class="entry-signal">(.*?)</div>',
        entry, re.DOTALL,
    )
    if m:
        out.append(f'<div class="entry-time">{m.group(1).strip()}</div>')
        out.append(f'<div class="entry-signal">{m.group(2).strip()}</div>')
    for p in re.findall(r'<p>.*?</p>', entry, re.DOTALL):
        if 'sec-label sl-warn' not in p:
            out.append(p)
    return '\n'.join(out)


def _fmt_num(v):
    return "—" if v is None else f"{v:.1f}"


def _t_min(t):
    """HH:MM → 分钟；解析失败返回 None。"""
    try:
        h, m = t.split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def slope_board(state):
    """板块斜率榜：从 sector_track 算每板块最近两帧增量 + 同向连续帧数。
    双侧各 TOP3：流入加速（正增量）+ 流出加速（负增量）——风险侧同样提前发现。
    只显示本帧仍在榜的板块（hist 末帧 t == updated_at，掉出榜的陈旧轨迹不显示）。
    隔午/长间隔（>25 分钟）断链：非相邻帧变化不构成斜率（午后首帧从零积累）。
    全零增量不占榜。"""
    track = state.get("sector_track") or {}
    cur_t = state.get("updated_at")
    pos, neg = [], []
    for name, hist in track.items():
        if len(hist) < 2 or cur_t is None or hist[-1].get("t") != cur_t:
            continue  # 本帧不在榜 → 不参与斜率榜（去向由榜单变化判断）
        t1, t2 = _t_min(hist[-1].get("t") or ""), _t_min(hist[-2].get("t") or "")
        if t1 is None or t2 is None or t1 - t2 > 25:
            continue
        last, prev = hist[-1], hist[-2]
        d_dayu = d_chg = None
        if last.get("dayu") is not None and prev.get("dayu") is not None:
            d_dayu = last["dayu"] - prev["dayu"]
        if last.get("chg") is not None and prev.get("chg") is not None:
            d_chg = last["chg"] - prev["chg"]
        if d_dayu is None and d_chg is None:
            continue
        if d_dayu == 0 and (d_chg is None or d_chg == 0):
            continue  # 两维均零增量 → 无加速/减速信息，不占榜
        # 同向连续帧数：以最近增量方向为准（dayu 优先，缺失用 chg）
        seq = [h.get("dayu") for h in hist]
        if all(v is None for v in seq):
            seq = [h.get("chg") for h in hist]
        inc = 1
        if seq[-1] is not None and len(seq) >= 2 and seq[-2] is not None:
            ref = seq[-1] - seq[-2]
            for i in range(len(seq) - 1, 0, -1):
                a, b = seq[i], seq[i - 1]
                if a is None or b is None or a == b or (a - b) * ref <= 0:
                    break
                inc += 1
        start = hist[-inc]
        # 方向判定：dayu 增量优先；dayu 持平(0)时用 chg 增量定方向（避免 0.0 误归负向侧）
        lead = d_dayu if (d_dayu is not None and d_dayu != 0) else d_chg
        row = {"name": name, "d_dayu": d_dayu, "d_chg": d_chg, "inc": inc,
               "start": start, "last": last}
        (pos if lead is not None and lead > 0 else neg).append(row)

    def sig(r):
        """排序/趋势签名：非零增量优先，零增量退化到另一维。"""
        if r["d_dayu"] not in (None, 0):
            return r["d_dayu"]
        return r["d_chg"] if r["d_chg"] is not None else 0

    # 正向：增量降序（流入最猛在前，同值连帧多者前）；负向：增量升序（流出最猛在前）
    pos.sort(key=lambda r: (sig(r), r["inc"]), reverse=True)
    neg.sort(key=lambda r: (sig(r), -r["inc"]))

    def fmt(r):
        trend = "增" if (sig(r) >= 0) else "跌"
        parts = [f"{r['name']}"]
        if r["d_dayu"] is not None:
            parts.append(f"dayu {r['d_dayu']:+.1f}亿/帧 · {r['inc']}连{trend}（{_fmt_num(r['start'].get('dayu'))}→{_fmt_num(r['last'].get('dayu'))}）")
        if r["d_chg"] is not None:
            parts.append(f"chg {r['d_chg']:+.1f}pp")
        return " ".join(parts)

    lines = []
    if pos:
        lines.append("流入加速: " + " ｜ ".join(fmt(r) for r in pos[:3]))
    if neg:
        lines.append("流出加速: " + " ｜ ".join(fmt(r) for r in neg[:3]))
    return lines


def dark_slope_board(state):
    """暗盘斜率榜：从 dark_track 算每只股票最近两帧暗盘增量 + 同向连续帧数。
    双侧各 TOP3：吸筹加速（正增量）+ 派发加速（负增量）——L2 独有字段，
    日盘大单之外的独立资金斜率，先于肉眼比对榜单的发现信号。
    只显示本帧仍在暗盘榜的股票（hist 末帧 t == updated_at，掉出榜的陈旧轨迹不显示）。
    断链/全零规则同板块斜率榜。"""
    track = state.get("dark_track") or {}
    cur_t = state.get("updated_at")
    pos, neg = [], []
    for name, hist in track.items():
        if len(hist) < 2 or cur_t is None or hist[-1].get("t") != cur_t:
            continue  # 本帧不在暗盘榜 → 不参与斜率（去向由榜单变化判断）
        t1, t2 = _t_min(hist[-1].get("t") or ""), _t_min(hist[-2].get("t") or "")
        if t1 is None or t2 is None or t1 - t2 > 25:
            continue
        last, prev = hist[-1], hist[-2]
        if last.get("dark") is None or prev.get("dark") is None:
            continue
        d = last["dark"] - prev["dark"]
        if d == 0:
            continue  # 零增量 → 无加速/减弱信息，不占榜
        # 同向连续帧数：以最近增量方向为准
        seq = [h.get("dark") for h in hist]
        inc = 1
        if seq[-1] is not None and len(seq) >= 2 and seq[-2] is not None:
            ref = seq[-1] - seq[-2]
            for i in range(len(seq) - 1, 0, -1):
                a, b = seq[i], seq[i - 1]
                if a is None or b is None or a == b or (a - b) * ref <= 0:
                    break
                inc += 1
        start = hist[-inc]
        row = {"name": name, "d": d, "inc": inc, "start": start, "last": last}
        (pos if d > 0 else neg).append(row)

    pos.sort(key=lambda r: (r["d"], r["inc"]), reverse=True)
    neg.sort(key=lambda r: (r["d"], -r["inc"]))

    def fmt(r):
        trend = "增" if r["d"] >= 0 else "减"
        return (f"{r['name']} {r['d']:+.1f}亿/帧 · {r['inc']}连{trend}"
                f"（{_fmt_num(r['start'].get('dark'))}→{_fmt_num(r['last'].get('dark'))}）")

    lines = []
    if pos:
        lines.append("吸筹加速: " + " ｜ ".join(fmt(r) for r in pos[:3]))
    if neg:
        lines.append("派发加速: " + " ｜ ".join(fmt(r) for r in neg[:3]))
    return lines


def lu_slope_board(state):
    """涨停群斜率榜：从 lu_track 算各板块最近两帧涨停家数增量 + 同向连续帧数。
    双侧各 TOP3：涨停群扩张（正增量）+ 收缩（负增量）——涨停生态变盘的先于榜单信号
    （发酵/退潮前兆；涨停群封死/消散的硬轨迹，不依赖 LLM 跨帧记忆）。
    只显示本帧仍有涨停归因的板块（涨停群消散 = 掉出榜）；断链/零增量规则同板块斜率榜。"""
    track = state.get("lu_track") or {}
    cur_t = state.get("updated_at")
    pos, neg = [], []
    for name, hist in track.items():
        if len(hist) < 2 or cur_t is None or hist[-1].get("t") != cur_t:
            continue
        t1, t2 = _t_min(hist[-1].get("t") or ""), _t_min(hist[-2].get("t") or "")
        if t1 is None or t2 is None or t1 - t2 > 25:
            continue
        last, prev = hist[-1], hist[-2]
        d = int(last.get("lu") or 0) - int(prev.get("lu") or 0)
        if d == 0:
            continue  # 家数持平 → 无扩张/收缩信息，不占榜
        seq = [h.get("lu") for h in hist]
        inc = 1
        if seq[-1] is not None and len(seq) >= 2 and seq[-2] is not None:
            ref = seq[-1] - seq[-2]
            for i in range(len(seq) - 1, 0, -1):
                a, b = seq[i], seq[i - 1]
                if a is None or b is None or a == b or (a - b) * ref <= 0:
                    break
                inc += 1
        start = hist[-inc]
        row = {"name": name, "d": d, "inc": inc, "start": start, "last": last}
        (pos if d > 0 else neg).append(row)

    pos.sort(key=lambda r: (r["d"], r["inc"]), reverse=True)
    neg.sort(key=lambda r: (r["d"], -r["inc"]))

    def fmt(r):
        trend = "增" if r["d"] >= 0 else "减"
        return (f"{r['name']} 涨停 {r['d']:+d}家/帧 · {r['inc']}连{trend}"
                f"（{int(r['start'].get('lu') or 0)}→{int(r['last'].get('lu') or 0)}）")

    lines = []
    if pos:
        lines.append("涨停群扩张: " + " ｜ ".join(fmt(r) for r in pos[:3]))
    if neg:
        lines.append("涨停群收缩: " + " ｜ ".join(fmt(r) for r in neg[:3]))
    return lines


def flow_slope_board(state):
    """个股大单斜率榜：flow_track 最近两帧增量 + 同向连帧。双侧各 TOP3：流入加速/流出加速。
    只显示本帧仍在 flow 榜的股票；断链/零增量规则同板块斜率榜。"""
    track = state.get("flow_track") or {}
    cur_t = state.get("updated_at")
    pos, neg = [], []
    for name, hist in track.items():
        if len(hist) < 2 or cur_t is None or hist[-1].get("t") != cur_t:
            continue
        t1, t2 = _t_min(hist[-1].get("t") or ""), _t_min(hist[-2].get("t") or "")
        if t1 is None or t2 is None or t1 - t2 > 25:
            continue
        last, prev = hist[-1], hist[-2]
        if last.get("dayu") is None or prev.get("dayu") is None:
            continue
        d = last["dayu"] - prev["dayu"]
        if d == 0:
            continue
        seq = [h.get("dayu") for h in hist]
        inc = 1
        if len(seq) >= 2 and seq[-1] is not None and seq[-2] is not None:
            ref = seq[-1] - seq[-2]
            for i in range(len(seq) - 1, 0, -1):
                a, b = seq[i], seq[i - 1]
                if a is None or b is None or a == b or (a - b) * ref <= 0:
                    break
                inc += 1
        start = hist[-inc]
        row = {"name": name, "d": d, "inc": inc, "start": start, "last": last}
        (pos if d > 0 else neg).append(row)

    pos.sort(key=lambda r: (r["d"], r["inc"]), reverse=True)
    neg.sort(key=lambda r: (r["d"], -r["inc"]))

    def fmt(r):
        trend = "增" if r["d"] >= 0 else "减"
        return (f"{r['name']} dayu {r['d']:+.1f}亿/帧 · {r['inc']}连{trend}"
                f"（{_fmt_num(r['start'].get('dayu'))}→{_fmt_num(r['last'].get('dayu'))}）")

    lines = []
    if pos:
        lines.append("流入加速: " + " ｜ ".join(fmt(r) for r in pos[:3]))
    if neg:
        lines.append("流出加速: " + " ｜ ".join(fmt(r) for r in neg[:3]))
    return lines


def seal_slope_board(state):
    """封单斜率榜：seal_track 封单额最近两帧增量 + 同向连帧。双侧各 TOP3：封单增强/封单衰减。
    只显示本帧仍在封单 TOP5 的股票；断链/零增量规则同板块斜率榜。"""
    track = state.get("seal_track") or {}
    cur_t = state.get("updated_at")
    pos, neg = [], []
    for name, hist in track.items():
        if len(hist) < 2 or cur_t is None or hist[-1].get("t") != cur_t:
            continue
        t1, t2 = _t_min(hist[-1].get("t") or ""), _t_min(hist[-2].get("t") or "")
        if t1 is None or t2 is None or t1 - t2 > 25:
            continue
        last, prev = hist[-1], hist[-2]
        if last.get("seal") is None or prev.get("seal") is None:
            continue
        d = last["seal"] - prev["seal"]
        if d == 0:
            continue
        seq = [h.get("seal") for h in hist]
        inc = 1
        if len(seq) >= 2 and seq[-1] is not None and seq[-2] is not None:
            ref = seq[-1] - seq[-2]
            for i in range(len(seq) - 1, 0, -1):
                a, b = seq[i], seq[i - 1]
                if a is None or b is None or a == b or (a - b) * ref <= 0:
                    break
                inc += 1
        start = hist[-inc]
        row = {"name": name, "d": d, "inc": inc, "start": start, "last": last}
        (pos if d > 0 else neg).append(row)

    pos.sort(key=lambda r: (r["d"], r["inc"]), reverse=True)
    neg.sort(key=lambda r: (r["d"], -r["inc"]))

    def fmt(r):
        trend = "增" if r["d"] >= 0 else "减"
        return (f"{r['name']} 封单 {r['d']:+.2f}亿/帧 · {r['inc']}连{trend}"
                f"（{_fmt_num(r['start'].get('seal'))}→{_fmt_num(r['last'].get('seal'))}）")

    lines = []
    if pos:
        lines.append("封单增强: " + " ｜ ".join(fmt(r) for r in pos[:3]))
    if neg:
        lines.append("封单衰减: " + " ｜ ".join(fmt(r) for r in neg[:3]))
    return lines


def signal_board(state, compact):
    """信号板：进出榜事件（state 快照 vs 当前帧 compact）现算，零帧滞后。
    事件判定用名单快照 + flow_track 轨迹交叉验证，裁决（真/噪/待确认）归 LLM。
    返回候选信号行列表。"""
    if not state or not compact:
        return []
    snap = state.get("flow_snapshot") or {}
    fl = compact.get("flow") or {}
    cur_in = {s.get("name"): s.get("dayu") for s in fl.get("in") or [] if s.get("name")}
    cur_out = {s.get("name"): s.get("dayu") for s in fl.get("out") or [] if s.get("name")}
    prev_in = set(snap.get("in") or [])
    prev_out = set(snap.get("out") or [])
    if not snap.get("t") or (not prev_in and not prev_out):
        return ["（首帧基线：无进出榜快照，不产出事件）"]
    # 断链基线：快照与本帧间隔 >25 分钟（午休/断帧）→ 进出榜事件无意义
    snap_t = _t_min(snap.get("t") or "")
    ga = (compact.get("meta") or {}).get("generated_at") or ""
    cur_t = _t_min(ga[11:16]) if len(ga) >= 16 else None
    if snap_t is None or cur_t is None or cur_t < snap_t or cur_t - snap_t > 25:
        return ["（快照断链 >25 分钟：本帧为基线帧，无进出榜事件）"]
    ftrack = state.get("flow_track") or {}

    def traj(name):
        hist = ftrack.get(name) or []
        vals = [h.get("dayu") for h in hist if h.get("dayu") is not None]
        if len(vals) >= 2:
            return f"轨迹 {'→'.join(f'{v:.1f}' for v in vals[-4:])}"
        return ""

    def ev(txt, t):
        return (txt + (" · " + t if t else "")).rstrip()

    lines = []
    # 风险侧：首上流出榜 / 掉出流入榜（首撤）
    for n in cur_out:
        if n not in prev_out:
            lines.append(ev(f"[风险] {n} 首上流出榜 {cur_out[n]:+.1f}亿", traj(n)))
    for n in sorted(prev_in - set(cur_in)):
        lines.append(ev(f"[风险] {n} 掉出流入榜", traj(n)))
    # 机会侧：首进流入榜 / 回榜 / 掉出流出榜
    for n in cur_in:
        if n not in prev_in:
            if n in ftrack and any(h.get("side") == "in" for h in ftrack[n]):
                lines.append(ev(f"[机会] {n} 回榜 {cur_in[n]:+.1f}亿", traj(n)))
            else:
                lines.append(ev(f"[机会] {n} 首进流入榜 {cur_in[n]:+.1f}亿", "无历史轨迹"))
    for n in sorted(prev_out - set(cur_out)):
        lines.append(ev(f"[机会] {n} 掉出流出榜", traj(n)))
    return lines


def print_menu_block(date_str: str):
    """催化问询菜单 + 已答集（vault 外状态文件，与 HTML 存在与否无关）。"""
    st = menu_state.load(date_str)
    menu_lines = menu_state.fmt_menu(st)
    ans_lines = menu_state.fmt_answered(st)
    if menu_lines:
        print("── 催化问询菜单（未答复条目——重建菜单沿用目标名，勿重起名）──")
        for line in menu_lines:
            print(" " + line)
    if ans_lines:
        print("── 已答复集（重建菜单时排除；用户主动点名不受限）──")
        for line in ans_lines:
            print(" " + line)


def cmd_get(args):
    html_path = args.html or default_html_path(args.date)
    # 当前帧 compact（信号板零帧滞后计算；Step 1 必传——读取失败只跳过信号板，不影响其余输出）
    compact = None
    if args.compact:
        try:
            with open(args.compact, encoding="utf-8") as f:
                compact = json.load(f)
        except (OSError, ValueError) as e:
            print(f"⚠️ --compact 文件不可读（{args.compact}: {e}）——信号板跳过，轨迹类输出照常", file=sys.stderr)
    if not os.path.isfile(html_path):
        print(f"ℹ️ 无当日 HTML（{html_path} 不存在）——当日首轮扫描，无历史状态")
    else:
        with open(html_path, 'r', encoding='utf-8') as f:
            html = f.read()

        state = load_state(html)
        print(f"── 状态（{html_path}）──")
        if state is None:
            print("null（旧版 HTML 无 radar-state，评估层按当日首轮处理）")
        else:
            if args.full:
                # 全量调试模式（sector_track 原始轨迹——评估不需要，脚本已消化为斜率榜）
                print(json.dumps(state, ensure_ascii=False, indent=2))
            else:
                # 摘要模式（默认）：一行事实轨迹 + 更新时刻——与 append 后打印的 📊 口径一致，
                # 评估层只消费这一行 + 斜率榜 + entry 摘要（原全量输出 88KB/帧 → ~1KB，sector_track 不上送）
                print(state_summary_line(state))
                if state.get("updated_at"):
                    print(f"更新于 {state['updated_at']}")
            board = slope_board(state)
            if board:
                print("── 板块斜率榜（近帧增量 · 同向连帧——流入/流出加速双侧，先于进榜的发现信号）──")
                for line in board:
                    print(" " + line)
            luboard = lu_slope_board(state)
            if luboard:
                print("── 涨停群斜率榜（近帧涨停家数增量 · 同向连帧——扩张/收缩双侧，涨停生态变盘信号）──")
                for line in luboard:
                    print(" " + line)
            dboard = dark_slope_board(state)
            if dboard:
                print("── 暗盘斜率榜（近帧增量 · 同向连帧——L2 独有字段，吸筹/派发加速双侧）──")
                for line in dboard:
                    print(" " + line)
            fboard = flow_slope_board(state)
            if fboard:
                print("── 个股大单斜率榜（flow 进出榜个股 · 近帧增量 · 同向连帧——流入/流出加速双侧）──")
                for line in fboard:
                    print(" " + line)
            sboard = seal_slope_board(state)
            if sboard:
                print("── 封单斜率榜（封单王 TOP5 · 近帧增量 · 同向连帧——增强/衰减双侧）──")
                for line in sboard:
                    print(" " + line)
            siglines = signal_board(state, compact)
            if siglines:
                print("── 信号板（进出榜事件 · 零帧滞后——轨迹交叉验证，裁决归 LLM：真/噪/待确认）──")
                for line in siglines:
                    print(" " + line)

        entry = extract_first_entry(html)
        if entry:
            print("\n── 上轮 entry 摘要（signal + 机会/风险/下轮验证）──")
            print(compress_entry(entry))

    # 菜单块放最后：上轮评估恢复优先（重建菜单的参照系），菜单状态独立于 HTML
    print_menu_block(args.date)


def cmd_menu_set(args):
    items = []
    for part in (args.items or "").split(","):
        part = part.strip()
        if not part:
            continue
        target, sep, typ = part.rpartition("|")
        if not sep or typ not in menu_state.VALID_TYPES:
            print(f"❌ 条目格式非法: {part!r}（应为 目标|类型，类型 ∈ {sorted(menu_state.VALID_TYPES)}）", file=sys.stderr)
            sys.exit(1)
        items.append({"type": typ, "target": target})
    if not items:
        print("❌ --items 为空", file=sys.stderr)
        sys.exit(1)
    st = menu_state.set_menu(args.date, items)
    print(f"✅ 催化问询菜单已覆盖写入（{menu_state.state_path(args.date)}）:")
    for line in menu_state.fmt_menu(st):
        print("  " + line)


def cmd_menu_answer(args):
    if args.n is None:
        print("❌ menu-answer 需要 --n（菜单条目号）", file=sys.stderr)
        sys.exit(1)
    try:
        item = menu_state.answer_item(args.date, args.n, declined=args.declined)
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(1)
    tag = "（用户不查）" if args.declined else "（答复段已由 radar_append 追加）"
    print(f"✅ 菜单条目 #{args.n}（{item['target']}|{item['type']}）已移除并记入已答集 {tag}")
    st = menu_state.load(args.date)
    for line in menu_state.fmt_menu(st):
        print("  剩余: " + line)


def main():
    ap = argparse.ArgumentParser(description="读取雷达当日状态 / 催化问询菜单管理")
    ap.add_argument("mode", choices=["get", "menu-set", "menu-answer"],
                    help="get: 读取状态；menu-set: 覆盖重建问询菜单；menu-answer: 移除条目并记已答集")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="日期 YYYY-MM-DD（默认今天）")
    ap.add_argument("--html", default=None, help="HTML 路径（默认按日期推导 vault 路径；仅 get）")
    ap.add_argument("--compact", default=None, help="当前帧 compact JSON 路径（信号板零帧滞后计算；Step 1 必传）")
    ap.add_argument("--full", action="store_true", help="全量输出（含 sector_track 原始轨迹，调试用；仅 get）")
    ap.add_argument("--items", default=None, help="menu-set: 条目 目标|类型 逗号分隔（类型: catalyst/leaders/news）")
    ap.add_argument("--n", type=int, default=None, help="menu-answer: 菜单条目号")
    ap.add_argument("--declined", action="store_true", help="menu-answer: 用户不查（只移除+记录，无答复段）")
    args = ap.parse_args()

    if args.mode == "get":
        cmd_get(args)
    elif args.mode == "menu-set":
        cmd_menu_set(args)
    elif args.mode == "menu-answer":
        cmd_menu_answer(args)


if __name__ == "__main__":
    main()
