# Radar V2 Daily Review

本文件用于“当日发现、下一交易日处理”的信号复盘。只评价决策信号，不推断实际成交或账户收益。

## 每日两批对象

- D 日信号：收盘只做过程复盘，判断当时证据、脆弱性、情景和门禁是否合理。
- D-1 信号：读取从生效时点到 D 日收盘的完整路径，做机械结算和结果归因。

当日看似最高点但下一日继续上涨，不能仅凭终点判错；如果信号后先大幅回落或先触发失效，再修复上涨，原信号仍是路径失败。风险信号出现在底部也不自动判错，要看风险是否已经兑现、是否仍有前向不利路径以及信号当时是否过晚。

V4 每次正式发布的逐股主力意图都在 `intent-records/` 中形成独立复盘单元，固定保存依据帧、当时价格、意图、阶段、置信、空仓/持有者映射、证据、反证和确认/失效条件。复盘不得只读最终 `semantic-state/current.json`，必须沿 `intent-state/history/`、`semantic-state/history/` 和逐股记录还原当时可见信息。

用户盘后反馈应追加到 `review-annotations/annotations.jsonl`，不得改写原结论：

```bash
python3 "$RADAR_SKILL/scripts/radar_memory.py" annotate \
  --day-dir "$DAY_DIR" \
  --intent-record-id "<intent-record-id>" \
  --label "<正确/过早/过晚/误判/其他>" \
  --note "<复盘说明>"
```

## 阶段一：盲过程复盘

先构造截断到 `effective_at` 的 packet。`BLIND_PROCESS_REVIEW` 禁止任何 D0 后续路径、D1 价格、MFE/MAE、结果哨兵或 outcome 字段。

```bash
python3 "$RADAR_SKILL/scripts/radar_review.py" blind-packet \
  --signal-json "<signal.json>" \
  --artifacts-json "<pre-outcome-artifacts.json>" \
  --output "<blind-packet.json>"
```

LLM 只读该 packet，输出 `review_phase=BLIND_PROCESS_REVIEW`，检查证据和反证、延伸/脆弱性/背离、盘中到 D1 的条件情景、tradability、thesis、风险包络、T+1 和 action gate。过程结论只用 `PASS/FAIL/INCONCLUSIVE/UNSCORABLE`。

冻结输出，之后不得被结果阶段改写：

```bash
python3 "$RADAR_SKILL/scripts/radar_review.py" freeze-blind \
  --review-json "<blind-review.json>" --day-dir "<D-day-dir>"
```

## 阶段二：路径结算与结果归因

脚本按预先承诺的确认/失效 predicate 结算完整路径：

```bash
python3 "$RADAR_SKILL/scripts/radar_review.py" settle \
  --signal-json "<signal.json>" \
  --observations-json "<D0-D1-observations.json>" \
  --output "<path-settlement.json>"
```

保留 `MFE/MAE`、首次确认、首次失效、确认前不利变动、失效后修复时间。路径至少区分 `FAVORABLE_FIRST`、`ADVERSE_FIRST_RECOVERED`、`ADVERSE_UNRECOVERED` 和 `INCONCLUSIVE`。失效先发生时不得因 D1 再涨追认原机会信号。

`OUTCOME_ATTRIBUTION` 必须引用冻结盲审的 `review_id` 与 `output_hash`。模型可解释过程错误与结果错误的关系，但不能改写 `process_verdict`：

```bash
python3 "$RADAR_SKILL/scripts/radar_review.py" validate-attribution \
  --outcome-json "<outcome-attribution.json>" \
  --blind-review-json "<frozen-blind-review.json>"
```

## 消息冲击与黑天鹅

普通小作文触发跳水时，若开仓前已有高延伸、资金衰减、宽度背离、龙头松动或偏高环境风险，默认检查 `MISSED_FRAGILITY/MISSED_EXTENSION/MISSED_DIVERGENCE`，不能用消息洗掉漏判。

`EXOGENOUS_BLACK_SWAN` 必须同时满足：来源已验证、信号后首次可见、不是已知日程、未被尾部情景覆盖、冲击超过事前包络、事前无同级脆弱性。`black-swan` 子命令只产生候选，最终仍需人工批准。

## 结果哨兵

```bash
python3 "$RADAR_SKILL/scripts/radar_outcome_sentinel.py" \
  --events-json "<events.json>" \
  --sentinels-json "<sentinels.json>" \
  --policy-json "<sentinel-policy.json>" \
  --output "<sentinel-match.json>"
```

匹配按实体、机会/风险侧、最早可观察时点和成熟时点做版本化一对一匹配，保留未匹配事件、漏报和重复候选。

## 每日报告

报告保持四段：今日过程错误、昨日路径结算、结果哨兵召回、改进建议。不要每天自动修改 Skill。判断类经验通常累计多个成熟独立失败后再建候选；数据污染、T+1 违规、`INVALID` 下开仓或可机械阻止的门禁绕过可以立即修复。
