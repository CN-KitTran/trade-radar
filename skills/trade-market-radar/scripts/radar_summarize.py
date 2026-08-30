#!/usr/bin/env python3
"""
雷达数据压缩摘要 — 从 ~2000 行 raw JSON 提取 LLM 写总结所需的 ~50 行关键数据。

用法:
  python3 radar_summarize.py /tmp/radar.json [-o /tmp/radar_compact.json]

输出: compact JSON，包含 indices/breadth/sector/flow/anomalies_flag/alerts_summary。
"""

import json, sys, argparse
from pathlib import Path


def extract_compact(raw: dict) -> dict:
    """从 raw radar.json 提取压缩摘要。"""

    mp = raw.get("market_pulse", {})
    sr = raw.get("sector_rotation", {})
    cf = raw.get("capital_flow", {})
    vp = raw.get("volume_price", {})
    sm = raw.get("stock_movers", {})
    heat = raw.get("anomaly_heatmap", [])
    dp = raw.get("dark_pool", {})

    # ── 指数 ──
    indices = []
    for idx in mp.get("indices", []):
        indices.append({
            "name": idx["name"],
            "chg": round(idx.get("chg") or 0, 2),
            "volume": idx.get("volume") or 0,
            "vol_ratio": idx.get("vol_ratio"),
            "high": idx.get("high"),
            "low": idx.get("low"),
        })

    # ── 涨跌比 ──
    breadth = mp.get("breadth", {"adv": 0, "dec": 0})

    # ── 板块 TOP8（候选池扩大——第 6-8 名的启动期线索可见）──
    sectors = []
    for s in sr.get("surge", [])[:8]:
        sectors.append({
            "name": s["name"],
            "chg": round(s.get("chg") or 0, 2),
            "dayu": s.get("dayu"),
            "lu": s.get("lu") or 0,
            "high": s.get("high"),
            "low": s.get("low"),
        })
    slumps = []
    for s in sr.get("slump", [])[:3]:
        slumps.append({
            "name": s["name"],
            "chg": round(s.get("chg") or 0, 2),
            "lu": s.get("lu") or 0,
        })

    # ── 量比 TOP8（活跃度突变——涨幅/大单榜外的放量信号）──
    # 数据语义：次新股/复牌股量比天然虚高（5 日均量分母小），不机械过滤，评估层自行消化
    volume_surge = []
    for a in vp.get("anomalies", []):
        if a.get("vol_ratio") is not None:
            volume_surge.append({
                "name": a.get("name", "?"),
                "chg": round(a.get("chg") or 0, 2),
                "vol_ratio": round(a.get("vol_ratio") or 0, 1),
            })
    volume_surge.sort(key=lambda x: x["vol_ratio"], reverse=True)
    volume_surge = volume_surge[:8]

    # ── 资金流向 TOP10/5 ──
    flow_in = []
    for f in cf.get("flow_in_kings", [])[:10]:
        flow_in.append({
            "name": f["name"],
            "dayu": round(f.get("dayu") or 0, 1),
            "chg": round(f.get("chg") or 0, 2),
        })
    flow_out = []
    for f in cf.get("flow_out_kings", [])[:5]:
        flow_out.append({
            "name": f["name"],
            "dayu": round(f.get("dayu") or 0, 1),
            "chg": round(f.get("chg") or 0, 2),
        })

    # ── 暗盘板（L2 key 独有字段，双榜各 TOP30 全量）──
    dark_in = []
    for d in dp.get("in", []):
        dark_in.append({
            "name": d.get("name", "?"),
            "chg": round(d.get("chg") or 0, 2),
            "dark_yi": round(d.get("dark_yi") or 0, 2),
        })
    dark_out = []
    for d in dp.get("out", []):
        dark_out.append({
            "name": d.get("name", "?"),
            "chg": round(d.get("chg") or 0, 2),
            "dark_yi": round(d.get("dark_yi") or 0, 2),
        })

    # ── 精选异常（LLM 最需要发现的"隐藏信号"）──
    anomalies_flag = []

    # 量比暴增但价格不动 → 潜在变盘
    for a in vp.get("alerts", []):
        if a.get("type") == "abnormal_volume_no_move":
            anomalies_flag.append({
                "stock": a.get("stock", "?"),
                "type": "vol_no_move",
                "vol_ratio": round(a.get("vol_ratio") or 0, 1),
                "chg": round(a.get("chg") or 0, 2),
            })

    # 极端涨跌 (>15% or < -15%)
    for a in sm.get("alerts", []):
        t = a.get("type", "")
        if t in ("gainer_outlier", "loser_outlier"):
            chg = round(a.get("chg") or 0, 2)
            if abs(chg) >= 10:
                anomalies_flag.append({
                    "stock": a.get("stock", "?"),
                    "type": "extreme_move",
                    "chg": chg,
                })

    # 暗盘吸筹
    for a in cf.get("alerts", []):
        if a.get("type") == "darkpool_accum":
            anpo = a.get("anpo") or 0
            if anpo and anpo > 1:
                anomalies_flag.append({
                    "stock": a.get("stock", "?"),
                    "type": "darkpool",
                    "anpo": round(anpo, 1),
                    "chg": round(a.get("chg") or 0, 2),
                })

    # 大盘急跌/急涨告警
    for a in mp.get("alerts", []):
        if a.get("type") == "index_sudden_move":
            anomalies_flag.append({
                "index": a.get("index", a.get("desc", "?")),
                "type": "index_alert",
                "severity": a.get("severity", "?"),
                "chg": round(a.get("chg") or 0, 2),
            })

    # 资金极端流入/流出（大极端 ≥20亿/≤-15亿）
    for a in sr.get("alerts", []):
        if a.get("type") == "capital_flow_extreme":
            anomalies_flag.append({
                "sector": a.get("sector", "?"),
                "type": "sector_flow_extreme",
                "flow": round(a.get("flow") or 0, 0),
            })

    # 资金小极端（5~20亿 / -5~-15亿——启动期资金信号，避免阈值吞掉早期流入）
    for a in sr.get("alerts", []):
        if a.get("type") == "capital_flow_small":
            anomalies_flag.append({
                "sector": a.get("sector", "?"),
                "type": "sector_flow_small",
                "flow": round(a.get("flow") or 0, 0),
            })

    # 去重：same stock + same type → keep one
    seen = set()
    deduped = []
    for a in anomalies_flag:
        key = (a.get("stock") or a.get("index") or a.get("sector"), a["type"])
        if key not in seen:
            seen.add(key)
            deduped.append(a)

    # 类目内限幅（不设总量上限——总量上限会在涨停潮日吞掉资金信号）：
    #   extreme_move 噪声守卫 15 条；其余类目（darkpool/index_alert/资金极端/资金小极端）全保留
    extreme = [a for a in deduped if a["type"] == "extreme_move"][:15]
    others = [a for a in deduped if a["type"] != "extreme_move"]
    anomalies_flag = extreme + others

    # ── 异动概要 ──
    alerts_summary = {
        "total": raw.get("summary", {}).get("total_alerts") or 0,
        "high": raw.get("summary", {}).get("high_alerts") or 0,
        "critical": raw.get("summary", {}).get("critical_alerts") or 0,
    }

    # ── 高换手标的 ──
    turnover_flags = []
    for a in vp.get("alerts", []):
        if a.get("type") == "high_turnover_move":
            turnover_flags.append({
                "stock": a.get("stock", "?"),
                "turnover": round(a.get("turnover") or 0, 1),
                "chg": round(a.get("chg") or 0, 2),
            })
    if turnover_flags:
        for tf in turnover_flags[:5]:
            anomalies_flag.append({
                "stock": tf["stock"],
                "type": "high_turnover",
                "turnover": tf["turnover"],
                "chg": tf["chg"],
            })

    # ── 涨停归因（涨停个股按所属概念计数——涨停群分布；涨停群斜率榜的轨迹数据源）──
    lu_map = raw.get("limit_up_by_sector") or {}
    limit_up_by_sector = dict(list(sorted(lu_map.items(), key=lambda kv: -kv[1]))[:15])

    # ── 涨停生态 ──
    limit_up = {
        "count": mp.get("limit_up_count"),
        "broken": [{
            "name": b.get("name", "?"),
            "chg": round(b.get("chg") or 0, 2),
            "open_times": b.get("open_times"),
            "seal_minutes": b.get("seal_minutes"),
        } for b in mp.get("broken_boards", [])[:5]],
        "lianban": [{
            "name": l.get("name", "?"),
            "days": l.get("days"),
            "label": l.get("label"),
            "seal_yi": l.get("seal_yi"),
            "reason": (l.get("reason") or "")[:20],
        } for l in mp.get("lianban", [])[:5]],
        "seal_top": [{
            "name": s.get("name", "?"),
            "seal_yi": s.get("seal_yi"),
        } for s in mp.get("seal_top", [])[:5]],
    }

    # ── 多日背景（TOP 板块近 5 日逐日大单/涨幅，脚本抓取）──
    multi_day = {}
    for name, hist in list((raw.get("sector_history") or {}).items())[:8]:
        flow = (hist or {}).get("flow_5d") or []
        chg = (hist or {}).get("chg_5d") or []
        if not flow:
            continue
        multi_day[name] = {
            "flow_5d": [f"{d[4:6]}-{d[6:8]}:{v:+.1f}亿" for d, v in flow],
            "chg_5d": [f"{d[4:6]}-{d[6:8]}:{v:+.1f}%" for d, v in chg],
        }

    # ── 多窗口背景（surge TOP8 + slump TOP3 形态特征，单行字符串，与 multi_day 风格一致）──
    # 三窗口（20日位置/5日动量/当日帧内）+ 四派生（回撤/价资背离/资金差分/3日资金连续）——脚本只报事实，形态定性归 LLM
    sw = raw.get("sector_windows") or {}
    sw_sectors = sw.get("sectors") or {}
    sector_windows = {}
    for s in list(sr.get("surge", []))[:8] + list(sr.get("slump", []))[:3]:
        f = sw_sectors.get(s.get("name"))
        if not f:
            continue
        parts = []
        if f.get("chg_20d") is not None:
            parts.append(f"20日{f['chg_20d']:+.1f}%")
        if f.get("drawdown") is not None:
            parts.append(f"回撤{f['drawdown'] * 100:.1f}%")
        if f.get("chg_5d") is not None:
            parts.append(f"5日{f['chg_5d']:+.1f}%")
        if f.get("chg_3d") is not None:
            parts.append(f"3日{f['chg_3d']:+.1f}%")
        if f.get("main") is not None:
            parts.append(f"主力{f['main']:+.1f}亿")
        if f.get("div"):
            parts.append(f["div"])
        if f.get("main_3d_sum") is not None:
            parts.append(f"3日和{f['main_3d_sum']:+.1f}亿")
        if f.get("flow_diff") is not None:
            parts.append(f"差分{f['flow_diff']:+.1f}亿")
        if f.get("flow_cont"):
            parts.append(f"{f['flow_cont']}连")
        if parts:
            sector_windows[s["name"]] = " ".join(parts)

    # ── 龙头前排（脚本按 连板>大单>涨幅 归因到板块）──
    leaders = {}
    for sname, lst in list((raw.get("sector_leaders") or {}).items())[:6]:
        if not lst:
            continue
        leaders[sname] = [{
            "name": m.get("name", "?"),
            "chg": m.get("chg"),
            "dayu": m.get("dayu"),
            "lianban": m.get("lianban") or 0,
        } for m in lst[:3]]

    # ── 组装 ──
    compact = {
        "meta": {
            "date": raw.get("meta", {}).get("date", "?"),
            "generated_at": raw.get("meta", {}).get("generated_at", "?"),
            "cross_section_source": raw.get("meta", {}).get(
                "cross_section_source", "unavailable"
            ),
            "cross_section_limitations": raw.get("meta", {}).get(
                "cross_section_limitations", []
            ),
        },
        "indices": indices,
        "breadth": breadth,
        "sectors": {"surge": sectors, "slump": slumps},
        "sector_ranking": raw.get("sector_ranking", {}),
        "volume_surge": volume_surge,
        "flow": {"in": flow_in, "out": flow_out},
        "dark_pool": {"in": dark_in, "out": dark_out},
        "limit_up": limit_up,
        "limit_up_by_sector": limit_up_by_sector,
        "limit_up_attr": raw.get("limit_up_attr"),
        "anomalies_flag": anomalies_flag,
        "alerts_summary": alerts_summary,
        "multi_day": multi_day,
        "sector_windows": sector_windows,
        "sector_windows_missing": sw.get("missing", []),
        "leaders": leaders,
        "fetch_errors": raw.get("fetch_errors", []),
        # 背景通道独立错误（不进 fetch_errors，不触发退出码——失败 = 降级纯日内判定）
        "bg_errors": raw.get("bg_errors", []),
    }

    return compact


def main():
    p = argparse.ArgumentParser(description="压缩雷达 raw JSON 为 LLM 友好摘要")
    p.add_argument("input", help="raw radar JSON 路径")
    p.add_argument("-o", "--output", help="输出路径 (默认 stdout)")
    args = p.parse_args()

    with open(args.input) as f:
        raw = json.load(f)

    compact = extract_compact(raw)

    if args.output:
        with open(args.output, "w") as f:
            json.dump(compact, f, ensure_ascii=False, indent=2)
        print(f"✅ compact JSON → {args.output} ({len(json.dumps(compact, ensure_ascii=False))} chars)", file=sys.stderr)
    else:
        print(json.dumps(compact, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
