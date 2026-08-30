#!/usr/bin/env python3
"""
雷达追加工具 — 原子化：写入 summary → 校验门禁 → 状态更新 → 渲染 HTML。

用法（frame 模式，默认）:
  python3 radar_append.py /tmp/radar.json \
    --signal "科创50 +8.41% 领涨 ..." \
    --body-file /tmp/radar_body.html \
    --mainline "CPO/光纤" --mainline-comp "CPO,光纤,光模块" \
    -o investment/radar/2026-08/W33/2026-08-13-radar.html

用法（answer 模式 — 催化问询菜单答复段）:
  python3 radar_append.py /tmp/radar.json \
    --kind answer --answer-type news --menu-item 1 \
    --signal "存储方向催化查证：..." --body-file /tmp/answer_body.html \
    -o investment/radar/2026-08/W33/2026-08-13-radar.html
  - radar.json 仅取 meta.date（菜单状态文件日期），不回写（防覆盖帧 summary）
  - --menu-item 强制绑定菜单条目号：校验条目存在，不传/传错 exit 1
  - 渲染成功后原子完成：答复段追加 HTML 顶部 + 条目移出菜单 + 记入已答集
    （渲染失败 → 菜单不动，允许重试）

mainline-flow / time 缺省自动取值（免手抄）:
  - --mainline-flow 缺省 → 按 mainline-comp 从 compact 匹配 |大单| 最大板块自动取值
  - --time 缺省 → 取 radar JSON meta.generated_at 的 HH:MM（scan 时刻）
  - 显式传 --mainline-flow → 与 compact 一致性校验（偏差 >1 亿 → exit 1 阻止写入，防手抄错误污染增量链）

校验门禁（frame 模式，任一失败 exit 1 阻止写入）:
  - signal/body 非空、signal ≤300 字（含 HTML 标签——环境评估需容纳同帧证据链）
  - body 必含 sl-warn 段标签、「机会：」「风险：」榜标记与「下轮验证」条件句
  - dir-tag class 白名单（仅 7 态 + 3 档温度共 10 个 class，signal 与 body 均校验）
  - body/signal 的 <span>/<p> 标签配对检查

校验门禁（answer 模式，放宽）:
  - signal/body 非空、signal ≤300 字、dir-tag 白名单、标签配对
  - 免 机会/风险/⚠️/下轮验证 门禁（答复段不是评估帧）

自动完成:
  1. summary 写入 radar JSON（signal + body）
  2. compact 生成（radar_summarize.extract_compact，含 fetch_errors）
  3. 调用 render_radar.py 追加 HTML + 更新 radar-state 硬状态
"""

import argparse, json, os, re, subprocess, sys
from datetime import datetime

REQUIRED_BODY_LABELS = ["sl-warn"]  # 环境已移至 signal 标题行，body 不再有 sl-ev
BOARD_MARKERS = ["变盘：", "机会：", "风险："]
VALID_DIR_TAGS = {
    # 七态周期
    "c-start", "c-grow", "c-rush", "c-fade", "c-ebb", "c-ice", "c-flat",
    # 环境温度三档
    "c-attack", "c-neutral", "c-defend",
}

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import menu_state
from radar_summarize import extract_compact


def _tag_pair_errors(text, where):
    """<span>/<p> 配对检查。返回错误列表。"""
    errors = []
    for tag in ("span", "p"):
        opens = len(re.findall(rf"<{tag}\b", text))
        closes = len(re.findall(rf"</{tag}>", text))
        if opens != closes:
            errors.append(f"{where} <{tag}> 标签不配对（开 {opens} / 闭 {closes}）")
    return errors


def _dir_tag_errors(text: str, where: str) -> list[str]:
    """dir-tag class 白名单检查——防 LLM 自造标签词汇漂移。"""
    tags = set(re.findall(r'dir-tag\s+([a-z0-9-]+)', text))
    return [f"{where} dir-tag class 非法: {t}" for t in sorted(tags - VALID_DIR_TAGS)]


def load_state_flow_src(html_path: str):
    """从当日 HTML radar-state 读上轮主线代表板块（flow_src）——auto 匹配优先同名。

    代表板块漂移（存储芯片↔先进封装↔芯片概念）会重置增量链——口径连续性
    优先于资金最大性；读取失败 → None（首帧/文件缺失时退化为 |大单| 最大）。
    """
    try:
        html = open(html_path, encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r'<script id="radar-state" type="application/json">\n(.*?)\n</script>', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1)).get("flow_src")
    except json.JSONDecodeError:
        return None


def auto_mainline_flow(compact: dict, comp_names: str, prefer: str | None = None):
    """从 compact 按 mainline-comp 匹配主线代表板块的大单值（免手抄）。

    - 匹配池 = compact.sectors.surge（TOP8）+ slump（TOP3）+ anomalies_flag
      sector_flow_extreme（大单极端榜——涨幅榜外的大单极端：涨幅温和但资金猛，
      如存储芯片 +176 亿不在涨幅 TOP8 时仍可匹配；补偿 surge 盲区）
    - 选择：① 与上轮代表板块同名（prefer，口径连续性——防代表板块随
      榜位漂移重置增量链）；② 否则取 |大单| 最大者
    - 返回 (flow, 板块名, pool)：pool = 全池（surge+anomalies 合并）——
      显式传值校验也用全池（存储值仅在 anomalies 时仍可显式传递）；
      comp 板块都不在榜 → (None, None, [])（保持增量链断开语义）
    """
    comp = [c.strip() for c in (comp_names or "").split(",") if c.strip()]
    if not comp:
        return None, None, []
    pool = []
    secs = list((compact.get("sectors") or {}).get("surge", [])) \
         + list((compact.get("sectors") or {}).get("slump", []))
    for sec in secs:
        n = sec.get("name") or ""
        if not n or not any(c == n or c in n or n in c for c in comp):
            continue
        v = sec.get("dayu")
        if v is not None:
            pool.append((float(v), n))
    for an in (compact.get("anomalies_flag") or []):
        if an.get("type") != "sector_flow_extreme":
            continue
        n = an.get("sector") or ""
        if not n or not any(c == n or c in n or n in c for c in comp):
            continue
        v = an.get("flow")
        if v is not None:
            pool.append((float(v), n))
    if not pool:
        return None, None, []
    if prefer:
        for v, n in pool:
            if n == prefer:
                return v, n, pool
    flow, name = max(pool, key=lambda x: abs(x[0]))
    return flow, name, pool


def validate_summary(summary: dict) -> list[str]:
    """校验 summary 结构。返回错误列表，空列表 = 通过。"""
    errors = []
    signal = summary.get("signal", "")
    body = summary.get("body", "")
    if not signal:
        errors.append("summary.signal 为空或缺失")
    if not body:
        errors.append("summary.body 为空或缺失")
    if signal:
        if len(signal) > 300:
            errors.append(f"summary.signal 超长 ({len(signal)} chars, 上限 300)")
        errors += _tag_pair_errors(signal, "signal")
        errors += _dir_tag_errors(signal, "signal")  # 温度标签在标题行
    if body:
        for lab in REQUIRED_BODY_LABELS:
            if lab not in body:
                errors.append(f"body 缺少必选段标签 {lab}")
        for mk in BOARD_MARKERS:
            if mk not in body:
                errors.append(f"body 缺少榜标记「{mk}」")
        if "下轮验证" not in body:
            errors.append("body 缺少「下轮验证」条件句")
        errors += _dir_tag_errors(body, "body")
        errors += _tag_pair_errors(body, "body")
    return errors


def validate_answer(summary: dict) -> list[str]:
    """answer 模式校验（放宽门禁）：非空、signal ≤300、dir-tag 白名单、标签配对。"""
    errors = []
    signal = summary.get("signal", "")
    body = summary.get("body", "")
    if not signal:
        errors.append("summary.signal 为空或缺失")
    if not body:
        errors.append("summary.body 为空或缺失")
    if signal:
        if len(signal) > 300:
            errors.append(f"summary.signal 超长 ({len(signal)} chars, 上限 300)")
        errors += _tag_pair_errors(signal, "signal")
        errors += _dir_tag_errors(signal, "signal")
    if body:
        errors += _dir_tag_errors(body, "body")
        errors += _tag_pair_errors(body, "body")
    return errors


def run_answer(args, body):
    """answer 模式：条目校验 → 答复段追加（render）→ 原子移除条目 + 记已答集。"""
    if not args.answer_type:
        print("❌ --kind answer 需要 --answer-type news|leaders", file=sys.stderr)
        sys.exit(1)
    if args.menu_item is None:
        print("❌ --kind answer 需要 --menu-item N（答复哪条菜单条目）", file=sys.stderr)
        sys.exit(1)

    # radar json 仅取 meta.date（菜单状态文件日期）——不回写，防覆盖帧 summary
    with open(args.radar_json) as f:
        data = json.load(f)
    date = (data.get("meta") or {}).get("date") or datetime.now().strftime("%Y-%m-%d")

    # ── 条目校验：必须存在于当前菜单 ──
    st = menu_state.load(date)
    item = next((it for it in (st.get("menu") or []) if it.get("n") == args.menu_item), None)
    if item is None:
        print(f"❌ 菜单条目 #{args.menu_item} 不存在（当前菜单: {menu_state.fmt_menu(st) or '空'}）", file=sys.stderr)
        sys.exit(1)
    # 类型与样式一致性：leaders 条目必须 🏆 样式，其余（catalyst/news）必须 📰 样式
    expect_type = "leaders" if item.get("type") == "leaders" else "news"
    if args.answer_type != expect_type:
        print(f"❌ 条目 #{args.menu_item}（{item['target']}|{item['type']}）需要 --answer-type {expect_type}，收到 {args.answer_type}", file=sys.stderr)
        sys.exit(1)

    summary = {"kind": "answer", "answer_type": args.answer_type,
               "signal": args.signal, "body": body}
    errors = validate_answer(summary)
    if errors:
        print("❌ 校验失败，已阻止写入:", file=sys.stderr)
        for e in errors:
            print(f"   - {e}", file=sys.stderr)
        sys.exit(1)

    # ── 临时 data json（不动原始帧 json）──
    now = datetime.now()
    tmp = os.path.join("/tmp", f"radar_answer_{now.strftime('%H%M%S')}.json")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"meta": {"date": date, "generated_at": now.strftime("%Y-%m-%d %H:%M:%S")},
                   "summary": summary}, f, ensure_ascii=False)

    render_script = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "render_radar.py"))
    cmd = [sys.executable, render_script, "append", tmp]
    cmd.append(args.template or "__builtin__")
    cmd.extend(["-o", args.output, "--kind", "answer", "--answer-type", args.answer_type])
    if args.time:
        cmd.extend(["--time", args.time])
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"❌ 渲染失败（菜单未动，可重试）: {result.stderr}", file=sys.stderr)
        sys.exit(result.returncode)
    print(result.stdout.strip(), file=sys.stderr)

    # ── 渲染成功后：原子移除菜单条目 + 记入已答集 ──
    removed = menu_state.answer_item(date, args.menu_item, declined=False)
    print(f"✅ 菜单条目 #{args.menu_item}（{removed['target']}|{removed['type']}）已答复："
          f"答复段已追加 + 已移出菜单 + 已记入已答集", file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description="雷达追加 — 原子写入+校验门禁+状态更新+渲染")
    p.add_argument("--legacy-v1", action="store_true",
                   help="显式启用旧 V1 自由 HTML 追加；V2 请使用 radar_runner.py commit-evaluation")
    p.add_argument("radar_json", help="/tmp/radar.json 路径（answer 模式仅取 meta.date，不回写）")
    p.add_argument("--signal", required=True, help="1 行环境评估（≤300 字，含 HTML 标签与温度标签，作标题行）")
    p.add_argument("--body", default=None, help="正文 HTML（与 --body-file 二选一；推荐 --body-file）")
    p.add_argument("--body-file", default=None, help="正文 HTML 文件路径（推荐，避免命令行转义）")
    p.add_argument("--kind", choices=["frame", "answer"], default="frame",
                   help="frame: 评估帧（完整门禁 + 状态更新）；answer: 答复段（绑定菜单条目，原子移除+记已答集）")
    p.add_argument("--answer-type", choices=["news", "leaders"], default=None,
                   help="answer 模式：答复段样式（news=📰 蓝 / leaders=🏆 金）")
    p.add_argument("--menu-item", type=int, default=None, help="answer 模式：绑定的菜单条目号（必传）")
    p.add_argument("--mainline", default=None, help="主线方向名（frame 模式必传；沿用上轮，方向实质切换才改名）")
    p.add_argument("--mainline-comp", default=None, help="主线成分板块名单（逗号分隔，frame 模式必传；沿用上轮）；成分实质变化须同步改主线名")
    p.add_argument("--mainline-flow", default=None, help="主线方向大单当前值（亿）；缺省自动按 mainline-comp 从 compact 匹配（|大单| 最大板块）；显式传值需与 compact 一致（±1 亿，否则 exit 1）")
    p.add_argument("--time", default=None, help="entry 时间戳 HH:MM；缺省自动取 radar JSON meta.generated_at 的 HH:MM（scan 时刻）")
    p.add_argument("--compact-json", default=None, help="compact JSON 路径（缺省时自动生成）")
    p.add_argument("-o", "--output", required=True, help="HTML 输出路径 (vault relative or absolute)")
    p.add_argument("--template", default=None, help="HTML 模板路径 (可选, render_radar.py 内置默认)")
    args = p.parse_args()

    if not args.legacy_v1:
        p.error("radar_append.py is V1 compatibility only; pass --legacy-v1 explicitly")

    # ── 0. body 来源：--body-file 优先，二者必居其一 ──
    if args.body_file:
        with open(args.body_file, 'r', encoding='utf-8') as f:
            body = f.read()
    elif args.body:
        body = args.body
    else:
        print("❌ 需要 --body 或 --body-file 之一", file=sys.stderr)
        sys.exit(1)

    if args.kind == "answer":
        run_answer(args, body)
        return

    if not args.mainline or not args.mainline_comp:
        print("❌ frame 模式需要 --mainline 与 --mainline-comp", file=sys.stderr)
        sys.exit(1)

    # ── 1. 读取 raw JSON ──
    with open(args.radar_json) as f:
        data = json.load(f)

    # ── 2. compact 准备（--compact-json 提供则读文件，否则自动生成；mainline-flow 自动匹配需要）──
    compact_path = args.compact_json or os.path.join(os.path.dirname(args.radar_json) or "/tmp", "radar_compact.json")
    if args.compact_json:
        if not os.path.isfile(args.compact_json):
            print(f"❌ compact 文件不存在: {args.compact_json}", file=sys.stderr)
            sys.exit(1)
        with open(args.compact_json, encoding="utf-8") as f:
            compact = json.load(f)
    else:
        compact = extract_compact(data)
        with open(compact_path, "w", encoding="utf-8") as f:
            json.dump(compact, f, ensure_ascii=False, indent=2)

    # ── 3. mainline-flow：缺省自动匹配（免手抄）；显式传值 → 与 compact 一致性校验 ──
    args.mainline_flow_src = None  # 显式传值 → 来源未知，不参与漂移检测
    # 上轮代表板块（flow_src）→ auto 匹配优先同名——防代表板块随榜位漂移重置增量链
    prefer_src = load_state_flow_src(args.output)
    auto_flow, auto_name, flow_pool = auto_mainline_flow(compact, args.mainline_comp, prefer=prefer_src)
    if args.mainline_flow is not None:
        # 显式传值 → float 化（命令行参数是 str）
        try:
            passed_flow = float(args.mainline_flow)
        except (TypeError, ValueError):
            print(f"❌ --mainline-flow 非法数值: {args.mainline_flow!r}", file=sys.stderr)
            sys.exit(1)
        # 防手抄错误污染 flow_peaks/flow_deltas 增量链：值必须与 comp 内某板块大单一致（±1 亿容差）
        # pool 为空（comp 板块都不在榜）→ 无法校验，宽松通过（沿用现语义，增量链断开）
        if flow_pool and not any(abs(passed_flow - v) <= 1 for v, _ in flow_pool):
            print("❌ --mainline-flow 与 compact 不一致（防手抄错误，已阻止写入）: "
                  f"传值 {passed_flow:.1f} 亿；compact 内匹配板块大单 "
                  f"{[f'{n}={v:+.1f}' for v, n in flow_pool]}", file=sys.stderr)
            sys.exit(1)
    elif auto_flow is not None:
        args.mainline_flow = auto_flow
        args.mainline_flow_src = auto_name  # 代表板块名透传 render——漂移检测（增量链重置）数据源
        print(f"ℹ️ 主线大单自动匹配: {auto_name} = {auto_flow:+.1f} 亿（comp 内 |大单| 最大板块）", file=sys.stderr)
    # auto 匹配不到 → flow 保持 None（增量链断开，语义不变）

    # ── 4. time：缺省自动取 scan 时刻（meta.generated_at 的 HH:MM）──
    if args.time is None:
        ga = (data.get("meta") or {}).get("generated_at")
        if isinstance(ga, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", ga):
            args.time = ga[11:16]
            print(f"ℹ️ 时间自动取 scan 时刻: {args.time}", file=sys.stderr)
        # ga 缺失/格式异常 → time 保持 None，渲染层回退当前时刻（旧语义）

    # ── 4.5 同分钟帧检测：前帧扫描跨分钟完成时，本帧 scan 时刻可能与前帧相同——
    #      静默追加会制造两个同时间戳 entry（渲染层重复，如 09:41/09:42 定时器帧同落 09:42）。
    #      存在同分钟评估 entry → 拒绝并提示归属，防静默重复。
    if args.time and os.path.isfile(args.output):
        with open(args.output, encoding="utf-8") as f:
            html = f.read()
        dup_count = len(re.findall(r'<div class="entry-time">' + re.escape(args.time) + r'\s', html))
        if dup_count:
            print(f"❌ 同分钟帧重复: {args.time} 已存在 {dup_count} 条 entry——"
                  f"上一帧扫描跨分钟完成（定时器延迟），时间戳归属分钟需人工确认："
                  f"请 --time 显式指定归属分钟（或先删除旧帧）", file=sys.stderr)
            sys.exit(1)

    # ── 5. 写入 summary ──
    summary = {"signal": args.signal, "body": body}
    data["summary"] = summary

    # ── 6. 校验门禁 ──
    errors = validate_summary(summary)
    if errors:
        print("❌ 校验失败，已阻止写入:", file=sys.stderr)
        for e in errors:
            print(f"   - {e}", file=sys.stderr)
        sys.exit(1)

    # ── 7. 写回 JSON ──
    with open(args.radar_json, "w") as f:
        json.dump(data, f, ensure_ascii=False)
    print("✅ summary 已写入并通过校验", file=sys.stderr)

    # ── 8. 渲染 HTML（render 内部完成 radar-state 更新）──
    render_script = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "render_radar.py"))
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)

    cmd = [sys.executable, render_script, "append", args.radar_json]
    cmd.append(args.template or "__builtin__")
    cmd.extend(["-o", args.output])
    if args.mainline:
        cmd.extend(["--mainline", args.mainline])
    if args.mainline_comp:
        cmd.extend(["--mainline-comp", args.mainline_comp])
    if args.mainline_flow is not None:
        cmd.extend(["--mainline-flow", str(args.mainline_flow)])
    if args.mainline_flow_src:
        cmd.extend(["--mainline-flow-src", args.mainline_flow_src])
    if args.time:
        cmd.extend(["--time", args.time])
    cmd.extend(["--compact-json", compact_path])

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"❌ 渲染失败: {result.stderr}", file=sys.stderr)
        sys.exit(result.returncode)

    print(result.stdout.strip(), file=sys.stderr)
    scan_s = (data.get("meta") or {}).get("scan_seconds")
    if scan_s is not None:
        print(f"⏱ 扫描耗时 {scan_s:.0f}s", file=sys.stderr)
    print("✅ 追加完成", file=sys.stderr)


if __name__ == "__main__":
    main()
