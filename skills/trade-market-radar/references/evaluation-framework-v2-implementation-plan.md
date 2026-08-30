# Radar Evaluation Framework V2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the approved V2 radar specification as a deterministic, archive-first A-share discovery, decision, review, and replay pipeline while retaining V1 commands as compatibility paths.

**Architecture:** Keep the fixed acquisition clock and mechanical safeguards in small Python standard-library modules. Feed the LLM only bounded immutable packets and accept only structured evaluations; scripts own health, evidence, authorization, action commit, persistence, review settlement, and replay isolation. Persist all source-of-truth artifacts directly under `~/Projects/radar-data/YYYY-MM/YYYY-MM-DD/`; Obsidian HTML is a rebuildable view.

**Tech Stack:** Python 3 standard library, `unittest`, JSON/JSONL, atomic filesystem writes, existing TDX client through `trade-data-gateway`.

**Spec:** `skills/trade-market-radar/references/evaluation-framework-v2-spec.md`

## Global Constraints

- Board and stock discovery execute independently from the same immutable market snapshot.
- Acquisition scheduling never waits for the LLM; only one runner instance may own a trading-day run.
- LLM performs semantic judgment only; scripts own facts, predicates, authorization, persistence, and review settlement.
- `ENTRY_READY` requires a latest-frame commit gate, delivery-time reauthorization, a non-personal `signal_risk_policy_ref`, and all critical `risk_fact_flags` resolved.
- A-share phases distinguish `AUCTION_FREEZE` (09:25-09:30), `PRE_CLOSE` (14:30-14:57), and `CLOSE_CALL_AUCTION` (14:57-15:00).
- Persisted raw data and decisions are never automatically deleted. `/tmp` is optional reconstructable cache only.
- Every persisted JSON artifact uses same-directory `.partial`, validation, checksum sidecar, flush/fsync, and atomic rename.
- Existing V1 scripts remain callable during migration; V2 validation failures never silently fall back to free-form V1 evaluation.
- Tests use no live market or network dependency.

---

### Task 1: Archive, IDs, Phase, and Version Foundation

**Files:**
- Create: `skills/trade-market-radar/scripts/radar_storage.py`
- Create: `skills/trade-market-radar/scripts/radar_versions.py`
- Create: `skills/trade-market-radar/tests/test_foundation.py`

**Interfaces:**
- Produces: `archive_root(day, root=None) -> Path`, `atomic_write_json(path, value) -> dict`, `read_verified_json(path) -> Any`, `make_id(kind, observed_at, sequence, subject=None) -> str`, `market_phase(at) -> str`, `build_system_version(components) -> dict`.
- Invariants: no automatic deletion API; IDs are stable from explicit inputs; checksums detect corruption; phase boundaries follow the spec.

- [x] **Step 1: Write failing behavior tests** for direct archive layout, checksum round-trip/corruption rejection, stable IDs, all A-share phase boundaries, and order-independent version fingerprints.
- [x] **Step 2: Run RED** with `python3 -m unittest discover -s skills/trade-market-radar/tests -p 'test_foundation.py' -v`; failure must be missing production modules.
- [x] **Step 3: Implement the minimal foundation** using `pathlib`, canonical JSON (`sort_keys=True`, compact separators), SHA-256, `os.replace`, and timezone-aware Asia/Shanghai inputs.
- [x] **Step 4: Run GREEN** with the same command and keep all filesystem tests inside `TemporaryDirectory`.

### Task 2: TDX Universe and Consistent Market Snapshot

**Files:**
- Modify: `skills/trade-data-gateway/adapters/tdx.py`
- Modify: `skills/trade-data-gateway/strategy.py`
- Modify: `skills/trade-data-gateway/gateway.py`
- Modify: `skills/trade-data-gateway/contract.py`
- Create: `skills/trade-data-gateway/tests/test_tdx_market_snapshot.py`

**Interfaces:**
- Produces: `fetch_universe(force_refresh=False) -> envelope`, `fetch_market_snapshot(codes, batch_size=80, rotation_offset=0) -> envelope`.
- Snapshot payload records `batch_started_at`, `batch_finished_at`, per-batch code ranges, `capture_span_ms`, `rotation_order`, failed batches, coverage, and `snapshot_consistency` (`CONSISTENT/PARTIAL/STALE`).
- CLI adds `universe` and `market-snapshot --codes ... --batch-size ... --rotation-offset ...`.

- [x] **Step 1: Write failing adapter and CLI contract tests** using a fake TDX client with deterministic batches, one injected failed batch, and delayed timestamps.
- [x] **Step 2: Run RED** with `python3 skills/trade-data-gateway/tests/test_tdx_market_snapshot.py`; failure must identify missing functions/subcommands.
- [x] **Step 3: Implement batching and envelopes** without introducing another data-source path. Normalize 6-digit A-share codes and reject empty/duplicate-invalid requests.
- [x] **Step 4: Run GREEN**, then run all existing gateway tests to prove routing and fallback remain unchanged.

### Task 3: Health, Authorization, Events, and Stock Features

**Files:**
- Create: `skills/trade-market-radar/scripts/radar_health.py`
- Create: `skills/trade-market-radar/scripts/radar_events.py`
- Create: `skills/trade-market-radar/scripts/radar_stock_features.py`
- Create: `skills/trade-market-radar/tests/test_health_events.py`

**Interfaces:**
- Produces: `compute_health(frame, now, prior_valid=None, decision_mode='SIGNAL_ONLY', portfolio=None) -> dict`, `authorize_actions(...) -> dict`, `normalize_track(points, planned_gap=False) -> dict`, `detect_events(current, previous, capabilities) -> list[dict]`, `EventLedger.upsert(events)`, `derive_stock_features(snapshot, previous=None) -> dict`.
- Health uses per-domain TTL/capability, optional groups never invalidate core health, and `INVALID` never extends continuity.
- Event IDs are deterministic; lifecycle is `NEW/ACTIVE/ESCALATED/COOLING/CLOSED`; reminders obey dedupe and budget rules.

- [x] **Step 1: Write failing table-driven tests** for `VALID/DEGRADED/INVALID`, optional-channel failures, authorization by mode, planned gaps, elapsed-minute slopes, deterministic event dedupe, and stock feature derivation.
- [x] **Step 2: Run RED** and confirm failures arise from absent modules.
- [x] **Step 3: Implement pure functions first**, then append-only JSONL event persistence through `radar_storage.atomic_append_jsonl`.
- [x] **Step 4: Run GREEN** and mutation-check wrong TTL, wrong optional/core grouping, duplicate event IDs, and cross-gap slope behavior.

### Task 4: Immutable Packet and Structured Evaluation Gate

**Files:**
- Create: `skills/trade-market-radar/scripts/radar_packet.py`
- Create: `skills/trade-market-radar/scripts/radar_evaluation.py`
- Create: `skills/trade-market-radar/tests/test_packet_evaluation.py`

**Interfaces:**
- Produces: `build_packet(frame, health, events, state, limits=None) -> dict`, `freeze_packet(packet, day_dir) -> Path`, `validate_evaluation(evaluation, packet, prior_state=None) -> list[str]`, `resolve_evidence_ref(ref, packet) -> Any`.
- Packet contains bounded top-N data, stable evidence refs, truncation metadata, exact source artifact refs, and no raw full-market rows.
- Evaluation gate enforces schema/version/frame identity, health compatibility, evidence resolvability, stance combinations, hypothesis predicates, and `INVALID` restrictions.

- [x] **Step 1: Write failing tests** for deterministic packet ordering/size limits, immutable round-trip, valid evaluation acceptance, unknown evidence rejection, `NO_ENTRY+PARTICIPATE` rejection, and `INVALID` restrictions.
- [x] **Step 2: Run RED** and confirm missing module failures.
- [x] **Step 3: Implement bounded packet assembly and explicit validation errors**; do not put semantic market conclusions in scripts.
- [x] **Step 4: Run GREEN** and verify packet size is stable when full-universe input grows.

### Task 5: Portfolio, Thesis, Action Commit, and Delivery Reauthorization

**Files:**
- Create: `skills/trade-market-radar/scripts/radar_portfolio.py`
- Create: `skills/trade-market-radar/scripts/radar_thesis.py`
- Create: `skills/trade-market-radar/scripts/radar_action_commit.py`
- Create: `skills/trade-market-radar/scripts/radar_notify.py`
- Create: `skills/trade-market-radar/tests/test_action_pipeline.py`

**Interfaces:**
- Produces: `normalize_portfolio(snapshot, as_of) -> dict`, `validate_thesis(thesis, packet) -> list[str]`, `evaluate_predicate(predicate, packet, baseline) -> str`, `commit_proposal(proposal, basis_packet, latest_packet, thesis, authorization, risk_policy) -> dict`, `reauthorize_delivery(committed, latest_packet, authorization, now) -> dict`.
- `SIGNAL_ONLY` never fabricates holdings. `PORTFOLIO_AWARE` enforces T+1 sellability and emits `LOCKED_RISK` rather than executable `EXIT` for unsellable shares.
- Action commit fails closed on stale basis, changed trigger, unresolved invalidation, unavailable target domain, missing/non-signal risk policy, or unresolved critical risk flags.

- [x] **Step 1: Write failing tests** for entry watch, successful entry commit, stale-frame rejection, degraded reauthorization, invalid risk policy, unresolved fragility flags, T+1 locked risk, hypothetical holder constraints, and delivery-time expiry.
- [x] **Step 2: Run RED** and confirm the action modules are absent.
- [x] **Step 3: Implement the gates as pure functions plus CLI validation**; persist proposal, decision, and delivery audit records atomically before notification adapters are invoked.
- [x] **Step 4: Run GREEN** and prove no test can publish `ENTRY_READY` by editing LLM output alone.

### Task 6: Blind Review, Sentinel Matching, and Replay

**Files:**
- Create: `skills/trade-market-radar/scripts/radar_review.py`
- Create: `skills/trade-market-radar/scripts/radar_outcome_sentinel.py`
- Create: `skills/trade-market-radar/scripts/radar_replay.py`
- Create: `skills/trade-market-radar/tests/test_review_replay.py`

**Interfaces:**
- Produces: `blind_process_review(signal, pre_outcome_path) -> dict`, `freeze_process_review(review, day_dir) -> Path`, `attribute_outcome(signal, frozen_review, path_metrics, shock=None) -> dict`, `match_sentinels(signals, outcomes, policy) -> dict`, `build_replay_manifest(day_dir, mode, clock, system_version) -> dict`, `assert_no_lookahead(manifest, artifact) -> None`.
- Sentinel matching is deterministic, versioned, one-to-one, and records unmatched signals/outcomes.
- Review runs in two passes: outcome-free process review is frozen before outcome attribution. Intraday drawdown and next-day recovery remain separate path facts; shock attribution never erases pre-existing fragility.

- [x] **Step 1: Write failing fixtures** for top-tick then recovery, immediate adverse excursion, unforecastable shock, pre-existing fragility plus shock, deterministic one-to-one matching, replay cutoff leakage, and version comparison.
- [x] **Step 2: Run RED** and confirm failures arise from absent review modules.
- [x] **Step 3: Implement review metrics and immutable review order**, including explicit `PROCESS_ERROR/OUTCOME_ERROR/SHOCK_DOMINATED/UNRESOLVED` dimensions rather than one binary label.
- [x] **Step 4: Run GREEN** and rerun with shuffled input ordering to prove deterministic matching.

### Task 7: Fixed Runner, Backpressure, and Archive-First Runtime

**Files:**
- Create: `skills/trade-market-radar/scripts/radar_runner.py`
- Create: `skills/trade-market-radar/tests/test_runner.py`
- Modify: `skills/trade-market-radar/scripts/radar_append.py`
- Modify: `skills/trade-market-radar/scripts/archive_radar.py`

**Interfaces:**
- Runner modes: `frame`, `run-day`, `resume`, `render`.
- Pipeline: acquire snapshot -> persist raw -> compute health/features/events -> freeze packet -> optionally invoke evaluator -> validate/persist evaluation -> commit actions -> render view.
- Single-instance lock contains PID/start time; stale locks are recoverable. Acquisition uses a fixed clock and skips/coalesces low-priority work under backpressure without waiting for LLM.

- [x] **Step 1: Write failing integration tests** with fake acquisition/evaluator adapters for successful frames, evaluator timeout, invalid output, duplicate runner, restart/resume, and archive persistence before evaluation.
- [x] **Step 2: Run RED** and confirm runner behavior is missing.
- [x] **Step 3: Implement stage checkpoints and failure isolation**. Keep legacy `radar_append.py` behavior behind explicit `--legacy-v1`; V2 mode accepts structured evaluation only.
- [x] **Step 4: Run GREEN** and verify a failed LLM call leaves raw/compact/packet artifacts usable for later replay.

### Task 8: Progressive Skill Routing and Operational References

**Files:**
- Replace: `skills/trade-market-radar/SKILL.md`
- Create: `skills/trade-market-radar/references/runtime.md`
- Create: `skills/trade-market-radar/references/review.md`
- Create: `skills/trade-market-radar/references/replay.md`
- Modify: `skills/trade-market-radar/references/management.md`

**Interfaces:**
- `SKILL.md` stays near 150 lines and routes `start/scan/stop`, `review`, `replay`, and troubleshooting to focused references.
- Runtime reference documents exact commands, artifacts, degradation behavior, and the LLM structured-output boundary.
- Review and replay references load only for those workflows.

- [x] **Step 1: Capture baseline smoke behavior** from the current skill and record the expected V2 invocation scenarios in `tests/test_skill_contract.py` using executable CLI behavior rather than exact prose matching.
- [x] **Step 2: Run RED** against missing V2 commands/references.
- [x] **Step 3: Rewrite the top-level skill as a concise router** with no embedded implementation code and no duplicate evaluation framework.
- [x] **Step 4: Run GREEN**, then scan top-level instructions for more than `7±2` simultaneous soft constraints and move mechanical rules into scripts.

### Task 9: Full Regression and Release Evidence

**Files:**
- Modify only files required by failures found in this task.

- [x] **Step 1: Run radar tests** with `python3 -m unittest discover -s skills/trade-market-radar/tests -p 'test_*.py' -v`.
- [x] **Step 2: Run gateway tests** individually using their existing script entry points, including `test_tdx_market_snapshot.py`.
- [x] **Step 3: Run syntax checks** with `python3 -m compileall -q skills/trade-market-radar skills/trade-data-gateway`.
- [x] **Step 4: Run optimizer smoke regression** with `python3 skills/skill-optimizer/scripts/run_tests.py --mode smoke`.
- [x] **Step 5: Verify storage safety** by scanning for deletion/retention calls in V2 modules and confirming all source-of-truth paths resolve under `~/Projects/radar-data`.
- [x] **Step 6: Recheck target mtimes and inspect scoped diff** so concurrent user edits are not overwritten; report any tests not runnable because of live credentials separately.

## Self-Review Result

- Spec coverage: chapters 4-13 map to Tasks 1, 3-5; chapters 20-24 map to Tasks 2-5 and 7; chapters 25-26 map to Task 6; presentation and migration map to Tasks 7-8.
- Deliberate exclusions: automatic trading, personalized position sizing, backup policy, disk-full orchestration, cold-tier migration, and automatic retention deletion remain outside scope per the specification and user decision.
- Compatibility: V1 collectors/rendering remain available, but V2 action authorization and persistence do not depend on V1 HTML state.

## Release Verification — 2026-08-20

- Radar V2 unit/contract suite: 82 tests passed.
- TDX universe/snapshot contract: 6 tests passed.
- Existing gateway strategy, keypool, Tushare, and Wencai suites: passed.
- Python `compileall`: passed.
- Skill optimizer smoke regression: passed with stable 100% detection on both fixtures.
- Skill package validation and scoped `git diff --check`: passed.
- Deletion scan found only same-directory `.partial` cleanup and runner-lock release; no formal archive deletion path exists.
- Live-session validation remains operational acceptance work: complete at least three A-share trading days in shadow mode before treating V2 action output as production-ready.
