"""Magentic dual-ledger persistence for the adaptive manager topology (Wave 28.9).

The ``magentic`` topology keeps two explicit, human-readable ledgers under
``missions/<scope_id>/coordinator/``:

* ``task_ledger.json`` — the stable problem model: known *facts*, explicit
  *assumptions*, and the current step *plan* (versioned; every replan archives the
  previous plan with its reason).
* ``progress_ledger.json`` — the round-by-round progress model: which specialist
  ran, whether the round made verified progress, the stall counter, the next
  specialist, and the replan count.

Both ledgers are plain JSON, written atomically (temp file + ``os.replace``), and
all helpers are deterministic and never raise on malformed or missing files.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from typing import Any, Iterable

SCHEMA_VERSION = 1
DEFAULT_STALL_ROUNDS = 2
_SCOPE_RE = re.compile(r"[^a-zA-Z0-9._-]+")


# ── small helpers ─────────────────────────────────────────────────────────────
def _now() -> float:
    return time.time()


def sanitize_scope_id(scope_id: Any) -> str:
    """Make ``scope_id`` safe as a single directory segment (no traversal)."""
    raw = str(scope_id or "").strip()
    raw = raw.replace("..", "-")
    cleaned = _SCOPE_RE.sub("-", raw).strip("-._")
    return (cleaned or "scope")[:64]


def coordinator_dir(root: str, scope_id: str) -> str:
    """Return ``<root>/missions/<scope_id>/coordinator`` (not created)."""
    return os.path.join(os.path.abspath(str(root)), "missions", sanitize_scope_id(scope_id), "coordinator")


def task_ledger_path(root: str, scope_id: str) -> str:
    return os.path.join(coordinator_dir(root, scope_id), "task_ledger.json")


def progress_ledger_path(root: str, scope_id: str) -> str:
    return os.path.join(coordinator_dir(root, scope_id), "progress_ledger.json")


def _atomic_write_json(path: str, payload: dict[str, Any]) -> str:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".ledger-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True, default=str)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return path


def _read_json(path: str) -> dict[str, Any] | None:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [v for v in value if v is not None]
    return [value]


def _as_text(value: Any) -> str:
    return str(value or "").strip()


# ── ledger constructors ───────────────────────────────────────────────────────
def new_task_ledger(
    goal: str = "",
    *,
    facts: Iterable[Any] | None = None,
    assumptions: Iterable[Any] | None = None,
    plan: Any = None,
) -> dict[str, Any]:
    """Create a fresh Task Ledger dict."""
    return {
        "schema_version": SCHEMA_VERSION,
        "goal": _as_text(goal),
        "facts": [str(f) for f in _as_list(list(facts) if facts is not None else [])],
        "assumptions": [str(a) for a in _as_list(list(assumptions) if assumptions is not None else [])],
        "plan": list(plan) if isinstance(plan, (list, tuple)) else ([plan] if plan else []),
        "plan_version": 1,
        "replans": [],
        "created_ts": _now(),
        "updated_ts": _now(),
    }


def new_progress_ledger(
    *,
    stall_rounds: int = DEFAULT_STALL_ROUNDS,
    next_specialist: str = "",
) -> dict[str, Any]:
    """Create a fresh Progress Ledger dict."""
    try:
        limit = max(0, int(stall_rounds))
    except Exception:
        limit = DEFAULT_STALL_ROUNDS
    return {
        "schema_version": SCHEMA_VERSION,
        "round": 0,
        "stall_rounds": limit,
        "stall_count": 0,
        "rounds_since_progress": 0,
        "stalled": False,
        "replans": 0,
        "next_specialist": _as_text(next_specialist),
        "stall_reset_round": 0,
        "rounds": [],
        "created_ts": _now(),
        "updated_ts": _now(),
    }


# ── pure progress / stall helpers ─────────────────────────────────────────────
def detect_stall(
    rounds: Iterable[dict[str, Any]] | dict[str, Any],
    stall_rounds: int | None = None,
) -> dict[str, Any]:
    """Count trailing rounds with no verified progress.

    ``rounds`` may be a progress ledger or its ``rounds`` list. A round counts as
    progress when ``progress`` is truthy, ``verified`` is truthy, or it added new
    facts. Returns ``{"stall_count", "stall_rounds", "stalled", "rounds_since_progress"}``.
    """
    if isinstance(rounds, dict):
        if stall_rounds is None:
            stall_rounds = rounds.get("stall_rounds", DEFAULT_STALL_ROUNDS)
        entries = rounds.get("rounds") or []
    else:
        entries = list(rounds or [])
    try:
        limit = max(0, int(stall_rounds if stall_rounds is not None else DEFAULT_STALL_ROUNDS))
    except Exception:
        limit = DEFAULT_STALL_ROUNDS
    trailing = 0
    last_progress_round = 0
    for idx, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        made = bool(entry.get("progress")) or bool(entry.get("verified")) or bool(entry.get("new_facts"))
        if made:
            trailing = 0
            last_progress_round = idx
        else:
            trailing += 1
    return {
        "stall_count": trailing,
        "stall_rounds": limit,
        "stalled": bool(limit > 0 and trailing >= limit),
        "rounds_since_progress": trailing,
        "last_progress_round": last_progress_round,
    }


def _stall_state(progress: dict[str, Any]) -> dict[str, Any]:
    """Stall state computed only from rounds since the last replan."""
    rounds = progress.get("rounds") or []
    try:
        reset = max(0, int(progress.get("stall_reset_round") or 0))
    except Exception:
        reset = 0
    state = detect_stall(rounds[reset:], progress.get("stall_rounds", DEFAULT_STALL_ROUNDS))
    state["last_progress_round"] = state.get("last_progress_round", 0) + (reset if reset <= len(rounds) else 0)
    return state


# ── persistence ───────────────────────────────────────────────────────────────
def load_task_ledger(
    root: str,
    scope_id: str,
    *,
    goal: str = "",
    create: bool = True,
) -> dict[str, Any] | None:
    data = _read_json(task_ledger_path(root, scope_id))
    if data is None:
        return new_task_ledger(goal) if create else None
    base = new_task_ledger(goal)
    base.update(data)
    base["facts"] = [str(f) for f in _as_list(base.get("facts"))]
    base["assumptions"] = [str(a) for a in _as_list(base.get("assumptions"))]
    plan = base.get("plan")
    base["plan"] = list(plan) if isinstance(plan, (list, tuple)) else ([plan] if plan else [])
    try:
        base["plan_version"] = int(base.get("plan_version") or 1)
    except Exception:
        base["plan_version"] = 1
    if not isinstance(base.get("replans"), list):
        base["replans"] = []
    return base


def save_task_ledger(root: str, scope_id: str, ledger: dict[str, Any]) -> str:
    ledger["updated_ts"] = _now()
    ledger.setdefault("schema_version", SCHEMA_VERSION)
    return _atomic_write_json(task_ledger_path(root, scope_id), ledger)


def load_progress_ledger(
    root: str,
    scope_id: str,
    *,
    stall_rounds: int = DEFAULT_STALL_ROUNDS,
    create: bool = True,
) -> dict[str, Any] | None:
    data = _read_json(progress_ledger_path(root, scope_id))
    if data is None:
        return new_progress_ledger(stall_rounds=stall_rounds) if create else None
    base = new_progress_ledger(stall_rounds=stall_rounds)
    base.update(data)
    if not isinstance(base.get("rounds"), list):
        base["rounds"] = []
    try:
        base["round"] = int(base.get("round") or 0)
    except Exception:
        base["round"] = len(base["rounds"])
    if "stall_rounds" not in data:
        base["stall_rounds"] = int(stall_rounds)
    state = _stall_state(base)
    base["stall_count"] = state["stall_count"]
    base["stalled"] = state["stalled"]
    base["rounds_since_progress"] = state["rounds_since_progress"]
    return base


def save_progress_ledger(root: str, scope_id: str, ledger: dict[str, Any]) -> str:
    ledger["updated_ts"] = _now()
    ledger.setdefault("schema_version", SCHEMA_VERSION)
    return _atomic_write_json(progress_ledger_path(root, scope_id), ledger)


# ── stateful ledger manager ───────────────────────────────────────────────────
class MagenticLedger:
    """In-memory Task + Progress ledgers with optional autosave to disk."""

    def __init__(
        self,
        root: str,
        scope_id: str,
        goal: str = "",
        *,
        stall_rounds: int = DEFAULT_STALL_ROUNDS,
        autosave: bool = True,
    ) -> None:
        self.root = os.path.abspath(str(root))
        self.scope_id = sanitize_scope_id(scope_id)
        self.autosave = bool(autosave)
        try:
            self.stall_rounds = max(0, int(stall_rounds))
        except Exception:
            self.stall_rounds = DEFAULT_STALL_ROUNDS
        self.task: dict[str, Any] = load_task_ledger(self.root, self.scope_id, goal=goal) or new_task_ledger(goal)
        if goal and not self.task.get("goal"):
            self.task["goal"] = str(goal)
        self.progress: dict[str, Any] = load_progress_ledger(
            self.root, self.scope_id, stall_rounds=self.stall_rounds
        ) or new_progress_ledger(stall_rounds=self.stall_rounds)
        if not self.progress.get("rounds"):
            self.progress["stall_rounds"] = self.stall_rounds

    # paths -----------------------------------------------------------------
    @property
    def directory(self) -> str:
        return coordinator_dir(self.root, self.scope_id)

    @property
    def task_path(self) -> str:
        return task_ledger_path(self.root, self.scope_id)

    @property
    def progress_path(self) -> str:
        return progress_ledger_path(self.root, self.scope_id)

    # task ledger -----------------------------------------------------------
    def update_task(
        self,
        *,
        goal: str | None = None,
        facts: Iterable[Any] | None = None,
        assumptions: Iterable[Any] | None = None,
        add_facts: Iterable[Any] | None = None,
        add_assumptions: Iterable[Any] | None = None,
        plan: Any = None,
        replace: bool = False,
    ) -> dict[str, Any]:
        """Update the Task Ledger. Lists append (deduped) unless ``replace=True``."""
        if goal is not None:
            self.task["goal"] = _as_text(goal)
        if facts is not None:
            items = [str(f) for f in _as_list(list(facts))]
            self.task["facts"] = _dedupe(items) if replace else _dedupe([*self.task["facts"], *items])
        if assumptions is not None:
            items = [str(a) for a in _as_list(list(assumptions))]
            self.task["assumptions"] = _dedupe(items) if replace else _dedupe([*self.task["assumptions"], *items])
        if add_facts:
            self.task["facts"] = _dedupe([*self.task["facts"], *[str(f) for f in _as_list(list(add_facts))]])
        if add_assumptions:
            self.task["assumptions"] = _dedupe(
                [*self.task["assumptions"], *[str(a) for a in _as_list(list(add_assumptions))]]
            )
        if plan is not None:
            self.task["plan"] = list(plan) if isinstance(plan, (list, tuple)) else ([plan] if plan else [])
        self.task["updated_ts"] = _now()
        if self.autosave:
            save_task_ledger(self.root, self.scope_id, self.task)
        return self.task

    # progress ledger -------------------------------------------------------
    def record_round(
        self,
        *,
        specialist: str = "",
        outcome: str = "",
        progress: bool = False,
        verified: bool = False,
        facts: Iterable[Any] | None = None,
        assumptions: Iterable[Any] | None = None,
        next_specialist: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """Append one round and recompute the stall check.

        A round counts as progress if ``progress`` or ``verified`` is true, or if it
        contributed at least one new fact to the Task Ledger. Returns the updated
        Progress Ledger snapshot (with ``stalled`` / ``replan_required``).
        """
        new_facts: list[str] = []
        if facts:
            for fact in _as_list(list(facts)):
                text = str(fact)
                if text and text not in self.task["facts"]:
                    self.task["facts"].append(text)
                    new_facts.append(text)
        if assumptions:
            for item in _as_list(list(assumptions)):
                text = str(item)
                if text and text not in self.task["assumptions"]:
                    self.task["assumptions"].append(text)
        made_progress = bool(progress) or bool(verified) or bool(new_facts)
        round_no = int(self.progress.get("round") or len(self.progress["rounds"])) + 1
        entry: dict[str, Any] = {
            "round": round_no,
            "specialist": _as_text(specialist),
            "outcome": _as_text(outcome),
            "progress": made_progress,
            "verified": bool(verified),
            "new_facts": new_facts,
            "next_specialist": _as_text(next_specialist),
            "note": _as_text(note),
            "ts": _now(),
        }
        self.progress["rounds"].append(entry)
        self.progress["round"] = round_no
        self.progress["next_specialist"] = _as_text(next_specialist)
        self.progress["stall_rounds"] = self.stall_rounds
        state = _stall_state(self.progress)
        self.progress["stall_count"] = state["stall_count"]
        self.progress["rounds_since_progress"] = state["rounds_since_progress"]
        self.progress["stalled"] = state["stalled"]
        self.progress["replan_required"] = bool(state["stalled"])
        self.progress["updated_ts"] = _now()
        self.task["updated_ts"] = _now()
        if self.autosave:
            save_progress_ledger(self.root, self.scope_id, self.progress)
            save_task_ledger(self.root, self.scope_id, self.task)
        return self.progress

    def stall_check(self) -> dict[str, Any]:
        state = _stall_state(self.progress)
        state["replan_required"] = bool(state["stalled"])
        state["next_specialist"] = str(self.progress.get("next_specialist") or "")
        state["round"] = int(self.progress.get("round") or 0)
        state["replans"] = int(self.progress.get("replans") or 0)
        return state

    @property
    def stalled(self) -> bool:
        return bool(self.stall_check().get("stalled"))

    @property
    def next_specialist(self) -> str:
        return str(self.progress.get("next_specialist") or "")

    def replan(
        self,
        plan: Any,
        *,
        reason: str = "stall",
        facts: Iterable[Any] | None = None,
        assumptions: Iterable[Any] | None = None,
        next_specialist: str = "",
    ) -> dict[str, Any]:
        """Replace the plan, bump ``plan_version``, archive the old plan, reset stall state."""
        previous = list(self.task.get("plan") or [])
        self.task["plan"] = list(plan) if isinstance(plan, (list, tuple)) else ([plan] if plan else [])
        self.task["plan_version"] = int(self.task.get("plan_version") or 1) + 1
        self.task.setdefault("replans", []).append(
            {
                "version": self.task["plan_version"],
                "reason": _as_text(reason) or "stall",
                "ts": _now(),
                "previous_plan": previous,
            }
        )
        if facts:
            self.update_task(add_facts=facts)
        if assumptions:
            self.update_task(add_assumptions=assumptions)
        self.progress["replans"] = int(self.progress.get("replans") or 0) + 1
        self.progress["stall_reset_round"] = len(self.progress.get("rounds") or [])
        self.progress["stall_count"] = 0
        self.progress["rounds_since_progress"] = 0
        self.progress["stalled"] = False
        self.progress["replan_required"] = False
        self.progress["next_specialist"] = _as_text(next_specialist)
        self.progress["last_replan_reason"] = _as_text(reason) or "stall"
        self.task["updated_ts"] = _now()
        self.progress["updated_ts"] = _now()
        if self.autosave:
            save_task_ledger(self.root, self.scope_id, self.task)
            save_progress_ledger(self.root, self.scope_id, self.progress)
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serialisable copy of both ledgers plus the stall check."""
        return {
            "scope_id": self.scope_id,
            "directory": self.directory,
            "task": json.loads(json.dumps(self.task, default=str)),
            "progress": json.loads(json.dumps(self.progress, default=str)),
            "stall": self.stall_check(),
        }

    def save(self) -> None:
        save_task_ledger(self.root, self.scope_id, self.task)
        save_progress_ledger(self.root, self.scope_id, self.progress)


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


__all__ = [
    "SCHEMA_VERSION",
    "DEFAULT_STALL_ROUNDS",
    "MagenticLedger",
    "sanitize_scope_id",
    "coordinator_dir",
    "task_ledger_path",
    "progress_ledger_path",
    "new_task_ledger",
    "new_progress_ledger",
    "detect_stall",
    "load_task_ledger",
    "save_task_ledger",
    "load_progress_ledger",
    "save_progress_ledger",
]
