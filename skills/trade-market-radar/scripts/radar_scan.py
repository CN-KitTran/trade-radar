#!/usr/bin/env python3
"""
全市场异动雷达 — 数据采集与异常检测引擎

架构：
  12 路实时并发取数（trade-data-gateway 统一入口）+ 候选感知背景补齐
  → 字段映射 → 6 维异常检测 → 组装 radar JSON

用法：
  python3 radar_scan.py --date 2026-07-09 -o /tmp/radar.json   # 全量扫描
  python3 radar_scan.py --probe                                  # 字段探测模式

输出：radar JSON（供 render_radar.py 消费）

设计原则：
  - 脚本包揽所有机械活（取数、映射、检测），LLM 只写 headline + footer.log
  - 阈值集中为模块级常量，方便调参
  - 问财字段名不稳定 → 3-tier 别名引擎兜底（regime_scan.py 范式）
  - 取数统一走 trade-data-gateway（密钥池轮换/限流识别/per-domain 熔断/契约校验内建；
    2026-08-18 阶段 6 迁移，替代 subprocess 直呼 hithink-* CLI + 本地 keypool 轮换）
  - 暗盘流入/流出两路查询含「主力暗盘资金」→ 网关自动检测并强制用户 L2 key；
    其余 10 路只走普通池，两个池不互相兜底
"""

import argparse, json, os, re, sys, threading, time
from pathlib import Path
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError

from radar_summarize import extract_compact

# ──────────── 路径 ────────────
SKILL_ROOT = Path(__file__).parent.parent

# trade-data-gateway 统一取数入口（密钥轮换/熔断/契约校验在网关内，脚本无直连）
_GATEWAY_DIR = Path.home() / ".claude/skills/trade-data-gateway"
if str(_GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(_GATEWAY_DIR))
try:
    from gateway import fetch_wencai
except Exception as _e:
    print(f"FATAL: 无法 import trade-data-gateway（依赖缺失或网关已迁移）: {_e}", file=sys.stderr)
    sys.exit(2)

# ──────────── 阈值常量 ────────────
# 大盘异动阈值
INDEX_SUDDEN_MOVE = 2.0      # ±2% 日内异动
INDEX_VOL_SPIKE = 30         # 成交额超5日均量 30%
BREADTH_EXTREME_RATIO = 5.0  # 涨跌比 >5:1 或 <1:5
INDEX_GAP = 1.0              # 开盘跳空 ±1%

# 板块轮动阈值
SECTOR_SURGE = 4.0           # >+4% 板块暴涨
SECTOR_SLUMP = -4.0          # >-4% 板块暴跌
SECTOR_FLOW_IN = 20          # 大单 >20亿 流入（大极端）
SECTOR_FLOW_OUT = -15        # 大单 <-15亿 流出（大极端）
SECTOR_FLOW_SMALL_IN = 5     # 大单 5~20亿 流入（小极端——启动期资金信号；流出侧不设小极端：连续流出加深由斜率榜覆盖，单帧小流出噪声大）

# 量价异动阈值
VOL_SURGE_5X = 5.0           # 量比 >5x
TURNOVER_HIGH = 15.0         # 换手率 >15%
BREAKOUT_CHG = 7.0           # 涨幅 >+7%
BREAKOUT_VOL_MULT = 2.0      # 量 >2x 均量
GAP_UP_OPEN = 5.0            # 开盘 >+5%
ABNORMAL_VOL_MULT = 3.0      # 量 >3x 但价格 <±1%

# 资金异动阈值
FLOW_CONCENTRATION = 50      # Top10 大单 >50亿
DARKPOOL_ACCUM = 2           # 暗盘 >2亿 涨日

# 个股异动阈值
GAINER_OUTLIER = 15.0        # >+15%
LOSER_OUTLIER = -10.0        # >-10%
TURNOVER_KING = 25.0         # 换手 >25%
GAINER_VOL_MULT = 2.0        # 量 >2x

# ──────────── 字段别名引擎 ────────────

def build_field_map(item: dict, candidates: dict) -> dict:
    """3-tier 字段匹配：精确 → 前缀 → 包含"""
    keys = list(item.keys())
    fm = {}
    for tgt, cands in candidates.items():
        found = None
        # 1) 精确
        for c in cands:
            if c in keys:
                found = c; break
        # 2) 前缀（兜底 '涨跌幅[20260708]'）
        if not found:
            for c in cands:
                for k in keys:
                    if k.startswith(c):
                        found = k; break
                if found: break
        # 3) 包含
        if not found:
            for c in cands:
                for k in keys:
                    if c in k:
                        found = k; break
                if found: break
        if found:
            fm[tgt] = found
    return fm


def extract_num(raw):
    """从字符串提取数值。支持 亿/万/%/科学计数法/千分位"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip().replace(",", "")
    if not s or s in ("—", "-", "数据待补", "待获取", "null"):
        return None
    mult = 1.0
    if "万亿" in s:   mult = 1e4
    elif "亿" in s:   mult = 1.0
    elif "万" in s:   mult = 1e-4
    # 去掉 % 和单位后缀
    cleaned = s.replace("%", "").replace("亿", "").replace("万", "")
    try:
        return round(float(cleaned) * mult, 4)
    except ValueError:
        pass
    m = re.search(r'([+-]?\d+(?:\.\d+)?)', cleaned)
    return round(float(m.group(1)) * mult, 4) if m else None


def safe_str(raw):
    if raw is None: return "—"
    return str(raw).strip()


# ──────────── 取数（trade-data-gateway 统一入口） ────────────

_RUN_DIAG = {}            # channel key → 失败诊断
_RUN_DIAG_LOCK = threading.Lock()
DARK_FIELD_MARK = "主力暗盘资金"
_QUERY_AUDIT_LOCK = threading.Lock()


def _empty_query_audit():
    return {
        pool: {
            "logical_queries": 0,
            "successful_queries": 0,
            "failed_queries": 0,
            "provider_attempts": 0,
        }
        for pool in ("normal", "dark_pool")
    }


_QUERY_AUDIT = _empty_query_audit()


def reset_query_audit():
    global _QUERY_AUDIT
    with _QUERY_AUDIT_LOCK:
        _QUERY_AUDIT = _empty_query_audit()


def query_audit_snapshot():
    with _QUERY_AUDIT_LOCK:
        return {pool: dict(values) for pool, values in _QUERY_AUDIT.items()}


def _audit_query(pool, *, successful, provider_attempts):
    attempts = max(0, int(provider_attempts or 0))
    with _QUERY_AUDIT_LOCK:
        counters = _QUERY_AUDIT[pool]
        counters["logical_queries"] += 1
        counters["successful_queries" if successful else "failed_queries"] += 1
        counters["provider_attempts"] += attempts


def _diag(channel, msg):
    with _RUN_DIAG_LOCK:
        _RUN_DIAG[channel] = msg


def _fetch(query, domain, limit=30, channel=None, page=1):
    """网关取数包装：fetch_wencai 异常 → _diag + None（保持 run_cmd 失败语义）。

    密钥轮换/限流识别/熔断冷却/契约校验全部在网关内完成（策略层 per-domain 熔断：
    wencai::sector 冷却不殃及 astock/market 等其余域）。失败原因经 _diag 记录，
    fetch_errors 输出「密钥池耗尽/熔断冷却中」等具体诊断（语义与旧 run_cmd 一致）。
    """
    pool = "dark_pool" if DARK_FIELD_MARK in query else "normal"
    try:
        result = fetch_wencai(query, domain=domain, page=page, limit=limit)
        attempts = (result or {}).get("meta", {}).get("provider_attempts", 0)
        _audit_query(pool, successful=result is not None, provider_attempts=attempts)
        return result
    except Exception as e:
        _audit_query(
            pool, successful=False,
            provider_attempts=getattr(e, "provider_attempts", 0),
        )
        _diag(channel, str(e)[:100])
        return None


def _datas(raw):
    """envelope → 原始行（零翻译透传；envelope 存在即成功，等价旧 success 判定）"""
    return raw["payload"]["rows"] if (raw and raw.get("payload")) else []


def _find_row(datas, name_field_cands, name_sub):
    """按名称子串在多行结果中定位一行"""
    for d in datas:
        fm = build_field_map(d, {"name": name_field_cands})
        nm = str(d.get(fm.get("name", ""), ""))
        if name_sub in nm:
            return d
    return None


# ──────────── 12 路实时问财取数 ────────────

def live_jobs(day_word):
    """Return the bounded live Wencai profile.

    Breadth, price movers and amount activity are derived from the coherent TDX
    full-market snapshot.  The remaining jobs are provider-exclusive semantics.
    """
    return {
        "indices": ("上证指数 深证成指 创业板指 科创50 最新价 涨跌幅 成交额 量比 最高价 最低价",
                    "zhishu", 10),
        "all_sectors": ("概念板块 按涨跌幅排序前30 大单净买入额 成交额 涨跌幅 主力资金净流入 最高价 最低价",
                        "sector", 30),
        "sector_losers": ("概念板块 按跌幅排序前15 大单净买入额 成交额 涨跌幅 主力资金净流入 最高价 最低价",
                          "sector", 15),
        "sector_flow_board": ("概念板块 按大单净买入额排序前15 大单净买入额 涨跌幅 成交额 主力资金净流入 最高价 最低价",
                              "sector", 15),
        "top_gainers": ("A股 涨幅排名前50 涨跌幅 现价 换手率 成交额 股票代码 所属概念 涨停封单额 涨停封板时长",
                        "astock", 50),
        "flow_in_kings": ("A股 大单净买入额排名前20 涨跌幅 现价 换手率 成交额 大单净买入额 所属概念",
                          "astock", 20),
        "flow_out_kings": ("A股 大单净卖出额排名前20 涨跌幅 现价 换手率 成交额 大单净买入额",
                           "astock", 20),
        "limit_up_count": (f"{day_word}涨停家数", "market", 1),
        "broken_boards": (f"{day_word}炸板股票 最新价 涨跌幅 涨停开板次数 涨停封板时长 按涨停开板次数排序",
                          "market", 15),
        "lianban": (f"{day_word}连板股票 连续涨停天数 几天几板 涨停封单额 涨停原因 首次涨停时间 最终涨停时间 按连续涨停天数排序",
                    "market", 10),
        "dark_pool_in": ("主力暗盘资金流入排名前30的股票 股票简称 主力暗盘资金 最新涨跌幅 成交额",
                         "astock", 30),
        "dark_pool_out": ("主力暗盘资金流出排名前30的股票 股票简称 主力暗盘资金 最新涨跌幅",
                          "astock", 30),
    }

def fetch_all(date=None):
    """12 路并发实时取数；TDX 横截面事实由 V2 acquirer 另行注入。"""
    reset_query_audit()
    with _RUN_DIAG_LOCK:
        _RUN_DIAG.clear()
    date_str = date or datetime.now().strftime("%Y-%m-%d")
    # 问财「今日」= 查询时刻当日（回放历史日期时按凌晨当天解释 → 空数据）。
    # 当日扫描沿用「今日」（盘中语义不变），历史回放注入具体日期取真实数据。
    day_word = "今日" if date_str == datetime.now().strftime("%Y-%m-%d") else date_str

    jobs = live_jobs(day_word)

    print(f"🔄 正在采集 {date_str} 全市场数据（{len(jobs)}路并发）...", file=sys.stderr)

    results = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(_fetch, q, d, lim, key): key for key, (q, d, lim) in jobs.items()}
        for f in as_completed(futs):
            key = futs[f]
            try:
                # Add a timeout on the future itself
                results[key] = f.result(timeout=50)
            except (TimeoutError, Exception):
                results[key] = None

    return results


def auction_jobs(day_word):
    """Two-query, pre-open profile; never consume the L2 dark-pool budget."""
    return {
        "auction_leaders": (
            f"{day_word}A股 集合竞价涨幅排名前30 股票代码 股票简称 集合竞价涨幅 集合竞价成交额 最新价 所属概念",
            "astock", 30,
        ),
        "auction_limit_candidates": (
            f"{day_word}A股 集合竞价涨停 股票代码 股票简称 集合竞价涨幅 集合竞价成交额 所属概念",
            "astock", 30,
        ),
    }


def fetch_auction(date=None):
    """Fetch only auction-preview facts for 09:20 and 09:25 frames."""
    reset_query_audit()
    with _RUN_DIAG_LOCK:
        _RUN_DIAG.clear()
    date_str = date or datetime.now().strftime("%Y-%m-%d")
    day_word = "今日" if date_str == datetime.now().strftime("%Y-%m-%d") else date_str
    jobs = auction_jobs(day_word)
    print(f"🔄 正在采集 {date_str} 集合竞价预览（{len(jobs)}路轻量查询）...", file=sys.stderr)
    results = {}
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {pool.submit(_fetch, query, domain, limit, key): key
                   for key, (query, domain, limit) in jobs.items()}
        for future in as_completed(futures):
            key = futures[future]
            try:
                results[key] = future.result(timeout=50)
            except (TimeoutError, Exception):
                results[key] = None
    with _RUN_DIAG_LOCK:
        errors = list(_RUN_DIAG.values())
    return {
        "results": results,
        "query_budget_increment": query_audit_snapshot(),
        "fetch_errors": errors,
    }


# ──────────── 解析函数 ────────────

IDX_CANDS = {
    "name": ["指数简称", "指数名称", "指数", "名称"],
    "price": ["最新价", "收盘价", "现价", "点位"],
    "chg": ["涨跌幅", "最新涨跌幅", "涨幅"],
    "volume": ["成交额", "成交金额"],
    "vol_ratio": ["量比"],
    "high": ["最高价", "最高"],
    "low": ["最低价", "最低"],
}

SECTOR_CANDS = {
    "name": ["指数简称", "板块名称", "概念名称", "行业名称", "板块", "名称"],
    "chg": ["涨跌幅", "涨幅"],
    "dayu": ["大单净买入额", "主力净买入额", "大单净买入", "大单", "主力净流入", "主力资金净流入"],
    "anpo": ["主力暗盘资金", "暗盘资金", "暗盘", "主力暗盘"],
    "volume": ["成交额", "成交金额"],
    "high": ["最高价", "最高"],
    "low": ["最低价", "最低"],
    # 主力口径独立 target（2026-08-17 探测确认：问财「主力资金净流入」查询词返回「主力净买入额[日期]」列，
    # 与「大单净买入额[日期]」并存 → 帧内两口径均可零新增查询获得；dayu 的「主力」fallback 语义保留不动）
    "main": ["主力净买入额", "主力资金净流入", "主力净流入", "主力买入额"],
}

STOCK_CANDS = {
    "code": ["股票代码", "代码"],
    "name": ["股票简称", "股票名称", "名称"],
    "chg": ["集合竞价涨幅", "最新涨跌幅", "涨跌幅", "涨幅"],
    "price": ["最新价", "现价", "当前价", "价格"],
    "volume": ["集合竞价成交额", "成交额", "成交量", "成交金额"],
    "turnover": ["换手率", "换手"],
    "dayu": ["大单净买入额", "大单净买入", "主力净买入额", "大单", "主力净流入"],
    "anpo": ["主力暗盘资金", "暗盘资金", "暗盘", "主力暗盘"],
    "vol_ratio": ["量比"],
    "concepts": ["所属概念"],
    "seal_yi": ["涨停封单额"],
    "seal_minutes": ["涨停封板时长"],
}

BREADTH_CANDS = {
    "adv": ["上涨家数", "涨家数", "上涨数", "上涨只数"],
    "dec": ["下跌家数", "跌家数", "下跌数", "下跌只数"],
}


def parse_indices(raw):
    """解析指数数据 → [{name, price, chg, volume}, ...]"""
    ds = _datas(raw)
    if not ds:
        return []
    # 尝试定位上证/深证/创业板/科创50
    targets = {"上证": "sh", "深证": "sz", "创业板": "cyb", "科创": "kc"}
    out = []
    for kw, short in targets.items():
        row = _find_row(ds, ["指数简称", "指数名称", "指数", "名称"], kw)
        if row is None:
            row = ds[0] if ds else None  # fallback
        if row:
            fm = build_field_map(row, IDX_CANDS)
            item = {
                "name": short,
                "display": safe_str(row.get(fm.get("name", ""), kw)),
                "price": extract_num(row.get(fm.get("price"))),
                "chg": extract_num(row.get(fm.get("chg"))),
                "volume": extract_num(row.get(fm.get("volume"))),
                "vol_ratio": extract_num(row.get(fm.get("vol_ratio"))),
                "high": extract_num(row.get(fm.get("high"))),
                "low": extract_num(row.get(fm.get("low"))),
            }
            # 成交额归一化为 亿
            v = item["volume"]
            if v is not None and v > 1e6:
                item["volume"] = round(v / 1e8, 2)
            out.append(item)
    return out


def _norm_to_yi(val):
    """归一化为亿：若数值 >1e6 视为「元」，除以 1e8"""
    if val is not None and isinstance(val, (int, float)) and abs(val) > 1e6:
        return round(val / 1e8, 2)
    return val


def parse_sectors(raw):
    """解析板块数据 → [{name, chg, dayu, main, anpo, volume}, ...]"""
    ds = _datas(raw)
    if not ds:
        return []
    fm = build_field_map(ds[0], SECTOR_CANDS) if ds else {}
    if "name" not in fm:
        return []
    parsed = []
    for item in ds:
        entry = {}
        for tgt, src in fm.items():
            entry[tgt] = extract_num(item.get(src)) if tgt != "name" else safe_str(item.get(src))
        # 归一化资金和成交额到亿（main 独立口径，与 dayu 并存；dayu 缺失时仍按旧语义 fallback 到主力列）
        for field in ("dayu", "anpo", "main", "volume"):
            if field in entry:
                entry[field] = _norm_to_yi(entry[field])
        parsed.append(entry)
    return parsed


def parse_stocks(raw):
    """解析个股数据 → [{code, name, chg, price, volume, turnover, dayu, anpo, vol_ratio, concepts}, ...]
    字段映射取全行并集——首行可能是北证/新股（缺大单等列），只看首行会全表丢字段。
    匹配两级：精确键 → 包含匹配兜底（问财键名可能带日期后缀/变体，如「涨跌幅:前复权[20260814]」「资金流向[20260814]」，
    盘后/休市日查询尤其常见；只做精确匹配会整表丢字段）。"""
    ds = _datas(raw)
    if not ds:
        return []
    fm = {}
    for item in ds:
        for tgt, cands in STOCK_CANDS.items():
            if tgt in fm:
                continue
            for c in cands:
                if c in item:
                    fm[tgt] = c
                    break
            if tgt in fm:
                continue
            for k in item:
                if any(c in k for c in cands):
                    fm[tgt] = k
                    break
    if "name" not in fm:
        return []
    parsed = []
    for item in ds:
        entry = {}
        for tgt, src in fm.items():
            v = item.get(src)
            if tgt in ("name", "code"):
                entry[tgt] = safe_str(v)
            elif tgt == "concepts":
                entry[tgt] = [safe_str(x) for x in v] if isinstance(v, list) else ([safe_str(v)] if v else [])
            else:
                entry[tgt] = extract_num(v)
        if "code" not in entry:
            entry["code"] = safe_str(item.get("股票代码", item.get("代码", "")))
        # 归一化资金到亿
        for field in ("dayu", "anpo", "seal_yi"):
            if field in entry:
                entry[field] = _norm_to_yi(entry[field])
        if entry.get("seal_minutes") is not None:
            entry["seal_minutes"] = round(entry["seal_minutes"] * 60)
        parsed.append(entry)
    return parsed


def derive_snapshot_cross_section(snapshot, previous_snapshot=None):
    """Derive cross-sectional facts from one coherent TDX full-market snapshot."""
    if snapshot.get("data_type") != "market_snapshot":
        raise ValueError("cross-section requires a market_snapshot envelope")
    if snapshot.get("meta", {}).get("snapshot_consistency") != "COHERENT":
        return {
            "trusted": False, "breadth": {}, "gainers": [], "losers": [],
            "activity": [], "limitations": ["CROSS_SECTION_UNTRUSTED"],
        }
    payload = snapshot.get("payload", {})
    limitations = []
    previous_trusted = (
        previous_snapshot is not None
        and previous_snapshot.get("meta", {}).get("snapshot_consistency") == "COHERENT"
    )
    if previous_snapshot is not None and not previous_trusted:
        limitations.append("PREVIOUS_CROSS_SECTION_UNTRUSTED")
    previous_payload = previous_snapshot.get("payload", {}) if previous_trusted else {}
    prior_by_code = {row.get("code"): row for row in previous_payload.get("rows", [])}
    elapsed_minutes = None
    if previous_trusted:
        current_at = datetime.fromisoformat(payload["capture_completed_at"])
        previous_at = datetime.fromisoformat(previous_payload["capture_completed_at"])
        elapsed_minutes = (current_at - previous_at).total_seconds() / 60
        if elapsed_minutes <= 0:
            raise ValueError("snapshot times must increase")

    movers = []
    activity = []
    adv = dec = flat = 0
    for row in payload.get("rows", []):
        price = extract_num(row.get("price"))
        pre_close = extract_num(row.get("pre_close"))
        if price is None or pre_close in (None, 0):
            continue
        chg = (price / pre_close - 1) * 100
        if chg > 0:
            adv += 1
        elif chg < 0:
            dec += 1
        else:
            flat += 1
        item = {
            "code": safe_str(row.get("code")), "name": safe_str(row.get("name")),
            "chg": round(chg, 4), "price": price, "volume": row.get("amount_yi"),
            "turnover": None, "vol_ratio": None, "concepts": [],
        }
        movers.append(item)
        prior = prior_by_code.get(row.get("code"))
        if prior and elapsed_minutes:
            current_amount = extract_num(row.get("amount_yi"))
            prior_amount = extract_num(prior.get("amount_yi"))
            if current_amount is not None and prior_amount is not None:
                active = dict(item)
                active["amount_delta_yi"] = current_amount - prior_amount
                active["amount_rate_yi_per_minute"] = (
                    (current_amount - prior_amount) / elapsed_minutes
                )
                activity.append(active)
    valid = adv + dec + flat
    denominator = int(payload.get("expected_count", valid))
    activity.sort(key=lambda item: item["amount_rate_yi_per_minute"], reverse=True)
    return {
        "trusted": True,
        "breadth": {
            "adv": adv, "dec": dec, "flat": flat, "valid": valid,
            "denominator": denominator,
            "coverage_ratio": valid / denominator if denominator else 0.0,
        },
        "gainers": sorted(movers, key=lambda item: item["chg"], reverse=True)[:50],
        "losers": sorted(movers, key=lambda item: item["chg"])[:30],
        "activity": activity[:30],
        "limitations": limitations,
    }


def parse_breadth(raw):
    """解析市场宽度 → {adv, dec}"""
    ds = _datas(raw)
    if not ds:
        return {}
    row = ds[0]
    fm = build_field_map(row, BREADTH_CANDS)
    out = {}
    if "adv" in fm:
        out["adv"] = int(extract_num(row.get(fm["adv"])) or 0)
    if "dec" in fm:
        out["dec"] = int(extract_num(row.get(fm["dec"])) or 0)
    return out


# ──────────── 涨停生态解析（键名带 [YYYYMMDD] 后缀，按前缀匹配） ────────────

def is_limit_up_stock(stock):
    """涨幅是否达到涨停级别——按代码判断涨跌幅板（10cm/20cm/30cm 三档，留 0.2pp 容差）。
    ST（5cm）涨停达不到 9.8 阈值，不计数——涨停群归因以主流板为口径。"""
    chg = stock.get("chg")
    if chg is None:
        return False
    code = stock.get("code") or ""
    if code.startswith(("30", "68")):
        return chg >= 19.8  # 创业板/科创板 20cm
    if code.startswith(("4", "8", "92")):
        return chg >= 29.8  # 北交所 30cm
    return chg >= 9.8  # 主板 10cm


# 涨停归因过滤：市场权限/成分标签（非可交易概念板块）——归因计数剔除
LU_LABEL_FILTER = {"融资融券", "深股通", "沪股通", "转融券标的", "MSCI概念", "标普道琼斯A股", "富时罗素概念"}


def _pick(row, prefixes):
    """按前缀匹配取行值（问财涨停类字段键名形如「涨停家数[20260812]」）"""
    for k, v in row.items():
        if any(k.startswith(p) for p in prefixes):
            return v
    return None


def parse_limit_up_count(raw):
    """解析涨停家数 → int"""
    ds = _datas(raw)
    if not ds:
        return None
    v = _pick(ds[0], ["涨停家数"])
    return int(extract_num(v)) if v is not None else None


def parse_broken_boards(raw):
    """解析炸板清单 → [{name, price, chg, open_times, seal_minutes}]"""
    out = []
    for row in _datas(raw):
        name = safe_str(row.get("股票简称", ""))
        if not name:
            continue
        hours = extract_num(_pick(row, ["涨停封板时长"]))
        out.append({
            "name": name,
            "price": extract_num(row.get("最新价")),
            "chg": extract_num(_pick(row, ["涨跌幅", "最新涨跌幅"])),
            "open_times": int(extract_num(_pick(row, ["涨停开板次数"])) or 0),
            "seal_minutes": round(hours * 60) if hours else None,  # 小时→分钟
        })
    return out


def parse_lianban(raw):
    """解析连板股票 → [{name, days, label, seal_yi, reason, first_time, last_time}]"""
    out = []
    for row in _datas(raw):
        name = safe_str(row.get("股票简称", ""))
        if not name:
            continue
        seal = extract_num(_pick(row, ["涨停封单额"]))
        out.append({
            "name": name,
            "days": int(extract_num(_pick(row, ["连续涨停天数"])) or 0),
            "label": safe_str(_pick(row, ["几天几板"])),
            "seal_yi": round(seal / 1e8, 2) if seal else None,  # 元→亿
            "reason": safe_str(_pick(row, ["涨停原因"])),
            "first_time": safe_str(_pick(row, ["首次涨停时间"]))[-8:-3] if _pick(row, ["首次涨停时间"]) else "",
            "last_time": safe_str(_pick(row, ["最终涨停时间"]))[-8:-3] if _pick(row, ["最终涨停时间"]) else "",
        })
    return out


def parse_seal_top(raw):
    """解析封单额排行 → [{name, seal_yi, seal_minutes, price, chg}]"""
    out = []
    for row in _datas(raw):
        name = safe_str(row.get("股票简称", ""))
        if not name:
            continue
        seal = extract_num(_pick(row, ["涨停封单额"]))
        hours = extract_num(_pick(row, ["涨停封板时长"]))
        out.append({
            "name": name,
            "seal_yi": round(seal / 1e8, 2) if seal else None,
            "seal_minutes": round(hours * 60) if hours else None,
            "price": extract_num(row.get("最新价")),
            "chg": extract_num(_pick(row, ["涨跌幅", "最新涨跌幅"])),
        })
    return out


def parse_sector_hl(raw, sector_name):
    """解析板块当日高低点 → {high, low, chg} 或 None
    只认板块指数行（含「指数简称」键）；问财未识别板块名时返回成分股列表
    （含「股票简称」键）或美股指数（如「光纤[US]」）→ 一律过滤为 None。"""
    for row in _datas(raw):
        if not any(k in row for k in ("指数简称", "指数代码")):
            continue
        hi = extract_num(_pick(row, ["最高价"]))
        lo = extract_num(_pick(row, ["最低价"]))
        if hi is None and lo is None:
            continue
        return {
            "high": hi,
            "low": lo,
            "chg": extract_num(_pick(row, ["涨跌幅", "最新涨跌幅"])),
        }
    return None


def sector_name_variants(name):
    """板块高低点查询的候选名序列：问财对全名（「XX概念板块」/带括号名）
    返回成分股行而非板块指数行，简化名才返回指数行。
    候选顺序：原名 → 括号内简称（共封装光学(CPO) → CPO）→ 去概念/指数/行业后缀（光纤概念 → 光纤）。"""
    cands = [name]
    if "(" in name:
        inner = name.split("(")[1].rstrip(")")
        if inner:
            cands.append(inner)
    base = re.sub(r"(概念|指数|行业)$", "", name)
    if base != name:
        cands.append(base)
    return cands


_BACKGROUND_CACHE_LOCK = threading.Lock()
BACKGROUND_RETRY_MINUTES = 15
BACKGROUND_MAX_ATTEMPTS = 3


def _normalize_sector_name(name):
    value = re.sub(r"\s+", "", safe_str(name)).lower()
    return re.sub(r"(概念|指数|行业|板块)$", "", value)


def _sector_aliases(name):
    aliases = {_normalize_sector_name(name)}
    aliases.update(_normalize_sector_name(value) for value in sector_name_variants(name))
    return sorted(alias for alias in aliases if alias and alias != "—")


def _background_cache_path(date_str, kind):
    root = Path.home() / "Projects" / "radar-data" / date_str[:7] / date_str / "background"
    return root / f"{kind}.json"


def _new_background_state(date_str, kind):
    return {
        "schema_version": 2, "date": date_str, "kind": kind,
        "entries": {},
    }


def _read_background_state(path, date_str, kind):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if (state.get("schema_version") == 2 and state.get("date") == date_str
                and state.get("kind") == kind and isinstance(state.get("entries"), dict)):
            return state
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return _new_background_state(date_str, kind)


def _write_background_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.partial")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def background_cache_summary(date_str, *, paths=None):
    """Return key-free coverage/attempt/failure counts for the V2 status view."""
    cache_paths = list(paths) if paths is not None else [
        _background_cache_path(date_str, "sector-history"),
        _background_cache_path(date_str, "sector-windows"),
    ]
    covered = set()
    attempts = failures = no_data = 0
    for path in cache_paths:
        try:
            state = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            continue
        for key, entry in (state.get("entries") or {}).items():
            attempts += max(0, int(entry.get("attempts", 0) or 0))
            status = entry.get("status")
            if status == "success":
                covered.add(_normalize_sector_name(entry.get("name") or key))
            elif status == "failed":
                failures += 1
            elif status == "no_data":
                no_data += 1
        prewarm = state.get("prewarm") or {}
        attempts += max(0, int(prewarm.get("attempts", 0) or 0))
        if prewarm.get("status") == "failed":
            failures += 1
    return {
        "coverage_count": len(covered),
        "attempt_count": attempts,
        "failure_count": failures,
        "no_data_count": no_data,
    }


def _find_background_entry(state, name):
    wanted = set(_sector_aliases(name))
    for key, entry in state.get("entries", {}).items():
        aliases = set(entry.get("aliases", [])) | {key}
        if wanted & aliases:
            return key, entry
    return None, None


def _background_due(entry, now):
    if not entry:
        return True
    if entry.get("status") in {"success", "no_data"}:
        return False
    if int(entry.get("attempts", 0)) >= BACKGROUND_MAX_ATTEMPTS:
        return False
    last = entry.get("last_attempt_at")
    if not last:
        return True
    try:
        return now - datetime.fromisoformat(last) >= timedelta(minutes=BACKGROUND_RETRY_MINUTES)
    except ValueError:
        return True


def _record_background_attempt(state, name, now, *, value=None, failed=False):
    key, prior = _find_background_entry(state, name)
    key = key or _normalize_sector_name(name)
    entry = dict(prior or {})
    entry.update({
        "name": name,
        "aliases": sorted(set(entry.get("aliases", [])) | set(_sector_aliases(name))),
        "attempts": int(entry.get("attempts", 0)) + 1,
        "last_attempt_at": now.isoformat(),
    })
    if failed:
        entry["status"] = "failed"
        entry.pop("value", None)
    elif value:
        entry["status"] = "success"
        entry["value"] = value
    else:
        entry["status"] = "no_data"
        entry.pop("value", None)
    state["entries"][key] = entry
    return entry


def sector_lu_count(name, lu_map):
    """板块涨停家数：直接命中优先；否则按名称变体匹配（概念名含变体）取最大。
    不在 map = 归因到 0 家（涨停归因口径，涨停>50 家日部分缺失由 limit_up_attr.partial 标注）。"""
    if not name or not lu_map:
        return 0
    if name in lu_map:
        return lu_map[name]
    best = 0
    for v in sector_name_variants(name):
        for c, n in lu_map.items():
            if v and v in c and n > best:
                best = n
    return best


def fetch_sector_positions(sectors, date=None):
    """第二轮并发：领涨 TOP2 + 大单 TOP2 + 领跌 TOP1 板块补查当日高低点
    返回 {板块名: {high, low, chg}}；歧义板块（查不到板块行）为 None。
    大单 TOP2 保证资金主线（涨幅未必领前，如 CPO 大单 133 亿但涨幅第 4）被覆盖。"""
    date_str = date or datetime.now().strftime("%Y-%m-%d")
    day_word = "今日" if date_str == datetime.now().strftime("%Y-%m-%d") else date_str
    with_name = [s for s in sectors if s.get("name")]
    by_chg = sorted(with_name, key=lambda x: x.get("chg") or 0, reverse=True)
    by_flow = sorted(with_name, key=lambda x: x.get("dayu") or 0, reverse=True)
    names = []
    for s in list(by_chg[:2]) + list(by_flow[:2]) + (by_chg[-1:] if by_chg else []):
        n = s["name"]
        if n not in names:
            names.append(n)

    def fetch_one(n):
        """候选名依次查询，命中板块指数行即返回"""
        for cand in sector_name_variants(n):
            raw = _fetch(f"{cand}板块 {day_word}最高价 最低价 涨跌幅",
                         "sector", 3, f"sector_hl:{n}")
            parsed = parse_sector_hl(raw, n) if raw else None
            if parsed:
                return parsed
        return None

    out = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(fetch_one, n): n for n in names}
        for f in as_completed(futs):
            name = futs[f]
            try:
                out[name] = f.result(timeout=150)
            except Exception:
                out[name] = None
    return out


def parse_sector_history(raw):
    """解析板块近5日逐日序列 → {flow_5d: [(YYYYMMDD, 亿), ...], chg_5d: [(YYYYMMDD, %), ...]}
    只认含「大单净买入额[日期]」列的板块行；问财未识别时返回其他行 → None。"""
    for row in _datas(raw):
        if not any(re.match(r"大单净买入额\[\d{8}\]", k) for k in row):
            continue
        flow, chg = [], []
        for k, v in sorted(row.items()):
            m = re.match(r"大单净买入额\[(\d{8})\]", k)
            if m and isinstance(v, (int, float)):
                flow.append([m.group(1), _norm_to_yi(v)])
            m = re.match(r"涨跌幅\[(\d{8})\]", k)
            if m and isinstance(v, (int, float)):
                chg.append([m.group(1), round(v, 2)])
        if flow:
            return {"flow_5d": flow, "chg_5d": chg}
    return None


def fetch_sector_history(sectors, date=None, *, cache_path=None, now=None):
    """Complete immutable T-5..T-1 background only for newly relevant sectors."""
    now = now or datetime.now().astimezone()
    date_str = date or now.strftime("%Y-%m-%d")
    today = now.strftime("%Y-%m-%d")
    path = Path(cache_path) if cache_path else _background_cache_path(date_str, "sector-history")
    if date_str != today:
        return {}, [f"sector_history: 历史回放日期（{date_str}）不抓取多日背景（问财「近N日」锚定查询当日）"]

    names = []
    for sector in sectors:
        name = sector.get("name")
        if name and name not in names:
            names.append(name)

    with _BACKGROUND_CACHE_LOCK:
        state = _read_background_state(path, date_str, "sector-history")
    due = []
    for name in names:
        _key, entry = _find_background_entry(state, name)
        if _background_due(entry, now):
            due.append(name)

    def fetch_one(name):
        # Use one canonical query name; candidate-name retry would multiply quota use.
        query_name = sector_name_variants(name)[-1]
        raw = _fetch(
            f"{query_name}板块 近5个交易日 每日大单净买入额 涨跌幅",
            "sector", 3, f"sector_hist:{name}",
        )
        if raw is None:
            return "failed", None
        return "done", parse_sector_history(raw)

    fetched = {}
    if due:
        with ThreadPoolExecutor(max_workers=min(6, len(due))) as pool:
            futures = {pool.submit(fetch_one, name): name for name in due}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    fetched[name] = future.result(timeout=150)
                except Exception:
                    fetched[name] = ("failed", None)

    with _BACKGROUND_CACHE_LOCK:
        # Re-read before merge in case another acquisition completed concurrently.
        state = _read_background_state(path, date_str, "sector-history")
        for name, (status, value) in fetched.items():
            _record_background_attempt(
                state, name, now, value=value, failed=status == "failed"
            )
        _write_background_state(path, state)

    out, errors = {}, []
    for name in names:
        _key, entry = _find_background_entry(state, name)
        if entry and entry.get("status") == "success":
            out[name] = entry["value"]
        elif entry and entry.get("status") == "no_data":
            errors.append(f"sector_history:{name} 明确无数据")
        elif entry:
            errors.append(
                f"sector_history:{name} 失败 {entry.get('attempts', 0)}/{BACKGROUND_MAX_ATTEMPTS}"
            )
    return out, errors


# ──────────── 多窗口背景（20日位置 × 5日动量 × 3日动量 × 回撤 × 当日主力） ────────────

_WIN_DATE_RE = re.compile(r"\[(\d{8})(?:-(\d{8}))?\]")


def _win_span_days(m):
    """区间自然日跨度；单日或解析失败返回 None。"""
    if not m or not m.group(2):
        return None
    try:
        d1 = datetime.strptime(m.group(1), "%Y%m%d")
        d2 = datetime.strptime(m.group(2), "%Y%m%d")
        return (d2 - d1).days
    except ValueError:
        return None


def _classify_window_key(key):
    """窗口列分类 → 类别（chg_3d/chg_5d/chg_10d/chg_20d/drawdown/main_flow）或 None。

    自然日跨度 → 交易日窗口，跨周末用「右端日期星期」消解 span=4 歧义（周一坑）：
      - span ≤ 3          → 3日窗（周三~周五查询，周内连续 3 交易日）
      - span == 4 且 d2 周一/周二 → 3日窗（跨周末：周四/周五 + 本周一/二）
      - span == 4 且 d2 周三~周五 → 5日窗（周内连续 5 交易日，8-14 实测近5日 span=4）
      - span ≤ 7          → 5日窗（跨周末 [上周中..本周中] span=6，含 1 节假日 span=7）
      - span ≤ 17         → 10日窗（本脚本不查 10 日，仅兼容）
      - > 17              → 20日窗
    注意：span ≤ 5 阈值方案会把周五的 5日窗（span=4）误判为 3日窗，故弃用，改用星期消解。
    长假后首个交易日：3日窗 span 可达 8+ → 错位落入 10 日窗被丢弃 → 该板块窗口缺失降级（可接受，SKILL.md 注明）。"""
    kk = str(key)
    m = _WIN_DATE_RE.search(kk)
    if not m:
        return None
    base = _WIN_DATE_RE.sub("", kk)
    span = _win_span_days(m)
    # 单日 key（如 涨跌幅[20260817]）无右端日期 → 用自身日期作 weekday 基准；
    # wd 消解只在区间 key（span=4 跨周末歧义）时参与，单日 key 各分支不依赖 wd
    d2 = datetime.strptime(m.group(2) or m.group(1), "%Y%m%d")
    wd = d2.weekday()

    # 回撤两种口径：'回撤幅度[date]'（正值）与 '(收盘价[date]-最高价)/绝对值(最高价)'（负值 fraction）
    if "回撤" in kk or ("收盘价" in kk and "最高价" in kk):
        return "drawdown"
    if any(kw in base for kw in ("涨跌", "涨幅", "跌幅")):
        if span is None:
            return "chg_today"
        if span <= 3:
            return "chg_3d"
        if span == 4:
            return "chg_3d" if wd <= 1 else "chg_5d"
        if span <= 7:
            return "chg_5d"
        if span <= 17:
            return "chg_10d"
        return "chg_20d"
    if "主力" in base and ("买入额" in base or "净" in base):
        # 只保留当日主力（span=None）；区间主力列（近N日主力）本脚本不查，丢弃
        return "main_flow" if span is None else None
    return None


def parse_sector_windows(raw):
    """解析窗口查询 → {板块名: {chg_3d, chg_5d, chg_20d, drawdown, main_flow}, ...}
    丢弃当日涨幅列（live 值由帧内通道提供，避免快照冻结与帧值打架）。
    drawdown 两口径统一为 fraction 绝对值（'回撤幅度[date]' 若为百分比形态 → /100 防御）。"""
    ds = _datas(raw)
    if not ds:
        return {}
    out = {}
    for row in ds:
        name = None
        feats = {}
        for k, v in row.items():
            if any(kw in k for kw in ("指数简称", "板块简称", "简称", "名称")):
                name = safe_str(v)
                continue
            cat = _classify_window_key(k)
            if cat is None or cat == "chg_today":
                continue
            if cat == "drawdown":
                vv = extract_num(v)
                if vv is not None:
                    vv = abs(vv)
                    if vv > 1:
                        vv = vv / 100.0  # 百分比形态（如 1.93）→ fraction
                    feats["drawdown"] = round(vv, 4)
            elif cat == "main_flow":
                feats["main_flow"] = _norm_to_yi(extract_num(v))
            elif isinstance(v, (int, float)):
                feats[cat] = round(float(v), 2)
            else:
                vv = extract_num(v)
                if vv is not None:
                    feats[cat] = round(vv, 2)
        if name and feats:
            out[name] = feats
    return out


def fetch_sector_windows(date=None, *, sectors=None, cache_path=None, now=None):
    """Prewarm broad windows once, then complete only newly relevant sectors."""
    now = now or datetime.now().astimezone()
    date_str = date or now.strftime("%Y-%m-%d")
    today = now.strftime("%Y-%m-%d")
    path = Path(cache_path) if cache_path else _background_cache_path(date_str, "sector-windows")
    if date_str != today:
        return {}, [f"sector_windows: 历史回放日期（{date_str}）不抓取多窗口背景（问财「近N日」锚定查询当日）"]

    names = []
    for sector in sectors or []:
        name = sector.get("name")
        if name and name not in names:
            names.append(name)

    with _BACKGROUND_CACHE_LOCK:
        state = _read_background_state(path, date_str, "sector-windows")
    prewarm = state.get("prewarm")
    if _background_due(prewarm, now):
        jobs = [
            (("概念板块 今日涨幅排名前40 近3日涨跌幅 近5日涨跌幅 近20日涨跌幅 距20日最高点回撤幅度 主力资金净流入",
              "sector", 40), "sector_windows:gain"),
            (("概念板块 今日跌幅排名前15 近3日涨跌幅 近5日涨跌幅 近20日涨跌幅 距20日最高点回撤幅度",
              "sector", 15), "sector_windows:loss"),
        ]
        prewarmed = {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {pool.submit(_fetch, q, domain, limit, channel): channel
                       for (q, domain, limit), channel in jobs}
            for future in as_completed(futures):
                try:
                    raw = future.result(timeout=60)
                except Exception:
                    raw = None
                if raw:
                    prewarmed.update(parse_sector_windows(raw))
        with _BACKGROUND_CACHE_LOCK:
            state = _read_background_state(path, date_str, "sector-windows")
            prior = state.get("prewarm") or {}
            state["prewarm"] = {
                "status": "success" if prewarmed else "failed",
                "attempts": int(prior.get("attempts", 0)) + 1,
                "last_attempt_at": now.isoformat(),
            }
            for name, value in prewarmed.items():
                key, entry = _find_background_entry(state, name)
                key = key or _normalize_sector_name(name)
                state["entries"][key] = {
                    "name": name, "aliases": _sector_aliases(name), "status": "success",
                    "attempts": int((entry or {}).get("attempts", 0)),
                    "last_attempt_at": now.isoformat(), "value": value,
                    "source": "prewarm",
                }
            _write_background_state(path, state)

    due = []
    for name in names:
        _key, entry = _find_background_entry(state, name)
        if _background_due(entry, now):
            due.append(name)

    def fetch_one(name):
        query_name = sector_name_variants(name)[-1]
        raw = _fetch(
            f"{query_name}板块 近3日涨跌幅 近5日涨跌幅 近20日涨跌幅 距20日最高点回撤幅度",
            "sector", 3, f"sector_window:{name}",
        )
        if raw is None:
            return "failed", None
        parsed = parse_sector_windows(raw)
        if name in parsed:
            return "done", parsed[name]
        for alias in sector_name_variants(name):
            if alias in parsed:
                return "done", parsed[alias]
        return "done", next(iter(parsed.values()), None)

    fetched = {}
    if due:
        with ThreadPoolExecutor(max_workers=min(6, len(due))) as pool:
            futures = {pool.submit(fetch_one, name): name for name in due}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    fetched[name] = future.result(timeout=60)
                except Exception:
                    fetched[name] = ("failed", None)
        with _BACKGROUND_CACHE_LOCK:
            state = _read_background_state(path, date_str, "sector-windows")
            for name, (status, value) in fetched.items():
                _record_background_attempt(
                    state, name, now, value=value, failed=status == "failed"
                )
            _write_background_state(path, state)

    out = {
        entry.get("name", key): entry["value"]
        for key, entry in state.get("entries", {}).items()
        if entry.get("status") == "success" and entry.get("value")
    }
    errors = []
    for name in names:
        _key, entry = _find_background_entry(state, name)
        if entry and entry.get("status") == "success":
            out[name] = entry["value"]
        elif entry and entry.get("status") == "no_data":
            errors.append(f"sector_windows:{name} 明确无数据")
        elif entry:
            errors.append(
                f"sector_windows:{name} 失败 {entry.get('attempts', 0)}/{BACKGROUND_MAX_ATTEMPTS}"
            )
    if state.get("prewarm", {}).get("status") == "failed":
        errors.append("sector_windows 批量预热失败，已按候选板块补查")
    return out, errors


def compute_sector_features(all_sectors, windows, sector_history):
    """形态特征（只报事实，不定性）——三窗口（20日位置/5日动量/当日帧内）+ 四派生（回撤距离/价资背离/资金差分/3日资金连续）。

    覆盖 surge TOP15 ∪ slump TOP15；名称匹配先原名再 sector_name_variants 变体。
    live 值（chg/main）随帧更新；窗口值（chg_3d/5d/20d/drawdown）日内不变（缓存快照）。
    main 两口径规则：帧内主力优先（live），缺失 → 窗口快照主力兜底；两口径不一致本身即证据。
    div（价资背离）只用主力口径，不拿大单凑；main 缺失 → None。
    flow_3d_sum/flow_5d_sum/flow_diff/flow_cont 派生自 sector_history 逐日序列（仅 surge TOP5+slump TOP3 有序列）。

    返回 (features, missing)：features = {板块名: {...}}；missing = 在榜但无窗口数据的板块名列表。"""
    sorted_by_chg = sorted(all_sectors, key=lambda x: x.get("chg") or 0, reverse=True)
    surge = [s for s in sorted_by_chg if (s.get("chg") or 0) > 0][:15]
    slump = sorted([s for s in sorted_by_chg if (s.get("chg") or 0) < 0][:15], key=lambda x: x.get("chg") or 0)
    targets = surge + slump

    def win(name):
        if name in windows:
            return windows[name]
        for cand in sector_name_variants(name):
            if cand in windows:
                return windows[cand]
        return None

    out, missing = {}, []
    for s in targets:
        name = s.get("name")
        if not name:
            continue
        w = win(name)
        f = {
            "chg": s.get("chg"),
            "main": s.get("main"),
            "chg_20d": None, "chg_5d": None, "chg_3d": None, "drawdown": None,
            "main_3d_sum": None, "main_5d_sum": None,
            "flow_diff": None, "flow_cont": 0,
            "div": None, "flow_5d": None,
        }
        if w:
            f["chg_20d"] = w.get("chg_20d")
            f["chg_5d"] = w.get("chg_5d")
            f["chg_3d"] = w.get("chg_3d")
            f["drawdown"] = w.get("drawdown")
            if f["main"] is None:
                f["main"] = w.get("main_flow")  # 帧内主力缺失 → 窗口快照兜底（快照口径）
        else:
            missing.append(name)

        # 5日逐日序列 → 3日/5日资金和 + 差分（近2日和 − 前3日和）+ 末段同号连续（cap 3）
        hist = sector_history.get(name)
        flow5 = (hist or {}).get("flow_5d") or []
        if flow5:
            f["flow_5d"] = flow5
            vals = [v for _, v in flow5]  # 按日期升序
            if len(vals) >= 3:
                f["main_3d_sum"] = round(sum(vals[-3:]), 2)
            if len(vals) >= 5:
                f["main_5d_sum"] = round(sum(vals[-5:]), 2)
                # 日均差（量纲一致）：近2日日均 − 前3日日均
                # 注：原方案「近2日和 − 前3日和」量纲不等（2日累计 vs 3日累计），对日均稳定的
                # 温和流入序列恒为负 → 系统性掩盖「资金回补」信号，修正为日均差
                f["flow_diff"] = round(sum(vals[-2:]) / 2 - sum(vals[-5:-2]) / 3, 2)
            if vals:
                sign = 1 if vals[-1] > 0 else (-1 if vals[-1] < 0 else 0)
                if sign != 0:
                    cont = 0
                    for v in reversed(vals):
                        if v != 0 and (v > 0) == (sign > 0):
                            cont += 1
                            if cont >= 3:
                                break
                        else:
                            break
                    f["flow_cont"] = cont

        # 价资背离（主力口径；噪声守卫：|chg|<0.5 或 |main|<1亿 → None）
        chg, main = f["chg"], f["main"]
        if chg is not None and main is not None and abs(chg) >= 0.5 and abs(main) >= 1:
            if chg > 0:
                f["div"] = "涨入" if main > 0 else "涨撤"
            else:
                f["div"] = "跌入" if main > 0 else "跌撤"

        out[name] = f
    return out, missing


def map_leaders(gainers, leader_sectors, lianban, flow_in_kings):
    """龙头归因：候选池 = 涨幅前排 ∪ 大单前排（涨幅前50 多为涨停股，会漏掉「温和涨幅+巨额大单」的资金龙）。
    按「所属概念」归到目标板块；大单从 flow_in_kings 通道取（涨幅榜查询不保证返回大单列）。
    排序口径：连板天数 > 大单流入 > 涨幅（连板高度是 A 股龙头第一判据）。
    返回 {板块名: [{name, chg, dayu, lianban}]}（每板块前 3，归不到则为空列表）。"""
    lianban_map = {}
    for l in lianban:
        nm = l.get("name")
        if nm:
            lianban_map[nm] = l.get("days") or 0
    pool, seen = [], set()
    for s in list(gainers) + list(flow_in_kings):
        nm = s.get("name")
        if nm and nm not in seen:
            seen.add(nm)
            pool.append(s)
    out = {}
    for s in leader_sectors:
        sname = s.get("name")
        if not sname:
            continue
        variants = sector_name_variants(sname)
        members = []
        for g in pool:
            concepts = g.get("concepts") or []
            if any(any(v and v in c for c in concepts) for v in variants):
                members.append(g)
        members.sort(
            key=lambda g: (lianban_map.get(g.get("name"), 0), g.get("dayu") or 0, g.get("chg") or 0),
            reverse=True,
        )
        out[sname] = [
            {"name": m.get("name"), "chg": m.get("chg"), "dayu": m.get("dayu"),
             "lianban": lianban_map.get(m.get("name"), 0)}
            for m in members[:3]
        ]
    return out


# ──────────── 6维异常检测 ────────────

def detect_market_pulse(indices, breadth):
    """大盘异动检测 → alerts[]"""
    alerts = []
    # 指数突然波动
    for idx in indices:
        chg = idx.get("chg")
        name = idx.get("display", idx.get("name", "?"))
        if chg is not None:
            if abs(chg) >= INDEX_SUDDEN_MOVE:
                direction = "急涨" if chg > 0 else "急跌"
                severity = "high" if abs(chg) >= 3 else "medium"
                alerts.append({
                    "type": "index_sudden_move",
                    "severity": severity,
                    "desc": f"{name} {direction} {chg:+.2f}%",
                    "chg": chg,
                    "index": name,
                })
    # 涨跌比极端
    if breadth.get("adv") and breadth.get("dec"):
        adv, dec = breadth["adv"], breadth["dec"]
        if dec > 0:
            ratio = adv / dec
            if ratio >= BREADTH_EXTREME_RATIO:
                alerts.append({
                    "type": "breadth_extreme",
                    "severity": "medium",
                    "desc": f"涨跌比 {ratio:.1f}:1，极度偏多（涨{adv}/跌{dec}）",
                    "adv": adv, "dec": dec, "ratio": round(ratio, 2),
                })
        if adv > 0:
            ratio = dec / adv
            if ratio >= BREADTH_EXTREME_RATIO:
                alerts.append({
                    "type": "breadth_extreme",
                    "severity": "medium",
                    "desc": f"涨跌比 1:{ratio:.1f}，极度偏空（涨{adv}/跌{dec}）",
                    "adv": adv, "dec": dec, "ratio": round(1/ratio, 2),
                })
    return alerts


def detect_sector_rotation(sectors):
    """板块轮动检测 → alerts[]"""
    alerts = []
    for sec in sectors:
        chg = sec.get("chg")
        dayu = sec.get("dayu")
        name = sec.get("name", "?")
        if chg is None:
            continue
        if chg >= SECTOR_SURGE:
            alerts.append({
                "type": "sector_surge",
                "severity": "high",
                "desc": f"{name} 暴涨 +{chg:.2f}%",
                "chg": chg, "sector": name,
            })
        if chg <= SECTOR_SLUMP:
            alerts.append({
                "type": "sector_slump",
                "severity": "high",
                "desc": f"{name} 暴跌 {chg:.2f}%",
                "chg": chg, "sector": name,
            })
        if dayu is not None and dayu >= SECTOR_FLOW_IN:
            alerts.append({
                "type": "capital_flow_extreme",
                "severity": "high",
                "desc": f"{name} 大单净流入 {dayu:.2f}亿（>20亿）",
                "flow": dayu, "sector": name,
            })
        elif dayu is not None and dayu >= SECTOR_FLOW_SMALL_IN:
            alerts.append({
                "type": "capital_flow_small",
                "severity": "medium",
                "desc": f"{name} 大单净流入 {dayu:.2f}亿（{SECTOR_FLOW_SMALL_IN}-{SECTOR_FLOW_IN}亿启动档）",
                "flow": dayu, "sector": name,
            })
        if dayu is not None and dayu <= SECTOR_FLOW_OUT:
            alerts.append({
                "type": "capital_flow_extreme",
                "severity": "high",
                "desc": f"{name} 大单净流出 {abs(dayu):.2f}亿（>{abs(SECTOR_FLOW_OUT)}亿）",
                "flow": dayu, "sector": name,
            })
    return alerts


def detect_volume_price(stocks):
    """量价异动检测 → alerts[]"""
    alerts = []
    for st in stocks:
        name = st.get("name", "?")
        code = st.get("code", "")
        chg = st.get("chg")
        turnover = st.get("turnover")
        vol_ratio = st.get("vol_ratio")
        vol = st.get("volume")

        # 量比 >5x
        if vol_ratio is not None and vol_ratio >= VOL_SURGE_5X:
            severity = "high" if chg and abs(chg) >= 3 else "medium"
            alerts.append({
                "type": "volume_surge",
                "severity": severity,
                "desc": f"{name}({code}) 量比 {vol_ratio:.1f}x，{'涨' if (chg or 0) >= 0 else '跌'}{abs(chg or 0):.2f}%",
                "stock": name, "code": code, "vol_ratio": vol_ratio, "chg": chg,
            })

        # 高换手 + 大波动
        if turnover is not None and chg is not None:
            if turnover >= TURNOVER_HIGH and abs(chg) >= 5:
                alerts.append({
                    "type": "high_turnover_move",
                    "severity": "high",
                    "desc": f"{name}({code}) 换手 {turnover:.1f}% + {chg:+.2f}%",
                    "stock": name, "code": code, "turnover": turnover, "chg": chg,
                })

        # 异常放量但价格不动
        if vol_ratio is not None and chg is not None:
            if vol_ratio >= ABNORMAL_VOL_MULT and abs(chg) < 1:
                alerts.append({
                    "type": "abnormal_volume_no_move",
                    "severity": "medium",
                    "desc": f"{name}({code}) 量比 {vol_ratio:.1f}x 但价格仅 {chg:+.2f}%（潜在变盘）",
                    "stock": name, "code": code, "vol_ratio": vol_ratio, "chg": chg,
                })

        # 突破放量
        if chg is not None and chg >= BREAKOUT_CHG and vol_ratio is not None and vol_ratio >= BREAKOUT_VOL_MULT:
            alerts.append({
                "type": "breakout_volume",
                "severity": "high",
                "desc": f"{name}({code}) 放量突破 +{chg:.2f}% 量比 {vol_ratio:.1f}x",
                "stock": name, "code": code, "chg": chg, "vol_ratio": vol_ratio,
            })

    return alerts


def detect_capital_flow(flow_in, flow_out):
    """资金异动检测 → alerts[]"""
    alerts = []

    # Top10 大单集中度
    total_in = sum(s.get("dayu", 0) or 0 for s in flow_in[:10])
    if total_in >= FLOW_CONCENTRATION:
        alerts.append({
            "type": "flow_concentration",
            "severity": "high",
            "desc": f"Top10 大单净买入合计 {total_in:.2f}亿（>50亿），资金高度集中",
            "total_flow": round(total_in, 2),
        })

    # 暗盘吸筹（涨日 + 暗盘>2亿）
    for st in flow_in:
        name = st.get("name", "?")
        code = st.get("code", "")
        anpo = st.get("anpo")
        chg = st.get("chg")
        if anpo is not None and anpo >= DARKPOOL_ACCUM and (chg or 0) > 0:
            alerts.append({
                "type": "darkpool_accum",
                "severity": "medium",
                "desc": f"{name}({code}) 暗盘吸筹 {anpo:.2f}亿，涨幅 {chg:+.2f}%",
                "stock": name, "code": code, "anpo": anpo, "chg": chg,
            })

    return alerts


def detect_stock_movers(gainers, losers, volume_surge):
    """个股异动检测 → alerts[]"""
    alerts = []

    # 涨幅异常
    for st in gainers[:10]:
        chg = st.get("chg")
        vol_ratio = st.get("vol_ratio")
        name = st.get("name", "?")
        code = st.get("code", "")
        if chg is not None and chg >= GAINER_OUTLIER:
            has_vol = vol_ratio is not None and vol_ratio >= GAINER_VOL_MULT
            alerts.append({
                "type": "gainer_outlier",
                "severity": "high" if has_vol else "medium",
                "desc": f"{name}({code}) 暴涨 +{chg:.2f}%{' · 放量' if has_vol else ''}",
                "stock": name, "code": code, "chg": chg,
            })

    # 跌幅异常
    for st in losers[:10]:
        chg = st.get("chg")
        vol_ratio = st.get("vol_ratio")
        name = st.get("name", "?")
        code = st.get("code", "")
        if chg is not None and chg <= LOSER_OUTLIER:
            has_vol = vol_ratio is not None and vol_ratio >= GAINER_VOL_MULT
            alerts.append({
                "type": "loser_outlier",
                "severity": "high" if has_vol else "medium",
                "desc": f"{name}({code}) 暴跌 {chg:.2f}%{' · 放量' if has_vol else ''}",
                "stock": name, "code": code, "chg": chg,
            })

    # 换手之王
    for st in volume_surge:
        turnover = st.get("turnover")
        name = st.get("name", "?")
        code = st.get("code", "")
        if turnover is not None and turnover >= TURNOVER_KING:
            alerts.append({
                "type": "turnover_king",
                "severity": "low",
                "desc": f"{name}({code}) 换手率 {turnover:.1f}%（>25%）",
                "stock": name, "code": code, "turnover": turnover,
            })

    return alerts


def detect_composite(all_alerts, sectors, indices):
    """综合异动 — 跨维度交叉验证 → alerts[]"""
    alerts = []
    severity_map = {"critical": 4, "high": 3, "medium": 2, "low": 1}

    # 板块+个股共振：同一板块3只以上触发
    sector_stock_count = {}
    for a in all_alerts:
        sector = a.get("sector", "")
        if sector:
            sector_stock_count[sector] = sector_stock_count.get(sector, 0) + 1
    for sector, count in sector_stock_count.items():
        if count >= 3:
            alerts.append({
                "type": "sector_stock_alignment",
                "severity": "high",
                "desc": f"板块共振：{sector} 板块内 {count} 只个股触发异动",
                "sector": sector, "count": count,
            })

    # 资金流 + 价格共振：同板块 dayu>10亿 AND chg>+3%
    for sec in sectors:
        dayu = sec.get("dayu")
        chg = sec.get("chg")
        name = sec.get("name", "?")
        if dayu is not None and chg is not None:
            if dayu >= 10 and chg >= 3:
                alerts.append({
                    "type": "flow_price_resonance",
                    "severity": "high",
                    "desc": f"{name} 大单 {dayu:.2f}亿 + 涨幅 {chg:+.2f}%，资金+价格共振",
                    "sector": name, "flow": dayu, "chg": chg,
                })

    # 宽度+量+指数三重共振
    pulse_high = [a for a in all_alerts if a.get("severity") == "high" and a.get("type", "").startswith("index")]
    breadth_high = [a for a in all_alerts if a.get("type") == "breadth_extreme"]
    vol_high = [a for a in all_alerts if a.get("type") == "volume_surge"]
    if pulse_high and breadth_high and len(vol_high) >= 3:
        alerts.append({
            "type": "triple_resonance",
            "severity": "critical",
            "desc": "⚠️ 指数异动+宽度极端+量能异常三重共振，市场可能进入关键时刻",
        })

    return alerts


# ──────────── 构建最终 radar JSON ────────────

def _merge_snapshot_movers(primary, provider):
    """Keep TDX price ordering while adding provider-only concept/seal fields."""
    by_code = {safe_str(item.get("code")).split(".")[0][:6]: item for item in provider
               if item.get("code")}
    by_name = {item.get("name"): item for item in provider if item.get("name")}
    out = []
    for item in primary:
        merged = dict(item)
        extra = by_code.get(safe_str(item.get("code")).split(".")[0][:6]) or by_name.get(item.get("name")) or {}
        for field in ("concepts", "seal_yi", "seal_minutes"):
            if field in extra:
                merged[field] = extra[field]
        out.append(merged)
    return out


def _seal_top_from_gainers(provider_gainers):
    rows = []
    for item in provider_gainers:
        if item.get("seal_yi") is None:
            continue
        rows.append({
            "name": item.get("name", "?"), "seal_yi": item.get("seal_yi"),
            "seal_minutes": item.get("seal_minutes"), "price": item.get("price"),
            "chg": item.get("chg"),
        })
    return sorted(rows, key=lambda item: item.get("seal_yi") or 0, reverse=True)


def build_auction_radar_json(date, auction_payload):
    """Build a deliberately non-actionable auction snapshot.

    Auction estimates are useful for candidate discovery but are not a substitute
    for the 09:30 continuous-market confirmation frame.
    """
    results = auction_payload.get("results", auction_payload)
    leaders = parse_stocks(results.get("auction_leaders"))
    limits = parse_stocks(results.get("auction_limit_candidates"))
    return {
        "schema_version": 2,
        "capture_profile": "AUCTION_LIGHT",
        "meta": {"date": date, "query_budget_increment": auction_payload.get("query_budget_increment", {})},
        "auction": {
            "leaders": leaders[:30],
            "limit_candidates": limits[:30],
            "limitations": [
                "集合竞价虚拟结果仍可在09:25前被新增申报改变",
                "仅作预警与候选发现；09:30连续竞价确认前不得生成行动信号",
            ],
        },
        "fetch_errors": list(auction_payload.get("fetch_errors", [])),
        "query_budget_increment": auction_payload.get("query_budget_increment", {}),
    }


def build_radar_json(date, results, snapshot_derived=None):
    """组装完整的 radar JSON"""
    # 解析
    indices = parse_indices(results.get("indices"))
    # 板块榜三路合并（去重）：涨幅前30 + 跌幅前15 + 大单前15——
    # 大单榜捕获「涨幅榜外的大单极端」（涨幅温和但资金猛的方向，如存储 +24.9亿 但 +1.34% 排不进前30）
    _sectors = (parse_sectors(results.get("all_sectors"))
                + parse_sectors(results.get("sector_losers"))
                + parse_sectors(results.get("sector_flow_board")))
    seen = set()
    all_sectors = []
    for _s in _sectors:
        _n = _s.get("name")
        if _n and _n not in seen:
            seen.add(_n)
            all_sectors.append(_s)
    provider_gainers = parse_stocks(results.get("top_gainers"))
    derived = snapshot_derived or {}
    if derived.get("trusted"):
        top_gainers = _merge_snapshot_movers(derived.get("gainers", []), provider_gainers)
        top_losers = list(derived.get("losers", []))
        volume_surge = list(derived.get("activity", []))
        breadth = dict(derived.get("breadth", {}))
        cross_section_source = "tdx_market_snapshot"
        cross_section_limitations = list(derived.get("limitations", []))
    else:
        # Wencai top-gainers remains a provider-exclusive supplement for concept/seal
        # fields, never a fallback price ordering when the TDX cross-section is untrusted.
        top_gainers = []
        top_losers = []
        volume_surge = []
        breadth = {}
        cross_section_source = "unavailable"
        cross_section_limitations = list(
            derived.get("limitations") or ["CROSS_SECTION_NOT_SUPPLIED"]
        )
    flow_in_kings = parse_stocks(results.get("flow_in_kings"))
    flow_out_kings = parse_stocks(results.get("flow_out_kings"))
    dark_pool_in = parse_stocks(results.get("dark_pool_in"))
    dark_pool_out = parse_stocks(results.get("dark_pool_out"))
    limit_up_count = parse_limit_up_count(results.get("limit_up_count"))
    broken_boards = parse_broken_boards(results.get("broken_boards"))
    lianban = parse_lianban(results.get("lianban"))
    seal_top = _seal_top_from_gainers(provider_gainers)

    # 涨停归因：涨幅前50 中涨停个股按所属概念计数（数据派生自 top_gainers，零新增查询；
    # 涨停>50 家日涨幅前50 覆盖不全 → limit_up_attr.partial 标注，不静默截断）
    # 过滤市场权限类标签（融资融券/股通）——非可交易概念，归因进真实概念板块即可
    limit_up_by_sector = {}
    lu_attr_count = 0
    for g in provider_gainers:
        if is_limit_up_stock(g):
            lu_attr_count += 1
            for c in g.get("concepts") or []:
                if c and c not in LU_LABEL_FILTER:
                    limit_up_by_sector[c] = limit_up_by_sector.get(c, 0) + 1
    limit_up_by_sector = dict(sorted(limit_up_by_sector.items(), key=lambda kv: -kv[1]))
    lu_partial = (lu_attr_count < limit_up_count) if limit_up_count is not None else None

    # 6维检测
    pulse_alerts = detect_market_pulse(indices, breadth)
    sector_alerts = detect_sector_rotation(all_sectors)
    vp_alerts = detect_volume_price(volume_surge)
    flow_alerts = detect_capital_flow(flow_in_kings, flow_out_kings)
    mover_alerts = detect_stock_movers(top_gainers, top_losers, volume_surge)

    all_alerts = pulse_alerts + sector_alerts + vp_alerts + flow_alerts + mover_alerts
    composite_alerts = detect_composite(all_alerts, all_sectors[:30], indices)

    # 按维度分组
    anomaly_heatmap = [
        {
            "name": "大盘异动",
            "key": "market_pulse",
            "alert_count": len(pulse_alerts),
            "max_severity": max([a["severity"] for a in pulse_alerts], key=lambda s: {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(s, 0)) if pulse_alerts else "low",
            "alerts": pulse_alerts,
        },
        {
            "name": "板块轮动",
            "key": "sector_rotation",
            "alert_count": len(sector_alerts),
            "max_severity": max([a["severity"] for a in sector_alerts], key=lambda s: {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(s, 0)) if sector_alerts else "low",
            "alerts": sector_alerts,
        },
        {
            "name": "量价异动",
            "key": "volume_price",
            "alert_count": len(vp_alerts),
            "max_severity": max([a["severity"] for a in vp_alerts], key=lambda s: {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(s, 0)) if vp_alerts else "low",
            "alerts": vp_alerts,
        },
        {
            "name": "资金异动",
            "key": "capital_flow",
            "alert_count": len(flow_alerts),
            "max_severity": max([a["severity"] for a in flow_alerts], key=lambda s: {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(s, 0)) if flow_alerts else "low",
            "alerts": flow_alerts,
        },
        {
            "name": "个股异动",
            "key": "stock_movers",
            "alert_count": len(mover_alerts),
            "max_severity": max([a["severity"] for a in mover_alerts], key=lambda s: {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(s, 0)) if mover_alerts else "low",
            "alerts": mover_alerts,
        },
        {
            "name": "综合异动",
            "key": "composite",
            "alert_count": len(composite_alerts),
            "max_severity": max([a["severity"] for a in composite_alerts], key=lambda s: {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(s, 0)) if composite_alerts else "low",
            "alerts": composite_alerts,
        },
    ]

    # 总评
    total_alerts = len(all_alerts) + len(composite_alerts)
    critical_count = len([a for a in all_alerts + composite_alerts if a["severity"] == "critical"])
    high_count = len([a for a in all_alerts + composite_alerts if a["severity"] == "high"])

    # 板块排序：涨幅 top / 跌幅 top
    sorted_by_chg = sorted(all_sectors, key=lambda x: x.get("chg") or 0, reverse=True)
    surge_sectors = [s for s in sorted_by_chg if (s.get("chg") or 0) > 0][:15]
    slump_sectors = [s for s in sorted_by_chg if (s.get("chg") or 0) < 0][:15]
    slump_sectors.sort(key=lambda x: x.get("chg") or 0)

    # 多日背景：surge TOP5 + slump TOP3 近 5 日逐日大单/涨幅；按新增候选补齐并缓存
    history_sectors = surge_sectors[:5] + slump_sectors[:3]
    sector_history, hist_errors = fetch_sector_history(history_sectors, date)

    # 多窗口背景：首个有效窗口批量预热；其后只为新增候选补齐 3/5/20 日位置与回撤
    sector_windows, win_errors = fetch_sector_windows(
        date, sectors=surge_sectors + slump_sectors
    )
    # 背景通道独立错误（不触发 exit 1 门禁——背景失败 = 降级纯日内判定；首波取数崩了才中止）
    bg_errors = hist_errors + win_errors
    # 形态特征：surge TOP15 ∪ slump TOP15（脚本只报事实，形态定性归 LLM）
    sector_features, missing_names = compute_sector_features(all_sectors, sector_windows, sector_history)

    # 龙头归因：涨幅 TOP3 + 大单 TOP3 板块的前排标的（数据派生自 top_gainers，零额外查询）
    leader_sectors, seen_names = [], set()
    for s in list(sorted_by_chg[:3]) + list(sorted(all_sectors, key=lambda x: x.get("dayu") or 0, reverse=True)[:3]):
        if s.get("name") and s["name"] not in seen_names:
            seen_names.add(s["name"])
            leader_sectors.append(s)
    sector_leaders = map_leaders(provider_gainers, leader_sectors, lianban, flow_in_kings)

    # 资金王排序
    flow_in_sorted = sorted(flow_in_kings, key=lambda x: x.get("dayu") or 0, reverse=True)[:10]
    flow_out_sorted = sorted(flow_out_kings, key=lambda x: x.get("dayu") or 0)[:10]

    radar = {
        "meta": {
            "date": date,
            "weekday": datetime.strptime(date, "%Y-%m-%d").strftime("%A"),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "version": "1.0",
            "cross_section_source": cross_section_source,
            "cross_section_limitations": cross_section_limitations,
        },
        "market_pulse": {
            "indices": [{
                "name": i.get("display", i.get("name", "?")),
                "key": i.get("name", "?"),
                "price": i.get("price"),
                "chg": i.get("chg"),
                "volume": i.get("volume"),
                "high": i.get("high"),
                "low": i.get("low"),
                "color_class": "c-up" if (i.get("chg") or 0) >= 0 else "c-down",
            } for i in indices],
            "breadth": breadth,
            "limit_up_count": limit_up_count,
            "broken_boards": broken_boards[:5],
            "lianban": lianban[:5],
            "seal_top": seal_top[:5],
            "alerts": pulse_alerts,
        },
        "anomaly_heatmap": anomaly_heatmap,
        "sector_rotation": {
            "surge": [{
                "name": s.get("name", "?"),
                "chg": s.get("chg"),
                "dayu": s.get("dayu"),
                "volume": s.get("volume"),
                "lu": sector_lu_count(s.get("name"), limit_up_by_sector),
                "high": s.get("high"),
                "low": s.get("low"),
            } for s in surge_sectors],
            "slump": [{
                "name": s.get("name", "?"),
                "chg": s.get("chg"),
                "dayu": s.get("dayu"),
                "volume": s.get("volume"),
                "lu": sector_lu_count(s.get("name"), limit_up_by_sector),
                "high": s.get("high"),
                "low": s.get("low"),
            } for s in slump_sectors],
            "alerts": sector_alerts,
        },
        # 资金榜是盘中候选发现层，不等同于板块结论。保留 Top 5，
        # 后续由跨帧变化和主线归并决定是否送入评估。
        "sector_ranking": {
            "net_inflow": [{
                "name": s.get("name", "?"), "dayu": s.get("dayu"), "chg": s.get("chg"),
            } for s in sorted(all_sectors, key=lambda x: x.get("dayu") or 0, reverse=True)[:5]],
            "net_outflow": [{
                "name": s.get("name", "?"), "dayu": s.get("dayu"), "chg": s.get("chg"),
            } for s in sorted(all_sectors, key=lambda x: x.get("dayu") or 0)[:5]],
            # 仅供本地跨帧计算边际改善/恶化，不会整体进入 LLM packet。
            "observed": [{
                "name": s.get("name", "?"), "dayu": s.get("dayu"), "chg": s.get("chg"),
            } for s in all_sectors],
        },
        "volume_price": {
            "anomalies": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "chg": s.get("chg"),
                "price": s.get("price"),
                "turnover": s.get("turnover"),
                "vol_ratio": s.get("vol_ratio"),
                "amount_rate_yi_per_minute": s.get("amount_rate_yi_per_minute"),
                "amount_delta_yi": s.get("amount_delta_yi"),
                "volume": s.get("volume"),
                "dayu": s.get("dayu"),
            } for s in volume_surge[:20]],
            "alerts": vp_alerts,
        },
        "capital_flow": {
            "flow_in_kings": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "dayu": s.get("dayu"),
                "chg": s.get("chg"),
                "turnover": s.get("turnover"),
            } for s in flow_in_sorted],
            "flow_out_kings": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "dayu": s.get("dayu"),
                "chg": s.get("chg"),
                "turnover": s.get("turnover"),
            } for s in flow_out_sorted],
            "alerts": flow_alerts,
        },
        "dark_pool": {
            "in": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "chg": s.get("chg"),
                "dark_yi": s.get("anpo"),
            } for s in dark_pool_in[:30]],
            "out": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "chg": s.get("chg"),
                "dark_yi": s.get("anpo"),
            } for s in dark_pool_out[:30]],
        },
        "stock_movers": {
            "gainers": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "chg": s.get("chg"),
                "price": s.get("price"),
                "turnover": s.get("turnover"),
                "dayu": s.get("dayu"),
                "vol_ratio": s.get("vol_ratio"),
            } for s in top_gainers[:15]],
            "losers": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "chg": s.get("chg"),
                "price": s.get("price"),
                "turnover": s.get("turnover"),
                "dayu": s.get("dayu"),
            } for s in top_losers[:15]],
            "turnover_kings": [{
                "code": s.get("code", ""),
                "name": s.get("name", "?"),
                "turnover": s.get("turnover"),
                "chg": s.get("chg"),
                "price": s.get("price"),
            } for s in sorted(volume_surge, key=lambda x: x.get("turnover") or 0, reverse=True)[:10]],
            "alerts": mover_alerts,
        },
        "composite_signals": {
            "alerts": composite_alerts,
        },
        "sector_history": sector_history,
        "sector_windows": {
            "date": date,
            "sectors": sector_features,
            "missing": missing_names,
        },
        "bg_errors": bg_errors,
        "sector_leaders": sector_leaders,
        "limit_up_by_sector": limit_up_by_sector,
        "limit_up_attr": {"counted": lu_attr_count, "total": limit_up_count, "partial": lu_partial},
        "summary": {
            "headline": "市场雷达扫描完成 — 待 LLM 补充研判",
            "total_alerts": total_alerts,
            "critical_alerts": critical_count,
            "high_alerts": high_count,
        },
        "footer": {
            "sources": ["trade-data-gateway（wencai 通道：zhishu/sector/astock/market 4 域）"],
            "log": [],
        },
        "fetch_errors": [],
        "query_budget_increment": query_audit_snapshot(),
        "background_cache": background_cache_summary(date),
    }

    # 采集状态（失败原因优先用 _fetch 记录的具体诊断）
    for key in live_jobs("今日"):
        if results.get(key) is None:
            radar["fetch_errors"].append(f"{key} 采集失败 — {_RUN_DIAG.get(key, '无诊断')}")
        elif not _datas(results[key]):
            radar["fetch_errors"].append(f"{key} 返回空数据")
    # limit_up_count 原始数据非空但解析不出家数值（问财返回指数行而非家数）→ 补标证据缺失
    if limit_up_count is None and not any("limit_up_count" in e for e in radar["fetch_errors"]):
        radar["fetch_errors"].append("limit_up_count 解析为空（涨停家数未取到）")

    return radar


# ──────────── probe 模式 ────────────

def probe(results):
    """打印每路查询首条数据的真实键名"""
    print("═══ 字段探测（radar_scan）═══")
    for key, raw in results.items():
        ds = _datas(raw)
        if not ds:
            print(f"\n[{key}] ✗ 无数据 (success={raw.get('success') if raw else None})")
            continue
        print(f"\n[{key}] 首条键名: {list(ds[0].keys())}")
        print(f"       行数: {len(ds)}  样例: {json.dumps(ds[0], ensure_ascii=False)[:200]}")


# ──────────── main ────────────

def main():
    ap = argparse.ArgumentParser(description="全市场异动雷达 — 数据采集与异常检测")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="扫描日期 YYYY-MM-DD")
    ap.add_argument("--probe", action="store_true", help="字段探测模式：打印真实键名，不生成雷达")
    ap.add_argument("-o", "--output", help="输出 JSON 路径（默认打印到 stdout）")
    ap.add_argument("--compact-out", help="同时输出压缩摘要（LLM 阅读用 compact JSON）路径")
    args = ap.parse_args()

    # 验证日期格式
    try:
        datetime.strptime(args.date, "%Y-%m-%d")
    except ValueError:
        print(json.dumps({"error": f"日期格式错误: {args.date}，需要 YYYY-MM-DD"}, ensure_ascii=False))
        sys.exit(2)

    t0 = time.time()
    results = fetch_all(args.date)

    if args.probe:
        probe(results)
        return

    radar = build_radar_json(args.date, results)
    # 耗时记录：采集耗时（含第二波多日背景/龙头归因）+ 扫描开始时刻（供 append 算全程）
    radar["meta"]["scan_seconds"] = round(time.time() - t0, 1)
    radar["meta"]["started_at"] = datetime.fromtimestamp(t0).strftime("%Y-%m-%d %H:%M:%S")

    # 输出
    payload = json.dumps(radar, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(payload, encoding="utf-8")
        print(f"✅ radar JSON 已写出: {args.output}", file=sys.stderr)
        errors = radar.get("fetch_errors", [])
        if errors:
            print("⚠️ 采集问题: " + " / ".join(errors), file=sys.stderr)
        print(f"   异动总计: {radar['summary']['total_alerts']}（critical {radar['summary']['critical_alerts']} / high {radar['summary']['high_alerts']}）", file=sys.stderr)
    else:
        print(payload)

    # compact 同步输出（LLM 阅读用，含 fetch_errors）
    if args.compact_out:
        compact = extract_compact(radar)
        Path(args.compact_out).write_text(json.dumps(compact, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"✅ compact JSON → {args.compact_out} ({len(json.dumps(compact, ensure_ascii=False))} chars)", file=sys.stderr)

    # durable 快照：多窗口特征按日落盘（回测铺垫——/tmp 缓存易失，flow_5d 序列已内嵌）
    # 盘中多次扫描覆盖写同日文件（当天最新状态 ≈ 收盘口径），不影响跨日积累
    try:
        snap = radar.get("sector_windows") or {}
        if snap.get("sectors"):
            state_dir = SKILL_ROOT / "state"
            state_dir.mkdir(exist_ok=True)
            snap_path = state_dir / f"sector_windows_{args.date.replace('-', '')}.json"
            snap_path.write_text(json.dumps({
                "date": args.date,
                "sectors": snap["sectors"],
                "missing": snap.get("missing", []),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"✅ 多窗口特征快照 → {snap_path.name}（{len(snap['sectors'])} 板块）", file=sys.stderr)
    except Exception:
        pass

    # 全部采集失败 → 退出码 1
    if len(radar.get("fetch_errors", [])) >= 6:
        sys.exit(1)


if __name__ == "__main__":
    main()
