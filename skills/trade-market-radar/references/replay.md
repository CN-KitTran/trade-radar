# Radar V2 Replay

历史回放用于验证候选版本，不用于重写原始信号。原始帧、packet、evaluation、thesis、decision、通知时点、复盘和 system version 都保持不可变。

## 模式与时钟

- `EVALUATION_ONLY`：复用当时冻结 packet，只比较判断。
- `FULL_CHAIN`：从当时 raw/快照重跑特征、事件、packet、判断和门禁。
- `JUDGMENT_ONLY`：两版本必须使用相同 frozen packet hash。
- `END_TO_END`：分别计入采集、模型、提交和送达时延。

不要把两个时钟合成单一得分。判断变好但更晚、失去前向空间，仍是退化。

## Manifest 与防前视

```bash
python3 "$RADAR_SKILL/scripts/radar_replay.py" manifest \
  --day-dir "<historical-day-dir>" \
  --mode EVALUATION_ONLY --clock JUDGMENT_ONLY \
  --system-version-json "<candidate-system-version.json>" \
  --cutoff-at "<historical-frame-time>" \
  --output "<replay-manifest.json>"
```

每个输入进入 evaluator 前都调用 `assert_no_lookahead` 对应的 guard：

```bash
python3 "$RADAR_SKILL/scripts/radar_replay.py" guard \
  --manifest-json "<replay-manifest.json>" \
  --artifact-json "<candidate-input-artifact.json>"
```

`OUTCOME_SENTINEL/D1_SETTLEMENT/OUTCOME_ATTRIBUTION/FUTURE_NEWS` 不能进入历史时点评估。D1 数据只用于结算。使用当日证券名称、制度、板块成员和当时已知消息，不用当前映射回填历史。

## 版本对照

对相同样本分别运行当前版与候选版，保存完整 system version、packet hash、动作、门禁结果和时延。`JUDGMENT_ONLY` 下 packet hash 不同直接拒绝：

```bash
python3 "$RADAR_SKILL/scripts/radar_replay.py" compare \
  --current-json "<current-result.json>" \
  --candidate-json "<candidate-result.json>" \
  --clock JUDGMENT_ONLY \
  --output "<version-comparison.json>"
```

## 样本隔离与发布

- `DEVELOPMENT_CASES`：触发本次修改的已知失败，只证明问题被修复。
- `REGRESSION_WINDOWS`：未参与规则编写的跨环境历史窗口。
- `FUTURE_SHADOW`：候选生成后的未见交易日，是发布前最终门。

同一冲击、方向链或根因的多只股票只算一个独立事件。分别比较发现召回与提前量、机会/风险行动、首次失效顺序、MFE/MAE 路径、脆弱性/背离漏判、门禁违规、重复运行稳定性、packet 大小、深评数量和端到端时延。首版不使用 realized P&L，也不压成单一收益分数。

候选至少满足：硬门禁违规为零；重大机会/风险召回不下降；目标根因改善；普通提醒不明显膨胀；packet 和深评硬预算不超限；未来 shadow 实际覆盖目标条件。历史通过只进入 `HISTORICAL_PASS`，用户确认且 shadow 通过后才能激活。
