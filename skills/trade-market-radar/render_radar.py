#!/usr/bin/env python3
"""
全市场异动雷达 — 段落式 HTML 追加引擎 + 跨帧硬状态维护

用法:
  render_radar.py append data.json templates_dir/ -o radar.html \
      --mainline "CPO/光纤" --mainline-flow 140.2 --time "14:35" \
      --compact-json /tmp/radar_compact.json
  # 答复段（催化问询菜单答复）：只插 entry，不重建 radar-data / radar-state
  render_radar.py append data.json __builtin__ -o radar.html --kind answer --answer-type news --time "14:35"

职责:
  - Entry 格式：标题行 = 环境评估（signal）+ 正文 4 段（机会/风险/⚠️/下轮验证）
  - 答复段格式：--kind answer（entry-answer 类，📰 蓝 / 🏆 金）——非评估帧，
    不参与 radar-state 更新，radar_state.py 上轮摘要恢复会跳过
  - radar-data：内嵌最新帧 compact（每次 append 覆盖；历史段落不受影响）
  - radar-state：内嵌跨帧硬状态（主线峰值/上轮值/增量序列/宽度峰值）——脚本维护，唯一真相源

状态语义:
  - mainline_comp: 主线成分板块名单（口径留痕——成分变化视为方向切换，增量链重置并警告）
  - flow_peaks: 方向名 → 主线大单当日峰值（亿）
  - flow_prev / flow_deltas: 上轮主线大单 / 最近 5 轮增量（方向切换或 flow 缺失时重置）
  - breadth_peak / breadth_cur: 宽度日内峰值 / 当前值（%，口径 adv/(adv+dec)）
"""

import argparse, json, os, re, sys
from datetime import datetime

TEMPLATE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>市场雷达 · {date}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  *,*::before,*::after{{margin:0;padding:0;box-sizing:border-box}}
  :root{{
    --bg:#1a1b1e;--surface:#212327;--border:rgba(255,255,255,.08);
    --text:#e4e4e7;--text-2:#8b8d93;--text-3:#5d5f64;
    --green:#10a37f;--green-bg:rgba(16,163,127,.08);
    --up:#e0556a;--up-bg:rgba(224,85,106,.10);
    --down:#10a37f;--down-bg:rgba(16,163,127,.08);
    --blue:#5ea3e0;--blue-bg:rgba(94,163,224,.10);
    --gold:#d9a441;
  }}
  body{{
    background:var(--bg);color:var(--text);
    font-family:"Inter","PingFang SC","Microsoft YaHei",sans-serif;
    line-height:1.75;font-size:15px;-webkit-font-smoothing:antialiased;
    padding:0 20px 60px;
  }}
  .wrap{{max-width:720px;margin:0 auto;}}
  .hero{{
    padding:44px 0 36px;text-align:center;
    border-bottom:1px solid var(--border);margin-bottom:32px;
  }}
  .hero h1{{font-size:1.6em;font-weight:700;letter-spacing:-.02em;}}
  .hero h1 span{{color:var(--green);}}
  .hero-meta{{color:var(--text-3);font-size:.78em;margin-top:4px;}}
  .hero-stats{{display:flex;gap:20px;justify-content:center;margin-top:14px;flex-wrap:wrap;}}
  .hero-stats .stat{{font-size:.78em;color:var(--text-2);}}
  .hero-stats .stat b{{color:var(--text);}}

  /* Entry */
  .entry{{
    padding:22px 0;border-bottom:1px solid rgba(255,255,255,.04);
  }}
  .entry-time{{
    font-size:.7em;font-weight:700;color:var(--green);
    letter-spacing:.08em;margin-bottom:10px;
  }}

  /* Signal — 环境评估（标题行，含温度标签） */
  .entry-signal{{
    font-size:.95em;font-weight:600;color:var(--text);
    line-height:1.8;margin-bottom:10px;
    padding:8px 14px;background:var(--surface);
    border-radius:6px;border-left:3px solid var(--green);
  }}
  .entry-signal .c-up{{color:var(--up);}}
  .entry-signal .c-down{{color:var(--down);}}
  .entry-signal .c-blue{{color:var(--blue);}}

  /* Body — 分节段落 */
  .entry-body{{font-size:.85em;color:var(--text-2);line-height:1.9;}}
  .entry-body p{{margin:7px 0;}}
  /* 标签统一规格（胶囊：0.9em · 2px 10px · 圆角 5px · 边框+底色）
     颜色逻辑：红=多头/强/警示 · 绿=空头/弱 · 蓝=中性 · 灰=观察信息 */
  .entry-body .sec-label,.entry-body .dir-tag,.entry-signal .dir-tag{{
    display:inline-block;padding:2px 10px;margin-right:6px;
    border-radius:5px;font-size:.9em;font-weight:700;
    line-height:1.5;vertical-align:middle;box-sizing:border-box;
  }}
  /* 评估段：中性灰 */
  .entry-body .sec-label.sl-ev{{color:var(--text-2);background:var(--surface);border:1px solid var(--border);}}
  /* 风险：红警示 */
  .entry-body .sec-label.sl-warn{{color:var(--up);background:var(--up-bg);border:1px solid var(--up);}}
  /* 状态标签七态：机会侧红系（启动框/发酵字淡底/加速底框）· 风险侧绿系（分歧框/退潮底框/冰点实底白字）· 混沌蓝
     环境温度三档：进攻红/中性蓝/防守绿 */
  .entry-body .dir-tag.c-start{{color:var(--up);border:1px solid var(--up);}}
  .entry-body .dir-tag.c-grow{{color:var(--up);background:var(--up-bg);}}
  .entry-body .dir-tag.c-rush{{color:var(--up);background:var(--up-bg);border:1px solid var(--up);}}
  .entry-body .dir-tag.c-fade{{color:var(--down);border:1px solid var(--down);}}
  .entry-body .dir-tag.c-ebb{{color:var(--down);background:var(--down-bg);border:1px solid var(--down);}}
  .entry-body .dir-tag.c-ice{{color:#fff;background:var(--down);border:1px solid var(--down);}}
  .entry-body .dir-tag.c-flat{{color:var(--blue);}}
  .entry-body .dir-tag.c-attack{{color:var(--up);font-weight:700;}}
  .entry-body .dir-tag.c-neutral{{color:var(--blue);font-weight:700;}}
  .entry-body .dir-tag.c-defend{{color:var(--down);font-weight:700;}}
  /* 信号段方向行 */
  .entry-body .dir-line{{display:block;margin:5px 0;}}
  .entry-body .sec-body{{display:inline;}}
  .entry-body b{{color:var(--text);font-weight:600;}}
  .entry-body .c-up{{color:var(--up);}}
  .entry-body .c-down{{color:var(--down);}}
  .entry-body .c-blue{{color:var(--blue);}}

  /* 答复段（催化查证/龙头查证——问询答复，非评估帧；📰 蓝 / 🏆 金） */
  .entry-answer .entry-time{{color:var(--blue);}}
  .entry-answer .entry-signal{{border-left:3px solid var(--blue);}}
  .entry-answer.answer-leaders .entry-time{{color:var(--gold);}}
  .entry-answer.answer-leaders .entry-signal{{border-left:3px solid var(--gold);}}

  /* Global color */
  .c-up{{color:var(--up);}}.c-down{{color:var(--down);}}.c-blue{{color:var(--blue);}}
  .c-start{{color:var(--up);}}.c-grow{{color:var(--up);}}.c-rush{{color:var(--up);font-weight:700;}}
  .c-fade{{color:var(--down);}}.c-ebb{{color:var(--down);font-weight:700;}}.c-ice{{color:var(--down);font-weight:700;}}
  .c-flat{{color:var(--blue);}}
  .c-attack{{color:var(--up);font-weight:700;}}.c-neutral{{color:var(--blue);font-weight:700;}}.c-defend{{color:var(--down);font-weight:700;}}

  .ft{{
    padding:32px 0 20px;text-align:center;
    color:var(--text-3);font-size:.72em;border-top:1px solid var(--border);margin-top:32px;
  }}
</style>
</head>
<body>
<div class="wrap">

<div class="hero">
  <h1>📡 <span>市场雷达</span> · {date}</h1>
  <div class="hero-meta">{weekday} · 全市场异动时间线</div>
  <div class="hero-stats">
    <div class="stat">扫描 <b id="scan-count">0</b> 次</div>
    <div class="stat">最新异动 <b id="alert-total">—</b></div>
  </div>
</div>

<div id="scan-list">
<!-- NEW_ENTRY -->
</div>

<div class="ft">
  市场雷达 · {date} · 段落式盘中扫描
  <div style="margin-top:4px">hithink-zhishu-query / sector-selector / astock-selector / market-query</div>
</div>

</div>
<script id="radar-data" type="application/json">
{data_json}
</script>
<script id="radar-state" type="application/json">
{state_json}
</script>
<script>
(function(){{
  var e=document.querySelectorAll('.entry:not(.entry-answer)');document.getElementById('scan-count').textContent=e.length;
  try{{
    var d=JSON.parse(document.getElementById('radar-data').textContent);
    var s=d.alerts_summary||d.summary||{{}};
    var p=[];if(s.critical>0)p.push(s.critical+' 危急');if(s.high>0)p.push(s.high+' 高危');
    document.getElementById('alert-total').textContent=p.length?p.join(' · '):((s.total||0)+' 异动');
  }}catch(ex){{}}
}})();
</script>
</body>
</html>"""

ENTRY_HTML = """<div class="entry">
  <div class="entry-time">{time}</div>
  <div class="entry-signal">{signal}</div>
  <div class="entry-body">{body}</div>
</div>"""

ANSWER_ENTRY_HTML = """<div class="entry entry-answer {answer_cls}">
  <div class="entry-time">{time}</div>
  <div class="entry-signal">{signal}</div>
  <div class="entry-body">{body}</div>
</div>"""

ANSWER_ICON = {"news": "📰 催化查证", "leaders": "🏆 龙头查证"}
ANSWER_CLS = {"news": "answer-news", "leaders": "answer-leaders"}

STATE_BLOCK = '<script id="radar-state" type="application/json">\n{state_json}\n</script>'


# ──────────── 状态 ────────────

def load_state(html: str):
    """从 HTML 提取 radar-state。无块或解析失败 → None。"""
    m = re.search(r'<script id="radar-state" type="application/json">(.*?)</script>', html, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(1).strip())
    except Exception:
        return None


def _extract_sector_track(compact, time_str):
    """从本帧 compact 提取在榜板块轨迹点（surge TOP8 + slump TOP3 + 资金极端/小极端榜）。
    返回 {板块名: {"t": HH:MM, "chg": 涨幅|None, "dayu": 大单|None}}。"""
    if not compact or not time_str:
        return {}
    pts = {}
    sectors = compact.get("sectors") or {}
    for s in sectors.get("surge") or []:
        name = s.get("name")
        if name:
            pts[name] = {"t": time_str, "chg": s.get("chg"), "dayu": s.get("dayu")}
    for s in sectors.get("slump") or []:
        name = s.get("name")
        if name:
            d = pts.setdefault(name, {"t": time_str, "chg": None, "dayu": None})
            d["chg"] = s.get("chg")
    for a in compact.get("anomalies_flag") or []:
        if a.get("type") in ("sector_flow_extreme", "sector_flow_small"):
            name = a.get("sector")
            if name:
                d = pts.setdefault(name, {"t": time_str, "chg": None, "dayu": None})
                d["dayu"] = a.get("flow")
    return pts


def _extract_dark_track(compact, time_str):
    """从本帧 compact 提取暗盘板双榜轨迹点（dark_pool in/out 各 TOP30——L2 独有字段）。
    返回 {股票名: {"t": HH:MM, "dark": 暗盘亿|None}}——同名双榜出现时 out 榜（派发口径）覆盖。"""
    if not compact or not time_str:
        return {}
    pts = {}
    pools = compact.get("dark_pool") or {}
    for s in pools.get("in") or []:
        name = s.get("name")
        if name and s.get("dark_yi") is not None:
            pts[name] = {"t": time_str, "dark": s["dark_yi"]}
    for s in pools.get("out") or []:
        name = s.get("name")
        if name and s.get("dark_yi") is not None:
            pts[name] = {"t": time_str, "dark": s["dark_yi"]}
    return pts


def _extract_lu_track(compact, time_str):
    """从本帧 compact 提取涨停归因板块轨迹点（limit_up_by_sector TOP15）。
    返回 {板块名: {"t": HH:MM, "lu": 涨停家数}}——lu ≥ 1 才记录（0 家不产生轨迹点，
    涨停群消散 = 掉出榜，斜率榜「本帧在榜」规则自然过滤）。
    涨停归因零新增查询、不依赖板块榜——板块榜缺失（L2 key 失败）时涨停群轨迹仍可用。"""
    if not compact or not time_str:
        return {}
    pts = {}
    for name, n in (compact.get("limit_up_by_sector") or {}).items():
        if isinstance(n, (int, float)) and n >= 1:
            pts[name] = {"t": time_str, "lu": int(n)}
    return pts


def _t_min(t):
    """HH:MM → 分钟；解析失败返回 None。"""
    try:
        h, m = str(t).split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return None


def _append_track(st, key, pts):
    """轨迹追加统一入口：时间窗 30 分钟保留（替代帧数窗——高频模式不截断，低频行为与现状一致）。
    历史点时间解析失败时保守保留（不因单点异常清空轨迹），上限 30 点。"""
    if not pts:
        return
    st.setdefault(key, {})
    for name, pt in pts.items():
        hist = st[key].setdefault(name, [])
        hist.append(pt)
        t_now = _t_min(pt.get("t") or "")
        if t_now is not None:
            kept = []
            for h in hist:
                t0 = _t_min(h.get("t") or "")
                if t0 is None or t_now - t0 <= 30:
                    kept.append(h)
            if kept:
                hist[:] = kept
        if len(hist) > 30:
            del hist[:-30]


def _extract_flow_track(compact, time_str):
    """从本帧 compact 提取 flow 进出榜个股轨迹点（流入 TOP10 + 流出 TOP5）。
    返回 {股票名: {"t": HH:MM, "dayu": 大单亿, "side": in/out}}——同名双榜出现时流出榜（派发口径）覆盖。
    side 供信号板回榜判定（曾入流入榜 ≠ 曾入流出榜）。"""
    if not compact or not time_str:
        return {}
    pts = {}
    fl = compact.get("flow") or {}
    for s in fl.get("in") or []:
        name = s.get("name")
        if name and s.get("dayu") is not None:
            pts[name] = {"t": time_str, "dayu": s["dayu"], "side": "in"}
    for s in fl.get("out") or []:
        name = s.get("name")
        if name and s.get("dayu") is not None:
            pts[name] = {"t": time_str, "dayu": s["dayu"], "side": "out"}
    return pts


def _extract_seal_track(compact, time_str):
    """从本帧 compact 提取封单王 TOP5 轨迹点（seal_yi 封单额）。
    返回 {股票名: {"t": HH:MM, "seal": 封单亿}}——掉出 TOP5 即断链（斜率榜「本帧在榜」规则）。"""
    if not compact or not time_str:
        return {}
    pts = {}
    lu = compact.get("limit_up") or {}
    for s in lu.get("seal_top") or []:
        name = s.get("name")
        if name and s.get("seal_yi") is not None:
            pts[name] = {"t": time_str, "seal": s["seal_yi"]}
    return pts


def build_state(prev, data, mainline, mainline_flow, mainline_comp, time_str, compact=None, mainline_flow_src=None):
    """由上一状态 + 本帧 raw 数据构建新状态。prev 为 None = 当日首轮。"""
    st = dict(prev) if prev else {}
    comp = [c.strip() for c in mainline_comp.split(",") if c.strip()] if mainline_comp else None
    # 主线切换 / 成分变化 → 增量链重置（flow_peaks 保留全方向历史）
    if mainline:
        name_changed = bool(st.get("mainline")) and st.get("mainline") != mainline
        comp_changed = bool(comp and st.get("mainline_comp")) and st.get("mainline_comp") != comp
        if name_changed or comp_changed:
            st["flow_prev"] = None
            st["flow_deltas"] = []
            if comp_changed and not name_changed:
                st.setdefault("flow_peaks", {}).pop(mainline, None)  # 峰值基准随成分重置，杜绝跨口径混合
                print("⚠️ 主线名未变但成分板块变化——轨迹基准已重置，成分实质变化请同步改主线名")
        st["mainline"] = mainline
        if comp:
            st["mainline_comp"] = comp
    # 宽度（口径统一 adv/(adv+dec)，脚本提取，LLM 不参与）
    b = ((data or {}).get("market_pulse") or {}).get("breadth") or {}
    adv, dec = b.get("adv") or 0, b.get("dec") or 0
    if adv + dec > 0:
        cur_b = round(adv / (adv + dec) * 100, 1)
        st["breadth_cur"] = cur_b
        st["breadth_peak"] = round(max(st.get("breadth_peak") or 0, cur_b), 1)
    # 主线大单：flow 缺失（None）→ 增量链断开，杜绝跨帧假增量
    if mainline:
        if mainline_flow is None:
            st["flow_prev"] = None
            st["flow_deltas"] = []
        else:
            f = float(mainline_flow)
            # 代表板块漂移检测（auto 匹配来源）：漂移 → 重置增量链与峰值基准，杜绝跨板块相减假增量
            src = mainline_flow_src or None
            prev_src = st.get("flow_src")
            if src and prev_src and prev_src != src:
                st["flow_prev"] = None
                st["flow_deltas"] = []
                st.setdefault("flow_peaks", {}).pop(mainline, None)
                print(f"⚠️ 主线代表板块漂移: {prev_src} → {src}——增量链与峰值基准已重置")
            if src:
                st["flow_src"] = src
            peaks = st.setdefault("flow_peaks", {})
            peaks[mainline] = round(max(peaks.get(mainline) or f, f), 1)
            prev_val = st.get("flow_prev")
            if prev_val is not None:
                deltas = list(st.get("flow_deltas") or [])
                deltas.append(round(f - prev_val, 1))
                st["flow_deltas"] = deltas[-5:]
            st["flow_prev"] = f
    # 板块日内轨迹：在榜板块 (t, chg, dayu)——斜率榜的数据源（时间窗 30 分钟保留）
    _append_track(st, "sector_track", _extract_sector_track(compact, time_str))
    # 暗盘轨迹：暗盘板在榜股票 (t, dark)——暗盘斜率榜的数据源
    # （L2 独有字段，跨帧跟踪暗盘吸筹/派发增量——暗盘与日盘大单互补的双资金口径）
    _append_track(st, "dark_track", _extract_dark_track(compact, time_str))
    # 涨停家数轨迹：涨停归因板块 (t, lu)——涨停群斜率榜的数据源
    _append_track(st, "lu_track", _extract_lu_track(compact, time_str))
    # flow 个股大单轨迹：flow 进出榜个股 (t, dayu)——个股大单斜率榜/进出榜交叉验证数据源
    _append_track(st, "flow_track", _extract_flow_track(compact, time_str))
    # 封单轨迹：封单王 TOP5 (t, seal)——封单斜率榜数据源
    _append_track(st, "seal_track", _extract_seal_track(compact, time_str))
    # flow 名单快照：进出榜事件计算的数据源（radar_state get 时对比当前帧 compact 现算，零帧滞后）
    fl = (compact or {}).get("flow") or {}
    in_names = [s.get("name") for s in fl.get("in") or [] if s.get("name")]
    out_names = [s.get("name") for s in fl.get("out") or [] if s.get("name")]
    if in_names or out_names:
        st["flow_snapshot"] = {"t": time_str, "in": in_names, "out": out_names}
    if time_str:
        st["updated_at"] = time_str
    return st


def state_summary_line(st):
    """append 后打印的事实轨迹——脚本算好的本帧事实（当前/峰值/回落%/增量/宽度），评估层自由判断。"""
    m = st.get("mainline")
    comp = st.get("mainline_comp")
    head = f"主线 {m or '?'}"
    if comp:
        head += f"（{'/'.join(comp)}）"
    parts = [head]
    if m and st.get("flow_prev") is not None:
        cur = st["flow_prev"]
        p = (st.get("flow_peaks") or {}).get(m)
        if p is not None and p > 0:
            drop = round((1 - cur / p) * 100, 1)
            parts.append(f"大单 {cur} (峰值 {p} · 自峰值回落 {max(drop, 0)}%)")
        elif p is not None:
            parts.append(f"大单 {cur} (峰值 {p})")
        else:
            parts.append(f"大单 {cur}")
    deltas = st.get("flow_deltas")
    if deltas:
        parts.append("增量 " + "/".join(f"{x:+.1f}" for x in deltas))
    if st.get("breadth_cur") is not None:
        bp = st.get("breadth_peak")
        if bp is not None and bp >= st["breadth_cur"]:
            parts.append(f"宽度 {st['breadth_cur']}% (峰值 {bp}% · 回落 {round(bp - st['breadth_cur'], 1)}pp)")
        else:
            parts.append(f"宽度 {st['breadth_cur']}%")
    return "📊 " + " · ".join(parts)


# ──────────── HTML ────────────

def _html_body(body_text):
    """将 LLM 写的正文转为 HTML。支持已有的 HTML 标记或纯文本。
    纯文本按空行分段，每段用 <p> 包裹。"""
    text = body_text.strip()
    if '<p>' in text or '<span' in text:
        return text
    paras = [p.strip() for p in text.split('\n\n') if p.strip()]
    if len(paras) <= 1:
        return f"<p>{text}</p>"
    return '\n'.join(f"<p>{p}</p>" for p in paras)


def _entry_time_line(data, now, time_str):
    """entry 时间行：HH:MM + ⏱ 扫描耗时 / 全程耗时（扫描开始 → 追加完成）。
    旧版 radar.json 无 meta.started_at → 只显示时间。"""
    t = time_str or now.strftime("%H:%M")
    meta = data.get("meta") or {}
    started = meta.get("started_at")
    if not started:
        return t
    try:
        st = datetime.strptime(started, "%Y-%m-%d %H:%M:%S")
        round_s = max(0, int((now - st).total_seconds()))
        scan_s = meta.get("scan_seconds")
        if scan_s is not None:
            return f"{t} · ⏱ 扫描 {scan_s:.0f}s · 全程 {round_s}s"
        return f"{t} · ⏱ 全程 {round_s}s"
    except Exception:
        return t


def build_entry_html(data, now, time_str):
    """从 radar JSON 构建一段 entry HTML。"""
    s = data.get("summary", {})
    signal = s.get("signal", s.get("headline", "—"))
    body = s.get("body", "")
    if not body:
        # fallback: use headline as body, signal stays
        body = s.get("headline", "")
    return ENTRY_HTML.format(
        time=_entry_time_line(data, now, time_str),
        signal=signal,
        body=_html_body(body),
    )


def build_answer_entry_html(data, now, time_str, answer_type):
    """答复段 entry（entry-answer）：时间行带 📰/🏆 图标，不显示扫描耗时。"""
    s = data.get("summary", {})
    signal = s.get("signal", "—")
    body = s.get("body", "")
    t = time_str or now.strftime("%H:%M")
    icon = ANSWER_ICON.get(answer_type, ANSWER_ICON["news"])
    return ANSWER_ENTRY_HTML.format(
        time=f"{t} · {icon}",
        signal=signal,
        body=_html_body(body),
        answer_cls=ANSWER_CLS.get(answer_type, "answer-news"),
    )


def _data_json_str(data, compact):
    """radar-data 内容：优先 compact（~60 行），无 compact 时回退 raw。"""
    return json.dumps(compact if compact is not None else data, ensure_ascii=False, indent=2)


def _insert_state_block(html):
    """radar-state 缺失时（旧版 HTML），插入到 radar-data 之后。"""
    m = re.search(r'<script id="radar-data" type="application/json">.*?</script>', html, flags=re.DOTALL)
    if not m:
        return html
    return html[:m.end()] + '\n' + STATE_BLOCK + html[m.end():]


def _render_html(html, entry, state, data, compact):
    """替换三个动态块：entry 插入 + radar-data + radar-state。"""
    # entry
    marker = '<div id="scan-list">'
    idx = html.find(marker)
    if idx == -1:
        sys.exit(f"错误: HTML 中未找到 {marker}")
    insert_pos = idx + len(marker) + 1
    new_html = html[:insert_pos] + '\n' + entry + '\n' + html[insert_pos:]
    # radar-data
    new_html = re.sub(
        r'<script id="radar-data" type="application/json">.*?</script>',
        f'<script id="radar-data" type="application/json">\n{_data_json_str(data, compact)}\n</script>',
        new_html, flags=re.DOTALL,
    )
    # radar-state
    state_block = STATE_BLOCK.format(state_json=json.dumps(state, ensure_ascii=False))
    if '<script id="radar-state"' in new_html:
        new_html = re.sub(
            r'<script id="radar-state" type="application/json">.*?</script>',
            lambda m: state_block,
            new_html, flags=re.DOTALL,
        )
    else:
        new_html = _insert_state_block(new_html)
        new_html = re.sub(
            r'<script id="radar-state" type="application/json">.*?</script>',
            lambda m: state_block,
            new_html, flags=re.DOTALL,
        )
    return new_html


def create_html(data, output_path, now, time_str, mainline, mainline_flow, mainline_comp, compact, mainline_flow_src=None):
    """用模板 + 第一段 entry 创建全新 HTML。"""
    meta = data.get("meta", {})
    date_str = meta.get("date", now.strftime("%Y-%m-%d"))
    weekday_str = meta.get("weekday", now.strftime("%A"))
    entry = build_entry_html(data, now, time_str)
    state = build_state(None, data, mainline, mainline_flow, mainline_comp, time_str, compact, mainline_flow_src)
    html = TEMPLATE_HTML.format(
        date=date_str,
        weekday=weekday_str,
        data_json=_data_json_str(data, compact),
        state_json=json.dumps(state, ensure_ascii=False),
    ).replace("<!-- NEW_ENTRY -->", entry)
    os.makedirs(os.path.dirname(output_path) or '.', exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f"✅ 新建雷达文件: {output_path}")
    print(state_summary_line(state))


def append_entry(data, html_path, now, time_str, mainline, mainline_flow, mainline_comp, compact, mainline_flow_src=None):
    """在现有 HTML 顶部插入新段，更新 radar-data 与 radar-state。"""
    if not os.path.isfile(html_path):
        sys.exit(f"错误: HTML 文件不存在: {html_path}")
    with open(html_path, 'r', encoding='utf-8') as f:
        html = f.read()
    entry = build_entry_html(data, now, time_str)
    prev = load_state(html)
    if prev is None:
        print("⚠️ 旧版 HTML 无 radar-state，按当日首轮初始化（峰值从本帧起算，轨迹基准可能失真）")
    state = build_state(prev, data, mainline, mainline_flow, mainline_comp, time_str, compact, mainline_flow_src)
    new_html = _render_html(html, entry, state, data, compact)
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(new_html)
    print(f"✅ 已追加到: {html_path}")
    print(state_summary_line(state))


def append_answer_entry(data, html_path, now, time_str, answer_type):
    """答复段插入：只插 entry，不重建 radar-data / radar-state（非评估帧，不碰硬状态）。"""
    if not os.path.isfile(html_path):
        sys.exit(f"错误: HTML 文件不存在: {html_path}")
    with open(html_path, 'r', encoding='utf-8') as f:
        html = f.read()
    entry = build_answer_entry_html(data, now, time_str, answer_type)
    marker = '<div id="scan-list">'
    idx = html.find(marker)
    if idx == -1:
        sys.exit(f"错误: HTML 中未找到 {marker}")
    insert_pos = idx + len(marker) + 1
    new_html = html[:insert_pos] + '\n' + entry + '\n' + html[insert_pos:]
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(new_html)
    print(f"✅ 答复段已追加到: {html_path}（radar-data/radar-state 未变）")


# ──────────── main ────────────

def main():
    parser = argparse.ArgumentParser(description='全市场异动雷达 — 段落式 HTML 追加引擎 + 状态维护')
    parser.add_argument('mode', choices=['append'])
    parser.add_argument('data', help='radar JSON 文件路径')
    parser.add_argument('templates_dir', help='模板目录（保留兼容）')
    parser.add_argument('-o', '--output', required=True, help='输出 HTML 文件路径')
    parser.add_argument('--kind', choices=['frame', 'answer'], default='frame',
                        help='frame: 评估帧（重建 radar-data/radar-state）；answer: 答复段（只插 entry）')
    parser.add_argument('--answer-type', choices=['news', 'leaders'], default=None,
                        help='answer 模式：答复段样式（news=📰 蓝 / leaders=🏆 金）')
    parser.add_argument('--mainline', default=None, help='主线方向名（沿用上轮，方向实质切换才改名）')
    parser.add_argument('--mainline-comp', default=None, help='主线成分板块名单，逗号分隔（如 CPO,光纤,光模块）；成分实质变化须同步改主线名')
    parser.add_argument('--mainline-flow', default=None, help='主线方向大单当前值（亿）；缺失则不更新，增量链断开')
    parser.add_argument('--mainline-flow-src', default=None, help='主线大单代表板块名（auto 匹配来源）——漂移检测：代表板块变化时重置增量链与峰值基准')
    parser.add_argument('--time', default=None, help='entry 时间戳 HH:MM（默认当前时刻；盘中延迟追加时传 scan 时刻）')
    parser.add_argument('--compact-json', default=None, help='compact JSON 路径（radar-data 内嵌内容）')
    args = parser.parse_args()

    if args.time and not re.match(r'^\d{2}:\d{2}$', args.time):
        sys.exit(f"错误: --time 格式需为 HH:MM，收到 {args.time}")

    with open(args.data, 'r', encoding='utf-8') as f:
        data = json.load(f)
    now = datetime.now()

    if args.kind == 'answer':
        if not args.answer_type:
            sys.exit("错误: --kind answer 需要 --answer-type news|leaders")
        append_answer_entry(data, args.output, now, args.time, args.answer_type)
        return

    mainline_flow = None
    if args.mainline_flow is not None:
        try:
            mainline_flow = float(args.mainline_flow)
        except ValueError:
            sys.exit(f"错误: --mainline-flow 需为数字（亿），收到 {args.mainline_flow}")

    compact = None
    if args.compact_json:
        with open(args.compact_json, 'r', encoding='utf-8') as f:
            compact = json.load(f)

    if os.path.isfile(args.output):
        append_entry(data, args.output, now, args.time, args.mainline, mainline_flow, args.mainline_comp, compact, args.mainline_flow_src)
    else:
        create_html(data, args.output, now, args.time, args.mainline, mainline_flow, args.mainline_comp, compact, args.mainline_flow_src)


if __name__ == '__main__':
    main()
