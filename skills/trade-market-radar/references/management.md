# Radar V2 Management

用于启动、停止、恢复、状态查看和收盘核验。运行判断细节见 `runtime.md`。

## 启动

先确认：

1. 日期和时区为 Asia/Shanghai，目标日是已确认的 A 股交易日；
2. `~/Projects/radar-data/config/active-system-version.json` 存在且内容完整；
3. 运行模式是 `SIGNAL_ONLY`，除非用户明确提供真实组合快照并要求 `PORTFOLIO_AWARE`；
4. 当日目录中没有仍存活的 `runner.lock` 进程。

频率先明确为 `low` 或 `high`。低频是默认的 3 分钟模式；高频保留 30/60 秒 V2 时钟。两者都只支持启动后手动停止，不设置自动运行时长。

后台启动固定时钟采集：

```bash
DAY="$(date +%F)"
DAY_DIR="$HOME/Projects/radar-data/${DAY:0:7}/$DAY"
RADAR="$HOME/.claude/skills/trade-market-radar"
mkdir -p "$DAY_DIR/logs"
nohup python3 "$RADAR/scripts/radar_runner.py" run-day \
  --date "$DAY" \
  --system-version-json "$HOME/Projects/radar-data/config/active-system-version.json" \
  --decision-mode SIGNAL_ONLY --frequency-mode low \
  >"$DAY_DIR/logs/runner.ndjson" 2>"$DAY_DIR/logs/runner.stderr" &
echo $!
```

`run-day` 按绝对计划时点采集，不等待 LLM。启动较晚时跳过过去帧，不补造历史。需要防止系统休眠时，可让 `caffeinate -w <runner-pid>` 跟随该进程；不要用宽泛的永久 caffeinate。

关键 1～2 小时使用高频时，将启动命令改为 `--frequency-mode high`；仍沿用同一个停止流程。高频每帧重新查询问财，不复用低频或上一高频帧的问财结果。

## 单次加急扫描

单次加急只增加一个 `live-frame`，不改固定时钟。使用新的 sequence，并保持同一 system version。单实例锁被整日 runner 持有时，不再并发启动第二个全市场采集进程；等待下一计划帧或停止整日 runner 后执行。

## 状态与恢复

```bash
python3 "$RADAR/scripts/radar_runner.py" resume --day-dir "$DAY_DIR"
tail -n 20 "$DAY_DIR/logs/runner.ndjson"
cat "$DAY_DIR/runner.lock"
```

checkpoint、快照、compact、packet 和事件都带校验和。只有正式文件参与恢复，残留 `.partial` 不作为有效帧。重启后事件 ledger 恢复去重状态，上一帧 compact 恢复跨帧比较；跨午休、跨日或超 TTL 时由健康/轨迹规则只建立新基线。

状态中的 `query_budget` 分普通池与 L2 暗盘池显示今日成功数、实际供应商尝试数、估计容量、估计剩余和预警级别。预算预警是观测性软阈值，不能自动停止 runner。背景缓存状态另显示覆盖、尝试与失败数。

如果旧锁 PID 已不存在，新 runner 会清理该锁并恢复。若 PID 仍存活，第二实例必须退出，不能强行覆盖。

## 手动停止

只停止 lock 中记录且命令行确认为 `radar_runner.py run-day` 的 PID：

```bash
PID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pid"])' "$DAY_DIR/runner.lock")"
ps -p "$PID" -o command=
kill "$PID"
```

不要使用宽泛 `pkill`。SIGTERM 后锁可能暂时保留；下次启动会在确认 PID 不存在后回收。停止采集不删除任何已写帧，也不撤销已归档 decision。

## 收盘核验

V2 数据在生成时已经直接持久化。收盘只做 checksum 与未完成文件核验：

```bash
python3 "$RADAR/scripts/archive_radar.py" "$DAY"
```

`VERIFIED` 表示正式对象均通过校验；`INCOMPLETE` 表示存在未完成文件；`CORRUPT` 表示 checksum 或文件损坏；`EMPTY` 表示没有正式对象。脚本只报告，不自动删除或迁移数据。

`--legacy-v1` 仅用于用户明确要求复制旧 V1 临时帧时。它不是 V2 默认路径，旧文件不得混入 V2 evaluation、decision 或复盘。

## 故障边界

- TDX 全市场失败：股票 capability 降级，板块链继续；不得伪装完整覆盖。
- 板块链失败：相关市场语义降级，全市场个股事实仍归档。
- LLM 失败或格式错误：packet 保留，写 failure/rejected 审计，下一采样继续。
- HTML 损坏：用 `radar_runner.py render` 从 verified eval 与 committed decisions 重建。
- 通知失败：保留 decision；每次重试前重新执行 delivery authorization，过期动作不补发。
