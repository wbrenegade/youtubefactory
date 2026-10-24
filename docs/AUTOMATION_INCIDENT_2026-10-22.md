# Incident: live automation slot stuck in PRODUCTION_QUEUED (2026-10-22 → 2026-10-23)

Profile: Before You Replace It (ASSISTED, Mon/Wed/Fri 09:00 America/Los_Angeles, 24 h lead, buffer 0, STOP_ON_FAILURE,
HOLD_FOR_NEXT_SLOT). Slot: publish Fri 2026-10-23 09:00 PT (16:00Z), production due Thu 2026-10-22 16:00Z. Queue item I3
"Car clicks but won't start: what it means" (auto-discovered, curated list, score 0.85).

## Verified state before any change (read-only)
* Scheduler running, 1 thread, `last_tick` advancing every ~30 s; production runtime lock held, owner self.
* Heavy-job lock: no `queue/autopilot.lock`, no active UI job (`jobs.json` = {}), zero `scheduler_deferred` events.
* Profile enabled, not paused, mode ASSISTED; ready_buffer 0; missed-slot policy not reached (publish time in the future).
* Budget (the scheduler's own `evaluate_budget_limits`): lifetime $3.4194 / $5.00 → remaining $1.5806 ≥ reserve $0.25; daily
  $0.00 ≤ $1.00; weekly $0.6504 (at 16:00Z) ≤ $1.50; project $0.00 ≤ $0.75 per video → **budget permitted the job**.
* I3: `queued`, no project, never claimed; slot: PRODUCTION_QUEUED, attempt_count 0, updated 16:00:09Z.
* Event log: 1 `topic_discovered` at 16:00:09Z, then **1,482 identical `scheduler_error` events** (every tick to 04:30Z):
  `Scheduler tick error: 'Queue' object has no attribute 'get'`. Dashboard status meanwhile: WAITING.

## Root causes (two latent bugs on the same path, plus a visibility gap)
1. `AutomationEngine._advance_slot` called `q.get(q_id)` on the factory `Queue` (it only has `find()`; `get()` never existed —
   present since the Phase 13 validation backup). It ran BEFORE the `try` that marks the slot IN_PRODUCTION and increments
   `attempt_count`, so every tick crashed at the same line → attempt_count stayed 0, nothing claimed, nothing spent.
   The same call existed in the SKIP_FAILED failure path.
2. Hidden behind (1): production called `make()`, whose duplicate check compares the idea with the queue — which contains I3
   itself (similarity 1.0) → `ApprovalError`. Creator mode and the factory autopilot exclude the item's own queue entry; scheduled
   automation did not. (Surfaced on the first tick after fix 1: slot FAILED, attempt 1, profile paused by STOP_ON_FAILURE; no
   project created, no spend.)
3. The tick loop swallowed exceptions and the overview still reported WAITING.
No test drove a slot past topic selection with the real `Queue` and real `new_idea`.

## Fixes (code only; no manual edits of production state)
* `queue_item()` helper (no `get()`); missing assigned item → slot blocked with a clear reason (never a generic fallback topic).
* Project is created with `new_idea(..., exclude={"queue/<id>"})` and bound to the slot + queue item BEFORE the paid pipeline runs
  (same order as the factory autopilot); duplicates of any OTHER work are still refused.
* A failure before any project exists releases the claimed item back to `queued`; startup reconciliation releases items left
  `running` without a project and not held by an active slot (this recovered I3).
* Tick errors record exception type + code location; repeated errors show as `SCHEDULER ERROR` with the message.
* `make()` gained an `exclude` parameter. Regression tests: tests/test_phase18_live_slot.py (7). Automation/creator/pipeline
  suites (Phase 7, 9, 13, 14, 15) pass.

## Live actions (approved: "You restart it now")
1. 04:46Z restart of 8765 (same command as start_ui.ps1; logs + automation.db copy archived in backups/phase18_pre_*) → fix 1 live
   → slot started (attempt 1) → bug 2 → FAILED, profile paused (policy), no spend.
2. 04:50Z restart for fix 2 → startup reconciliation released I3 to `queued`. Profile remains paused (STOP_ON_FAILURE needs a human).
3. ~05:20Z stop → Pillow 13.0.0 into `.venv` → start (security upgrade; profile still paused, no job running). Afterwards: slot
   FAILED/attempt 1, profile paused, I3 queued, spend $3.4194 — unchanged.

## Outcome
C — slot correctly blocked for a documented reason. Friday 09:00 PT will not be produced automatically. Spend delta: $0.00.
After the owner clicks **Resume**, the next slot (publish Mon 2026-10-26 09:00 PT; production Sun 2026-10-25 09:00 PT) selects the
oldest queued topic — I3 — under the existing ASSISTED gates (stops for script review; never auto-publishes).
