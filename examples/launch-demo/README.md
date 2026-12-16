# Release Readiness Factory — Launch Video Demo

A self-contained, screen-recordable launch demo showing why **Pydantic AI Factory** is different from ad-hoc agent scripts:

- **Typed stations on Pydantic AI** (`triage` → `parallel_audit` → `release_plan` → `publish`)
- **Concurrent fan-out (`Parallel`)** running `security_scan` and `perf_audit` side by side
- **Deterministic Python `Gate` + automatic `Rework`**: models produce evidence; Python decides the gate. When `security_scan` catches an unredacted webhook secret on attempt 1, the gate rejects it and `Rework` loops back automatically until it passes on attempt 2.
- **Human `Checkpoint` + durable SQLite pause/resume**: the run pauses before production rollout, persists to SQLite, and resumes from the exact checkpoint on `Approve` or `Changes` — in the terminal or on the live **Web Board**.
- **Pydantic AI Gateway + Logfire native tracing**: flip one model prefix (`gateway/anthropic:claude-opus-5-5`) and set `LOGFIRE_TOKEN` to inspect the full OpenTelemetry span waterfall (`factory` → `station` → `agent` → `gate` → `answer`).

---

## Quick Start

### Option A — Narrated terminal demo (fastest to test)

```bash
# Offline scripted mode (zero API keys; deterministically replays gate fail -> rework -> checkpoint)
uv run python examples/launch-demo/demo.py --offline

# Live mode through Pydantic AI Gateway + Logfire
PYDANTIC_AI_GATEWAY_API_KEY=... LOGFIRE_TOKEN=... \
  uv run --with logfire python examples/launch-demo/demo.py
```

### Option B — Live Web Board (best visual for the launch video)

Terminal 1 (web board — needs no model key):

```bash
uv run uvicorn demo_board:app --app-dir examples/launch-demo --port 8000
```

Terminal 2 (worker — offline or live Gateway + Logfire):

```bash
# Offline rehearsal:
uv run python examples/launch-demo/demo_board.py --offline

# Live recording with Gateway + Logfire:
PYDANTIC_AI_GATEWAY_API_KEY=... LOGFIRE_TOKEN=... \
  uv run --with logfire python examples/launch-demo/demo_board.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

---

## 90-Second Launch Video Screen-Recording Guide

### Pre-recording checklist

1. **Clean state** so the board starts empty:
   ```bash
   rm -f .launch-demo.db .launch-demo-board.db
   ```
2. **Display setup**: 1920×1080 (or 1440p scaled cleanly), browser at 110% zoom, terminal font 16–18pt, dark or light theme consistent across editor, browser, and Logfire.
3. **Three windows ready**:
   - **Editor** open to `examples/launch-demo/release_factory.py` (lines 78–195 visible).
   - **Browser tab 1**: Web Board at `http://127.0.0.1:8000` (started via Option B).
   - **Browser tab 2**: Logfire Live view filtered by `service_name = 'release-readiness-factory'` (when `LOGFIRE_TOKEN` is set).
4. **Live vs. offline**:
   - Use **live Gateway + Logfire** when built-in providers (or your custom route) are active in Pydantic AI Gateway.
   - Use **`--offline`** for guaranteed sub-second timing on the gate-rejection → automatic-rework beat (great for B-roll or rehearsal; Logfire still records the full real OTel span waterfall if `LOGFIRE_TOKEN` is set!).

---

### Shot list & voiceover cues

| Time | Window | What to do on screen | Voiceover beat |
|---|---|---|---|
| **0:00–0:15** | Editor (`release_factory.py`) | Show the 15-line `Factory(...)` assembly: `triage`, `Parallel("parallel_audit", (security_scan, perf_audit), gate=release_audit_gate)`, `release_plan` (`Checkpoint`), `publish`, and `Rework(station=parallel_audit, limit=2)`. | *"Agents are great at generating work — not at enforcing engineering policy. Pydantic AI Factory turns Pydantic AI agents into typed, durable production lines in plain Python."* |
| **0:15–0:30** | Editor (`release_audit_gate`) | Highlight `@gate` `release_audit_gate` (lines 80–110): plain Python checking `critical_findings`, `secrets_redacted`, `rollback_verified`, and `p99_regression_ms <= 25`. | *"Notice the rule: models produce structured evidence; deterministic Python decides the gate. No LLM grading its own homework."* |
| **0:30–0:55** | Browser (Web Board `localhost:8000`) | Click **New goal**, paste: `v2.4.0 — Real-time Billing & Webhook Replay: adds idempotent Stripe webhook replay, streaming usage metering, and a zero-downtime Postgres index migration.` Submit and watch the card move `Queued` → `Working` → `Waiting`. Open the card to show `parallel_audit` **attempt 1 failed the Python gate** (unredacted webhook secret) and **automatic `Rework` fixed and passed attempt 2**. | *"Submit a release goal. Security and performance audits run in parallel. Attempt 1 catches an unredacted webhook secret — our Python gate rejects it, Rework loops automatically with the exact reason, and attempt 2 passes."* |
| **0:55–1:15** | Browser (Web Board card) | Scroll to the **Human Checkpoint** (`Approve this release plan for production rollout?`). Inspect the rollout steps and rollback command. Click **Approve** (or optionally click **Changes** first to show the feedback loop, then **Approve**). Watch the card resume durably from SQLite and finish `publish` → **Passed**. | *"Before anything touches production, the factory pauses durably at a human checkpoint. One click resumes right where it left off — no re-running earlier stations — and emits a signed release verdict."* |
| **1:15–1:30** | Browser (Logfire tab) | Switch to Logfire and click the trace matching `factory.run.id`. Expand the waterfall: `factory` → `triage` → `parallel_audit` (attempt 1 failed, attempt 2 passed) → `release_plan` → `answer` → `publish`. End on `uv add pydantic-ai-factory` + Claude/Codex/Cursor plugin install command. | *"Every station, model call, gate verdict, and human approval streams straight into Logfire. Install `pydantic-ai-factory` — and add our Claude Code, Codex, or Cursor plugin to build your first factory in minutes."* |

---

### Terminal-only alternative cut (60 seconds)

If you want a pure terminal cut alongside or instead of the Web Board:

```bash
rm -f .launch-demo.db
LOGFIRE_TOKEN=... uv run --with logfire python examples/launch-demo/demo.py --offline
```

Press `c` at the checkpoint to demonstrate a live change request (`Hold canary at 10% for 15 minutes`), watch `release_plan` revise itself, then press `a` to approve and finish `publish`.
