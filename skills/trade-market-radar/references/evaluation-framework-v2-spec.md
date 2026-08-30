# 雷达评估框架 V2 规格

- 日期：2026-08-20
- 状态：讨论稿 v0.7（完成二次多角度审计修订，待用户确认）
- 适用对象：`trade-market-radar`
- 目标版本：评估协议 `evaluation_schema_version = 2`
- 范围：全市场快速发现、方向研判、个股开仓/持有/退出、多时域决策、跨帧验证、跨日信号复盘和历史验收

## 目录

1. 背景
2. 目标与非目标
3. 总体架构
4. 按域数据有效性与评估授权
5. 时间归一化轨迹
6. 正交评估模型
7. 统一方向评估
8. 证据引用协议
9. 假设与自动结算
10. 结构化评估契约
11. 校验门禁
12. HTML 展示契约
13. 状态持久化
14. 校准与报告
15. 实现边界建议
16. 分阶段迁移
17. 验收场景
18. 讨论焦点与当前默认决策
19. 成功标准
20. 发现优先的双链路
21. A 股多时域情景决策模型
22. TDX 全市场轻扫描与并行发现
23. 个股交易假设与开仓/持有/退出
24. 端到端时延、存储与运行蓝图
25. 跨日信号复盘与失败归因
26. 历史回放、改进反馈与候选版本验收

## 1. 背景

现有雷达已经完成数据采集、压缩、跨帧硬状态、事实轨迹、LLM 评估、HTML 追加和自链调度。它的主要优势是事实与判断分层、同帧证据约束、状态可恢复和输出可审计。

当前系统仍有十三个结构性问题：

1. 数据严重缺失时仍会输出环境温度和方向结论，缺少先于市场判断的数据有效性总闸门。
2. 周期、情绪和认知不确定性混在七态标签中，不同性质的状态被压到同一轴线上。
3. 连续帧语义受扫描频率影响；高频两帧和低频两帧代表的时间长度不同。
4. 机会榜、风险榜、周期状态和空仓/持有立场混在一起，可能出现“机会：分歧，空仓回避”的语义冲突。
5. “下轮验证”是自然语言提示，没有形成可结算、可统计、可校准的假设记录。
6. 采集、LLM 评估、HTML 追加和下一帧调度串行耦合，模型耗时会直接推迟下一次市场观察。
7. 当前状态容易被线性外推，缺少时段、来路、脆弱性、修复能力和多分支情景，无法表达“当前强但后续跳水风险高，跳水后又可能修复”这类路径依赖。
8. 方向判断尚未连接个股角色、用户持仓、T+1 可卖状态和交易假设，无法形成具体股票的开仓、持有和退出决策。
9. 收盘复盘尚未区分当日过程质量与跨日结果成熟度，也没有形成“原始数据 -> 信号结算 -> 改进归因 -> 候选 Skill -> 历史/未来验收”的版本化反馈闭环。
10. 慢速 LLM 可能基于旧帧生成行动结论，当前只有状态防覆盖，没有在信号发布前用最新事实重新授权。
11. 高延伸、高脆弱和高修复能力可以同时出现，但行动门禁尚未强制区分“冲击前可观察”和“冲击吸收后可开仓”。
12. 复盘中的路径事实、语义归因和黑天鹅审批职责混在一起，部分不可机械判定的标签缺少责任边界。
13. 现有复盘主要评价已发信号，没有独立的盘后结果哨兵识别漏掉的重大机会与风险，因而无法可靠计算发现召回。

V2 不强制新增付费数据源，但阶段 D 的完整能力要求网关能够提供可审计的时点化证券主数据、板块成员和公司行为。现有数据源无法提供时，相应 capability 必须保持 `UNKNOWN/UNAVAILABLE` 并限制动作，不能用猜测补齐。V2 同时解耦采集时钟与 LLM 评估。核心原则是：**发现层对漏报负责，研判层对误报负责，行动层对可交易性负责；当前状态不等于未来路径。**

## 2. 目标与非目标

### 2.1 目标

1. 每帧数据就绪后立即产生高召回候选事件，不等待 LLM 或 HTML。
2. 数据不足时按信号域保留可用发现能力，同时禁止残缺证据生成完整市场结论。
3. 将环境、周期、结构、情绪、置信度、可交易性和行动立场拆成正交维度。
4. 所有连续性描述使用真实时间和有效观察点，不再只使用帧数。
5. 将当前状态、历史路径、时段位置、脆弱性、修复能力和未来情景分开表达。
6. 每个方向形成可审计的假设：支持证据、反向证据、失效条件、验证期限。
7. 下一有效帧自动结算结构化条件，区分确认、否定、待定和不可验证。
8. 保持现有 raw/compact、HTML 时间线和 radar-state 的可读取性。
9. 为后续离线回放和效果评估提供稳定数据结构。
10. 在方向与个股并行发现的基础上，将少量高优先级个股转化为可验证的开仓、持有和退出决策。
11. 个股决策始终绑定原始交易假设、持仓上下文状态、T+1 约束和多时域情景；未提供持仓时显式标记 `MISSING`，避免伪造个性化信息或随价格逐帧改口。
12. 每日收盘同时复盘当日信号过程并结算上一交易日成熟信号，按完整价格路径而不是单一终点判断质量。
13. 改进建议先完成根因归类和历史回放，再以未来影子运行作为候选 Skill 的最终发布门。
14. 所有可见行动信号在发布前必须基于最新有效帧重新校验授权、触发、失效、脆弱性、可交易性和价格路径；过时提案不得直接发布。
15. 盘后使用与雷达事件流独立的结果哨兵评价重大机会/风险漏报；未来结果只用于复盘，绝不回流到 D0 输入。
16. 已成功落盘的原始帧、事件、决策和复盘数据不得自动删除；盘中关键数据直接写入 vault 外持久归档根，`/tmp` 只能保存丢失后可由持久数据重建的工作缓存。

### 2.2 非目标

1. V2 不自动下单、不连接券商交易端，也不承诺收益。
2. V2 可以输出具体股票的条件开仓、持有、减仓和退出倾向；未配置资金与组合风险约束时，不输出精确股数或仓位比例。
3. V2 不把市场判断改造成固定阈值交易策略。
4. V2 只定义并实现基于已缓存时点数据的离线回放与版本对照，不自动搜索最优参数、不根据历史收益自动改写 Skill，也不把历史通过视为未来收益证明。
5. V2 不要求新增付费数据源或改变催化问询菜单；采集频率仍由模式决定，但采集时钟不再等待 LLM 完成。
6. V2 不回写或重排已有 HTML entry。
7. 首版不记录用户真实成交，不评价实际账户收益；只评价雷达在信号时点给出的发现、机会、风险和条件动作。

## 3. 总体架构

V2 使用固定采集时钟和快速/慢速双链路：

```text
TDX 全 A 轻量快照 ──> 个股特征/事件 ──┐
                                      ├─> 统一事件流 ─> 即时提醒
板块/资金/涨停扫描 ──> 方向特征/事件 ─┤                 （不等待 LLM）
                                      │
持仓/活跃池高频跟踪 ─> 持仓风险事件 ──┘
                                      |
                                      `─> 事件聚类与方向/个股关联
                                           -> 上轮假设结算
                                           -> LLM 多时域研判
                                           -> 个股开仓/持有/退出决策
                                           -> 评估 JSON 门禁与 HTML
                                           -> radar-state / thesis ledger
```

板块与个股是并行发现源，互不作为前置门槛。板块事件可以下钻寻找个股，个股事件也可以先被发现后再聚类到方向。用户持仓与活跃候选使用独立高频通道，不能等待全市场或板块帧。

职责边界：

| 层 | 负责 | 不负责 |
|---|---|---|
| 采集层 | 原始市场事实、错误诊断 | 市场含义 |
| 有效性层 | 通道可用性、证据年龄、允许的评估动作 | 环境温度、周期判断 |
| 轨迹层 | 差值、每分钟变化率、持续分钟数、断链 | 健康/恶化等语义 |
| 事件发现层 | 首现、拐点、加速度、背离、扩散和紧急度 | 完整市场结论、行动建议 |
| 即时提醒层 | 新候选与紧急风险的低延迟送达、去重和抑制 | 等待多通道确认 |
| LLM 评估层 | 多维判断、证据权衡、假设与立场 | 手算轨迹、自由生成 HTML |
| 个股决策层 | 个股角色、交易假设、持仓状态、T+1、开仓/持有/退出 | 自动下单、脱离方向与组合孤立判断 |
| 校验/渲染层 | Schema、证据引用、状态约束、HTML | 修改 LLM 判断 |
| 结算层 | 按结构化条件验证上轮假设 | 事后重写原结论 |

## 4. 按域数据有效性与评估授权

`evaluation_health.status` 描述“能否完成全市场研判”，不是快速发现层的总开关。每个数据域另有独立 capability；健康域可以继续产生候选事件，失效域只停止自身事件。

例如只有指数通道可用时：全市场研判为 `INVALID`，不得输出环境温度和方向立场，但指数急跌、急拉或破低事件仍可即时提醒，并明确标注“仅指数证据”。

### 4.1 通道分组

常规交易时段的通道分为：

| 分组 | 通道 | 性质 |
|---|---|---|
| 指数 | `indices` | 核心 |
| 市场宽度 | `breadth` | 核心 |
| 方向发现 | `sectors.surge/slump`、板块资金异常 | 核心，任一路有效即可 |
| 个股资金 | `flow.in/out` | 核心 |
| 涨停结构 | `limit_up`、`limit_up_by_sector` | 核心，任一路有效即可 |
| 暗盘 | `dark_pool` | 可选，L2 配额失败不得拖低核心有效性 |
| 多窗口背景 | `sector_windows`、`multi_day` | 可选，缺失只降低方向背景置信度 |
| 量比榜 | `volume_surge` | 可选 |

竞价阶段按市场语义调整期望通道：09:15-09:25 的大单、封单等未成交或失真通道不进入有效性分母。休市、午休和冻结段不产生评估帧。

### 4.2 有效性状态

`evaluation_health.status` 只有三种：

#### `VALID`

同时满足：

1. 指数可用；
2. 宽度可用；
3. 方向发现可用；
4. 个股资金或涨停结构至少一组可用；
5. 所有被引用证据均来自本帧或明确标注的上轮有效帧。

允许：完整环境判断、方向升降级、置信度最高到 `HIGH`、创建新假设。

#### `DEGRADED`

指数可用，且宽度、方向发现、个股资金、涨停结构四组中至少两组可用，但不满足 `VALID`。

允许：

- 输出环境判断，但标题必须带“证据降级”；
- 延续或降级已有方向；
- 新方向只能标记为 `WATCH`，不得给 `PROBE` 或 `PARTICIPATE`；
- 置信度最高为 `MEDIUM`；
- 假设必须把缺失通道写入反向证据或限制条件。

#### `INVALID`

满足任一条件：

1. 指数不可用；
2. 除指数外，可用核心组少于两组；
3. 当前 compact 与最后有效非指数证据间隔超过 6 分钟；
4. `fetch_errors` 表明核心查询结果可能被错误字段替代，无法确认数据语义。

行为：

- 环境温度为 `UNKNOWN`，不得输出进攻/中性/防守；
- 慢速研判不生成新的方向排序、周期升降级或行动立场；
- 快速发现仍可从健康域产生候选事件，但事件置信度受域健康状态限制；
- 上轮方向以 `FROZEN` 快照展示，注明最后有效时间和证据年龄；
- 未结算假设保持 `PENDING_DATA`，不得记为失败；
- HTML 必须显示数据不可判原因；
- 当前帧不得延长任何连续性链。

### 4.3 数据有效性对象

由脚本生成并写入 compact 与 radar-state：

```json
{
  "evaluation_health": {
    "status": "VALID",
    "phase": "continuous_auction",
    "generated_at": "2026-08-20 10:03:00",
    "last_valid_at": "2026-08-20 10:03:00",
    "evidence_age_minutes": 0,
    "expected_groups": ["indices", "breadth", "direction", "flow", "limit_up"],
    "available_groups": ["indices", "breadth", "direction", "flow", "limit_up"],
    "missing_groups": [],
    "optional_missing": ["dark_pool"],
    "reason_codes": [],
    "action_authorization": {
      "decision_mode": "SIGNAL_ONLY",
      "new": ["evaluate_environment", "transition_phase", "create_hypothesis", "ENTRY_WATCH", "ENTRY_READY"],
      "continue": ["freeze_or_update_thesis", "HOLD"],
      "risk": ["risk_event", "REDUCE", "EXIT"],
      "blocked": ["LOCKED_RISK"],
      "reason_codes": ["PORTFOLIO_CONTEXT_MISSING"]
    },
    "capabilities": {
      "indices": {"status": "FRESH", "ttl_seconds": 60, "allow_event": true},
      "direction": {"status": "FRESH", "ttl_seconds": 180, "allow_event": true},
      "flow": {"status": "FRESH", "ttl_seconds": 180, "allow_event": true},
      "limit_up": {"status": "FRESH", "ttl_seconds": 180, "allow_event": true},
      "dark_pool": {"status": "UNAVAILABLE", "ttl_seconds": 180, "allow_event": false}
    }
  }
}
```

`reason_codes` 使用稳定枚举，例如：

- `INDEX_MISSING`
- `CORE_GROUPS_INSUFFICIENT`
- `CORE_EVIDENCE_STALE`
- `FIELD_SEMANTICS_UNTRUSTED`
- `BACKGROUND_MISSING`
- `DARK_POOL_UNAVAILABLE`

暗盘和背景缺失只能进入 `optional_missing` 或方向级限制，不得单独使整帧变为 `INVALID`。

域状态使用 `FRESH / STALE / UNAVAILABLE / UNTRUSTED`。TTL 按数据语义配置，不再用一个全局陈旧阈值控制所有发现能力：指数默认 60 秒，盘中资金/板块/涨停默认 180 秒，多窗口背景在交易日内有效。全局 6 分钟仅保留为“完整研判是否还能沿用旧方向上下文”的上限。

### 4.4 唯一行动授权矩阵

`evaluation_health.status` 只描述全市场研判能力；真正控制动作的是脚本根据全局健康、目标对象域、决策视角、原 thesis 和组合快照生成的 `action_authorization`。LLM 只能在该集合内提出动作，不得自行解释例外。

| 状态 | 新方向/新 thesis | 空仓机会动作 | 已有 thesis | 持仓风险动作 |
|---|---|---|---|---|
| `VALID` | 允许 | 允许 `ENTRY_WATCH`；满足第 11.1、11.2、23.5 节全部门禁后允许 `ENTRY_READY` | 允许延续、升降级或关闭 | 目标股票、原 thesis 和持仓域有效时允许 |
| `DEGRADED` | 新方向最高 `WATCH`，新 thesis 最高 `ENTRY_WATCH` | 禁止新发或维持可执行含义的 `ENTRY_READY` | 只能延续、降级、关闭或冻结；历史上已发布的 `ENTRY_READY` 不删除，但当前状态必须降为 `ENTRY_WATCH/EXPIRED` | 与风险判断直接相关的股票、thesis、持仓域均有效时允许 `REDUCE/EXIT/LOCKED_RISK`，否则只发风险事件 |
| `INVALID` | 禁止 | 禁止 | 冻结或关闭，不产生新市场解释 | 只有股票价格、原 thesis 硬条件和持仓快照均有效时才允许风险动作；否则只发注明数据限制的紧急风险事件 |

授权按动作逐项生成，不允许只用一个全局布尔值。至少包含：

- `can_create_thesis`
- `can_publish_entry_watch`
- `can_publish_entry_ready`
- `can_publish_hold`
- `can_publish_reduce`
- `can_publish_exit`
- `can_publish_locked_risk`

任一动作的授权必须附稳定 `reason_codes` 和所依赖域的状态。`DEGRADED` 下“执行已在有效帧成立的条件”只表示保存原信号历史或结算 predicate，不构成继续向用户表达当前可开仓；系统没有成交回报时更不能假设用户已经执行。

## 5. 时间归一化轨迹

### 5.1 轨迹字段

所有轨迹点继续保留 `t` 和原值，并由脚本补充：

```json
{
  "from": "09:36",
  "to": "09:39",
  "elapsed_minutes": 3,
  "delta": 8.7,
  "rate_per_minute": 2.9,
  "valid_observations": 2,
  "continuous_minutes": 3,
  "gap_minutes": 0
}
```

### 5.2 连续性规则

1. “N 连增/连减”改为“持续 N 分钟，M 个有效观察点”。
2. 斜率排序使用 `rate_per_minute`，不使用“每帧变化”。
3. `INVALID` 帧不产生轨迹点，也不延长连续时间。
4. 相邻有效观察点间隔超过 6 分钟时断链；新点作为新基线，不产出跨间隔斜率。
5. 午休和竞价冻结段属于计划间隔；恢复后的第一帧只建立基线，不与休市前相减。
6. 文案可以保留“二连”等辅助说法，但必须同时带真实分钟数；判断不得只依赖帧数。

这样，高频和低频模式对同一段市场变化具有相同时间语义。

## 6. 正交评估模型

### 6.1 环境层

`environment.temperature`：

- `ATTACK`：进攻
- `NEUTRAL`：中性
- `DEFEND`：防守
- `UNKNOWN`：数据不可判，仅 `INVALID` 使用

环境层必须列出：

1. 赚钱/亏钱效应证据；
2. 量能或宽度证据；
3. 主线与指数是否共振；
4. 一条最重要的反向证据；
5. 相对上轮是升温、持平还是降温。

环境温度只回答“整体风险预算”，不描述具体方向周期。

### 6.2 方向周期

`cycle_phase` 只保留生命周期语义：

- `START`：启动
- `GROW`：发酵
- `RUSH`：加速
- `FADE`：分歧
- `EBB`：退潮

原“冰点”移到情绪轴，原“混沌”移到置信度/可判定性，不再作为周期标签。

### 6.3 趋势结构

`structure`：

- `UP`：多窗口结构上行
- `RANGE`：结构震荡或方向不一致
- `DOWN`：多窗口结构下行
- `UNKNOWN`：背景缺失，不能判断

结构只基于 `sector_windows`、`multi_day` 和明确补查结果，不用单日涨跌替代。

### 6.4 情绪位置

`sentiment`：

- `HOT`：一致或拥挤，高位风险上升
- `NORMAL`：非极端状态
- `ICE`：亏钱效应或抛压处于极端区，可能孕育反转但不等于已反转
- `UNKNOWN`：证据不足

`ICE` 不能直接产生机会立场。只有后续资金衰竭或首启证据，周期才可进入 `START`。

### 6.5 证据置信度

`confidence` 表示证据对结论的支持强度，不表示收益概率：

- `HIGH`：核心证据完整，至少两个独立维度同向，且无同等级反证
- `MEDIUM`：证据完整但存在重要反证，或数据处于 `DEGRADED`
- `LOW`：单通道、首次出现、依赖上轮证据或反证明显
- `INVALID`：整帧不可判

约束：

- `DEGRADED` 最高为 `MEDIUM`；
- 机会侧首次信号默认不高于 `LOW`；
- `INVALID` 只能为 `INVALID`；
- 置信度变化必须引用证据变化，禁止因文案语气自行升降。

### 6.6 可交易性

`tradability`：

- `TRADABLE`：存在可见、未封死的前排路径
- `LIMITED`：仅二线、拥挤或流动性受限
- `NO_ENTRY`：前排全封或没有可执行路径
- `UNKNOWN`：龙头/前排证据缺失

可交易性不改变周期状态。例如方向可以处于 `GROW`，同时为 `NO_ENTRY`。

### 6.7 双视角立场

空仓者立场 `flat_stance`：

- `WATCH`：观察
- `PROBE`：条件满足后可试错
- `PARTICIPATE`：条件满足后可参与
- `AVOID`：回避
- `UNKNOWN`：数据不可判

持有者立场 `holder_stance`：

- `HOLD`：持有观察
- `REDUCE`：减仓倾向
- `EXIT`：退出倾向
- `WATCH`：等待更多证据
- `UNKNOWN`：数据不可判

立场仍只到倾向级，不输出仓位和价格。`PROBE`/`PARTICIPATE` 必须绑定可结算的验证条件。

## 7. 统一方向评估

V2 取消 HTML 中重复的“机会榜/风险榜”容器，改为单一“方向评估”列表。每个方向同时表达状态、立场和可交易性，避免榜名与内容冲突。

方向记录：

```json
{
  "direction_id": "医药生物",
  "display_name": "医药生物方向",
  "components": ["医药生物", "创新药", "生物疫苗"],
  "cycle_phase": "FADE",
  "structure": "UP",
  "sentiment": "HOT",
  "confidence": "MEDIUM",
  "tradability": "NO_ENTRY",
  "flat_stance": "AVOID",
  "holder_stance": "REDUCE",
  "transition": {
    "from": "RUSH",
    "to": "FADE",
    "change": "DOWNGRADE"
  },
  "evidence_refs": ["sector:医药生物:dayu", "lu_group:医药生物", "leader:凯莱英"],
  "counter_evidence_refs": ["structure:医药生物:20d"],
  "summary": "资金仍在但涨停群收缩，结构未破、周期转弱",
  "limitations": ["前排全封"]
}
```

排序优先级：

1. 新出现且影响决策的变化；
2. 主线方向；
3. 高置信度风险；
4. 条件接近满足的观察方向；
5. 无变化的延续方向。

不得因为方向处于机会侧就隐藏风险证据，也不得因为进入 `FADE` 就从上一轮列表静默消失。

## 8. 证据引用协议

### 8.1 稳定引用

LLM 不直接复制任意数字作为唯一证据，而是引用 compact/state 中可解析的 `evidence_ref`。脚本在渲染时把引用解析为当帧数字和来源。

引用示例：

```text
index:创业板:chg
breadth:current
sector:创新药:dayu
sector_window:创新药:shape
flow:药明康德:dayu
dark_pool:恒瑞医药:dark_yi
lu_group:医药生物:count
leader:凯莱英
slope:sector:创新药:dayu
```

### 8.2 支持与反证

每个非 `UNKNOWN` 方向至少包含：

- 一条支持证据；
- 一条反向证据；若确无反证，明确写 `counter_evidence_refs: []` 并给出 `counter_evidence_note: "本帧未见同等级反证"`；
- 一条限制或失效条件。

心法、格言和历史经验只能写入 `interpretation_note`，不能进入 `evidence_refs`。

## 9. 假设与自动结算

### 9.1 假设对象

需要 `PROBE`、`PARTICIPATE` 或等待确认的关键判断必须创建假设：

```json
{
  "hypothesis_id": "20260820-1003-存储-01",
  "direction_id": "存储",
  "claim_type": "CONTINUATION",
  "claim": "存储资金首启可能延续",
  "created_at": "2026-08-20 10:03:00",
  "baseline_ref": "sector:存储芯片:dayu",
  "predicate": {
    "metric_ref": "sector:存储芯片:dayu",
    "operator": "GT_BASELINE",
    "minimum_valid_observations": 1
  },
  "deadline": {
    "type": "TRADING_MINUTES",
    "value": 6,
    "observation_tolerance_minutes": 3
  },
  "display_condition": "资金继续增强",
  "status": "OPEN"
}
```

支持的首版操作符：

- `GT_BASELINE`
- `LT_BASELINE`
- `REMAINS_IN_LIST`
- `EXITS_LIST`
- `CROSSES_ZERO_UP`
- `CROSSES_ZERO_DOWN`
- `NON_DECREASING`
- `NON_INCREASING`

baseline 数值由脚本从当前 compact 解析并写入 ledger，LLM 不手抄。

### 9.2 结算状态

- `CONFIRMED`：期限内条件满足
- `REJECTED`：期限内出现明确反向结果
- `EXPIRED`：期限结束但既未满足也未明确反向
- `PENDING_DATA`：到达期限但仍在观察容差窗口内，且没有有效帧
- `UNVERIFIABLE`：引用对象永久失去可解析性或收盘后仍无有效数据

期限使用交易分钟，午休和非交易时段不计时。只有 `VALID` 或允许该指标判断的 `DEGRADED` 帧可结算：脚本在期限时点后的首个有效观察上判断 predicate；期限后 3 个交易分钟内仍无有效观察则记为 `UNVERIFIABLE`，不得记为 `REJECTED`。

### 9.3 与“下轮验证”的关系

HTML 仍显示简短“下轮验证”，但文本从开放假设的 `display_condition` 自动生成。自然语言不再是唯一状态源。

上轮验证结果在本帧方向评估之前显示：

```text
验证：存储资金继续增强 -> 已确认（24.9 -> 31.2 亿，3 分钟）
```

原结论不修改；结算结果作为新事实追加。

## 10. 结构化评估契约

LLM 每帧生成结构化评估，由 runner 直接写入 `~/Projects/radar-data/YYYY-MM/YYYY-MM-DD/eval/radar_eval_<frame_id>_<evaluation_id>.json`。写入遵守第 24.4 节的同目录 `.partial`、校验和原子 rename，不得把 `/tmp` 中的文件作为唯一副本；LLM 不再直接写正文 HTML。顶层结构：

```json
{
  "evaluation_schema_version": 2,
  "evaluation_id": "evaluation-20260820-100300-stock-01",
  "frame_id": "20260820-100300-stock-01",
  "system_version_id": "radar-system-20260820-v2.0.0",
  "source_packet_ref": "packet-20260820-100300-01",
  "frame_time": "2026-08-20 10:03:00",
  "health_status": "VALID",
  "decision_mode": "SIGNAL_ONLY",
  "environment": {
    "temperature": "ATTACK",
    "transition": "WARMER",
    "confidence": "HIGH",
    "evidence_refs": ["breadth:current", "index:创业板:chg", "lu:count"],
    "counter_evidence_refs": ["index:科创50:chg"],
    "summary": "赚钱效应扩散，但科技方向仍弱"
  },
  "changes": [],
  "directions": [],
  "stock_candidates": [],
  "stock_decisions": [],
  "portfolio_context": {
    "status": "MISSING",
    "snapshot_ref": null
  },
  "hypotheses": [],
  "fact_highlights": [],
  "interpretation_note": ""
}
```

`evaluation_id / frame_id / system_version_id / source_packet_ref` 必须与 runner 和冻结 packet 完全一致，`health_status` 必须与脚本生成的 `evaluation_health.status` 完全一致，否则门禁失败。

### 10.1 `INVALID` 专用契约

当健康状态为 `INVALID`：

- `environment.temperature` 必须为 `UNKNOWN`；
- `environment.confidence` 必须为 `INVALID`；
- `directions` 只能为空；
- 不得创建新开仓决策；只有持仓快照、个股价格域和原 thesis 硬条件仍可验证时，`stock_decisions` 才可包含 `REDUCE / EXIT / LOCKED_RISK`，否则只输出不带执行动作的持仓紧急风险事件；
- `hypotheses` 只能为空；
- `changes` 只能包含数据状态变化；
- `summary` 必须说明缺失组、最后有效时间和证据年龄。

冻结方向由渲染器从 radar-state 读取，不由 LLM 重写。

## 11. 校验门禁

`radar_append.py` 在写入前执行：

1. JSON Schema 和枚举校验；
2. 帧时间与 raw/compact 一致性校验；
3. health 状态一致性校验；
4. 所有 `evidence_ref` 可解析性校验；
5. 同帧/上轮来源校验；
6. 状态与立场组合约束；
7. 假设 predicate 可执行性校验；
8. 主线名称和成分连续性校验；
9. 结构化对象通过后才渲染 HTML；
10. 任一失败均 exit 1，不静默回退 V1 自由 HTML。

关键组合约束：

- `INVALID` 帧不得含方向和新假设；
- `NO_ENTRY` 不得配 `PROBE`/`PARTICIPATE`；
- `UNKNOWN` 结构不得被描述为顺势或逆势；
- `ICE` 不得直接配 `PARTICIPATE`；
- `DEGRADED` 的新方向不得高于 `WATCH`；
- `PROBE`/`PARTICIPATE` 必须有开放假设；
- 周期跨两级以上必须有 `transition_reason_refs`；
- `ENTRY_READY` 必须绑定个股交易假设、有效触发条件、失效条件、事前风险包络和 T+1 风险说明；
- `ACTUAL_HOLDER` 的 `HOLD`/`REDUCE`/`EXIT` 必须引用当前持仓快照与原始交易假设；`HYPOTHETICAL_HOLDER` 必须标记 `CONDITIONAL` 且不得引用虚构数量、成本或可卖状态；
- `PORTFOLIO_AWARE` 下今日买入且 `sellable_qty=0` 时不得输出可立即执行的 `EXIT`，只能输出 `LOCKED_RISK` 和次日处理条件；`SIGNAL_ONLY` 不得生成 `LOCKED_RISK`；
- 未提供组合状态时，只能输出市场视角的条件决策，不得输出精确仓位或个性化加减仓数量。
- 任一动作必须存在于脚本生成的 `action_authorization` 中；LLM 输出不构成授权。
- `ENTRY_READY` 在结构化校验通过后仍必须经过第 11.1 节最新帧提交门和第 11.2 节送达前复核，不能从旧证据帧直接发布或延迟补发。

### 11.1 行动提案与最新帧提交门

慢速 LLM 输出的是 `action_proposal`，不是已经生效的行动信号。提案至少保存：

```json
{
  "action_proposal_id": "action-proposal-20260820-1005-600519-FLAT-01",
  "basis_frame_id": "20260820-1003",
  "evaluation_ready_at": "2026-08-20T10:05:42+08:00",
  "proposed_action": "ENTRY_READY",
  "thesis_id": "20260820-1005-600519-01",
  "commit_guard": {
    "all_of": [
      {"metric_ref": "stock:600519:entry_trigger", "operator": "IS_TRUE"},
      {"metric_ref": "stock:600519:entry_clearance", "operator": "EQ", "value": "CLEARED"}
    ]
  }
}
```

`radar_append.py` 或独立 `radar_action_commit.py` 在同一原子提交中读取最新已完成帧，重新计算：

1. 最新 `action_authorization.can_publish_<action>`；
2. 全局健康和提案引用的每个目标域是否仍满足该动作的新鲜度；
3. 原 thesis 的触发条件是否仍全部成立、失效条件是否仍未触发；
4. 股票是否仍可交易，是否新增停牌、涨跌停封死、盘口失真或制度不明；
5. 从 `basis_frame_id` 到最新帧是否出现新冲击、风险升格、价格过度延伸、资金/宽度/龙头背离或风险包络突破；
6. 高延伸/高脆弱对象是否满足第 23.5 节的冲击吸收和剩余前向空间门禁；
7. `commit_guard` 中所有 predicate 是否可在最新帧确定性求值。

提交结果只有：

- `COMMITTED`：生成新的 `decision_id`，此时才记录 `evaluation_committed_at`；
- `DOWNGRADED`：默认降为 `ENTRY_WATCH` 或只保留风险事件，并记录失败门禁；
- `REJECTED_STALE`：依赖域过期、最新事实冲突或 predicate 不可执行，不发布原动作；
- `REJECTED_INVALIDATED`：失效或风险包络突破，不发布原动作并结算原 thesis。

提交门不得让 LLM 再解释最新数据，也不得静默沿用旧值。被拒提案保留在审计日志中，但不进入用户可见的 `ENTRY_READY`。风险事件可以在新事实出现时由快速链先行发布；慢速提案不能压低已升格的风险状态。

### 11.2 通知送达前复核

`COMMITTED` 只表示行动已经通过提交门，不表示它可以在任意延迟后继续送达。通知 worker 在每次实际送达前执行确定性的 `delivery_authorization`：

1. 当前时间不得晚于动作 `expires_at`；
2. 读取最新已完成帧，重新检查对应 `can_publish_<action>`、目标域新鲜度、thesis 触发/失效、可交易性和关键风险状态；
3. 从 `evaluation_committed_at` 到送达前不得出现风险升格、包络突破或同一 thesis 的更新决策；
4. 重试使用同一 `decision_id` 和幂等键，不能创建第二条行动，也不能绕过复核；
5. `notification_ready_at` 只在用户实际可见后写入。

复核结果使用 `DELIVERED / SUPPRESSED_EXPIRED / SUPPRESSED_STALE / SUPPRESSED_INVALIDATED / DOWNGRADED_DELIVERED`。机会动作过期或失效后不补发；允许降级时只能送达最新的 `ENTRY_WATCH` 或风险状态，并明确原动作已失效。风险事件重试也必须合并期间更新，不能把较旧风险级别覆盖到最新状态。

## 12. HTML 展示契约

现有页面外壳、颜色和顶部追加规则保持不变。每帧内容调整为：

```text
标题：数据有效性 + 环境温度 + 一句环境结论
1. 上轮验证结果
2. 变盘发现
3. 方向评估（统一列表）
4. 个股候选与持仓风险
5. 开仓/持有/退出决策（有正式假设时）
6. 数据质量（DEGRADED/INVALID 时必显）
7. 事实轨迹
8. 下轮验证
```

方向行建议格式：

```text
[周期:分歧][结构:上行][情绪:拥挤][置信:中]
医药生物 | 空仓:回避 | 持有:减仓倾向 | 可交易性:无上车点
证据：资金仍在但涨停群收缩；反证：20日结构仍上行
```

`INVALID` 示例：

```text
数据：不可判 · 最后有效 10:42 · 证据陈旧 7 分钟
环境：未知
冻结状态：医药生物/有色/CPO（仅展示，不重判）
缺失：宽度、板块、个股资金、涨停结构
```

V2 不再要求 HTML 中存在“机会：”“风险：”标记；门禁改为检查结构化评估对象和确定性渲染结果。

## 13. 状态持久化

`radar-state` 增加：

```json
{
  "schema_version": 2,
  "evaluation_health": {},
  "last_valid_frame": {},
  "direction_states": {},
  "stock_candidate_pool": {},
  "stock_theses": {},
  "portfolio_snapshot_ref": null,
  "active_system_version": {
    "system_version_id": "radar-system-20260820-v2.0.0",
    "skill_hash": "sha256:example",
    "script_bundle_hash": "sha256:example",
    "evaluation_schema_version": 2,
    "model_id": "recorded-model-id",
    "prompt_hash": "sha256:example",
    "inference_config_hash": "sha256:example",
    "gateway_hash": "sha256:example",
    "adapter_versions": {"tdx": "eltdx-0.5.1"},
    "data_source_config_hash": "sha256:example",
    "security_master_version": "security-master-20260820-v1",
    "membership_snapshot_version": "membership-20260820-v1",
    "trading_calendar_version": "cn-calendar-2026-v1",
    "threshold_set_version": "radar-thresholds-v1",
    "signal_risk_policy_ref": "a-share-signal-baseline-v1",
    "sentinel_match_version": "sentinel-match-v1",
    "feature_flags_hash": "sha256:example"
  },
  "pending_signal_reviews": [],
  "open_hypotheses": [],
  "recent_settlements": [],
  "evaluation_metrics": {
    "created": 0,
    "confirmed": 0,
    "rejected": 0,
    "expired": 0,
    "unverifiable": 0
  }
}
```

兼容规则：

1. 旧状态无 `schema_version` 时按 V1 读取；
2. 首个 V2 有效帧从 V1 主线和轨迹初始化，但不伪造历史假设；
3. 现有 `sector_track`、`dark_track`、`lu_track`、`flow_track`、`seal_track` 保留；
4. 轨迹读取器兼容缺少时间归一化派生字段的旧点；
5. 不修改旧 entry，只更新动态 `radar-state` 和 `radar-data`。

状态体积规则：

- `open_hypotheses` 保留当日全部未结算假设；
- `stock_candidate_pool` 只保存活跃候选的紧凑特征、晋级原因和 TTL；
- `stock_theses` 保存正式进入行动层的个股假设及决策历史，不保存券商凭证；
- 组合和持仓原始数据放在独立本地状态文件，radar-state 只存只读快照引用与决策所需摘要；
- `active_system_version` 保存完整运行指纹：Skill、脚本、Schema、模型、prompt、推理配置、网关/适配器、数据源配置、证券主数据、板块成员、交易日历、阈值、基准风险政策、哨兵匹配规则和 feature flags；`pending_signal_reviews` 只保存尚未到 D1 成熟点的信号 ID 与期限；
- 完整 signal review、人工备注、proposal 和版本对照报告保存在 vault 外独立 ledger，不进入 radar-state；
- `recent_settlements` 只保留最近 30 分钟，供盘中恢复和展示；
- 完整结算记录保存在各帧 eval JSON、raw summary 和收盘归档中；
- `evaluation_metrics` 保存当日累计计数，避免 radar-state 随帧数无限增长。

版本默认只在盘前原子激活。开放 thesis、已提交信号和待复盘对象固定引用创建时的 `system_version_id`，不得随当前版本切换而改写；盘中确定性紧急修复必须创建新的 version epoch。回滚切换版本引用和对应状态命名空间，不把新版本状态按旧 Schema 强读。

## 14. 校准与报告

V2 首版只统计框架自身能够可靠定义的指标：

1. 假设确认率：`CONFIRMED / 可结算假设`
2. 假设否定率：`REJECTED / 可结算假设`
3. 不可验证率：数据问题导致的 `UNVERIFIABLE` 占比
4. 弃权正确性：`INVALID` 帧是否确实没有生成市场结论
5. 状态抖动率：同一方向 30 分钟内周期变化次数
6. 发现提前量：结构化事件首次出现到方向升降级的分钟差
7. 证据覆盖：每个结论的支持、反证和可解析引用完整率
8. 候选转正式个股假设的比例
9. 记录开仓决策的时点、基准价和观察期限，供盘后/离线计算最大有利/不利变动（MFE/MAE）
10. 持有、减仓和退出后的情景兑现与决策反悔率
11. 持仓风险从首次可见到提醒的延迟
12. T+1 锁定期间风险事件的覆盖率
13. 行动信号 `VALID/LATE/FALSE/MIXED/UNSCORABLE` 分布
14. `FAVORABLE_FIRST/ADVERSE_FIRST_RECOVERED/ADVERSE_UNRECOVERED/NO_FORWARD_EDGE` 路径分布
15. 失效先于有利确认的比例，以及失效后修复被错误追认的次数
16. `MISSED_FRAGILITY/MISSED_EXTENSION/BAD_ACTION_GATE` 归因频率
17. 外部冲击中普通消息、证据不足事件和严格黑天鹅的分布
18. 当前版本与候选版本在相同时点数据上的发现、行动、门禁和稳定性差异
19. outcome sentinel 的 `DETECTED_EARLY/DETECTED_LATE/MISSED/UNVERIFIABLE/EXCLUDED` 分布和按市场环境拆分的重大事件召回
20. `UNSCORABLE` 比例及其缺失 predicate/legacy 阈值原因，防止通过扩大弃权掩盖质量问题

这些指标衡量一致性和可验证性，不直接宣称收益能力。

实时层只记录决策时点、基准事实和后续原始观察，不在盘中用未结束路径计算 MFE/MAE。收益、超额收益、MFE/MAE 等市场效果指标统一放到盘后或独立离线评估中；必须使用逐帧时点数据，禁止用当前查询结果回填历史帧。

## 15. 实现边界建议

规格对应的代码责任建议如下，具体拆分留到实施计划：

| 文件/模块 | V2 职责 |
|---|---|
| `radar_summarize.py` | 输出通道存在性和稳定 evidence refs |
| 新建 `radar_health.py` | 阶段感知的有效性评估 |
| 新建 `radar_events.py` | 确定性事件检测、事件 ID、紧迫度、新颖度、域健康约束和去重 |
| 新建 `radar_queue.py` | 采集帧与慢速研判解耦；只合并待研判任务，不丢 raw/compact |
| 新建 `radar_runner.py` | 固定时钟采集、frame_id、单实例锁和慢速任务投递 |
| `radar_next.py` | 保留交易窗口/高低频时刻裁决，不再依赖上一帧 LLM 完成后自链 |
| `trade-data-gateway` 新增 `universe` | TDX 全 A 代码、名称、交易所和基础制度元数据的日缓存契约 |
| `trade-data-gateway` 新增 `market-snapshot` | TDX 全市场轻量快照；消费者不指定 source |
| 新建 `radar_stock_features.py` | 全市场个股增量特征、相对板块强弱、事件晋级和活跃池维护 |
| 新建 `radar_portfolio.py` | 本地持仓快照、可卖数量、今日锁定数量和组合暴露摘要 |
| 新建 `radar_thesis.py` | 个股交易假设、开仓/持有/退出决策状态机与历史 |
| 新建 `radar_action_commit.py` | 基于最新帧重算行动授权、触发/失效、脆弱性、可交易性和 commit guard；提交、降级或拒绝 LLM 提案 |
| 新建 `radar_notify.py` | 幂等通知、重试队列和送达前 `delivery_authorization`；过期/失效动作抑制或降级 |
| 新建 `radar_review.py` | D0/D1 路径事实、首次触发顺序、可评分性和确定性结算；不擅自生成语义归因 |
| 新建 `radar_outcome_sentinel.py` | 盘后从独立全市场路径识别重大机会/风险结果集，与事件流匹配以审计漏报和延迟 |
| 新建 `radar_external_evidence.py` | 缓存盘中可见公告、新闻或人工事件引用的首次观测时间、来源和内容 hash；不负责判断真假或影响 |
| 新建 `radar_replay.py` | 原时钟全链路回放、冻结 evidence packet 评估回放和版本对照 |
| 新建 `radar_versions.py` | system version hash、proposal、候选状态、发布与回滚引用 |
| 新建 `radar_packet.py` | 按运行模式生成有硬体积和对象上限的 `evaluation_packet_v2`，确定性裁剪、聚类和记录溢出 |
| `render_radar.py` | V2 state、冻结状态、确定性 HTML 渲染 |
| `radar_state.py` | 时间归一化斜率、健康摘要、上轮假设结算摘要 |
| `radar_append.py` | 读取 eval JSON、Schema/引用/组合门禁、原子写入 |
| 新建 `radar_evaluation.py` | Schema、证据解析、假设 predicate 与结算 |
| `SKILL.md` | 短路由：识别盘中评估、收盘复盘、历史回放或管理模式，只加载对应 reference |

不得继续把 V2 逻辑全部堆进 `SKILL.md`。主 Skill 目标不超过约 150 行，只保留模式路由、最高级不变量和单一入口命令；盘中评估、收盘复盘、历史回放和管理分别使用独立 reference。完整 Schema、枚举、授权矩阵和示例由脚本作为最终执行标准，完整规格不得在每个盘中帧进入 LLM 上下文。

V2 上线时必须删除或明确废止 V1 中“判断全部交给 LLM、不套机械规则”的宽泛表述。V2 仍把不可预先枚举的市场语义综合交给 LLM，但数据健康、事件计算、动作授权、最新帧提交、送达前复核、路径结算和写入校验属于确定性系统责任。同一运行版本不得同时激活 V1 自由 HTML 契约与 V2 结构化行动契约。

## 16. 分阶段迁移

### 阶段 A：快速发现与数据授权

1. 增加全局 `evaluation_health` 和按域 capability；
2. 建立确定性事件发现器和即时提醒；
3. 采集时钟与 LLM 评估解耦；
4. `INVALID` 时禁止完整评估，但保留健康域事件；
5. 斜率改为每分钟变化率和持续分钟数；
6. HTML 增加数据质量显示。

这一阶段不改变七态和机会/风险版式，先解决发现延迟与错误结论问题。

### 阶段 B：结构化评估与正交状态

1. 引入 V2 eval JSON；
2. 拆分周期、结构、情绪、置信度、可交易性和立场；
3. 改为统一方向列表；
4. HTML 由脚本确定性渲染。

### 阶段 C：多时域情景、假设结算与校准

1. 建立 A 股时段、路径、脆弱性和修复能力对象；
2. 输出主情景、对立情景和尾部情景；
3. 建立 hypothesis ledger；
4. 下一有效帧自动结算；
5. 增加当日统计；
6. 收盘归档时生成评估质量摘要。

### 阶段 D：个股行动层

1. 网关增加 `universe` 与 `market-snapshot` 正式契约；
2. 建立全市场个股轻扫描和滚动活跃池；
3. 板块事件与个股事件并行进入统一事件流；
4. 支持可选的本地持仓快照和 T+1 可卖状态；未提供时只输出市场视角条件决策；
5. 建立个股 thesis ledger；
6. 输出具体股票的 `ENTRY_WATCH / ENTRY_READY / HOLD / REDUCE / EXIT / LOCKED_RISK`；
7. 默认以 `SIGNAL_ONLY` 运行，可选 `PORTFOLIO_AWARE`；两种模式使用不同 action authorization；
8. LLM 只生成 action proposal，最新帧提交门决定提交、降级或拒绝，通知送达前再次复核有效性；
9. 增加个股决策结算，归档 MFE/MAE 的计算输入，并在盘后/离线生成结果。

### 阶段 E：跨日复盘与版本反馈

1. 决策信号保存完整 `system_version_id`、运行指纹和时点证据包；
2. 收盘生成“今日过程复盘 + 昨日成熟结果”双批次；
3. 按完整路径结算机会、风险、首次触发顺序和修复过程；
4. 脚本结算路径事实，LLM 提出语义归因，人工审批黑天鹅和争议；
5. 盘后 outcome sentinel 独立生成重大机会/风险结果集，评价漏报和延迟；
6. 改进建议进入待验证池，不直接覆盖当前 Skill；
7. 候选版本通过历史回放、旧版对照和未来影子运行后再发布。

每阶段单独验收；阶段 A 可以先上线，不要求等待 B/C/D/E 全部完成。阶段 D 依赖 A 的事件流和 B/C 的结构化研判，但持仓紧急风险通道可以提前独立上线。阶段 E 可以先对现有方向级“可试错/可参与”和风险信号工作，再接入 D 的个股 `ENTRY_READY`。

## 17. 验收场景

### 17.1 数据有效性

1. 全核心通道正常：状态为 `VALID`，允许完整评估。
2. 仅暗盘失败：仍为 `VALID`，显示“暗盘缺失”，不得把普通资金流替代暗盘。
3. 仅指数存在，其余核心通道失败：第一帧即为 `INVALID`，不得输出“中性”或方向榜；指数域仍可产生急跌/急拉事件，并标注单域证据。
4. 连续 67 帧仅指数存在：每帧保持 `INVALID`，冻结状态年龄持续增加，不生成新假设；相同指数事件必须去重，不得每帧重复提醒。
5. 数据恢复：恢复帧先建立连续性基线；不得跨故障间隔计算斜率。

### 17.2 时间归一化

1. 同一组 09:36 -> 09:39 数据，在高频和低频模式下得到相同的 `delta`、`elapsed_minutes` 和 `rate_per_minute`。
2. 中间存在 `INVALID` 帧时，不增加 `valid_observations`，不写“持续增强”。
3. 午休后 13:00 帧不与 11:30 前数据计算分钟斜率。

### 17.3 状态模型

1. `GROW + NO_ENTRY + AVOID` 可以合法表达“方向强但无上车点”。
2. `FADE + UP + REDUCE` 可以合法表达“结构未破但周期转弱”。
3. `ICE` 不会自动映射为 `START` 或 `PARTICIPATE`。
4. 数据背景缺失时结构为 `UNKNOWN`，不得写“顺势共振”。

### 17.4 假设结算

1. 条件满足：结算为 `CONFIRMED`，保留原始假设和实际数值。
2. 条件反向：结算为 `REJECTED`，不得修改上一帧文本。
3. 到达期限但仍在 3 分钟容差窗口内且全是无效帧：保持 `PENDING_DATA`，不误记失败。
4. 容差窗口结束或到收盘仍无数据：结算为 `UNVERIFIABLE`。

### 17.5 门禁与兼容

1. LLM health 与脚本 health 不一致时阻止写入。
2. evidence ref 不存在或指向旧帧但未标注时阻止写入。
3. `NO_ENTRY + PARTICIPATE` 时阻止写入。
4. 旧 HTML 可继续打开，旧 radar-state 可被 V2 读取。
5. V2 校验失败时不回退 V1，不产生半写入 entry。

### 17.6 发现延迟与双链路

1. compact 写出后，快速事件发现不调用 LLM，脚本处理与提醒生成目标耗时小于 2 秒。
2. LLM 单帧耗时 90 秒时，下一次固定采集仍按模式时钟执行。
3. 慢速研判落后时可以合并待处理帧，但 raw、compact 和快速事件不得丢失。
4. 同一事件持续存在时只更新状态，不重复推送；发生实质升格、反转或紧迫度跳变时才再次提醒。
5. 每小时允许 5-10 条早期候选作为默认提醒预算；紧急风险不受普通预算抑制。
6. LLM 基于旧帧返回 `ENTRY_READY` 时，若最新帧已经环境降级、触发解除、失效、过度延伸、脆弱性升高或不可交易，提交门必须降级或拒绝，用户不可见原动作。
7. LLM 超时、格式修复失败或 circuit-open 时，固定采集、快速候选、风险冻结和事件归档继续运行，不补发过期动作。

### 17.7 多时域情景

1. “当前强度高 + 脆弱性高”可以合法表达，不得被压成单一看多标签。
2. “脆弱性高 + 修复能力高”可以同时成立，输出必须包含跳水情景和修复情景各自的触发条件。
3. 早盘强势不得直接外推为收盘强势；必须纳入所处时段和早盘延伸程度。
4. 下午跳水不得直接外推为收盘退潮；必须判断环境风险、承接、主线结构和修复能力。
5. `INVALID` 或关键域失效时，情景只能冻结或降置信，不得用旧证据生成新的未来路径。

### 17.8 全市场与并行发现

1. TDX 代码表按交易日缓存，不得在每个 30/60 秒帧重新拉取。
2. TDX 全量快照返回数量应与当日 universe 基本一致；缺失对象进入健康报告，不静默丢弃。
3. 个股首次异动时，即使所属板块没有事件，也必须产生独立候选。
4. 板块出现资金加速时，可以下钻晋级板块内相对强势个股，但不得删除已存在的独立个股候选。
5. 持仓风险、龙头炸板和紧急风险不受普通候选提醒预算限制。
6. 板块扫描失败时，TDX 个股价格/量能事件继续工作并标注方向证据缺失。
7. TDX 快照失败时，板块雷达继续工作，个股行动层冻结新增开仓、保留持仓风险降级提示。

### 17.9 个股决策

1. `SIGNAL_ONLY` 下同一股票可以同时输出空仓者 `ENTRY_WATCH` 和 `HYPOTHETICAL_HOLDER` 条件化 `HOLD/REDUCE/EXIT`，但不得输出 `LOCKED_RISK`；只有 `PORTFOLIO_AWARE` 新鲜快照才能对昨日可卖持仓输出实际 `HOLD/REDUCE/EXIT`、对今日锁定仓位输出 `LOCKED_RISK`。
2. `ENTRY_READY` 必须在开仓前写明预期周期、触发条件、失效条件和 T+1 最坏情景。
3. `HOLD` 必须证明原交易假设仍成立，不得仅因浮盈或价格上涨维持。
4. `REDUCE` 必须区分周期转弱、组合暴露过高和个股证据恶化。
5. `EXIT` 必须引用假设证伪、结构破坏或明确期限失效；纯价格波动不足以单独触发，除非原假设以价格条件定义。
6. `sellable_qty=0` 时不得输出立即退出，只能记录风险锁定和下一可卖时点的条件。
7. 未提供持仓快照时，不得伪造成本、数量、浮盈或个性化仓位建议。
8. `fragility=HIGH` 或 `extension=HIGH` 时，未发生真实冲击、`absorption_state` 未到 `REPAIRED`、复测未通过或 `forward_edge != POSITIVE`，均不得输出 `ENTRY_READY`。
9. 每个可见行动都能追溯到 LLM proposal、最新提交帧、action authorization 和提交结果。

### 17.10 跨日复盘与失败归因

1. D 日收盘只完成 D 日过程复盘和日内路径 checkpoint；默认跨日行动信号保持 `OPEN`。
2. D+1 收盘读取从原信号到 D+1 收盘的全部有效帧，完成上一交易日信号结算；节假日使用下一交易日。
3. 机会信号的失效条件先于有利确认触发时，原信号必须判失败；D+1 修复只能形成新修复事件，不能回写原结果。
4. `ENTRY_READY` 发出后当日大幅回落、次日再涨：必须分别评价方向、时机、兑现风险和 T+1 路径，不得只按次日终点判正确。
5. 普通“小作文”触发高位、高拥挤、高脆弱对象跳水时，归因为 `MISSED_FRAGILITY` 或 `BAD_ACTION_GATE`，不得使用黑天鹅免责。
6. 只有外部信息晚于信号、事前无可见脆弱性、冲击显著超出预设尾部包络且证据可审计时，才允许提出 `EXOGENOUS_BLACK_SWAN` 候选；没有人工确认不得正式归因。
7. 不记录真实成交时，报告只能使用 `signal_outcome` 和路径指标，不生成 realized P&L。
8. 历史回放必须按原时点逐帧输入，禁止把 D+1 结果、收盘汇总或后来消息提供给 D 日模型。
9. 独立 outcome sentinel 能识别未被雷达事件流覆盖的重大机会/风险，并证明该标签没有进入 D0 packet。

## 18. 讨论焦点与当前默认决策

以下事项仍可在实施前调整；为保证规格可执行，本文先采用明确默认值：

1. **证据时效**：按域 TTL；指数 60 秒，板块/资金/涨停 180 秒，多窗口背景当日有效。全局 6 分钟只限制完整研判沿用旧上下文。
2. **输出组织**：默认取消机会/风险双榜，使用统一方向评估；排序承担优先级表达。
3. **LLM 输出**：默认结构化 JSON，由脚本渲染 HTML；不继续让 LLM 直接控制标签结构。
4. **置信度**：默认四档枚举，不使用 0-100，避免未经校准的伪精度。
5. **假设期限**：默认 6 个交易分钟，期限后提供 3 个交易分钟的有效观察容差；无有效数据记 `UNVERIFIABLE`，不记失败。
6. **迁移方式**：默认 A/B/C/D/E 五阶段上线，不进行一次性全量重写。
7. **候选提醒预算**：接受高召回，默认每小时 5-10 条普通候选；紧急风险单独处理。
8. **时钟语义**：固定采集优先于完整研判；LLM 落后不得拖慢市场观察。
9. **未来表达**：不输出唯一预测，默认输出主情景、对立情景和尾部情景及其触发条件。
10. **并行发现**：板块和个股互不设前置门槛；关联发生在事件产生之后。
11. **TDX 全市场频率**：09:30-10:00、13:00-13:30、14:30-14:57 默认 30 秒，其余连续竞价默认 60 秒；14:57-15:00 按 30 秒收盘集合竞价观察帧运行但不新发 `ENTRY_READY`；代码表每日缓存。
12. **活跃池频率**：持仓、龙头和高优先级候选默认 5-15 秒批量跟踪。
13. **个股深度预算**：每个慢速研判帧默认深评 5-10 只普通对象；运行时总对象硬上限 12，只允许紧急风险替换普通对象，不允许无限扩包。
14. **持仓数据缺失**：仍可给市场视角条件决策，但不得称为个性化开仓/持有/退出方案。
15. **实际成交**：首版不记录用户真实买卖和成交价格，只评价雷达决策信号，不输出 realized P&L。
16. **默认成熟点**：当日发现、次日处理；行动信号默认在下一交易日收盘成熟，D 日收盘只做过程复盘和日内 checkpoint。
17. **路径优先**：先触发失效、后发生修复时，原机会信号仍判失败；修复属于新事件。
18. **黑天鹅边界**：普通消息冲击不是免责项；只有不可预见、无事前脆弱性且显著超出尾部包络的冲击才可提出黑天鹅候选，最终标签必须人工确认。
19. **改进节奏**：每日生成建议，判断类变更进入候选池；历史回放和未来影子运行通过后才替换当前 Skill。
20. **行动发布**：LLM 只产出 proposal；`ENTRY_READY` 和其他动作必须通过最新帧提交门，并在实际送达前再次复核，过期动作不补发。
21. **决策模式**：默认 `SIGNAL_ONLY`；只有新鲜只读持仓快照存在时才进入 `PORTFOLIO_AWARE`。
22. **召回真值**：盘后 outcome sentinel 独立于事件流生成，评价漏报但不回流 D0。

## 19. 成功标准

V2 达成以下结果即视为成功：

1. 数据全面失败时，雷达明确弃权，不再把证据缺失解释成市场中性。
2. 高频与低频对连续性使用相同的时间语义。
3. 任一方向都能独立回答周期、结构、情绪、置信度、可交易性和双视角立场。
4. 任一行动倾向都能追溯到当帧证据、反证和可结算条件。
5. 每个关键判断最终都有确认、否定、过期或不可验证结果。
6. HTML 仍适合盘中扫读，但底层结论成为可验证、可统计的结构化记录。
7. 快速候选在 compact 后 2 秒内生成，不等待 LLM。
8. LLM 耗时不会改变计划采样时点。
9. 当前强弱、反转脆弱性和下跌后修复能力可以同时表达，不再被压成单一方向结论。
10. 早盘、午后和尾盘的相同读数能够因时段与历史路径不同而产生不同情景。
11. 个股可以先于板块被发现，板块也可以反向下钻发现个股。
12. 5,000+ 股票不会进入 LLM；LLM 每帧只消费事件摘要、持仓和 5-10 只深度对象。
13. 每个正式个股决策都能追溯到方向、角色、交易假设、持仓上下文状态、T+1 和条件情景；持仓缺失时明确显示 `MISSING`。
14. 开仓、持有、减仓和退出不会随单帧价格变化无依据反复切换。
15. 每个跨日信号都能区分信号结果、决策过程、失败归因和完整路径，不能用 D+1 终点掩盖 D 日大幅不利波动。
16. 高脆弱状态下被普通消息触发的兑现会被识别为评估或门禁问题，不被归为运气。
17. 每日收盘可以同时完成今日过程复盘和昨日成熟结算，且原始决策记录不可覆盖。
18. Skill 改进具有版本、证据和回放记录；候选版本失败时可回滚到上一激活版本。
19. 旧帧 LLM 结论不会绕过最新健康、脆弱性、失效和可交易性状态发布行动。
20. 高延伸/高脆弱对象只有在真实冲击修复、复测通过且仍有前向空间时才能进入 `ENTRY_READY`。
21. 重大机会/风险召回由独立结果哨兵评价，不再只统计已发信号。
22. 脚本事实、LLM 语义归因和人工审批字段彼此隔离并可追溯。

## 20. 发现优先的双链路

### 20.1 优化目标

快速发现层优先降低漏报和发现延迟，允许每小时出现 5-10 条需要后续裁决的普通候选。研判层负责降低误报，不能通过等待确认来代替及时发现。

发现层、研判层和行动层分别优化：

| 层 | 第一责任 | 容许的代价 |
|---|---|---|
| 发现层 | 尽早发现变化，降低漏报 | 候选中允许存在噪音 |
| 研判层 | 区分真变盘、噪音和待确认 | 可以晚于候选事件 |
| 行动层 | 判断是否可交易、是否适合当前环境 | 宁可弃权，不强行给立场 |

### 20.2 固定采集时钟

采集任务按计划时刻独立触发，不在 LLM 完成后才预约下一帧。每个采集帧有唯一 `frame_id`，raw 和 compact 先落盘，再进入快速链和慢速队列。

慢速队列积压时：

1. raw/compact 和快速事件逐帧保留；
2. 尚未开始的相邻慢速任务可合并为“最新帧 + 中间事件摘要”；
3. 已经开始的评估不并发写同一个 HTML；
4. radar-state 更新按 `frame_time` 单调提交，过期评估不得覆盖新状态；
5. 快速提醒不等待 HTML 原子追加。

### 20.3 事件类型

快速发现器至少覆盖：

| 类别 | 事件 |
|---|---|
| 绝对异常 | 资金极端、极端涨跌、指数急拉/急跌、量比异常 |
| 变化率 | 资金/价格/封单/涨停群每分钟加速或减速 |
| 拐点 | 由负转正、由正转负、增量方向反转、宽度拐头 |
| 榜单运动 | 首进、回榜、掉榜、排名快速上升或下降 |
| 扩散结构 | 涨停群扩张/收缩、方向从龙头向跟风扩散或反向塌缩 |
| 先行信号 | 龙头流入/流出、炸板、封单突降、暗盘先于日盘变化 |
| 背离 | 价涨资撤、价跌资入、指数与宽度背离、板块与龙头背离 |
| 数据风险 | 关键通道失效、语义改写、数据陈旧或恢复 |

发现器输出事件，不直接输出“启动”“退潮”或“可参与”。

发现器维护“滚动活跃宇宙”：最近 30 分钟内进入过任一板块、资金、涨停、暗盘或异常榜的实体即使当前掉榜，也保留基线和离榜事件，不能因不在本帧 TOP-N 就停止跟踪。

现有 TOP-N 查询仍存在覆盖上限。阶段 A 先基于现有采集联合集建立滚动宇宙；收盘统计候选漏报后，再决定是否增加全板块轻量快照或轮转扫描。未覆盖对象不能被解释为“没有异动”。

### 20.4 事件契约

```json
{
  "event_id": "20260820-100301-sector-flow-存储芯片",
  "frame_id": "20260820-1003",
  "first_seen_at": "2026-08-20 10:03:01",
  "entity_type": "SECTOR",
  "entity_id": "存储芯片",
  "event_type": "FLOW_ACCELERATION",
  "side": "OPPORTUNITY",
  "stage": "CANDIDATE",
  "novelty": "HIGH",
  "urgency": "MEDIUM",
  "confidence": "LOW",
  "domain_health": "FRESH",
  "evidence_refs": ["sector:存储芯片:dayu", "slope:sector:存储芯片:dayu"],
  "limitations": ["首次观察", "尚无价格扩散确认"],
  "dedup_key": "SECTOR:存储芯片:FLOW_ACCELERATION"
}
```

### 20.5 四个独立评价维度

事件不得压成单一总分，至少保留：

- `novelty`：是不是刚出现、刚拐点、刚升格；
- `urgency`：速度、幅度、影响范围和风险迫近程度；
- `confidence`：数据可靠性、独立证据数、时间连续性和反证；
- `actionability`：环境、位置、拥挤度、可交易性和 A 股 T+1 风险。

快速提醒主要由新颖度和紧迫度决定。低置信度不能阻止高新颖度候选被发现，但必须限制它进入行动层。

### 20.6 生命周期

事件生命周期：

```text
CANDIDATE -> CONFIRMED -> ACTIONABLE
          -> REJECTED
          -> EXPIRED
```

- `CANDIDATE`：第一可靠通道出现变化，立即可见；
- `CONFIRMED`：时间连续或独立通道交叉验证成立；
- `ACTIONABLE`：环境与可交易性通过，且有结构化条件；
- `REJECTED`：后续证据明确证伪；
- `EXPIRED`：没有继续发展，失去决策价值。

风险事件允许一次跳变直接升为 `CONFIRMED` 或紧急风险；机会事件可以立即成为候选，但不得因单通道直接成为 `ACTIONABLE`。

### 20.7 提醒去重和预算

普通候选默认预算为每小时 5-10 条。预算控制的是通知次数，不是事件检测和归档：

1. 所有事件写入事件流；
2. 相同 `dedup_key` 的持续状态不重复提醒；
3. 新候选、侧别反转、紧迫度跳变或升格才重新提醒；
4. 多个相关板块事件优先聚类为一个方向级提醒；
5. 紧急风险、全市场宽度坍塌和龙头突发炸板不受普通预算限制；
6. 被预算抑制的事件仍进入慢速研判。

### 20.8 发现质量指标

发现层至少统计：

- 从事实首次可见到候选生成的脚本延迟；
- 候选到确认的分钟差；
- 候选转确认率；
- 被研判为噪音的比例；
- 每小时提醒数；
- 同一事件重复提醒率；
- outcome sentinel 和人工 `manual_missed_event` 定义的重大变盘候选漏报率；
- 风险事件在价格/宽度明显恶化前的领先分钟数。

不以降低候选噪音为理由牺牲重大事件召回率。

## 21. A 股多时域情景决策模型

### 21.1 核心问题

完整决策不能只回答“现在强不强”，还必须回答：

1. 当前强弱是怎样形成的；
2. 当前处于哪个日内时段；
3. 当前强度是否已经过度延伸；
4. 环境是否允许强势延续；
5. 如果发生跳水，承接与修复能力如何；
6. 哪些条件会把市场推向延续、跳水或跳水后修复；
7. 这些路径对空仓者和持有者分别意味着什么。

因此，当前状态与未来路径必须分离。雷达不输出唯一预测，而是输出条件化情景。

### 21.2 A 股时段透镜

`session_phase` 使用：

- `CALL_AUCTION`：09:15-09:25，方向预期与封单变化，成交资金语义受限；
- `AUCTION_FREEZE`：09:25-09:30，开盘价已经形成但尚未进入连续竞价，只建立边界基线；
- `OPEN_DISCOVERY`：09:30-10:00，价格发现与情绪释放，波动大、假突破多；
- `MORNING_CONFIRMATION`：10:00-11:00，观察早盘方向是否扩散、承接和资金持续；
- `PRE_LUNCH`：11:00-11:30，上午定型，但不能直接外推下午；
- `AFTERNOON_REOPEN`：13:00-13:30，午间信息和持筹/持币选择重新定价；
- `AFTERNOON_CONFIRMATION`：13:30-14:30，检验上午逻辑能否持续；
- `PRE_CLOSE`：14:30-14:57，连续竞价尾段，观察隔夜持仓意愿、回封和兑现风险；
- `CLOSE_CALL_AUCTION`：14:57-15:00，收盘集合竞价，价格与可成交性语义不同于连续竞价。

同一资金增量、宽度或板块涨幅在不同时段语义不同。早盘强代表主动意愿，不自动代表下午承接；尾盘强更接近隔夜共识，但也可能是抢筹或被动回补。`CLOSE_CALL_AUCTION` 不生成新的 `ENTRY_READY`，也不把集合竞价中的理论可见价格描述为已经成交；风险事件可以继续更新，最终可交易参考价以 15:00 定盘和后续收盘帧为准。

### 21.3 决策所需的八块状态

每次完整研判至少维护：

1. **当前事实**：价格、资金、宽度、涨停生态、龙头和异常；
2. **来路**：竞价到当前的路径、前一交易日和多日结构；
3. **环境风险**：赚钱/亏钱效应、流动性、指数与主线共振；
4. **当前强度**：方向此刻的价格、资金和扩散强度；
5. **延伸程度**：相对日内均衡、日内高点和多日结构是否过度；
6. **脆弱性**：发生反转、跳水或兑现的条件是否正在积累；
7. **修复能力**：跳水后是否有资金、结构、龙头和环境承接；
8. **可交易性**：前排是否可买、拥挤度、涨跌停约束和 T+1 隔夜风险。

### 21.4 当前强度、脆弱性与修复能力

三者是独立维度：

- `current_strength`：`STRONG / NEUTRAL / WEAK / UNKNOWN`
- `fragility`：`HIGH / MEDIUM / LOW / UNKNOWN`
- `repair_capacity`：`HIGH / MEDIUM / LOW / UNKNOWN`

允许的典型组合：

| 组合 | 含义 |
|---|---|
| 强度高 + 脆弱性低 | 强势延续基础较好 |
| 强度高 + 脆弱性高 | 强而脆，容易冲高回落或剧烈分歧 |
| 脆弱性高 + 修复能力高 | 容易跳水，但跳水后也可能快速修复 |
| 强度弱 + 修复能力高 | 当前弱，但具备反转候选条件 |
| 强度弱 + 修复能力低 | 弱且无承接，退潮风险更高 |

这三个维度不直接由单个阈值映射。LLM 必须引用各自证据和反证。

脆弱性重点观察：

- 早盘涨幅和情绪过度延伸；
- 宽度、资金或涨停群未跟随价格；
- 龙头封单衰减、炸板或个股先流出；
- 高位结构、拥挤和获利盘兑现压力；
- 环境风险上升、指数与主线背离；
- 上午后段增量衰减，强度依靠存量而非新增资金。

修复能力重点观察：

- 多日结构仍上行且关键方向未破坏；
- 跳水时资金流出收窄或暗盘/大单回补；
- 龙头回封、核心标的承接和涨停群重新扩张；
- 宽度止跌、指数关键防线未破；
- 环境只是风险偏高而非全面亏钱效应；
- 下跌由兑现或换手造成，而非逻辑和资金同步证伪。

### 21.5 路径对象

`intraday_path` 描述市场如何到达当前状态，而不是只保存当前值：

```json
{
  "session_phase": "MORNING_CONFIRMATION",
  "path_shape": "SURGE_THEN_DIVERGE",
  "opening_state": "STRONG",
  "current_strength": "STRONG",
  "extension": "HIGH",
  "fragility": "HIGH",
  "repair_capacity": "MEDIUM",
  "path_evidence_refs": [
    "breadth:path:open_to_now",
    "sector:医药生物:dayu_path",
    "lu_group:医药生物:path",
    "seal:leader:path"
  ]
}
```

首版 `path_shape` 枚举：

- `STEADY_EXPANSION`：强度和扩散稳步增强；
- `SURGE_THEN_DIVERGE`：冲高后资金/宽度/龙头出现背离；
- `WEAK_THEN_RECOVER`：先弱后修复；
- `DROP_THEN_REPAIR`：跳水后承接恢复；
- `ONE_WAY_DISTRIBUTION`：持续走弱且修复失败；
- `RANGE_ROTATION`：震荡轮动，无稳定主线；
- `UNKNOWN`：数据不足。

### 21.6 条件情景而非唯一预测

每次完整研判最多保留三个情景：

1. `PRIMARY`：当前证据最支持的主情景；
2. `ALTERNATIVE`：与主情景竞争、具有现实触发条件的对立情景；
3. `TAIL`：概率不一定高，但一旦发生影响大的风险情景。

```json
{
  "scenario_id": "20260820-1030-医药-PRIMARY",
  "priority": "PRIMARY",
  "type": "AFTERNOON_REVERSAL",
  "horizon": "AFTERNOON_CONFIRMATION",
  "claim": "早盘强势在下午转为分歧",
  "support_refs": ["path:extension", "fragility:医药", "seal:leader:path"],
  "counter_refs": ["structure:医药生物:20d", "repair_capacity:医药"],
  "trigger_predicates": [
    {"metric_ref": "breadth:current", "operator": "LT_MORNING_LOW"},
    {"metric_ref": "seal:leader:amount", "operator": "NON_INCREASING"}
  ],
  "invalidation_predicates": [
    {"metric_ref": "sector:医药生物:dayu", "operator": "GT_MORNING_PEAK"}
  ],
  "confidence": "MEDIUM"
}
```

情景不是同时给出三段模糊话术。每个情景必须有不同的触发条件、失效条件和时间范围；没有现实证据的分支不列。

### 21.7 多时域输出

完整决策至少区分：

- `NOW`：当前新发生了什么，是否需要即时关注；
- `NEXT_15M`：当前变化是否可能延续或反转；
- `AFTERNOON`：上午路径在午后最需要验证什么；
- `CLOSE`：尾盘是否形成隔夜共识或风险；
- `NEXT_DAY`：仅在收盘阶段评估 T+1 和隔夜风险，不在早盘伪精确预测。

早盘不要求预测一个确定的收盘结果，而是提前建立午后情景和触发器。下午发生跳水后，不直接把跳水本身当作结论，而是立即重新评估脆弱性是否兑现、修复能力是否仍在。

### 21.8 A 股特有约束

1. **T+1**：空仓者早盘新开仓无法当日卖出，下午跳水与隔夜风险必须进入 `actionability`；持有者立场与空仓者严格分开。
2. **涨跌停与板块差异**：10cm、20cm、30cm 标的强度和拥挤不能直接横比；封板无成交时资金小不等于流出。
3. **竞价语义**：竞价大单和封单不等同于连续竞价成交；09:25 定盘、09:25-09:30 冻结、09:30 后确认以及 14:57-15:00 收盘集合竞价分别处理。
4. **午休断点**：11:30 状态不是 13:00 的机械延续；午后首帧建立新基线并验证上午假设。
5. **尾盘隔夜选择**：14:30 后的回封、资金回补和宽度修复比上午同等读数更接近持筹意愿。
6. **龙头与跟风**：方向强度必须区分龙头稳定、前排扩散和跟风补涨，避免只看板块平均涨幅。

### 21.9 决策输出契约

慢速研判的方向对象增加：

```json
{
  "temporal_context": {
    "session_phase": "MORNING_CONFIRMATION",
    "path_shape": "SURGE_THEN_DIVERGE",
    "current_strength": "STRONG",
    "extension": "HIGH",
    "fragility": "HIGH",
    "repair_capacity": "HIGH"
  },
  "decision_by_horizon": {
    "now": "不追，观察分歧承接",
    "next_15m": "验证宽度与龙头封单",
    "afternoon": "同时保留跳水与跳水后修复情景",
    "close": "等待尾盘资金选择"
  },
  "scenarios": ["PRIMARY", "ALTERNATIVE", "TAIL"]
}
```

这里的“脆弱性高 + 修复能力高”不是自相矛盾，而是对路径分布的描述：短期下行风险高，同时下行后的再平衡能力也高。系统应提示用户关注两个不同时间点的决策，而不是强迫输出一个静态多空结论。

### 21.10 冲击吸收与条件更新

环境风险不能只用一个高低值表达。至少拆成：

- `stress_pressure`：当前兑现、亏钱效应和流动性压力；
- `liquidity_buffer`：场内增量、回补和承接资金；
- `structure_buffer`：指数、主线与龙头结构是否仍能吸收波动；
- `crowding_pressure`：高位一致、封板拥挤和获利盘压力。

风险压力和缓冲能力可以同时偏高。这意味着市场容易发生冲击，但冲击未必发展成单边退潮。

完整路径按四步更新：

```text
脆弱性积累
  -> 冲击触发（跳水/炸板/宽度骤降）
  -> 冲击响应（资金撤退或承接、龙头失守或回封）
  -> 结果（修复、震荡消化、结构破坏）
```

`shock_response` 对象：

```json
{
  "shock_id": "20260820-1338-market-drop-01",
  "shock_type": "INTRADAY_DROP",
  "started_at": "2026-08-20 13:38:00",
  "severity": "MEDIUM",
  "pre_shock": {
    "current_strength": "STRONG",
    "fragility": "HIGH",
    "repair_capacity": "HIGH"
  },
  "absorption_state": "ABSORBING",
  "response_evidence_refs": [
    "flow:market:outflow_rate",
    "breadth:recovery_rate",
    "leader:mainline:reopen_or_reseal",
    "sector:mainline:dayu_recovery"
  ],
  "next_check": "承接是否扩散到宽度与前排"
}
```

`absorption_state`：

- `SHOCKING`：冲击正在发生，尚无足够响应证据；
- `ABSORBING`：价格受压但资金、宽度或龙头出现承接；
- `REPAIRED`：主要损伤恢复，修复情景兑现；
- `UNABSORBED`：承接不足，压力继续扩散；
- `BROKEN`：资金、结构与龙头同步证伪，进入结构破坏。

下午跳水后的判断必须比较“价格冲击”和“内部响应”：

| 价格冲击 | 内部响应 | 情景更新 |
|---|---|---|
| 跳水 | 资金留存、宽度止跌、龙头回封 | 修复情景升格 |
| 跳水 | 流出加速、宽度继续塌、龙头失守 | 退潮/破坏情景升格 |
| 跳水 | 证据分裂 | 保留两条情景，缩短验证窗口 |
| 快速拉回 | 无资金与宽度跟随 | 只记价格修复，不确认结构修复 |

每个新事件只更新受影响的情景权重和条件，不从零生成一套新故事。原主情景、反向情景和触发记录全部保留，从而区分“预判正确”“条件变化后合理转向”和“事后改口”。

### 21.11 决策原则

完整决策不是预测唯一终点，而是在不同时间点回答不同问题：

1. **冲击前**：当前强势是否正在积累脆弱性，是否值得追随；
2. **冲击时**：这是预期内波动还是超出原情景的结构变化；
3. **冲击后**：市场是在吸收压力，还是压力正在扩散；
4. **修复时**：修复来自真实资金和宽度，还是只有价格拉回；
5. **收盘前**：最终形成的是隔夜共识、勉强修复还是结构破坏。

因此，雷达可以同时说“早盘存在机会”“下午跳水风险偏高”“若跳水后资金留存则修复概率上升”。三句话分别描述当前机会、未来风险和条件化修复，并不互相否定。

## 22. TDX 全市场轻扫描与并行发现

### 22.1 设计结论

全市场个股发现不采用“先选板块，再扫描板块内个股”的串行漏斗。V2 同时运行三条发现通道：

1. TDX 全 A 轻量快照直接发现个股价格、量额、盘口和涨跌停状态变化；
2. 现有板块、资金、涨停和暗盘扫描直接发现方向变化；
3. 用户持仓、龙头和活跃候选走独立高频跟踪。

三路事件产生后再做方向关联和互相晋级。板块没有异动不能阻止个股进入候选；个股没有先入选也不能阻止板块事件下钻。因而，“看板块再看个股”只是一条补充发现路径，不是系统的全局执行顺序。

全市场轮询仍有客观延迟，不能表述为实时逐笔监控。普通个股首次异动的延迟上限主要由 30/60 秒采样间隔、TDX 响应时间和事件脚本时间组成；已经进入持仓/活跃池的对象由 5-15 秒通道缩短延迟。

### 22.2 TDX 盘后实测基线

2026-08-20 通过 `trade-data-gateway` 已注册的 TDX 适配器做只读诊断，结果如下：

| 项目 | 盘后实测 |
|---|---:|
| 全 A 代码数 | 5,553 |
| 首次代码表耗时 | 17.964 秒 |
| 全市场行情快照耗时 | 3.723 秒 |
| 有效价格数 | 5,553 |
| 缺失价格数 | 0 |
| 单股分钟线 | 240 条，约 586 毫秒 |
| 单股竞价序列 | 164 条，约 776 毫秒 |

快照可提供价格、开高低、昨收、成交量、成交额、五档和竞价字段。quote 对象不提供名称、量比和涨停布尔值：名称从当日代码表合并；量能和涨跌停状态由脚本按明确口径派生，不伪装成源字段。

这组结果只证明 5,000+ 标的批量快照具有工程可行性，不是盘中 SLA。当前 TDX 适配器只配置一个 `FAST_HOST`，交易时段的实时性、稳定性、快照一致性和单主机故障仍须影子运行验证。现有网关也尚未公开 `universe` 与 `market-snapshot` 子命令，实施时必须先补正式契约，雷达不得绕过网关直接调用 TDX 客户端。

### 22.3 网关新增契约

消费方只表达数据需求，不传 `source`。网关内部选择实际源，并在返回 envelope 中保留实际来源、延迟和降级信息。

`universe` 每交易日获取一次并缓存，建议返回：

```json
{
  "schema_version": "1.4",
  "data_type": "universe",
  "code": "*",
  "ts": "2026-08-20T08:50:00+08:00",
  "source": "tdx",
  "payload": {
    "trading_date": "2026-08-20",
    "security_master_version": "security-master-20260820-v1",
    "count": 5553,
    "cache_status": "MISS",
    "items": [
      {
        "code": "600519",
        "name": "贵州茅台",
        "exchange": "SH",
        "board": "MAIN",
        "listing_date": "2001-08-27",
        "listing_status": "LISTED",
        "trading_status": "TRADING",
        "st_status": "NORMAL",
        "tick_size": 0.01,
        "price_limit_regime": "REGULAR_10",
        "corporate_action_ref": null
      }
    ]
  },
  "meta": {
    "latency_ms": 17964,
    "degraded": false,
    "fetch_errors": []
  }
}
```

`price_limit_regime` 首版允许 `REGULAR_10 / GROWTH_20 / BSE_30 / ST_5 / NONE / UNKNOWN`。仅在板块、ST 状态、上市日期等元数据足以确定时填写；不能仅凭代码猜测新股无涨跌幅限制等特殊状态。`UNKNOWN` 时不生成依赖涨跌停价的事件。

`universe` 是网关对外的时点化证券主数据契约，不等于“TDX 代码表原样返回”。网关可以在内部组合 TDX 和其他已授权的免费/现有数据源，但必须为 `listing_date / listing_status / trading_status / st_status / tick_size / price_limit_regime / corporate_action_ref` 保存字段级来源、观测时间和健康状态。无法确认的字段使用 `UNKNOWN/null`，由 capability 禁止依赖该字段的事件和动作，不能用名称前缀或当前代码规则静默回填历史。

网关还必须保存按交易日版本化的 `membership_snapshot`，至少包含股票代码、方向/板块 ID、关系类型、置信度、有效起止时间和来源。盘中方向关联使用当日快照；历史回放使用原交易日快照，不得用当前板块成员覆盖历史。没有可靠归属时个股自身事件继续工作，但 `direction_relation` 为 `UNKNOWN`，正式 thesis 置信度和行动级别受限。

除权、除息、送转、分红、停复牌、上市首日和退市整理等公司行为必须进入 `corporate_action_ref` 或独立日历。盘中原始价格保持供应商口径；D0/D1 收益、MFE/MAE 和结果哨兵必须同时保存原始价格与经可审计公司行为处理的比较口径，避免把机械除权当成跳水或机会。

`market-snapshot` 必须由网关内部执行单次批量请求和代码表合并，不允许消费者循环调用 5,553 次 `quote`：

```json
{
  "schema_version": "1.4",
  "data_type": "market_snapshot",
  "code": "*",
  "ts": "2026-08-20T10:03:04+08:00",
  "source": "tdx",
  "payload": {
    "frame_id": "20260820-100300-stock",
    "capture_started_at": "2026-08-20T10:03:00+08:00",
    "capture_completed_at": "2026-08-20T10:03:04+08:00",
    "capture_span_ms": 3723,
    "timestamp_precision": "CLIENT_BATCH",
    "batch_count": 1,
    "batch_order_version": "rotating-v1",
    "batch_windows": [
      {
        "batch_id": 1,
        "started_at": "2026-08-20T10:03:00+08:00",
        "completed_at": "2026-08-20T10:03:04+08:00",
        "code_count": 5553
      }
    ],
    "expected_count": 5553,
    "returned_count": 5553,
    "valid_price_count": 5553,
    "missing_codes": [],
    "rows": [
      {
        "code": "600519",
        "name": "贵州茅台",
        "price": 1341.99,
        "chg_pct": -0.98,
        "open": 1355.0,
        "high": 1359.0,
        "low": 1338.14,
        "pre_close": 1355.29,
        "volume_hand": 29853,
        "amount_yi": 40.24,
        "bid1_price": 1341.98,
        "bid1_vol_hand": 1,
        "ask1_price": 1341.99,
        "ask1_vol_hand": 3
      }
    ]
  },
  "meta": {
    "latency_ms": 3723,
    "snapshot_consistency": "COHERENT",
    "degraded": false,
    "fetch_errors": []
  }
}
```

批量结果必须原子发布，但原子发布不等于所有行天然属于同一市场时刻。网关必须记录真实批次边界和捕获跨度；底层库未提供服务端行情时间时，`timestamp_precision` 明确为客户端批次时间，不能给每行伪造同一精确时间。分批请求按交易日版本化的顺序轮换，避免固定代码长期处于批次头尾。请求失败或只返回部分对象时，不把部分结果伪装成完整全市场帧；仍可保留可用行供单股事件使用，但 coverage 状态必须明确降级。

### 22.4 全市场派生特征

全市场帧只计算便宜、确定性的增量特征，不逐股调用 LLM，也不逐股补分钟线。至少包括：

| 特征组 | 派生事实 |
|---|---|
| 价格路径 | 30/60 秒涨跌、开盘至今涨跌、距日内高低点、创新高/新低 |
| 量额路径 | 本周期成交量/额增量、每分钟成交速率、相对自身早盘基线的放大或衰减 |
| 盘口 | 买一/卖一量变化、封单出现/衰减、可成交性 |
| 涨跌停 | 距合法涨跌停价距离、封板、开板、回封；制度未知时不判 |
| 相对强弱 | 相对全市场宽度、宽基指数和已知所属方向的强弱 |
| 路径背离 | 价升量额衰减、价格创新高但相对强弱回落、下跌中成交缩减或承接增强 |
| 市场聚合 | 上涨/下跌家数、各涨跌幅区间分布、创新高/新低家数、涨跌停近端数量 |

“量比”若不是源字段，必须使用可解释的新名字，例如 `amount_rate_vs_own_baseline`，并保存基线窗口；不得把自算指标冒充供应商量比。板块归属缺失只影响相对板块特征，不阻断个股自身价格/量额事件。

`breadth:current` 只有一个解析结果。优先使用当日 `universe` 与同一全市场快照确定性聚合，并保存分母、停牌/无效对象数和覆盖率。现有供应商宽度只能以 `breadth:provider:<source>` 进入交叉验证：主口径不可用时，只有已通过语义和覆盖率校验的供应商宽度可以作为降级回退，并明确标记来源；两者显著不一致时将宽度域置为 `UNTRUSTED`，不得让 LLM 自行挑选更符合结论的一路。

涨跌停价应使用证券制度元数据、昨收和最小价位计算，并处理四舍五入口径。任何制度不确定、停牌、无有效昨收或上市初期特殊状态都进入 `UNKNOWN`，不能生成“炸板”或“即将涨停”结论。

### 22.5 采样时钟

V2 首版使用以下默认值：

| 时段 | 全市场轻扫描 | 语义 |
|---|---:|---|
| 09:24:50-09:25:10 | 1 次边界帧 | 建立竞价定盘基线，不计算连续竞价斜率 |
| 09:30-10:00 | 每 30 秒 | 开盘价格发现和假突破高发 |
| 10:00-11:30 | 每 60 秒 | 上午确认 |
| 13:00-13:30 | 每 30 秒 | 午后重新定价 |
| 13:30-14:30 | 每 60 秒 | 午后确认 |
| 14:30-14:57 | 每 30 秒 | 连续竞价尾段的持筹选择和兑现风险 |
| 14:57-15:00 | 每 30 秒 | 收盘集合竞价观察，不新发 `ENTRY_READY` |
| 15:00 后 | 1 次收盘帧 | 结算当日状态，不再产生盘中开仓动作 |

连续时段按左闭右开执行，边界时点只生成一帧；14:57 必须切换为 `CLOSE_CALL_AUCTION`，最后计划帧与 15:00 收盘边界帧按 frame_id 去重。

09:15-09:25 不对 5,553 只股票逐只拉取竞价序列。竞价逐秒序列只用于持仓、既有活跃池和极少量重点对象；全市场使用 09:25 附近的批量 quote 边界帧。09:25-09:30 不计算连续竞价斜率。午休不扫描，13:00 首帧重建基线，不与 11:30 前数据计算每分钟斜率。14:57 后网关和雷达都必须显式传递收盘集合竞价 phase，不能沿用普通 `trading` 语义。

持仓、方向龙头、正式 thesis 和高紧迫度候选构成活跃池，默认每 5-15 秒批量 quote。其调度和 I/O 通道独立于全市场帧：网关维护一个有界全市场通道和一个有界优先通道，每条通道同一时刻最多一个请求；优先通道使用独立客户端连接，不能等待最长 20 秒的全市场批次结束。若实际源只允许单连接，必须提供可取消/分片的全市场请求并证明活跃池 SLA，否则不得宣称 5-15 秒能力。两条通道都禁止消费者无界并发，并共享主机健康、限流与熔断状态。

当前单一 `FAST_HOST` 只能用于影子基线，不满足正式稳定性要求。网关至少配置一个经过握手和字段校验的备用主机；切换必须记录原主机、错误、备用主机和切换时点。连续失败时快速发现链按域降级，不能反复重连阻塞固定采集时钟。

### 22.6 候选漏斗与深评预算

全市场帧经过以下漏斗：

```text
5,553 只轻量快照
  -> 全量确定性增量特征
  -> 全量事件检测与归档
  -> 活跃候选池（紧凑状态 + TTL）
  -> 与板块/涨停/持仓事件关联
  -> 每个慢速帧选 5-10 只进入深度研判
  -> 少量正式个股 thesis 和行动决策
```

候选对象示例：

```json
{
  "candidate_id": "20260820-100301-600519-01",
  "code": "600519",
  "name": "贵州茅台",
  "first_seen_at": "2026-08-20 10:03:01",
  "last_seen_at": "2026-08-20 10:03:01",
  "source_event_ids": ["20260820-100301-stock-price-600519"],
  "direction_links": [
    {"direction_id": "白酒", "relation": "MEMBER", "confidence": "HIGH"}
  ],
  "novelty": "HIGH",
  "urgency": "MEDIUM",
  "confidence": "LOW",
  "actionability": "UNKNOWN",
  "feature_refs": ["stock:600519:return_60s", "stock:600519:amount_rate"],
  "limitations": ["首次观察", "尚未完成方向与承接确认"],
  "expires_after_trading_minutes": 30
}
```

晋级不依赖单一总分，按以下词典序处理：

1. 持仓紧急风险和 T+1 锁定风险；
2. 已有 thesis 的触发、失效或反向事件；
3. 高紧迫度个股事件；
4. 高新颖度且有第二独立维度支持的事件；
5. 板块事件下钻出的相对强势/弱势个股；
6. 普通延续候选。

默认 5-10 只是普通深评软预算。持仓紧急风险可以超过普通软预算，但总对象仍不得超过第 24.3 节硬上限；必须只把“发生变化或接近条件”的持仓送入 LLM，不能每帧重评全部静止持仓。分钟线、竞价序列和逐笔属于按需补查：优先使用已积累的快照路径，每帧原则上只对最需要消歧的 0-3 只追加网络查询。

候选池按事件 TTL 和最近变化清理；普通候选默认 30 个交易分钟无新事件则过期。持仓、正式 thesis 和当日龙头不受普通 TTL 清理。候选池可以设置 200 个普通对象的软上限；超限时只抑制低优先级对象进入热状态，不删除已落盘事件，也不影响持仓和紧急风险。

### 22.7 覆盖率、失败与延迟边界

全市场股票域独立维护健康状态：

- `FRESH`：有效价格覆盖率不低于 99.5%，快照年龄在当前时钟容差内，且 `snapshot_consistency = COHERENT`；
- `DEGRADED`：覆盖率不低于 95% 但低于 99.5%，响应明显变慢，或 `snapshot_consistency = WEAK`；
- `UNAVAILABLE`：覆盖率低于 95%、批量请求失败、字段语义不可信，或捕获跨度使全市场横截面为 `UNTRUSTED`。

`snapshot_consistency` 使用 `COHERENT / WEAK / UNTRUSTED`，由捕获跨度、批次数、批次错误和当时市场变化速度按版本化规则确定；`UNTRUSTED` 帧不得计算全市场宽度、横截面排名或相对强弱，但其中时间可定位且新鲜的单股行仍可用于单股事件。阈值是首版默认值，交易时段影子数据可以校准。缺失代码列表、覆盖率、开始/完成时间、捕获跨度、批次窗口、批次顺序和主机错误必须进入健康报告，不能用上一帧悄悄补齐当前帧。单股上一帧事实可明确标记为 stale 后用于上下文，但不能冒充本帧价格。

基于盘后 3.723 秒实测，在 30 秒窗口内仍有约 26 秒调度余量，因此容量上不存在必须“先板块后个股”的理由。但发现延迟不是零：

- 快速窗口普通个股，盘后基线下平均约为半个采样周期 + 3.723 秒 + 事件处理时间；
- 工程验收按更保守的上限计算：30 秒窗口约不超过 40 秒，60 秒窗口约不超过 70 秒；
- 已进入活跃池的对象按 5-15 秒时钟处理；
- 板块、涨停或资金通道先发现时，可以在全市场帧完成前先发方向事件。

首版目标是全市场批量请求通常不超过 8 秒，超过 10 秒记 `SLOW`，超过 20 秒中止该帧并降级。交易时段连续三日验证前，这些数值是验收目标，不是已证实能力。

## 23. 个股交易假设与开仓/持有/退出

### 23.1 从候选到行动的边界

个股事件只说明“值得看”，不能直接产生开仓。正式行动必须同时回答：

1. 这只股票为什么在当前方向和环境中值得交易；
2. 它是龙头、核心、前排、跟随、独立催化还是风险暴露；
3. 预期持有到哪个时间范围，预期路径是什么；
4. 什么事实允许开仓，什么事实使原逻辑失效；
5. 当前价格位置、流动性和涨跌停制度是否可交易；
6. 对空仓、昨日持仓和今日锁定仓位分别应做什么；
7. 如果早盘买入后下午跳水，T+1 最坏情景是什么；
8. 该股票会给现有组合增加什么方向、风格和单票暴露。

个股可以在板块事件之前被发现，但进入正式 thesis 时必须写明方向上下文。确实由公司级独立催化驱动的，使用 `direction_relation = INDEPENDENT_CATALYST`，而不是伪造热门板块；方向证据缺失必须降低置信度和行动级别。

### 23.2 行动层输入

行动层只消费少量深评对象，每只对象至少包含：

| 输入 | 必要内容 |
|---|---|
| 市场环境 | 温度、压力、流动性/结构缓冲、当前时段 |
| 方向上下文 | 周期、结构、脆弱性、修复能力、主/对立/尾部情景 |
| 个股角色 | `LEADER / CORE / FRONT_ROW / FOLLOWER / INDEPENDENT_CATALYST / RISK_EXPOSURE / UNKNOWN` |
| 个股路径 | 竞价、开盘至今、最近 5/15 分钟、日内高低点、量额和盘口变化 |
| 相对强弱 | 相对方向、指数和同角色股票 |
| 可交易性 | 流动性、封板/开板、距涨跌停、是否存在可成交路径 |
| 交易假设 | 原因、预期路径、时间范围、触发、失效和反证 |
| 基准风险政策 | `SIGNAL_ONLY` 使用版本化 `signal_risk_policy_ref`；`PORTFOLIO_AWARE` 另叠加组合风险政策 |
| 持仓上下文 | `PORTFOLIO_AWARE` 时为总量、可卖量、今日锁定量、成本、快照时点；`SIGNAL_ONLY` 时为 `MISSING` |
| 组合上下文 | `PORTFOLIO_AWARE` 时为单票、方向、风格集中度和风险限制；`SIGNAL_ONLY` 时为 `MISSING` |

成本和浮盈亏只影响用户的风险承受与组合决策，不能作为市场 thesis 成立的证据。“已经盈利”不能单独支持 `HOLD`，“已经亏损”也不能单独支持 `EXIT`。

行动层必须显式声明运行模式：

- `SIGNAL_ONLY`：首版默认。系统不知道用户是否持有、何时成交或是否 T+1 锁定；可以输出 `FLAT` 视角的 `ENTRY_WATCH/ENTRY_READY`，也可以输出 `HYPOTHETICAL_HOLDER` 视角的条件化 `HOLD/REDUCE/EXIT`，但不得声称用户已经持有、成功规避风险或实际可卖。
- `PORTFOLIO_AWARE`：只有新鲜只读持仓快照存在时启用。允许输出 `ACTUAL_HOLDER` 视角和 `SELLABLE/LOCKED/ALL` 范围动作。

`LOCKED_RISK` 只允许在 `PORTFOLIO_AWARE` 且 `locked_qty > 0` 时产生；`SIGNAL_ONLY` 只能表达“若为当日买入仓位，将存在 T+1 锁定风险”的条件事实。运行模式由脚本确定并进入 `action_authorization`，LLM 不得自行切换。

`SIGNAL_ONLY` 不使用不存在的个人风险承受能力，而使用版本化的非个性化 `signal_risk_policy_ref`。该政策只定义市场侧最低条件，例如数据有效、可成交、风险包络可定义、T+1 尾部情景有界和关键反证已解决；它不定义买入数量，也不代表适合任何具体用户。缺少有效政策引用时，空仓机会最高只能为 `ENTRY_WATCH`。因此 `ENTRY_READY` 的准确含义是“在该基准政策下市场条件已经完备”，不是个性化买入建议。

### 23.3 持仓快照与 T+1

持仓数据保存在 vault 外的独立本地文件或只读数据源中，radar-state 只保存引用和决策摘要，不保存券商凭证。统一快照建议为：

```json
{
  "snapshot_id": "portfolio-20260820-100300",
  "as_of": "2026-08-20T10:03:00+08:00",
  "mode": "FILE_WATCH",
  "status": "AVAILABLE",
  "positions": [
    {
      "code": "600519",
      "total_qty": 100,
      "sellable_qty": 60,
      "locked_qty": 40,
      "today_buy_qty": 40,
      "avg_cost": 1338.5,
      "market_value_yuan": 134199.0
    }
  ],
  "portfolio": {
    "cash_yuan": 200000.0,
    "gross_exposure_pct": 42.0,
    "direction_exposure_pct": {"白酒": 18.0}
  },
  "risk_policy_ref": null
}
```

`mode` 可为 `MANUAL / FILE_WATCH / BROKER_READONLY`。V2 不负责连接券商或下单；若未来接入，只允许只读持仓进入本框架。每种 mode 必须定义自己的新鲜度规则：

- `FILE_WATCH/BROKER_READONLY` 超过配置 TTL 未更新则为 `STALE`；
- `MANUAL` 必须明确“本日无其他交易”的假设，用户一旦交易就需要更新；
- `MISSING/STALE` 时不得伪造可卖量、成本、成交或个性化仓位动作。

T+1 按可卖范围执行：

1. `sellable_qty = 0` 且退出条件触发，只能输出 `LOCKED_RISK`，列出下一可卖时点和隔夜情景；
2. 同一股票同时存在可卖和今日锁定部分时，可以对 `SELLABLE` 范围输出 `REDUCE/EXIT`，同时对 `LOCKED` 范围输出 `LOCKED_RISK`；
3. 决策对象的 `perspective` 必须为 `FLAT / HYPOTHETICAL_HOLDER / ACTUAL_HOLDER` 之一，`position_scope` 必须为 `FLAT / CONDITIONAL / SELLABLE / LOCKED / ALL` 之一；
4. 没有风险策略时不输出精确卖出股数、买入股数或目标仓位，只说明适用范围和条件。

### 23.4 个股 thesis 契约

候选进入正式行动层时创建不可变的原始 thesis：

```json
{
  "thesis_id": "20260820-1005-600519-01",
  "revision_of": null,
  "code": "600519",
  "name": "贵州茅台",
  "created_at": "2026-08-20T10:05:00+08:00",
  "status": "OPEN",
  "origin_event_ids": ["20260820-100301-stock-price-600519"],
  "direction_id": "白酒",
  "direction_relation": "CORE",
  "role": "CORE",
  "horizon": {
    "type": "INTRADAY_TO_NEXT_DAY",
    "deadline": "2026-08-21T10:00:00+08:00"
  },
  "claim": "方向扩散和个股相对强势延续，回踩承接后仍能保持核心地位",
  "expected_path": "回踩不破早盘承接区，量额收缩后重新增强",
  "entry_trigger": {
    "all_of": [
      {"metric_ref": "stock:600519:relative_strength", "operator": "NON_DECREASING"},
      {"metric_ref": "direction:白酒:absorption_state", "operator": "EQ", "value": "REPAIRED"},
      {"metric_ref": "stock:600519:retest_status", "operator": "EQ", "value": "PASSED"},
      {"metric_ref": "stock:600519:forward_edge", "operator": "EQ", "value": "POSITIVE"},
      {"metric_ref": "stock:600519:tradable", "operator": "IS_TRUE"}
    ]
  },
  "invalidation": {
    "any_of": [
      {"metric_ref": "stock:600519:relative_strength", "operator": "CROSSES_ZERO_DOWN"},
      {"metric_ref": "direction:白酒:absorption_state", "operator": "EQ", "value": "BROKEN"}
    ]
  },
  "evidence_refs": [
    "stock:600519:return_5m",
    "stock:600519:amount_rate",
    "direction:白酒:cycle_phase"
  ],
  "counter_evidence_refs": ["direction:白酒:fragility"],
  "scenario_refs": ["20260820-1000-白酒-PRIMARY", "20260820-1000-白酒-TAIL"],
  "risk_envelope": {
    "expected_adverse_path": "允许短暂回踩，但相对强弱不得转负，方向不得进入 BROKEN",
    "acceptable_if_all": [
      {"metric_ref": "stock:600519:relative_strength", "operator": "GT_VALUE", "value": 0},
      {"metric_ref": "direction:白酒:absorption_state", "operator": "NE", "value": "BROKEN"}
    ],
    "exceeded_if_any": [
      {"metric_ref": "stock:600519:relative_strength", "operator": "CROSSES_ZERO_DOWN"},
      {"metric_ref": "direction:白酒:absorption_state", "operator": "EQ", "value": "BROKEN"}
    ],
    "max_unresolved_shock_trading_minutes": 6,
    "tail_scenario_ref": "20260820-1000-白酒-TAIL"
  },
  "entry_clearance": {
    "extension": "HIGH",
    "fragility": "HIGH",
    "forward_edge": "POSITIVE",
    "clearance_mode": "POST_SHOCK_REPAIR",
    "shock_response_ref": "20260820-1004-白酒-drop-01",
    "required_absorption_state": "REPAIRED",
    "retest_predicate_refs": ["stock:600519:retest_status"],
    "status": "CLEARED"
  },
  "t1_worst_case": "早盘开仓后若方向午后破坏，当日不可卖，只能承受尾盘与隔夜重新定价",
  "baseline_snapshot_ref": "stock-frame:20260820-100500"
}
```

原始 `claim`、`created_at`、基准事实、初始触发/失效条件、风险包络和初始情景不可覆盖。`risk_envelope` 描述哪些不利路径仍属预案、哪些事实代表超出预案；没有事前包络，复盘时不得用“本来就允许波动”解释回撤。后续只追加：

- 新证据和反证；
- predicate 结算；
- 决策记录；
- 状态变化原因；
- 必要时创建带 `revision_of` 的新 thesis。

允许的 thesis 状态为 `OPEN / WEAKENED / INVALIDATED / EXPIRED / CLOSED`。条件变化后创建新 revision 是合理转向；覆盖旧 thesis、删除旧反证或用新故事解释旧交易属于事后改口。

行动层 predicate 沿用第 9 章操作符，并可增加 `EQ / NE / GT_VALUE / LT_VALUE / BETWEEN / CROSSES_UP / CROSSES_DOWN / IS_TRUE / IS_FALSE`。固定值在 thesis 创建时落盘；脚本负责求值，LLM 不在后续帧手改基准。

### 23.5 决策状态与门禁

空仓视角只使用：

| 动作 | 必要条件 |
|---|---|
| `ENTRY_WATCH` | thesis 有现实依据，但触发尚未全部成立，或环境/方向/可交易性仍有限制 |
| `ENTRY_READY` | 最新帧授权允许、触发全部成立、失效条件未触发、股票可成交、`entry_clearance=CLEARED`，且已写明风险包络、T+1 最坏情景和有效 `signal_risk_policy_ref`；最终通过第 11.1、11.2 节门禁 |

持有视角只使用：

| 动作 | 必要条件 |
|---|---|
| `HOLD` | 原 thesis 仍成立，关键反证未触发，当前波动仍在预设情景内 |
| `REDUCE` | thesis 明显弱化、组合暴露超限、时间价值衰减或风险收益恶化，但尚未完全证伪 |
| `EXIT` | thesis 失效、结构破坏、期限到达且预期未兑现，或预定义硬风险触发；仅适用于可卖范围 |
| `LOCKED_RISK` | 已满足减仓/退出条件但 T+1 锁定，当前不能执行 |

通用门禁：

1. 个股首次事件可以立即产生 `CANDIDATE`，但机会侧不能由单通道直接跳到 `ENTRY_READY`；
2. `ENTRY_READY` 要求全局健康为 `VALID`、个股价格域为 `FRESH`，方向上下文可解释、`tradability = TRADABLE`，风险包络 predicates 可执行、基准风险政策有效、关键风险事实全部解决，且最新帧 `action_authorization.can_publish_entry_ready = true`；
3. `DEGRADED` 下新 thesis 最高为 `ENTRY_WATCH`；已有 thesis 只能延续、降级、关闭或冻结。先前 `VALID` 帧成立的 predicate 可以继续结算，但不能据此新发或维持当前可执行含义的 `ENTRY_READY`；
4. `INVALID` 下禁止新开仓；健康持仓域仍可输出风险事件，但完整 `EXIT` 决策要求持仓和个股事实可验证；
5. 风险可以因硬失效条件单帧从 `HOLD` 直接升级到 `EXIT/LOCKED_RISK`；机会不能用同样捷径跳过确认；
6. `REDUCE` 必须带 `reason_code`：`THESIS_WEAKENED / PORTFOLIO_CONCENTRATION / TIME_DECAY / EVENT_RISK`；
7. `EXIT` 必须带 `reason_code`：`THESIS_INVALIDATED / STRUCTURE_BROKEN / DEADLINE_FAILED / HARD_RISK_TRIGGERED`；
8. 风险动作降级回 `HOLD` 必须由原 thesis 中预设的修复情景兑现，或创建可审计的新 revision；价格拉回本身不足以翻转；
9. 同一 thesis 的动作反向切换必须记录前一决策、发生的新事实和已结算条件。

`entry_clearance` 是 `ENTRY_READY` 的强制对象：

- `forward_edge` 使用 `POSITIVE / THIN / NONE / UNKNOWN`；只有 `POSITIVE` 允许进入 `ENTRY_READY`。该语义判断由 LLM 基于位置、预期确认路径和剩余空间提出，脚本检查字段、证据和门禁，不自行伪造收益预测。
- 当 `extension != HIGH` 且 `fragility != HIGH` 时，允许 `clearance_mode = NORMAL`，但仍须有可执行触发、失效和前向空间证据。
- 当 `extension = HIGH` 或 `fragility = HIGH` 时，`clearance_mode` 必须为 `POST_SHOCK_REPAIR`；必须引用已经发生的 `shock_response`，且 `absorption_state = REPAIRED`、回踩/换手复测 predicate 已通过。`SHOCKING/ABSORBING/UNABSORBED/BROKEN` 均只能保持 `ENTRY_WATCH` 或结束 thesis。
- `repair_capacity = HIGH` 只说明发生冲击后可能修复，不能替代已经发生的冲击吸收事实。
- 任何 counter evidence 不能只作为文字列出后被忽略；若它构成 `HIGH` 脆弱性、`NONE/UNKNOWN` 前向空间或风险包络突破，提交门必须拒绝 `ENTRY_READY`。

脚本同时生成 `risk_fact_flags`，只表达可确定计算或直接观测的风险事实，例如显著预先涨幅、资金/成交速率衰减、宽度背离、龙头破坏、未吸收冲击、环境降级和不可交易。每项保存 `flag_id / severity / evidence_refs / resolution_predicate_ref / resolution_status`。LLM 可以解释这些事实如何影响 fragility 和 forward edge，但不能自行删除 flag，也不能只用自然语言声称“已经消化”；`CRITICAL` flag 或任何要求解决但仍为 `UNRESOLVED/UNKNOWN` 的 flag 由脚本直接否决 `ENTRY_READY`。`RESOLVED` 必须来自已注册 predicate 的确定性结算。

### 23.6 个股决策契约

`stock_decisions` 中每条记录使用以下结构：

```json
{
  "decision_id": "20260820-1006-600519-FLAT-01",
  "decision_version": 1,
  "action_proposal_id": "action-proposal-20260820-1005-600519-FLAT-01",
  "basis_frame_id": "20260820-1003",
  "committed_against_frame_id": "20260820-1006",
  "action_authorization_ref": "authorization-20260820-1006",
  "evaluation_committed_at": "2026-08-20T10:06:05+08:00",
  "frame_time": "2026-08-20T10:06:00+08:00",
  "code": "600519",
  "name": "贵州茅台",
  "thesis_id": "20260820-1005-600519-01",
  "perspective": "FLAT",
  "position_scope": "FLAT",
  "portfolio_snapshot_ref": null,
  "signal_risk_policy_ref": "a-share-signal-baseline-v1",
  "risk_fact_resolution_ref": "risk-resolution-20260820-1006-600519",
  "action": "ENTRY_READY",
  "urgency": "MEDIUM",
  "horizon": "INTRADAY_TO_NEXT_DAY",
  "trigger_status": "SATISFIED",
  "invalidation_status": "NOT_TRIGGERED",
  "entry_clearance_status": "CLEARED",
  "evidence_refs": [
    "stock:600519:relative_strength",
    "stock:600519:tradable",
    "direction:白酒:cycle_phase"
  ],
  "counter_evidence_refs": ["direction:白酒:fragility"],
  "scenario_refs": ["20260820-1000-白酒-PRIMARY", "20260820-1000-白酒-TAIL"],
  "reason_code": "ENTRY_TRIGGER_CONFIRMED",
  "summary": "早盘高脆弱性已通过实际跳水、宽度修复和个股回踩复测；剩余前向空间仍为正",
  "t1_risk": {
    "same_day_exit_available": false,
    "worst_case": "午后方向破坏时当日无法退出",
    "next_review": "AFTERNOON_REOPEN"
  },
  "expires_at": "2026-08-20T10:21:00+08:00",
  "limitations": ["未配置组合风险策略，不给出买入数量"]
}
```

`ENTRY_READY` 是一个有期限的条件状态，不是永久推荐。到期、触发失效、可交易性改变或环境降级后，应转为 `ENTRY_WATCH` 或结束该决策。系统没有成交回报时，不得把 `ENTRY_READY` 自动当作已经买入；只有新的持仓快照能把视角切为 holder。

同一股票可以同时存在不同视角或范围的决策。例如：

- 对未持有该股的市场视角为 `ENTRY_WATCH`；
- 对昨日持仓的 `SELLABLE` 范围为 `REDUCE`；
- 对今日加仓的 `LOCKED` 范围为 `LOCKED_RISK`。

渲染器必须按视角和范围分行，不能合并成一句自相矛盾的“可买又应卖”。

### 23.7 开仓决策

开仓不是对“当前涨得好”的确认，而是对未来路径和风险收益的条件承诺：

1. 早盘强且脆弱性高时，可以保留 `ENTRY_WATCH`，等待回踩承接或午后重定价，不因涨幅扩大自动升级；
2. 修复能力高不等于应该在跳水前买入，它只定义跳水后需要观察的承接条件；
3. 个股相对方向强，但方向正在 `BROKEN` 时，除非有可验证的独立催化，否则不进入 `ENTRY_READY`；
4. 涨停封死、流动性不足或只有不可成交价格时，即使 thesis 正确也只能观察；
5. T+1 最坏情景不满足当前 `signal_risk_policy_ref`、尾部风险无法定义或失效后当日无法处理时，行动层应弃权；
6. 没有组合风险策略时，只给条件，不给买入比例、精确股数或“满仓/重仓”措辞。

### 23.8 持有、减仓和退出

持仓判断始终从原 thesis 出发：

- `HOLD` 回答“原本为什么买的条件是否仍成立”，不是“现在是否盈利”；
- `REDUCE` 回答“逻辑尚未完全破坏，但继续承担全部暴露是否不再划算”；
- `EXIT` 回答“哪个预定义条件已经证明不应继续持有”；
- `LOCKED_RISK` 回答“风险已经成立但制度上不能执行，下一可卖时点前如何观察”。

下午跳水时按第 21 章冲击响应更新：

| 状态 | 持仓动作 |
|---|---|
| 价格跳水，但资金留存、宽度止跌、龙头回封，符合原修复情景 | `HOLD` 或维持已有 `REDUCE`，不得仅因价格拉回加码 |
| 流出加速、宽度继续塌、龙头失守，原失效条件触发 | 可卖范围 `EXIT`，锁定范围 `LOCKED_RISK` |
| 证据分裂，尚未触发硬失效 | `HOLD` 或 `REDUCE`，缩短验证窗口 |
| 快速拉回但无资金与宽度跟随 | 不撤销风险动作，等待结构修复证据 |

组合原因和个股原因必须分开。因白酒方向暴露超限而 `REDUCE`，不等于贵州茅台 thesis 已被证伪；反之，个股 thesis 失效也不能被组合整体仍健康所掩盖。

### 23.9 结算与效果归因

实时系统分别结算三类对象：

1. **事实假设**：触发/失效 predicate 是否成立；
2. **情景判断**：主、对立、尾部情景最终走向及条件兑现顺序；
3. **行动决策**：在当时可见信息下，动作是否遵守门禁、是否发生无依据反悔。

没有成交回报时，只能评估“决策信号”，不能声称真实交易收益。若持仓快照后来显示新增持仓，可把首次出现时点视为已观测成交后的新基线，但不得猜测精确成交价。

MFE/MAE、收益和超额收益在盘后/离线按决策时间之后的时点数据计算。每条记录至少固定：决策时间、参考价、观察期限、方向基准、是否可成交和当时的涨跌停状态。盘中只追加原始观察，不用尚未走完的未来路径反向修改决策。

## 24. 端到端时延、存储与运行蓝图

### 24.1 时延预算

固定采集时钟以“计划时点”而非“上一轮完成时点”为基准。首版目标预算：

| 环节 | 通常目标 | 超时/降级动作 |
|---|---:|---|
| TDX 全市场批量快照 | 不超过 8 秒 | 10 秒记 `SLOW`，20 秒中止该帧 |
| 全市场特征与事件 | 快照落盘后不超过 2 秒 | 超时记录积压，不阻塞下一计划帧 |
| 持仓/活跃池 quote | 在 5-15 秒周期内完成 | 合并重复请求，风险对象优先 |
| 即时提醒 | 事件生成后不超过 2 秒 | 通知失败写重试队列；每次重试先执行第 11.2 节送达复核，不重跑采集 |
| 慢速 LLM 研判 | 不约束采集；目标保持最新任务年龄不超过 2 分钟 | 合并未开始的旧任务，保留中间事件摘要 |
| Schema 校验与 HTML | LLM 返回后不超过 2 秒 | 校验失败不写 HTML，不覆盖状态 |

所有帧记录 `scheduled_at / capture_started_at / captured_at / event_ready_at / evaluation_started_at / evaluation_ready_at / committed_at`，从而区分数据源慢、脚本慢、模型慢和写入慢。

### 24.2 调度、单实例与背压

运行时遵守：

1. 全市场采集同一时刻只允许一个实例；
2. 上一全市场请求超过下一计划时点时，不并发再开一个请求，记录 `FRAME_SKIPPED_OVERLAP` 并在下一时点恢复；
3. TDX I/O 使用第 22.5 节定义的有界全市场通道和有界优先通道；每条通道内部串行，持仓/活跃池请求不得被全市场长批次阻塞；
4. raw、compact 和事件按帧写入，慢速队列只保存一个“最新待研判帧 + 尚未消费的中间事件摘要”；
5. 已开始的 LLM 任务不重复启动；旧结果不得覆盖较新 radar-state，也不得绕过第 11.1 节最新帧提交门或第 11.2 节送达前复核发布动作；
6. 即时提醒、慢速研判和 HTML 写入相互解耦；任一环节失败都不能改变下一次采样计划；
7. 关键信号先写事件日志再通知，避免通知成功但本地无审计记录。

慢速合并只丢弃“对旧完整帧再做一次 LLM 研判”的必要性，不丢市场事实。合并输入必须包含期间首现、升格、反转、失效和紧急风险事件，模型才能理解最新状态是如何形成的。

### 24.3 LLM 输入包、调用模式与硬预算

LLM 不直接读取 raw、全量 compact、事件 JSONL、完整规格或上一份 HTML。`radar_packet.py` 按调用目的生成独立的 `evaluation_packet_v2`：

```json
{
  "packet_schema_version": 2,
  "mode": "RUNTIME_EVALUATION",
  "packet_id": "packet-20260820-1005-01",
  "basis_frame_id": "20260820-1005",
  "generated_at": "2026-08-20T10:05:02+08:00",
  "system_version_id": "radar-system-20260820-v2.0.0",
  "system_version_ref": "system-versions/radar-system-20260820-v2.0.0.json",
  "evaluation_health": {},
  "action_authorization": {},
  "market_context": {},
  "changed_directions": [],
  "event_digest": [],
  "deep_stock_objects": [],
  "portfolio_context": {"mode": "SIGNAL_ONLY", "status": "MISSING"},
  "intermediate_event_summary": {},
  "packet_limits": {},
  "omitted_counts": {}
}
```

`mode` 只有：

- `RUNTIME_EVALUATION`：盘中环境、方向、情景、thesis 和行动提案；
- `DAILY_REVIEW`：冻结信号、D0/D1 路径事实和待归因对象；
- `REPLAY_EVALUATION`：冻结历史证据包上的当前版/候选版判断对照；
- `MANAGEMENT`：启停、健康和归档，不加载市场判断规则。

`DAILY_REVIEW` 必须额外声明 `review_phase = BLIND_PROCESS_REVIEW / OUTCOME_ATTRIBUTION`。`radar_packet.py` 按 phase 使用字段白名单生成不同 packet：盲审 packet 的时间截断为 `effective_at`，Schema 禁止任何后续路径字段；结果归因 packet 必须引用已经冻结的盲审输出 hash，不能把两阶段合成一次模型调用。

首版运行时硬预算：序列化 packet 不超过 49,152 bytes，`changed_directions` 不超过 8 个，`event_digest` 不超过 40 条，`deep_stock_objects` 不超过 12 只，其中普通候选仍为 5-10 只软预算，紧急风险通过替换低优先级普通对象进入硬上限。补查仍限制为每次 0-3 只。数值可经 transcript 和影子运行校准，但任何版本都必须存在明确硬上限。

超过上限时由脚本按第 22.6 节词典序确定性保留对象，将同方向、同冲击或全市场风险聚类为摘要，并记录全部 `omitted_counts`、最高紧迫度和未送入 LLM 的事件 ID。所有原始事件继续落盘；超载不能变成漏记录。市场级风险爆发时，脚本可以直接冻结新增 `ENTRY_READY`、发布聚合风险事件，不能等待 LLM 逐股解释。

模型调用默认 120 秒超时。同一冻结 packet 最多允许一次格式修复重试，且只有 packet 年龄仍低于 2 分钟、没有更新的待研判帧时才能重试；重试不得重新采集数据或改变 packet。超时后的旧 packet 不重试。仍失败则记 `LLM_EVALUATION_FAILED`，快速发现、风险冻结和下一采样照常运行。连续三次失败进入 LLM circuit-open，暂停慢评并显式告警，直到冷却后探测成功或人工恢复。恢复不得补发已经过期的行动提案。

### 24.4 数据量控制

按默认频率，一个完整交易日约产生 330 个连续竞价全市场帧，即约 183 万条股票观测。这个规模适合确定性数组/列式处理，不适合把每只股票每帧都展开为 verbose JSON 塞进 compact、radar-state 或 LLM。

采用五层存储：

| 层 | 内容 | 保留策略 |
|---|---|---|
| 热状态 | 当日代码字典、最近两帧全市场基础数组、活跃池短轨迹 | 内存加 vault 外持久 checkpoint；`/tmp` 仅作可重建缓存 |
| 事件层 | 全量事件 JSONL、候选状态、提醒和去重记录 | 生成时直接追加到 vault 外归档，长期保留，不自动删除 |
| 决策层 | compact、eval JSON、方向/个股 thesis 和结算 | 生成时直接写持久归档，长期保留，不自动删除 |
| 全量行情层 | code 字典 + 时间列 + 数值列的压缩分区文件 | vault 外逐帧持久化；全部交易日保留，不自动删除 |
| 展示层 | 当日雷达 HTML | 写入 Obsidian vault，允许 iCloud 同步；仅为可重建视图，不是事实或决策真相源 |

全量行情持久化必须使用紧凑的列式或等效二进制格式，至少保存复现事件所需的 code、帧时间、价格、昨收、开高低、量额和必要盘口字段。禁止每个样本重复存 name、板块名、字段名和长文本。名称、交易所、板块制度通过当日 universe 字典关联。

默认设置 250 MB/交易日的全量行情观测预算；按该预算估算约为每年 60-65 GB，实施时以真实无损压缩结果校准。该预算只用于容量观察，不构成自动删除条件。已经成功落盘的数据长期保留，系统不执行自动清理。

高频全量行情不得写入 Obsidian vault 或 iCloud 同步目录。沿用现有 vault 外归档根 `~/Projects/radar-data/YYYY-MM/YYYY-MM-DD/`，新增独立 `stock-snapshots` 分区。采集器直接在目标持久目录内写入同文件系统的 `.partial` 文件，完成写入、flush、`fsync` 和校验后原子 rename 为正式帧；不得先把唯一副本写到 `/tmp` 再等待收盘复制。只有正式帧提交成功后，才允许生成依赖它的事件、行动或通知。compact、eval、事件和 checkpoint 使用同样的持久目录原子写入原则；`/tmp` 只能放可从正式帧重建的工作缓存。收盘任务只负责无损压缩、索引和完整性核对，不是当天数据第一次持久化。

所有持久对象使用唯一 ID 命名，不使用只有 `HHMM` 的文件名。`frame_id` 至少包含交易日、计划时点到秒、I/O lane 和单调序号；评估、提案、决策、通知和复盘另有自己的唯一 ID。正式文件禁止覆盖创建；同一逻辑帧重试产生新的 `attempt_id`，最终状态通过索引引用，不能覆盖前一次尝试来伪装唯一历史。

最近 20 个交易日默认建立快速索引，但不表示第 21 个交易日删除数据；更早数据仍完整保留。系统不得自动删除任何已持久化雷达数据。

`radar-state` 只保留：普通候选最多 200 个紧凑对象、所有持仓/正式 thesis、最近 30 分钟结算摘要和当日计数。HTML 继续写入 `investment/radar/YYYY-MM/Wxx/YYYY-MM-DD-radar.html`，只展示发生变化、需要判断或需要行动的少量对象，不渲染全市场表；HTML 损坏时必须能从持久决策层重建。

### 24.5 启动、断点与收盘

每个交易日的运行顺序：

```text
08:50 后：加载/刷新 universe，校验交易日和代码数
09:25 附近：生成竞价边界帧
09:30-11:30：按 30/60 秒固定时钟扫描
11:30：结算上午开放条件，保存断点，不延长午休轨迹
13:00：建立午后新基线，验证上午情景
13:00-15:00：按 30/60 秒固定时钟扫描
15:00 后：生成收盘帧，停止新开仓动作
收盘后：结算、压缩、归档、生成质量报告和离线计算输入
```

冷启动或重启时：

1. universe 缓存必须属于当前交易日；
2. 只有同一交易时段且年龄未超过域 TTL 的旧快照可恢复增量链；
3. 跨午休、跨日或超 TTL 的首帧只建基线，不计算斜率；
4. 未完成临时文件不参与恢复，所有 checkpoint 采用临时文件 + 原子 rename；
5. 上轮已通知但未写 HTML 的事件仍从事件日志恢复，不重复通知；
6. 收盘归档幂等，可在再次启动时补做未完成交易日。

### 24.6 可观测性

每个交易日质量报告至少包含：

- 计划帧数、成功帧数、重叠跳过和失败帧数；
- TDX 延迟 p50/p95/max、重连次数和主机错误；
- universe 数、快照返回数、有效价格覆盖率和缺失代码；
- 特征/事件脚本延迟、候选数、升格数和每小时提醒数；
- 活跃池大小、持仓风险事件延迟和 T+1 锁定覆盖；
- LLM 队列最大年龄、合并次数、每帧深评对象数和输入体积；
- stale 评估拒绝次数、Schema 门禁失败原因和 HTML 写入结果；
- 当日各存储层字节数、压缩率和磁盘余量；自动删除计数必须恒为零。

以下情况需要盘中显式告警，而不是只写日志：

- 连续两个全市场帧失败；
- 覆盖率低于 95%；
- TDX 快照连续三帧超过 10 秒；
- 持仓高频通道超过两个计划周期无新鲜数据；
- 慢速队列最新任务年龄超过 2 分钟；
- 归档失败或当日数据超过存储硬限制。

### 24.7 影子运行验收

盘后实测不能替代交易时段验证。正式启用个股行动层前至少完成三个交易日影子运行，覆盖开盘、午后重开和尾盘，且至少包含一个明显波动时段；三天只是 smoke floor，不单独构成发布证据。候选版本还必须达到变更计划预先声明的有效独立事件数并实际覆盖本次修改针对的市场条件；同一冲击、同一方向链或同一根因下的多个股票只算一个独立事件。影子期间只采集、发现和生成决策记录，不对外宣称可执行建议。

验收条件：

1. 至少 95% 的全市场帧有效价格覆盖率不低于 99.5%；
2. 30 秒时段无持续重叠，TDX 延迟 p95 不超过 8 秒；
3. 快照完成到事件生成 p95 不超过 2 秒；
4. 抽样股票与独立可用行情源的价格、昨收和涨跌幅口径一致；
5. 个股独立异动不依赖板块事件即可进入候选；
6. 板块事件先到时能下钻个股，但不覆盖独立候选历史；
7. 5,553 行原始快照从不进入 LLM，运行时 packet 不超过 49,152 bytes、普通深评通常 5-10 只且总数不超过 12；
8. 模拟 TDX 失败时板块雷达继续运行，新增个股开仓冻结；
9. 模拟板块源失败时个股价格/量额事件继续运行并标注限制；
10. `SIGNAL_ONLY` 不生成个性化持仓动作或 `LOCKED_RISK`；`PORTFOLIO_AWARE` 的混合可卖/锁定持仓能同时生成范围正确的 `EXIT/LOCKED_RISK`；
11. 重启、午休和跨日都不会错误续接斜率或重复提醒；
12. 全量行情归档不进入 vault，每日报告实际存储量且不自动删除；盘中进程异常退出后，已完成帧仍能从 vault 外持久层恢复。
13. 全市场通道被模拟阻塞 20 秒时，独立活跃池通道仍满足批准的 5-15 秒 SLA；主机切换不会产生无界重连。
14. 过时 `ENTRY_READY` proposal 在最新帧恶化时被提交门拒绝，且拒绝记录可审计。
15. 在任意盘中帧正式写入后、收盘任务运行前强制终止进程并清空 `/tmp`，该帧的 raw、compact、event 和 eval 仍可从 vault 外持久归档完整恢复。
16. 同一分钟重复扫描、重试或重启不会覆盖已有 raw、compact、event 或 eval，所有尝试都能通过唯一 ID 追溯。
17. 通知延迟期间动作过期、授权撤销或 thesis 失效时，送达前复核会抑制或降级原动作，不补发过期 `ENTRY_READY`。
18. 14:57 后不新发 `ENTRY_READY`，集合竞价价格不被标记为连续竞价已经成交。
19. 人为拉长全市场批次使 `snapshot_consistency = UNTRUSTED` 时，宽度、横截面排名和相对强弱停止生成，时间可定位的单股事件仍可降级工作。
20. 任一未解决关键 `risk_fact_flag` 能机械否决 `ENTRY_READY`，LLM 文字解释不能绕过。

### 24.8 实施前需最终确认的默认值

本讨论稿已经给出可实现默认值；以下同时列出仍待确认的运行参数和已经确认的首版边界，不影响架构成立：

1. 是否保留 09:25 竞价边界帧和 15:00 收盘边界帧；
2. **已确认**：全量股票快照全部长期保留且不自动删除；最近 20 个交易日建立快速索引，250 MB/日仅作容量观测预算；
3. **已确认**：首版不记录真实成交或持仓变化，反馈只评价信号；若另行提供持仓，只作为可选决策上下文，不作为复盘依赖；
4. 是否已有单票、方向和总仓位风险规则；没有时系统只输出条件与范围；
5. 即时提醒的实际送达通道和紧急风险重试策略。

这些项目只决定运行参数、个性化程度和通知方式。板块/个股并行发现、固定采集时钟、5-10 只普通深评预算与 12 只硬上限、交易假设不可覆盖、最新帧提交、送达前复核、T+1 范围门禁、结果哨兵和盘后效果计算是 V2 的核心不变量。

## 25. 跨日信号复盘与失败归因

### 25.1 复盘对象与边界

首版不记录用户真实成交、仓位和账户收益，只评价雷达信号。不同层级使用不同目标，不能都用后续涨跌判对错：

| 对象 | 复盘目标 | 不使用的结论 |
|---|---|---|
| `CANDIDATE` | 是否及时发现、是否漏报、是否重复 | 不用盈利判断高召回候选 |
| `ENTRY_WATCH` | 是否足够早进入观察、后续是否形成行动条件 | 不视为已经可以买入 |
| `ENTRY_READY` | 信号后是否仍有前向机会、路径风险是否符合预案 | 不根据 D+1 单一终点追认 |
| 方向级 `PROBE/PARTICIPATE` | 方向行动窗口是否真实存在、是否过晚 | 不等同于具体股票成交 |
| 风险事件 | 是否提前发现脆弱性或冲击 | 不等同于立即退出 |
| `REDUCE/EXIT/LOCKED_RISK` | 风险条件、时机和制度约束是否合理 | 无持仓时不评价实际操作收益 |

现有 Skill 的“可试错/可参与”属于方向级行动信号，可以先接入本复盘；阶段 D 上线后，再对个股 `ENTRY_READY` 使用同一套路径协议。

每条信号分别维护：

- `process_verdict`：基于信号时点信息，决策过程是否合格；
- `signal_outcome`：信号之后的实际市场路径是否提供决策价值；
- `path_outcome`：有利、失效、回撤和修复的先后顺序；
- `failure_attribution`：失败应由哪个层处理；
- `shock_response_verdict`：发生突发冲击后，雷达是否及时更新风险。

允许“结果失败但过程通过”，例如真正不可预见的黑天鹅；也允许“方向后来上涨但开仓信号错误”，例如失效先发生、随后才出现新修复。

复盘职责固定分为三层：

1. **脚本事实层**：数据完整性、交易时钟、参考价、MFE/MAE、逐帧事件、首次 predicate 触发、信号延迟、可交易性和公司行为调整。只有输入输出已被规格确定的标签才能机械结算。
2. **LLM 语义层**：先在看不到信号后路径的条件下完成过程盲审，再读取冻结盲审和脚本路径事实完成结果归因，提出 `MISSED_EXTENSION/MISSED_FRAGILITY/MISSED_DIVERGENCE/SCENARIO_MISS` 等候选，并引用证据与反证。LLM 不改写路径事实，也不能通过看到 D1 结果后重写 D0 thesis 或过程结论。
3. **人工审批层**：只处理黑天鹅候选、争议复盘、重大系统性失败和版本激活。人工可追加 revision 和理由，不能覆盖原始数据、原信号或脚本事实。

LLM 复盘强制分成两个不可逆阶段：

1. `BLIND_PROCESS_REVIEW` 只读取截止 `effective_at` 的冻结证据、原 thesis、动作提案、授权和当时已知反证；packet 中不得包含后续价格、MFE/MAE、D0 收盘或 D1 字段。输出 `process_verdict`、过程问题候选和证据引用后立即以 hash 冻结。
2. `OUTCOME_ATTRIBUTION` 读取冻结的盲审结果和后续路径事实，生成 `signal_outcome / path_outcome / failure_attribution / shock_response_verdict`；可以补充归因，不能修改已冻结 `process_verdict`。如果盲审没有成功完成，过程结论为 `UNSCORABLE`，不能让结果阶段代填。

`process_verdict`、语义 `failure_attribution` 和黑天鹅不是 `radar_review.py` 单方面生成的确定性指标。没有事前 predicate 或版本化阈值时，即使路径数据完整，也必须记 `UNSCORABLE`，不能临时选择阈值把对象判为 `LATE/FALSE`。

`process_verdict` 使用 `PASS / FAIL / INCONCLUSIVE / UNSCORABLE`。`attribution_status` 使用 `DETERMINISTIC / MODEL_PROPOSED / PENDING_HUMAN / HUMAN_APPROVED / HUMAN_REJECTED / INCONCLUSIVE`；`PENDING_HUMAN` 和 `HUMAN_REJECTED` 不得按正式黑天鹅或正式根因进入改进统计。

### 25.2 滚动双批次收盘复盘

用户交易周期默认为“当日发现、下一交易日处理”。每个交易日收盘同时处理两批对象：

```text
D 日收盘
  -> 归档 D 日不可变原始数据与版本信息
  -> 复盘 D 日信号过程和日内路径，跨日结果保持 OPEN
  -> 结算 D-1 日信号从发出到 D 日收盘的完整路径
  -> 追加人工复盘备注
  -> 生成结构化改进建议，进入待验证池
```

节假日和周末按交易日历推进，`D+1` 永远表示下一交易日。默认 checkpoint：

1. `D0_SIGNAL`：信号真正可见的时点；
2. `D0_CLOSE`：当日锁定路径和尾盘状态；
3. `D1_AUCTION_0925`：下一交易日竞价定盘和首个可执行状态；
4. `D1_MORNING_1000`：次日早盘主要处理窗口；
5. `D1_CLOSE`：默认最终成熟点。

有明确更短 deadline 的假设在 deadline 后首个有效观察点结算并冻结原信号结论；之后仍保留上述路径 checkpoint 作为二级观察，但后续修复或上涨不能重新把已经失效、过期或失败的原信号改为 `VALID`，只能创建新事件或新 thesis。到 D1 收盘仍缺少关键数据时记 `UNVERIFIABLE`，不能用收盘查询结果回填中间路径。

### 25.3 信号生效时点与参考价

用于复盘的参考时点不能直接使用 LLM 所读 compact 的 `frame_time`。若 10:03 帧在 10:05 才完成评估和通知，用户在 10:03 不可能看到信号。

定义：

```text
effective_at = max(evaluation_committed_at, notification_ready_at)
reference_quote = effective_at 之后第一条 FRESH 且可交易的报价
```

每条信号必须保存：

- `source_frame_time`：证据帧时点；
- `evaluation_committed_at`：结构化结果通过门禁时点；
- `delivery_authorized_at` 与 `delivery_authorization_ref`：最后一次送达复核通过的时点与记录；
- `notification_ready_at`：信号可见时点；
- `effective_at`：信号正式生效时点；
- `reference_quote_at` 与 `reference_price`；
- `delivery_delay_seconds`：从事实帧到可见的延迟。

生效后一个配置 TTL 内没有新鲜可交易报价时，结果为 `UNVERIFIABLE`。封死涨停、跌停无流动性、停牌或快照缺失必须单独记录 `tradability_at_signal`，不能用理论价格假定可执行。

### 25.4 完整路径指标

默认读取从 `effective_at` 到 D1 收盘的全部有效帧，至少生成：

| 指标 | 含义 |
|---|---|
| `return_d0_close` | 参考价到 D 日收盘的变化 |
| `return_d1_0925` | 隔夜与竞价重新定价 |
| `return_d1_1000` | 次日主要处理窗口结果 |
| `return_d1_close` | 默认成熟终点 |
| `mfe` / `mae` | 信号后的最大有利/不利变化 |
| `mfe_at` / `mae_at` | 最大有利/不利变化出现时点 |
| `first_hit` | `CONFIRMATION / INVALIDATION / NEITHER` 谁先触发 |
| `time_to_confirmation` | 到首次有利确认的交易分钟数 |
| `time_to_invalidation` | 到首次失效的交易分钟数 |
| `adverse_before_confirmation` | 有利确认前必须承受的最大不利路径 |
| `recovery_time` | 不利路径后重新回到参考价或修复条件的时间 |
| `pre_signal_move` | 主要涨跌在信号前已经走了多少，用于判断追涨杀跌 |
| `relative_return` | 相对方向和宽基基准的前向表现 |

MFE/MAE 不能替代顺序。`+5% MFE / -7% MAE` 可能是先涨后跌，也可能是先跌后修复；对 T+1 开仓信号含义完全不同。最终结算必须以 `first_hit` 和逐帧事件序列为主，终点收益为辅。

有利确认和失效优先使用 thesis 中预先落盘的 predicate。没有正式 thesis 的现有方向信号，首版使用方向级确认/失效条件，并在创建时固定；复盘时不得根据结果新设阈值。

### 25.5 路径与信号结论

`path_outcome` 使用：

- `FAVORABLE_FIRST`：先满足有利确认，之后波动未推翻原条件；
- `ADVERSE_FIRST_RECOVERED`：先出现显著不利路径，之后修复；
- `ADVERSE_UNRECOVERED`：先出现不利路径且期限内未修复；
- `NO_FORWARD_EDGE`：按信号创建时已固定的前向空间 predicate 或版本化 legacy 阈值，信号后没有足够剩余空间，主要行情发生在信号前；
- `INCONCLUSIVE`：条件分裂或数据不足以形成路径结论。

“有利/不利”始终相对信号 claim：机会信号的有利通常是向上确认，风险信号的有利是后续风险路径继续兑现或信号具有前向风险提示价值，不能机械按价格涨跌解释枚举名。由于首版不记录真实交易，不得使用“成功规避”“避免损失”等账户结果措辞。

`signal_outcome` 使用 `OPEN / VALID / LATE / FALSE / MIXED / UNVERIFIABLE / UNSCORABLE`。`UNVERIFIABLE` 表示数据不足，`UNSCORABLE` 表示数据存在但原信号没有可事前执行的评分标准；两者都不得计入正确或错误分母。

机会信号结算规则：

1. 失效条件先于有利确认触发，原信号为 `FALSE`；
2. 失效后 D1 再修复，路径为 `ADVERSE_FIRST_RECOVERED`，原信号仍为 `FALSE`，修复另建事件；
3. 只有事前前向空间 predicate 或版本化 legacy 阈值能够判定“主要上涨末端”时，之后无前向空间但未显著下跌才为 `LATE`；否则为 `UNSCORABLE`；
4. 有利确认先触发、可交易性成立且后续未出现超出预案的结构破坏，才可为 `VALID`；
5. 先有可容忍的不利波动、未触发失效，随后按预设修复情景确认，可以为 `MIXED`；
6. “D 日高点发机会、当日大幅回落、D1 再涨”不得只按 D1 上涨判正确，必须先检查失效、锁定回撤和兑现风险。

风险信号结算规则：

1. 风险条件发出后进一步恶化或隔夜风险兑现，为 `VALID`；
2. 只有事前风险期限/predicate 或版本化 legacy 阈值能够判定主要下跌已完成时，信号后无新增风险空间才为 `LATE`；否则为 `UNSCORABLE`；
3. 风险 predicate 在进一步恶化前解除，随后结构性修复，为 `FALSE`；
4. 风险先兑现、随后修复，按风险信号的期限和用途记 `VALID` 或 `MIXED`，不能因最终反弹抹掉中间风险；
5. 风险信号出现在底部时，必须区分“晚于大部分下跌”“信号后隔夜风险继续兑现”和“随后立即修复”三种情况。

### 25.6 兑现风险与黑天鹅边界

突发消息只描述冲击触发器，不自动解释系统为什么脆弱。复盘首先检查信号前是否已经存在：

- 高位或日内过度延伸；
- 资金/成交速率衰减；
- 指数、宽度、方向和个股背离；
- 龙头松动、封单衰减或涨停群收缩；
- 高拥挤和集中兑现压力；
- 环境风险偏高、流动性/结构缓冲不足；
- 已知事件窗口或未经证实但已传播的风险信息。

如果上述脆弱性已经可见，普通“小作文”只是触发兑现，`ENTRY_READY` 失败应归因 `MISSED_FRAGILITY / MISSED_EXTENSION / BAD_ACTION_GATE`，不能归因运气。尤其是“脆弱性高 + 修复能力高”：修复能力不构成冲击前开仓许可，空仓视角应等待冲击吸收后再升为 `ENTRY_READY`。

只有同时满足以下条件，才允许提出 `EXOGENOUS_BLACK_SWAN` 候选：

1. 外部事件首次可验证时间严格晚于信号 `effective_at`；
2. 事件不属于已知日程、公司既有风险或原尾部情景；
3. 信号前没有同等级价格、资金、宽度、龙头或拥挤脆弱性；
4. 冲击幅度和传播速度显著超出当时预设的尾部包络；
5. 事件时间、来源和冲击起点有缓存证据或人工复盘引用。

外部事件证据使用不可变 `external_event_evidence`：至少保存 `event_id / first_observed_at / source_published_at / archived_at / source_type / source_ref / content_hash / verification_status`。人工“小作文”可以使用本地引用，但必须保存首次观测时间和原文 hash；后来转述或收盘总结不能回填为盘中已知。

缺少事件时间或来源时只能记 `EXTERNAL_EVENT_UNVERIFIED`，不得主动升级为黑天鹅。即使第 25.6 节五项均通过，LLM 也只能设置 `attribution_status = PENDING_HUMAN`；用户或指定人工复盘者确认后，才可以出现：

```json
{
  "signal_outcome": "FALSE",
  "process_verdict": "PASS",
  "failure_attribution": "EXOGENOUS_BLACK_SWAN",
  "attribution_status": "HUMAN_APPROVED"
}
```

这表示市场路径使信号失败，但当前证据不支持修改原判断逻辑。没有人工确认时保持 `PENDING_HUMAN`，不得进入黑天鹅统计分子。若相同类型冲击反复发生，它不再是孤立黑天鹅，应重新评估尾部包络和行动门禁。

### 25.7 冲击响应单独复盘

开仓信号之后发生冲击，不只复盘原信号，还要复盘雷达响应：

1. 是否在价格、资金或宽度首次可见后及时创建 shock event；
2. 是否立即停止新的 `ENTRY_READY`；
3. 是否区分消息真假与市场内部响应；
4. 是否按 `SHOCKING -> ABSORBING/UNABSORBED -> REPAIRED/BROKEN` 更新；
5. 是否在原 thesis 失效时停止用“可能修复”维持旧结论；
6. 数据不足时是否降级，而不是擅自判断消息影响。

`shock_response_verdict` 使用 `PASS / FAIL / NOT_APPLICABLE / UNVERIFIABLE`。原开仓信号过程通过，不代表冲击处理自动通过；反之，原信号失败后及时识别和处理风险，仍可以得到 `shock_response_verdict = PASS`。

### 25.8 失败归因

首版 `failure_attribution`：

- `NONE`：没有需要归因的失败；
- `DATA_GAP`：关键时点数据缺失或语义不可信；
- `LATE_DETECTION`：事实已出现但候选/行动信号生成过晚；
- `MISSED_EXTENSION`：未识别主要行情已经走完；
- `MISSED_FRAGILITY`：未识别资金、宽度、龙头、拥挤等脆弱性；
- `MISSED_DIVERGENCE`：已存在明确背离但没有进入风险判断；
- `BAD_ACTION_GATE`：风险已识别，却仍错误放行行动状态；
- `SCENARIO_MISS`：现实路径不在合理主/对立/尾部情景内；
- `SHOCK_HANDLING_FAILURE`：冲击后发现、冻结或更新不及时；
- `EXOGENOUS_BLACK_SWAN`：满足第 25.6 节全部条件且已经人工批准；
- `EXTERNAL_EVENT_UNVERIFIED`：疑似外部事件但证据不足；
- `NOISE_WITHIN_PLAN`：波动在预设容差内，不构成错误。

一次失败可以有一个 `primary_attribution` 和多个 `contributing_attributions`。主归因决定改进路由；不能为了让结果好看，把 `MISSED_FRAGILITY` 改标成 `EXOGENOUS_BLACK_SWAN`。

归因所有权：`DATA_GAP / LATE_DETECTION / BAD_ACTION_GATE / SHOCK_HANDLING_FAILURE` 在存在明确机械证据时可由脚本提出并标 `DETERMINISTIC`；`MISSED_EXTENSION / MISSED_FRAGILITY / MISSED_DIVERGENCE / SCENARIO_MISS / NOISE_WITHIN_PLAN` 由 LLM 提出并标 `MODEL_PROPOSED`；`EXOGENOUS_BLACK_SWAN` 必须标 `HUMAN_APPROVED`。证据不足时使用 `INCONCLUSIVE` 或 `EXTERNAL_EVENT_UNVERIFIED`，不强行选一个主归因。

### 25.9 复盘记录契约

```json
{
  "review_schema_version": 2,
  "review_id": "review-20260821-20260820-1006-600519-FLAT-01",
  "signal_id": "20260820-1006-600519-FLAT-01",
  "signal_kind": "ACTION_OPPORTUNITY",
  "source_action": "ENTRY_READY",
  "skill_version": "trade-market-radar@sha256:example",
  "source_frame_time": "2026-08-20T10:03:00+08:00",
  "effective_at": "2026-08-20T10:06:05+08:00",
  "reference_quote_at": "2026-08-20T10:06:06+08:00",
  "reference_price": 10.25,
  "maturity": "NEXT_TRADING_DAY_CLOSE",
  "review_status": "MATURED",
  "mechanical_settlement": {
    "owner": "SCRIPT",
    "scoreability": "SCORABLE",
    "scoring_predicate_refs": ["thesis:entry:confirmation", "thesis:entry:invalidation"],
    "checkpoints": {
      "d0_close": -5.8,
      "d1_0925": -2.1,
      "d1_1000": 0.4,
      "d1_close": 2.0
    },
    "path_metrics": {
      "mfe_pct": 2.4,
      "mae_pct": -7.1,
      "first_hit": "INVALIDATION",
      "adverse_before_confirmation_pct": -7.1,
      "recovery_time_trading_minutes": 250
    },
    "path_outcome": "ADVERSE_FIRST_RECOVERED",
    "signal_outcome": "FALSE",
    "shock_response_verdict": "PASS"
  },
  "blind_process_review": {
    "owner": "LLM",
    "model_id": "recorded-at-review",
    "review_packet_ref": "blind-review-packet-20260821-01",
    "packet_cutoff_at": "2026-08-20T10:06:05+08:00",
    "frozen_at": "2026-08-21T15:10:00+08:00",
    "output_hash": "sha256:example",
    "process_verdict": "FAIL",
    "process_issue_candidates": ["MISSED_FRAGILITY"],
    "evidence_refs": ["direction:白酒:fragility", "breadth:path:open_to_now"]
  },
  "semantic_review": {
    "owner": "LLM",
    "model_id": "recorded-at-review",
    "review_packet_ref": "outcome-review-packet-20260821-01",
    "blind_process_review_ref": "blind-review-packet-20260821-01",
    "primary_attribution": "MISSED_FRAGILITY",
    "contributing_attributions": ["BAD_ACTION_GATE"],
    "attribution_status": "MODEL_PROPOSED",
    "evidence_refs": ["direction:白酒:fragility", "breadth:path:open_to_now"]
  },
  "human_review": {
    "status": "NOT_REQUIRED",
    "reviewer": null,
    "note": null,
    "reviewed_at": null
  },
  "improvement_status": "PROPOSED"
}
```

脚本、LLM 和人工字段分区保存，不共用可覆盖字段。脚本事实、原始信号和路径数据不可覆盖；`blind_process_review` 一经冻结不得被 outcome pass 覆盖，LLM 复评只能生成引用前版的新 revision；人工可以批准、驳回或提出异议，但不能改写市场事实。争议记录使用新 revision 并引用前一版本。

### 25.10 盘后结果哨兵与漏报审计

只复盘已发信号无法评价召回。`radar_outcome_sentinel.py` 在 D0 收盘和 D1 成熟后，使用与雷达事件流独立的全市场路径生成 `outcome_sentinel`。它不是“事后选股真理”，只是一套版本化、对所有股票和方向一致执行的漏报审计标签。

结果哨兵至少覆盖：

- 机会侧：从某个可交易时点开始出现显著绝对/相对前向空间、方向扩散或可验证修复；
- 风险侧：从某个可交易时点开始出现显著不利路径、隔夜重定价、结构破坏或流动性恶化；
- 市场级：宽度坍塌、快速修复、主线切换和涨停生态突变；
- 排除项：停牌、不可交易涨跌停、公司行为机械跳变、数据不完整和无法建立事前观察窗口。

每个哨兵保存 `sentinel_version / entity / opportunity_or_risk / earliest_observable_at / maturity / path_predicate_refs / exclusion_refs`。阈值必须独立版本化，并在全市场统一运行；调整雷达规则时不能同时偷偷调整哨兵让召回变好。

哨兵匹配使用独立版本化的 `sentinel_match_version`，并遵守：

1. 机会/风险侧别必须一致；股票、方向和市场级实体默认只与同层级同实体匹配，跨层级匹配必须由预先版本化的关系规则允许；
2. 时间窗、允许的领先/滞后容差、`major_path_started_at` 和 maturity 在匹配版本中固定，不能按单个结果临时放宽；
3. 使用确定性一对一匹配，同一雷达事件最多贡献一个哨兵命中，同一哨兵也只计一次；重复提醒不增加召回；
4. 匹配冲突按实体特异性、侧别、首次发现时间和稳定 ID 顺序解决，并保存 matched event、未匹配候选和拒绝原因；
5. 每次召回报告同时给出哨兵总数、可评价分母、匹配数、未匹配行动候选、重复提醒数和每小时提醒量，不能只报 recall。

哨兵与事件流匹配后输出：

- `DETECTED_EARLY`：雷达在 `earliest_observable_at` 后、主要路径前已有同侧候选；
- `DETECTED_LATE`：主要路径已经发生后才发现；
- `MISSED`：成熟前没有匹配候选；
- `UNVERIFIABLE`：所需 D0/D1 数据不完整；
- `EXCLUDED`：不属于可交易或可评价对象。

用户人工指出的漏报使用 `manual_missed_event` 追加，并由脚本尝试与哨兵或原始路径对齐；没有客观路径支持时保留为待审案例，不直接修改 Skill。哨兵和人工漏报只在对应路径成熟后生成，任何字段都不得进入原 D0 packet、事件检测或行动提交门。

### 25.11 每日复盘输出

每日复盘报告保持四段，避免演变成复杂交易日志：

1. **今日过程**：信号数、发现延迟、行动门禁、明显追高/杀跌、尚未成熟对象；
2. **昨日结算**：`VALID/LATE/FALSE/MIXED/UNSCORABLE`、首次触发顺序、兑现风险和冲击归因；
3. **召回审计**：结果哨兵的 `DETECTED_EARLY/DETECTED_LATE/MISSED` 和人工漏报；
4. **改进建议**：问题属于数据、发现、判断、门禁还是无需修改，并附最少证据。

报告必须包含全部正式行动信号和高紧迫度风险信号，不能只挑印象深刻的成功或失败。普通 `CANDIDATE` 以聚合指标进入报告，只有漏报、严重延迟或误升格时才展开单条。

## 26. 历史回放、改进反馈与候选版本验收

### 26.1 闭环总流程

```text
不可变时点原始数据
  -> 当时版本的事实/事件/评估/信号
  -> D0 过程复盘 + D1 路径结算
  -> 失败归因与改进建议
  -> 候选数据/脚本/门禁/Skill 版本
  -> 历史逐帧回放，与当前版本同场对照
  -> 未来交易日影子运行
  -> 人工确认发布或拒绝
```

每日复盘产生建议，不直接修改当前 Skill。反馈闭环的目标是减少可重复错误，同时防止根据单日结果过拟合。

### 26.2 不可变归档与可复现性

每个信号至少能追溯到：

- 当日 universe、制度元数据和交易日历；
- 原始全市场/板块/资金/涨停等时点帧；
- compact 和稳定 evidence refs；
- 事件流、候选晋级历史和通知时间；
- LLM 实际输入证据包与结构化输出；
- Skill 内容 hash、Schema 版本、脚本版本和模型 ID；
- 原 thesis、情景、触发和失效条件；
- D0/D1 路径结算和人工备注。

归档只追加，不原地修改，也不执行自动删除。20 个交易日仅是快速索引范围，更早的完整全市场交易日仍长期保留。不得只截取已发信号附近窗口代替全市场数据。

没有缓存当时可见的新闻、公告或人工“小作文”证据时，历史回放只能验证行情与评估包，外部事件归因必须标 `PARTIAL_REPLAY`，不能声称完整复现。

### 26.3 两种回放模式与两种时钟对照

1. **全链路回放**：从 raw 逐计划时点重建 compact、事件、候选、方向和行动信号，用于验证漏报、延迟和门禁。
2. **评估层回放**：直接使用当时冻结的 evidence packet，对当前版本和候选版本运行相同评估，用于定位 Skill 判断差异。

每次版本对照必须分别输出两份报告：

1. **判断隔离对照 `JUDGMENT_ONLY`**：当前版和候选版使用相同冻结 packet、相同原始 `effective_at` 和参考价，只比较情景、thesis、动作提案和归因，隔离运行速度差异。
2. **端到端对照 `END_TO_END`**：各版本从原 `scheduled_at` 开始，使用自己的采集、排队、模型、提交门和通知时延生成 `effective_at`。历史回放不得因为离线机器跑得更快而凭空提前；必须使用已记录生产时延、可复现实测的候选基准或明确的保守时延模型。未来 shadow 使用真实墙钟时延，作为发布门的最终依据。

两份报告不得混成一个得分。判断改善但变慢到失去前向空间，或判断相同但提交门显著减少过时信号，都必须分别显示。参考价始终取各自报告所定义 `effective_at` 后第一条新鲜可交易报价。

确定性脚本应在相同版本和输入下得到完全一致结果。LLM 输出可能存在随机性，因此保存模型 ID 和完整结构化输入；对关键失败用例，候选版本默认重复三次，检查门禁、行动级别和失败归因是否稳定。模型版本变化时，对照结果代表“系统版本变化”，不得全部归因 Skill 文案。

完整测试分四级：

1. **确定性单元测试**：Schema、predicate、首次触发顺序、D0/D1 交易时钟、T+1、行动授权、最新帧提交、送达前复核、集合竞价 phase、快照一致性、风险事实否决、结果哨兵匹配和黑天鹅候选 all-of 门禁；
2. **黄金路径用例**：固定小型时点序列，覆盖先涨后跌、先失效后修复、底部风险、普通消息触发高脆弱兑现等案例；
3. **历史逐帧回放**：检查真实市场中的召回、时机、归因和非目标回归；
4. **未来影子运行**：在未见交易日验证候选，这是发布前最后一门。

### 26.4 防止前视偏差和同样本过拟合

历史数据按时间和用途分为：

- `DEVELOPMENT_CASES`：触发本次改进的失败样本；
- `REGRESSION_WINDOWS`：未参与本次规则撰写的历史时段；
- `FUTURE_SHADOW`：候选产生之后的新交易日。

约束：

1. 触发改进的 D 日及其 D1 路径只能证明候选修复了已知问题，不能计为独立验收成功；
2. D1 数据只用于结算，绝不能进入 D 日时点的评估输入；
3. 回放使用当时的股票名称、板块归属、ST/涨跌停制度和已知消息，不使用当前映射回填；
4. 调整阈值后必须在不同市场环境的 regression windows 上对照，不能只挑同类成功样本；
5. 历史通过只属于回归门，未来 shadow 才提供未见样本；
6. 同一历史窗口反复参与多轮优化后，应降低其独立证明权重。

### 26.5 改进建议与根因路由

| 主归因 | 默认修改对象 |
|---|---|
| `DATA_GAP` | 数据网关、采集、缓存或健康状态 |
| `LATE_DETECTION` | 扫描频率、特征或事件发现器 |
| `MISSED_EXTENSION/MISSED_FRAGILITY/MISSED_DIVERGENCE` | 评估输入、情景模型或 Skill 判断 |
| `BAD_ACTION_GATE` | Schema、确定性门禁优先，Skill 只负责解释 |
| `SCENARIO_MISS` | 情景生成与尾部包络 |
| `SHOCK_HANDLING_FAILURE` | shock 事件与状态更新链路 |
| 人工批准的 `EXOGENOUS_BLACK_SWAN` | 默认不修改；进入尾部统计 |
| `EXTERNAL_EVENT_UNVERIFIED` | 补证据，不据此修改 |

改进建议对象：

```json
{
  "proposal_id": "proposal-20260821-missed-fragility-01",
  "created_at": "2026-08-21T16:10:00+08:00",
  "source_review_ids": ["review-20260821-20260820-1006-600519-FLAT-01"],
  "root_cause": "MISSED_FRAGILITY",
  "change_target": "SKILL_AND_ACTION_GATE",
  "claim": "高延伸且资金/宽度背离时，ENTRY_READY 应降为 ENTRY_WATCH",
  "status": "PROPOSED",
  "candidate_version": null,
  "acceptance_refs": []
}
```

一例即可触发修复的项目：证据引用错误、数据口径污染、T+1 违规、`INVALID` 下错误开仓、Schema 可机械阻止的矛盾。判断类经验默认至少需要三个成熟同类失败、覆盖两个交易日，或一个后果严重且证据链完整的系统性失败，才升级为候选修改。同一市场冲击、同一方向链或同一根因造成的多个相关标的默认只算一个独立事件。该数量只决定“是否值得建立候选”，不是候选正确性的证据；development cases 仍不得计入独立验收，候选必须通过跨环境 regression 和未来 shadow。

### 26.6 历史对照指标

候选版本和当前版本在相同时点数据上比较，不压成单一收益分数：

| 层 | 指标 |
|---|---|
| 发现 | 基于 outcome sentinel 的重大事件召回、`DETECTED_EARLY/DETECTED_LATE/MISSED`、首次发现时间、重复提醒、每小时候选数 |
| 机会行动 | `VALID/LATE/FALSE/MIXED/UNSCORABLE`、失效先触发率、无前向空间率 |
| 风险行动 | 风险领先时间、底部晚报率、风险后进一步不利路径、错误风险率 |
| 路径 | `FAVORABLE_FIRST`、`ADVERSE_FIRST_RECOVERED`、锁定期 MAE、修复时间 |
| 研判 | `MISSED_FRAGILITY`、`MISSED_DIVERGENCE`、情景遗漏和无依据反悔 |
| 门禁 | 证据、数据健康、T+1、可交易性和 action 组合违规数 |
| 稳定性 | 关键样本重复运行时行动级别和归因一致率 |
| 效率 | 数据延迟、LLM 深评数、packet 字节数、溢出聚类数、队列年龄和端到端 `effective_at` |

首版不记录 realized P&L，不以收益最大化选择版本。候选必须首先满足：

1. 硬门禁违规为零；
2. 重大机会/风险的发现召回不下降；
3. 本次目标归因明显改善；
4. 不用大幅增加普通提醒换取表面召回；
5. 其他路径指标没有不可解释的显著退化；
6. 时延和 5-10 只普通深评预算仍满足规格；
7. 运行时 packet、深评对象和补查数量不超过硬上限，超载对象全部可从事件日志追溯。

### 26.7 版本生命周期与发布门

```text
ACTIVE
  -> CANDIDATE
  -> HISTORICAL_PASS
  -> SHADOW_PASS
  -> ACTIVE

任一门失败 -> REJECTED
发布后严重回归 -> ROLLED_BACK
```

每个候选版本保存第 13 节完整 system version 指纹、来源 proposal 和回放报告，不能只保存 Skill、脚本和 Schema。发布要求：

1. development cases 的目标问题被修复；
2. regression windows 通过第 26.6 节门禁；
3. 至少三个未来交易日 shadow 未出现同类严重失败，并达到候选变更计划预先声明的有效独立事件数；三个交易日只作为 smoke floor；
4. 涉及脆弱性、冲击或风险门禁的修改，shadow 必须实际覆盖目标市场条件；没有相关样本时继续观察，不能按日历自动通过；报告必须披露独立事件分母和市场环境覆盖；
5. 用户查看版本对照摘要后确认激活；
6. 最新帧提交门、送达前复核、`SIGNAL_ONLY/PORTFOLIO_AWARE` 模式门和黑天鹅人工审批门均无绕过记录。

发布只切换版本引用，不覆盖旧 Skill 包和历史输出。当前版本、候选版本和上一稳定版本必须可定位，回滚不依赖重新生成历史文件。

### 26.8 日常运行节奏

首版保持简单：

- **每日收盘**：今日过程 + 昨日结算 + 结果哨兵召回审计 + 改进建议；
- **日内立即修复**：仅数据污染、硬门禁违规和确定性程序错误；
- **每周或样本成熟后**：聚合同类失败，最多选择少量明确问题创建候选；
- **候选建立后**：历史回放，不影响当前雷达；
- **后续交易日**：当前版与候选版影子对照；
- **通过后**：人工确认发布，否则拒绝或继续修改。

反馈系统不要求每天修改 Skill。它要求每天保留可复盘事实，让修改发生时有足够证据，也让“不应该修改”的黑天鹅和普通噪音停留在统计层。

### 26.9 反馈闭环核心不变量

1. 原始帧、原始信号、原 thesis 和原版本不可覆盖；
2. 信号从真正可见时点开始评价，不使用更早的证据帧价格；
3. 路径顺序高于终点收益，失效后修复不追认原信号；
4. 普通消息触发高脆弱对象兑现，不归因黑天鹅；
5. 结果失败不自动等于过程错误，过程通过也不改变信号失败事实；
6. 不记录实际成交时只评价信号，不声称账户收益；
7. 触发修改的样本不能同时充当独立验收样本；
8. 历史回放是回归门，未来 shadow 是发布门；
9. 能用脚本和 Schema 阻止的问题，不只依赖 Skill 文案；
10. 候选版本不得自动发布，用户保留最终激活权。
11. LLM 只提出行动和语义归因；脚本负责事实、授权和提交，黑天鹅与发布由人工批准。
12. 结果哨兵和 D1 成熟标签永远不进入原 D0 评估输入。
13. `ENTRY_READY` 只在最新帧提交门通过且送达前复核仍有效后对用户生效；高脆弱/高延伸对象必须先有真实冲击吸收和复测证据。
14. 过程评价必须先完成不含未来路径的盲审并冻结，结果归因不能改写过程结论。
15. 全市场横截面只有在快照一致性可用时才生成；原子发布不替代时间偏斜检查。
16. 所有决策固定引用完整 system version，开放 thesis 不随盘中版本切换而漂移。
17. 已持久化数据不自动删除，`/tmp` 不得成为任何关键数据的唯一副本。
