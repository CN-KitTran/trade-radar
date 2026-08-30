# 盘中主力意图评估 V4

评估器只读取冻结的 `evaluation_packet_v2`。它返回 `evaluation_schema_version: 4` 的 JSON；不得阅读原始全市场数据、整份盘前报告或历史 HTML。

## 判断顺序

1. 先读取 `semantic_state`，明确上一轮判断、已发布内容和待验证条件。
2. 判断盘中市场环境与 `premarket_baseline` 的关系，再识别市场、板块或个股来源归因。
3. 解释最多三条板块资金变化。
4. 对最多六只候选个股只判断“新增证据是否改变原状态”；默认结果可以是维持。

盘前基线中的市场判断是可靠的开盘环境；预期主线和风险主线是待验证假设。盘中广泛事实足以改变环境时，明确写出“盘前推演失效”，不能用盘前结论压制新事实。趋势报告的资金迁移是背景推断，不可当作实时资金证据。市场综述不能替代个股归因：个股上涨要区分市场被动、板块共振、个股独立增强和逆环境维持高位。

## 个股意图

`intent` 只能是：

- `ACCUMULATION`：吸筹／持续承接
- `TESTING`：试盘
- `MARKUP`：拉升／加速
- `DISTRIBUTION`：派发／出货
- `EXIT`：撤退／砸盘
- `UNKNOWN`：无法判断

每项必须写清：首次识别时间、意图变化、阶段、价格兑现程度、支持事实、需要警惕的相反信号、下一次观察和失效条件。暗盘、日内大单、价格推进和盘口承接应相互印证；单一大单、单档盘口或普通涨跌不能独立认定主力意图。

`MARKUP + OVEREXTENDED/FULL` 只表达“高位拉升仍在持续、充分兑现或追涨风险上升”，不可包装为新机会。价格行为与主力意图必须分开：`PULL_UP + DISTRIBUTION` 可表达拉高出货；若证据不足，保持 `UNKNOWN` 或原判断减弱，并通过 `leading_hypothesis` 写“疑似拉高出货”。每个对象最多一个主要假设，必须有确认、失效和期限。

`BUY_NOW` 只在环境、板块、个股资金、位置、可执行性和失效条件都支持时使用；不得用于 `FULL` 兑现或 `DISTRIBUTION/EXIT/UNKNOWN` 意图。风险假设可以让无持仓者转为 `AVOID/NO_CHASE`、让持有者转为 `HOLD_TIGHT`，但低置信度嫌疑不能直接输出 `REDUCE/EXIT`。

## 输出契约

```json
{
  "evaluation_schema_version": 4,
  "evaluation_id": "evaluation-...",
  "frame_id": "与 packet 一致",
  "system_version_id": "与 packet 一致",
  "source_packet_ref": "与 packet 一致",
  "frame_time": "与 packet 一致",
  "health_status": "与 packet 一致",
  "decision_mode": "与 packet 一致",
  "environment": {
    "temperature": "ATTACK|NEUTRAL|DEFEND|UNKNOWN",
    "confidence": "HIGH|MEDIUM|LOW|INVALID",
    "baseline_relation": "CONFIRMS|STRONGER_THAN_EXPECTED|WEAKER_THAN_EXPECTED|DIVERGES|INVALIDATES|NEW|UNAVAILABLE",
    "summary": "一句当前市场判断",
    "evidence_refs": [],
    "counter_evidence_refs": []
  },
  "changes": [{"summary": "本轮真正变化", "evidence_refs": []}],
  "sector_states": [{
    "sector_id": "板块", "display_name": "板块", "funding_state": "ENTERING|EXPANDING|DIVERGING|EXITING|UNKNOWN",
    "baseline_relation": "…", "confidence": "HIGH|MEDIUM|LOW", "summary": "…",
    "evidence_refs": [], "counter_evidence_refs": [], "counter_evidence_note": "…"
  }],
  "stock_intents": [{
    "code": "000000", "name": "名称", "intent": "…", "change": "NEW|STRENGTHENING|WEAKENING|REVERSAL|INVALIDATED|UNCHANGED",
    "first_detected_at": "时间", "stage": "EARLY|DEVELOPING|ACCELERATING|OVEREXTENDED|EXHAUSTED|UNKNOWN",
    "price_realization": "EARLY|PARTIAL|FULL|UNKNOWN", "confidence": "HIGH|MEDIUM|LOW", "summary": "…",
    "price_behavior": "PULL_UP|HOLDING_HIGH|ROTATION|DOWN_PRESS|BREAKDOWN|UNKNOWN",
    "environment_relation": "MARKET_FOLLOWING|SECTOR_CONFIRMED|STOCK_SPECIFIC|COUNTER_TREND_SUPPORT|COUNTER_TREND_HOLDING_HIGH|UNKNOWN",
    "time_horizon": "INTRADAY_SHORT|INTRADAY_PERSISTENT|CROSS_DAY_HYPOTHESIS|UNKNOWN",
    "entry_stance": "BUY_NOW|WAIT_TRIGGER|NO_CHASE|AVOID|UNKNOWN_ACTION",
    "holder_stance": "HOLD|HOLD_TIGHT|REDUCE|EXIT|UNKNOWN_ACTION", "action_window": "盘中即时／当日余下时段／隔夜",
    "leading_hypothesis": {"pattern": "疑似拉高出货", "status": "SUSPECTED|STRENGTHENING|CONFIRMED|WEAKENING|REJECTED", "summary": "…", "confirmation": "…", "invalidation": "…", "deadline": "…"},
    "evidence_refs": [], "counter_evidence_refs": [], "counter_evidence_note": "…",
    "next_observation": "…", "invalidation": "…"
  }],
  "stock_decisions": []
}
```

所有 evidence ref 必须存在于 packet。`INVALID` 时环境只能为 `UNKNOWN/INVALID`，板块与个股结论必须为空。没有实质变化时可输出空数组，不能以“继续观察”“暂不参与”填充页面。不要将供应商资金标签、成交额增量或盘口挂单单独当作主力意图证据；说明数据缺失、异步或事件归因不可用时，降低置信度或保持不明。
