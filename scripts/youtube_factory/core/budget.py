"""Per-project budgets (projects/<slug>/budget.json) layered under the existing lifetime ledger (YTF_MAX_SPEND_USD).

Each paid stage gets a cap = min(stage allocation left, project total left). The paid clients still check the
lifetime ledger and their own run cap before every request, so no stage can exceed any of the three limits.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

STAGES = ("research", "script")
DEFAULT_SPLIT = {"research": 0.4, "script": 0.6}


class ProjectBudgetExceeded(RuntimeError):
    pass


def set_budget(project: Any, total: float, research: float | None = None, script: float | None = None) -> dict[str, Any]:
    if total <= 0:
        raise ValueError("budget must be > 0")
    research = DEFAULT_SPLIT["research"] * total if research is None else research
    script = DEFAULT_SPLIT["script"] * total if script is None else script
    if research + script > total + 1e-9:
        raise ValueError(f"research ({research:.2f}) + script ({script:.2f}) budgets exceed the project budget ({total:.2f})")
    old = project.read("budget.json", {}) or {}
    data = {"total": round(total, 4), "allocations": {"research": round(research, 4), "script": round(script, 4)},
            "spent": old.get("spent", {s: 0.0 for s in STAGES}), "log": old.get("log", []),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    project.write("budget.json", data)
    return data


def load(project: Any) -> dict[str, Any] | None:
    return project.read("budget.json", None)


def stage_cap(project: Any, stage: str) -> float:
    b = load(project)
    if b is None:
        raise ProjectBudgetExceeded("No project budget set. Pass --budget <USD> with --allow-paid.")
    spent_total = sum(b["spent"].values())
    left = min(b["allocations"][stage] - b["spent"].get(stage, 0.0), b["total"] - spent_total)
    return round(max(0.0, left), 6)


def require(project: Any, stage: str, minimum: float = 0.005) -> float:
    cap = stage_cap(project, stage)
    if cap < minimum:
        raise ProjectBudgetExceeded(f"{stage} budget exhausted (${cap:.4f} left). Raise it with --budget/--{stage}-budget; it is never raised automatically.")
    return cap


def record(project: Any, stage: str, usd: float, note: str = "") -> dict[str, Any]:
    b = load(project) or {"total": 0.0, "allocations": {s: 0.0 for s in STAGES}, "spent": {s: 0.0 for s in STAGES}, "log": []}
    b["spent"][stage] = round(b["spent"].get(stage, 0.0) + float(usd), 6)
    b.setdefault("log", []).append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "stage": stage, "usd": round(float(usd), 6), "note": note})
    project.write("budget.json", b)
    return b
