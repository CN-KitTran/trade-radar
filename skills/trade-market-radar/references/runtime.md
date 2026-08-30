# Radar V4 Runtime

本文件只用于盘中采集、结构化研判、行动提交与展示。事实和门禁由脚本产生；不要手算健康状态、特征、授权或 predicate。

## 路径与版本

```bash
RADAR_SKILL="$HOME/.claude/skills/trade-market-radar"
DAY="$(date +%F)"
DAY_DIR="$HOME/Projects/radar-data/${DAY:0:7}/$DAY"
VERSION_JSON="$HOME/Projects/radar-data/config/active-system-version.json"
HTML="investment/radar/${DAY:0:7}/W$(date +%V)/$DAY-radar.html"
```

持久根目录是 `~/Projects/radar-data`。正式帧、事件、packet、评估、thesis、proposal、decision、通知回执和复盘全部在 `$DAY_DIR`。页面可以重建，不是真相源。任何命令都不得清理已持久化对象。

为保证后续复盘和 Skill 优化可重放，正式归档还必须保留：TDX 买卖五档列；`intent-state/history/` 与 `semantic-state/history/` 的不可变状态轨迹；`evaluation-timing/` 的提交、开始、完成、校验和提交时点；`intent-records/` 的逐股发布结论；以及 `system-version-bundles/` 中与 system version 对应的实际 Skill、契约和脚本正文。`current.json` 只用于快速恢复，不替代历史。

运行前必须有完整 system version。缺失时停止，不要编造字段。组件契约以 `scripts/radar_versions.py:REQUIRED_COMPONENTS` 为准，固定 Skill、脚本、Schema、模型、prompt、推理配置、网关、适配器、数据源配置、证券主数据、板块成员、交易日历、阈值、非个人风险政策、哨兵规则和 feature flags。

```bash
python3 "$RADAR_SKILL/scripts/radar_versions.py" \
  --components-json "<verified-components.json>" \
  --created-at "$(date -Iseconds)" \
  --output "$VERSION_JSON"
```

同一 `system_version_id` 内容冲突会被拒绝。盘中不原地改版本；紧急修复创建新 version epoch。

## 单帧与整日采集

频率只有两种：`low`（默认，连续竞价每 180 秒）和 `high`（V2 30/60 秒固定时钟）。两种模式都先做 09:20、09:25 两个集合竞价轻量预览帧（2 路普通池、无 L2、不可生成行动信号），09:30 起才按所选模式做全量帧。启动后均由用户手动停止，不传自动时长参数。

低频单帧只采集、派生事实、写事件并冻结 packet，不调用 LLM：

```bash
python3 "$RADAR_SKILL/scripts/radar_runner.py" live-frame \
  --scheduled-at "$(date -Iseconds)" --sequence 1 \
  --system-version-json "$VERSION_JSON" \
  --frequency-mode low
```

高频单帧仍是实时新查询，只把当前模式写入归档：

```bash
python3 "$RADAR_SKILL/scripts/radar_runner.py" live-frame \
  --scheduled-at "$(date -Iseconds)" --sequence 1 \
  --system-version-json "$VERSION_JSON" \
  --frequency-mode high
```

默认低频固定时钟整日采集。`--output-html` 会在每个已持久化帧后重建页面的运行状态与评估覆盖；它不把未提交的模型判断伪装成信号：

```bash
python3 "$RADAR_SKILL/scripts/radar_runner.py" run-day \
  --date "$DAY" --system-version-json "$VERSION_JSON" \
  --decision-mode SIGNAL_ONLY --frequency-mode low --output-html "$HTML"
```

关键窗口高频运行时把最后一项改为 `--frequency-mode high`。低频完整日 83 帧，高频完整日 333 帧；午休不生成帧。

`run-day` 跳过已经错过的计划帧，不补造历史；重叠时记 `FRAME_SKIPPED_OVERLAP`。板块链与 TDX 全市场链并行，任一路失败只降低自身 capability。慢评与采集解耦，模型超时不得改变下一采样时点。

每帧正常配置为 10 路普通问财 + 2 路 L2 暗盘问财。`PACKET_READY`、checkpoint、compact 和页面使用同一份累计 `query_budget`：分别显示两个池的 `logical_queries/successful_queries/failed_queries/provider_attempts/estimated_capacity/estimated_remaining/warning_level`。`WARN/CRITICAL/EXHAUSTED` 都是预算预警，不跳过查询、不自动停止；供应商响应与 capability health 才是可用性真相。默认每 Key 日容量估计为 1000，可用 `WENCAI_DAILY_QUOTA_PER_KEY` 覆盖。

从结果读取 `packet_path`。LLM 只读冻结 packet，不读全量股票快照、raw、完整 compact、旧 HTML 或完整事件 ledger。packet 硬上限为 49,152 bytes、8 个方向、40 个事件、12 只深评对象。

## LLM 研判

先检查 `evaluation_health` 和 `action_authorization`。判断覆盖：

1. 环境温度及相对上轮变化；
2. 方向周期、趋势结构、情绪位置、证据置信度、可交易性；
3. 空仓与持有两个视角；
4. 当前强度、位置、延伸、脆弱性、背离、冲击吸收和修复能力；
5. 盘中、尾盘、下一交易日的条件路径；
6. 个股 thesis 的触发、失效、事前风险包络、T+1 和剩余前向空间。

只输出 JSON，不输出 HTML 或解释性前后缀：

```json
{
  "evaluation_schema_version": 2,
  "evaluation_id": "evaluation-YYYYMMDD-HHMMSS-0001",
  "frame_id": "<basis_frame_id>",
  "system_version_id": "<packet.system_version_id>",
  "source_packet_ref": "<packet.packet_id>",
  "frame_time": "<packet.generated_at>",
  "health_status": "VALID",
  "decision_mode": "SIGNAL_ONLY",
  "environment": {
    "temperature": "ATTACK",
    "transition": "UNCHANGED",
    "confidence": "MEDIUM",
    "evidence_refs": [],
    "counter_evidence_refs": [],
    "summary": ""
  },
  "changes": [],
  "directions": [],
  "stock_candidates": [],
  "stock_decisions": [],
  "portfolio_context": {"status": "MISSING", "snapshot_ref": null},
  "hypotheses": [],
  "review_signals": [],
  "fact_highlights": [],
  "interpretation_note": ""
}
```

方向对象包含 `direction_id/display_name/cycle_phase/structure/sentiment/confidence/tradability/flat_stance/holder_stance/evidence_refs/counter_evidence_refs/limitations/summary`。枚举：

- `cycle_phase`：`START/GROW/RUSH/FADE/EBB`
- `structure`：`UP/RANGE/DOWN/UNKNOWN`
- `sentiment`：`HOT/NORMAL/ICE/UNKNOWN`
- `tradability`：`TRADABLE/LIMITED/NO_ENTRY/UNKNOWN`
- `flat_stance`：`WATCH/PROBE/PARTICIPATE/AVOID/UNKNOWN`
- `holder_stance`：`HOLD/REDUCE/EXIT/WATCH/UNKNOWN`

`NO_ENTRY` 不能配 `PROBE/PARTICIPATE`；`PROBE/PARTICIPATE` 必须有开放假设。上涨很强但高延伸、资金衰减、宽度背离、龙头松动或环境风险偏高时，显式提高脆弱性，不能只因眼前强度给 `ENTRY_READY`。高延伸或高脆弱对象只有在冲击后吸收、复测和剩余前向空间全部通过时才能进入开仓提案。

`INVALID` 时环境只能是 `UNKNOWN/INVALID`，`directions=[]`、`hypotheses=[]`，不创建新开仓 proposal。`DEGRADED` 不把新方向提高到 `PROBE/PARTICIPATE`。

对每个 `WATCH` 或 `AVOID` 方向，必须写一条 `review_signals` 中的 `NO_ACTION` 记录。它包含 `signal_id`、`direction_id`、`effective_at`（等于 `frame_time`）、`source_frame_id`、确认/反证 predicate 和 deadline，用于事后验证“暂不行动”是否合理；它不是开仓建议。

## 状态迁移评估队列与覆盖

采集不等待模型。每帧先更新确定性事实和本地状态；只有首次达到观察条件、出现有效新增证据、触发确认／失效条件、或到达3分钟一致性复核时点的 packet 进入 `$DAY_DIR/evaluation-queue/`。队列只保留**最新待研判 packet**及期间的重要事件摘要。评估 Subagent 必须读取 packet 内的 `semantic_state`，做状态迁移而非从零分类；提交成功后才会清除匹配任务。

```bash
python3 "$RADAR_SKILL/scripts/radar_queue.py" next --day-dir "$DAY_DIR"
```

外部评估器/Subagent 真正开始读取 packet 前必须认领当前任务，以记录真实开始时点：

```bash
python3 "$RADAR_SKILL/scripts/radar_queue.py" claim --day-dir "$DAY_DIR" --packet-id "<packet-id>"
```

提交时记录的是该评估所依据的 `frame_time`，不会用模型完成时刻冒充信号生效时刻；运行耗时另存于 `evaluation-timing/`。若外部评估器未主动回传完成时间，`commit-evaluation` 的接收时刻作为“已完成推理”的保守上界并明确标记为 `COMMIT_RECEIVED`。

HTML 顶部“评估覆盖”会显示采集帧数、已提交评估数、排队/合并次数和最新待评估时点；这使“已采集”与“已研判”可见地区分。

## 评估提交

将模型 JSON 写入 `$DAY_DIR/inbox/<evaluation-id>.candidate`。该文件是保留的未验证输入，不使用正式 `.json` 后缀；通过门禁后脚本才生成带 checksum 的 `eval/*.json`：

```bash
python3 "$RADAR_SKILL/scripts/radar_runner.py" commit-evaluation \
  --day-dir "$DAY_DIR" \
  --evaluation-json "$DAY_DIR/inbox/<evaluation-id>.candidate" \
  --output-html "$HTML"
```

脚本校验身份、健康、evidence ref、枚举、环境归因、行动信号与动作边界。失败只写 `eval-rejected` 和 `evaluation-timing/` 并返回非零，不更新页面，不回退 V1。成功写 `eval/`、`semantic-state/history/`、`intent-records/` 与 `evaluation-timing/`；页面显示无持仓／持有者行动信号，但不显示个性化委托或自动交易 proposal。

## 个股行动提交

正式 thesis 与 proposal 至少包含触发、失效、风险包络、`action_proposal_id/basis_frame_id/evaluation_ready_at/proposed_action/code/thesis_id/commit_guard/expires_at/perspective/position_scope`。`ENTRY_READY` 只能引用非个人基准风险政策 `assets/a-share-signal-risk-policy-v1.json`，不得把它解释成个性化仓位建议。

读取 basis packet 和 checkpoint 指向的最新 packet：

```bash
python3 "$RADAR_SKILL/scripts/radar_action_commit.py" \
  --day-dir "$DAY_DIR" \
  --proposal-json "<proposal.json>" \
  --basis-packet "<basis-packet.json>" \
  --latest-packet "<latest-packet.json>" \
  --thesis-json "<thesis.json>" \
  --risk-policy-json "$RADAR_SKILL/assets/a-share-signal-risk-policy-v1.json" \
  --output-html "$HTML"
```

只把 `decisions/` 中的 committed decision 当作有效动作。`DOWNGRADED` 可生成 `ENTRY_WATCH`；`REJECTED_STALE/REJECTED_INVALIDATED` 不发布原动作。`PORTFOLIO_AWARE` 还必须传真实、未过期的组合快照；T+1 不可卖对象使用 `LOCKED_RISK`。

## 送达前复核

每次实际通知前重新读取最新 packet：

```bash
python3 "$RADAR_SKILL/scripts/radar_notify.py" \
  --day-dir "$DAY_DIR" \
  --decision-json "<decision.json>" \
  --latest-packet "<latest-packet.json>" \
  --thesis-json "<thesis.json>" \
  --risk-policy-json "$RADAR_SKILL/assets/a-share-signal-risk-policy-v1.json"
```

只有 `DELIVERED` 或 `DOWNGRADED_DELIVERED` 才可调用通知工具。实际可见后，用返回的 `delivery_audit_ref` 记录可见时点：

```bash
python3 "$RADAR_SKILL/scripts/radar_notify.py" \
  --day-dir "$DAY_DIR" \
  --record-visible-from "$DAY_DIR/<delivery_audit_ref>" \
  --visible-at "$(date -Iseconds)"
```

`SUPPRESSED_EXPIRED/SUPPRESSED_STALE/SUPPRESSED_INVALIDATED` 不重试旧动作。重试沿用同一 decision ID 和幂等键，并再次复核。

## 展示、恢复与核验

```bash
python3 "$RADAR_SKILL/scripts/radar_runner.py" resume --day-dir "$DAY_DIR"
python3 "$RADAR_SKILL/scripts/radar_runner.py" render \
  --day-dir "$DAY_DIR" --output-html "$HTML"
python3 "$RADAR_SKILL/scripts/archive_radar.py" "$DAY"
```

`archive_radar.py` 的 V2 默认行为是校验直接归档的数据及 checksum，不复制、不删除。`INCOMPLETE/CORRUPT/EMPTY` 返回非零。旧复制模式只在用户明确要求 V1 时使用 `--legacy-v1`。
