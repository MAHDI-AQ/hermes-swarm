"""Wave 28.13 — metacognitive self-healing core (recruitment, pivot, sketches, apprentice).

Pure core helpers (wiring into ``_runner/outer_loop.py``, ``_bus/autonomic.py`` and the
command/desktop surfaces lands in a later wave segment):

* **Mid-flight specialist recruitment** — :func:`recruit_specialist`,
  :func:`make_specialist_role`, :class:`SpecialistRecruiter`. Recruits one bounded
  specialist role for an emerging need, dedupes against the team roster and caps the
  number of mid-flight recruits per scope.
* **Fresh-mind respawn + Orthogonal Pivot** — :class:`PivotPolicy`,
  :func:`fresh_mind_respawn`, :func:`enforce_orthogonal_pivot`. A strategy that has failed
  twice (``failure_limit``) is forbidden; any replacement must be orthogonal (token /
  sequence similarity below ``similarity_threshold``) to the failed strategies.
* **12s non-blocking "3-Vibe Sketch (A/B/C)"** — :func:`is_open_creative_task`,
  :func:`build_three_vibe_sketch`, :func:`start_three_vibe_sketch`,
  :func:`settle_three_vibe_sketch`. Creative tasks get three vibe directions; the helper
  never blocks longer than 12 seconds and settles itself on timeout with vibe A.
* **Silent Apprentice preference pills** — :class:`PreferenceApprentice`,
  :func:`run_apprentice_cycle`, :func:`preference_pills_from_signals`,
  :func:`build_fork_request`, :func:`maybe_fork_session`. Observes ``review_signals``
  (edits / corrections / explicit preferences / repeated rejections), proposes preference
  pills, writes accepted pills to ``$HERMES_HOME/swarm/taste.md``, and requests a
  ``ctx.fork_session`` probe when two preferences conflict.
* **Dead-source / paywall rerouting** — :func:`classify_source_failure`,
  :func:`reroute_source`.

Every public function returns plain JSON-able dicts/lists and never raises on bad input.
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:
    from . import wiki as _wiki
    from ._common import read_text_safe, sha12
except ImportError:  # pragma: no cover - flat fallback
    import wiki as _wiki  # type: ignore
    from _common import read_text_safe, sha12  # type: ignore

FAILURE_LIMIT = 2
ORTHOGONAL_THRESHOLD = 0.6
SKETCH_DEADLINE_S = 12.0
SKETCH_LABEL = "3-Vibe Sketch (A/B/C)"
MAX_RECRUITS_DEFAULT = 3

_STATE_LOCKS: dict[str, threading.RLock] = {}
_STATE_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _STATE_LOCKS_GUARD:
        lock = _STATE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STATE_LOCKS[key] = lock
        return lock


def _atomic_write_text(path: Path, text: str) -> bool:
    target = Path(path)
    tmp: Path | None = None
    with _lock_for(target):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.parent / f".{target.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
            with open(tmp, "wb") as fh:
                fh.write(str(text).encode("utf-8", errors="replace"))
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp, target)
            return True
        except OSError:
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            return False


def _write_json(path: Path | None, data: Any) -> bool:
    if path is None:
        return False
    try:
        body = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    except (TypeError, ValueError):
        return False
    return _atomic_write_text(Path(path), body)


def _read_json(path: Path | None, default: Any) -> Any:
    if path is None:
        return copy.deepcopy(default)
    raw = read_text_safe(Path(path))
    if not raw.strip():
        return copy.deepcopy(default)
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return copy.deepcopy(default)
    return data if isinstance(data, type(default)) else copy.deepcopy(default)


def _state_path(swarm_dir: Any, filename: str) -> Path | None:
    if swarm_dir is None or not str(swarm_dir).strip():
        return None
    try:
        base = _wiki.normalize_swarm_dir(str(swarm_dir))
    except Exception:
        base = Path(str(swarm_dir)).expanduser()
    return base / "brain" / filename


# ── shared text helpers ───────────────────────────────────────────────────────
def _tokens(text: Any) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", str(text or "").lower()) if len(t) > 1]


_SHARED_STOP: frozenset[str] = frozenset(
    {
        "the", "a", "an", "and", "or", "for", "to", "of", "in", "on", "at", "with", "by", "as",
        "please", "we", "should", "it", "this", "that", "is", "are", "be", "from", "do", "not",
        "dont", "don't", "specialist", "expert", "need", "needs", "help", "someone", "who", "can",
    }
)


def _slug_key(text: Any, *, max_words: int = 4, stop: frozenset[str] = _SHARED_STOP) -> str:
    toks = [t for t in _tokens(text) if t not in stop] or _tokens(text) or ["x"]
    return "-".join(toks[:max_words])


def _title_label(text: Any) -> str:
    s = " ".join(str(text or "").split()).strip().rstrip(".!?")
    if not s:
        return ""
    return s[:1].upper() + s[1:]


# ── mid-flight specialist recruitment ─────────────────────────────────────────
def recruited_roles_path(swarm_dir: Any) -> Path | None:
    return _state_path(swarm_dir, "recruited_roles.json")


def make_specialist_role(need: Any, *, scope_id: str = "", reason: str = "") -> dict[str, Any]:
    """Deterministically build a specialist role record for a mid-flight *need*."""
    need_s = " ".join(str(need or "").split())
    kept = [t for t in _tokens(need_s) if t not in _SHARED_STOP] or _tokens(need_s) or ["general"]
    slug_base = "-".join(kept[:3])
    slug = f"specialist-{slug_base}"
    display = " ".join(w.capitalize() for w in kept[:4]) + " Specialist"
    return {
        "role": slug,
        "slug": slug,
        "name": display,
        "display_name": display,
        "specialty": need_s,
        "scope_id": str(scope_id or ""),
        "reason": str(reason or ""),
        "kind": "mid_flight_specialist",
        "brief": (
            f"You are {display}, recruited mid-flight for: {need_s}. "
            "Own this specialty end to end, return concrete evidence, and stay inside this scope."
        ),
    }


def _role_text(role: Any) -> str:
    if isinstance(role, Mapping):
        parts = [
            role.get("role"),
            role.get("slug"),
            role.get("name"),
            role.get("display_name"),
            role.get("specialty"),
        ]
        return " ".join(str(p) for p in parts if p)
    return str(role or "")


def _role_slug_of(role: Any) -> str:
    if isinstance(role, Mapping):
        raw = role.get("slug") or role.get("role") or role.get("name") or ""
    else:
        raw = role or ""
    return str(raw).strip().lower()


def _find_matching_role(need: str, slug: str, roles: Iterable[Any]) -> dict[str, Any] | None:
    need_toks = {t for t in _tokens(need) if t not in _SHARED_STOP} or set(_tokens(need))
    for role in roles:
        role_toks = {t for t in _tokens(_role_text(role)) if t not in _SHARED_STOP}
        r_slug = _role_slug_of(role)
        if r_slug and (r_slug == slug or slug in r_slug or r_slug in slug):
            return copy.deepcopy(role) if isinstance(role, Mapping) else {"role": r_slug}
        if need_toks and role_toks:
            overlap = len(need_toks & role_toks) / float(max(1, len(need_toks)))
            if overlap >= 0.6:
                return copy.deepcopy(role) if isinstance(role, Mapping) else {"role": r_slug or str(role)}
    return None


class SpecialistRecruiter:
    """Tracks mid-flight specialist recruits for one scope (optional JSON persistence)."""

    def __init__(
        self,
        *,
        max_recruits: int = MAX_RECRUITS_DEFAULT,
        state_path: str | os.PathLike[str] | None = None,
    ) -> None:
        try:
            self.max_recruits = max(0, int(max_recruits))
        except (TypeError, ValueError):
            self.max_recruits = MAX_RECRUITS_DEFAULT
        self.state_path = Path(state_path) if state_path is not None else None
        data = _read_json(self.state_path, {"version": 1, "recruited": []})
        recruited = data.get("recruited")
        self._recruited: list[dict[str, Any]] = [r for r in recruited if isinstance(r, dict)] if isinstance(recruited, list) else []

    def recruited(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._recruited)

    def snapshot(self) -> dict[str, Any]:
        return {
            "ok": True,
            "max_recruits": self.max_recruits,
            "recruited": copy.deepcopy(self._recruited),
            "count": len(self._recruited),
        }

    def _save(self) -> None:
        _write_json(self.state_path, {"version": 1, "recruited": self._recruited})

    def consider(
        self,
        need: Any,
        *,
        reason: str = "",
        scope_id: str = "",
        existing_roles: Iterable[Any] = (),
        now: float | None = None,
    ) -> dict[str, Any]:
        need_s = " ".join(str(need or "").split())
        if not need_s:
            return {"ok": False, "error": "specialist need required"}
        role = make_specialist_role(need_s, scope_id=scope_id, reason=reason)
        known: list[Any] = [*self._recruited, *list(existing_roles or ())]
        matched = _find_matching_role(need_s, role["slug"], known)
        if matched is not None:
            return {
                "ok": True,
                "recruited": False,
                "reason": "already_on_team",
                "matched": matched,
                "role": None,
                "need": need_s,
                "recruited_roles": len(self._recruited),
                "max_recruits": self.max_recruits,
            }
        if len(self._recruited) >= self.max_recruits:
            return {
                "ok": True,
                "recruited": False,
                "reason": "recruit_cap",
                "matched": None,
                "role": None,
                "need": need_s,
                "recruited_roles": len(self._recruited),
                "max_recruits": self.max_recruits,
            }
        record = dict(role)
        record["recruited_at"] = float(now if now is not None else time.time())
        self._recruited.append(record)
        self._save()
        spawn_request = {
            "kind": "mid_flight_specialist",
            "role": record["role"],
            "slug": record["slug"],
            "scope_id": str(scope_id or ""),
            "specialty": record["specialty"],
            "brief": record["brief"],
            "fresh": True,
        }
        return {
            "ok": True,
            "recruited": True,
            "reason": "recruited",
            "matched": None,
            "role": copy.deepcopy(record),
            "spawn_request": spawn_request,
            "need": need_s,
            "recruited_roles": len(self._recruited),
            "max_recruits": self.max_recruits,
        }


def recruit_specialist(
    need: Any,
    *,
    scope_id: str = "",
    reason: str = "",
    existing_roles: Iterable[Any] = (),
    max_recruits: int = MAX_RECRUITS_DEFAULT,
    state_path: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """One-call mid-flight recruitment helper (persists under ``swarm_dir/brain`` when given)."""
    path = Path(state_path) if state_path is not None else recruited_roles_path(swarm_dir)
    recruiter = SpecialistRecruiter(max_recruits=max_recruits, state_path=path)
    return recruiter.consider(need, reason=reason, scope_id=scope_id, existing_roles=existing_roles, now=now)


# ── fresh-mind respawn + Orthogonal Pivot ─────────────────────────────────────
_STRATEGY_STOP: frozenset[str] = frozenset(
    {
        "the", "a", "an", "and", "or", "to", "of", "in", "on", "at", "for", "with", "by", "then",
        "please", "we", "should", "it", "this", "that", "is", "are", "be", "as",
    }
)


def _strategy_text(strategy: Any) -> str:
    if isinstance(strategy, Mapping):
        for key in ("text", "strategy", "approach", "name", "id"):
            val = strategy.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
        return ""
    return str(strategy or "").strip()


def normalize_strategy(strategy: Any) -> str:
    """Lowercase, numbers -> ``#``, punctuation collapsed (near-duplicate friendly)."""
    raw = _strategy_text(strategy).lower()
    if not raw:
        return ""
    raw = re.sub(r"[0-9]+", "#", raw)
    raw = re.sub(r"[^a-z#\s_\-/]+", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw


def strategy_tokens(strategy: Any) -> frozenset[str]:
    norm = normalize_strategy(strategy)
    toks = [t for t in re.split(r"[\s_\-/]+", norm) if t and t not in _STRATEGY_STOP]
    return frozenset(toks)


def strategy_similarity(a: Any, b: Any) -> float:
    """Similarity in ``[0, 1]``: 0.7 token Jaccard + 0.3 sequence ratio."""
    na, nb = normalize_strategy(a), normalize_strategy(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = strategy_tokens(a), strategy_tokens(b)
    union = ta | tb
    jaccard = (len(ta & tb) / float(len(union))) if union else 0.0
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    return round(0.7 * jaccard + 0.3 * ratio, 4)


def strategies_are_orthogonal(a: Any, b: Any, *, threshold: float = ORTHOGONAL_THRESHOLD) -> bool:
    return strategy_similarity(a, b) < float(threshold)


def _blocked_entries(failed: Iterable[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in failed or ():
        if isinstance(item, Mapping):
            text = _strategy_text(item.get("strategy") or item.get("text") or item)
            try:
                count = int(item.get("failures") or item.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            note = str(item.get("note") or "")
        else:
            text = _strategy_text(item)
            count = 0
            note = ""
        if text:
            out.append({"strategy": text, "failures": count, "note": note})
    return out


def _match_failed(strategy: Any, failed_entries: Sequence[Mapping[str, Any]], threshold: float) -> dict[str, Any] | None:
    norm = normalize_strategy(strategy)
    if not norm:
        return None
    best: dict[str, Any] | None = None
    for entry in failed_entries:
        other = str(entry.get("strategy") or "")
        other_norm = normalize_strategy(other)
        if not other_norm:
            continue
        sim = strategy_similarity(strategy, other)
        if other_norm == norm:
            return {"matched": other, "similarity": 1.0, "kind": "repeat", "entry": entry}
        if sim >= threshold and (best is None or sim > float(best.get("similarity") or 0.0)):
            best = {"matched": other, "similarity": round(sim, 3), "kind": "near_duplicate", "entry": entry}
    return best


def fresh_mind_respawn(
    task_key: Any,
    *,
    goal: str = "",
    notes: str = "",
    failed: Iterable[Any] = (),
    failed_attempts: Iterable[Any] = (),
    keep: Iterable[Any] = (),
    reason: str = "twice_failed",
    now: float | None = None,
) -> dict[str, Any]:
    """Build a fresh-context respawn packet that forbids repeating failed strategies."""
    key = str(task_key or "").strip() or "task"
    forbidden = _blocked_entries(failed)
    attempts = _blocked_entries(failed_attempts)
    forbidden_norms = {normalize_strategy(f["strategy"]) for f in forbidden}
    extra_attempts: list[dict[str, Any]] = []
    for att in attempts:
        norm = normalize_strategy(att["strategy"])
        if norm not in forbidden_norms and all(norm != normalize_strategy(x["strategy"]) for x in extra_attempts):
            extra_attempts.append(att)
    keep_list = [str(k) for k in (keep or ()) if str(k).strip()]
    goal_s = " ".join(str(goal or "").split()) or key
    notes_s = " ".join(str(notes or "").split())
    lines = [
        f"Fresh-mind respawn for task: {key}",
        f"Goal: {goal_s}",
        "Context: this is a clean session — the prior transcript is intentionally discarded.",
    ]
    if notes_s:
        lines.append(f"Carry-over notes: {notes_s}")
    if keep_list:
        lines.append("Carry-over facts:")
        lines.extend(f"  - {item}" for item in keep_list)
    if forbidden:
        lines.append("Ruled-out strategies (do NOT repeat; failed at least twice):")
        for item in forbidden:
            count_s = f" ({item['failures']}x)" if item.get("failures") else ""
            note_s = f" — {item['note']}" if item.get("note") else ""
            lines.append(f"  - {item['strategy']}{count_s}{note_s}")
        lines.append(
            "Choose an ORTHOGONAL approach: a different mechanism from every ruled-out strategy above."
        )
    else:
        lines.append("No strategy is forbidden yet; still avoid repeating known dead ends.")
    if extra_attempts:
        lines.append("Earlier failed attempts (also do NOT repeat):")
        for item in extra_attempts:
            count_s = f" ({item['failures']}x)" if item.get("failures") else ""
            note_s = f" — {item['note']}" if item.get("note") else ""
            lines.append(f"  - {item['strategy']}{count_s}{note_s}")
    brief = "\n".join(lines) + "\n"
    return {
        "ok": True,
        "kind": "fresh_mind_respawn",
        "task_key": key,
        "reason": str(reason or "twice_failed"),
        "fresh_mind": True,
        "fresh_context": True,
        "drop_transcript": True,
        "forbidden_strategies": [item["strategy"] for item in forbidden],
        "forbidden": copy.deepcopy(forbidden),
        "carry_over": {"goal": goal_s, "notes": notes_s, "facts": keep_list},
        "brief": brief,
        "instructions": (
            "You are a fresh mind. Read the brief, use the carry-over facts, and try an orthogonal "
            "approach — never repeat any forbidden strategy."
        ),
        "generated_at": float(now if now is not None else time.time()),
    }


def enforce_orthogonal_pivot(
    task_key: Any,
    candidates: Iterable[Any],
    *,
    failed: Iterable[Any],
    failure_limit: int = FAILURE_LIMIT,
    threshold: float = ORTHOGONAL_THRESHOLD,
) -> dict[str, Any]:
    """Stateless Orthogonal Pivot check: pick the first candidate orthogonal to failed strategies."""
    key = str(task_key or "").strip() or "task"
    del failure_limit  # failed entries are already treated as blocked by the caller
    blocked_entries = _blocked_entries(failed)
    allowed: list[Any] = []
    blocked: list[dict[str, Any]] = []
    for cand in candidates or ():
        match = _match_failed(cand, blocked_entries, float(threshold))
        if match is None:
            allowed.append(cand)
            continue
        reason = "twice_failed_strategy" if match["kind"] == "repeat" else "non_orthogonal_to_failed_strategy"
        blocked.append(
            {
                "candidate": cand,
                "strategy": _strategy_text(cand),
                "reason": reason,
                "matched": match["matched"],
                "similarity": match["similarity"],
            }
        )
    if allowed:
        return {
            "ok": True,
            "task_key": key,
            "allowed": allowed,
            "blocked": blocked,
            "candidate": allowed[0],
            "reason": "orthogonal",
            "pivot_required": bool(blocked_entries),
        }
    return {
        "ok": False,
        "task_key": key,
        "allowed": [],
        "blocked": blocked,
        "candidate": None,
        "reason": "no_orthogonal_candidate" if blocked_entries else "no_candidates",
        "pivot_required": bool(blocked_entries),
    }


class PivotPolicy:
    """Persistent per-task strategy ledger enforcing the twice-failed Orthogonal Pivot rule."""

    def __init__(
        self,
        *,
        failure_limit: int = FAILURE_LIMIT,
        similarity_threshold: float = ORTHOGONAL_THRESHOLD,
        state_path: str | os.PathLike[str] | None = None,
    ) -> None:
        try:
            self.failure_limit = max(1, int(failure_limit))
        except (TypeError, ValueError):
            self.failure_limit = FAILURE_LIMIT
        self.similarity_threshold = float(similarity_threshold)
        self.state_path = Path(state_path) if state_path is not None else None
        data = _read_json(self.state_path, {"version": 1, "tasks": {}})
        tasks = data.get("tasks")
        self._tasks: dict[str, dict[str, Any]] = tasks if isinstance(tasks, dict) else {}

    def _save(self) -> None:
        _write_json(self.state_path, {"version": 1, "tasks": self._tasks})

    def _task(self, task_key: str, *, create: bool = False) -> dict[str, Any]:
        task = self._tasks.get(task_key)
        if not isinstance(task, dict):
            if not create:
                return {}
            task = {"attempts": [], "failures": {}}
            self._tasks[task_key] = task
        if not isinstance(task.get("attempts"), list):
            task["attempts"] = []
        if not isinstance(task.get("failures"), dict):
            task["failures"] = {}
        return task

    def record_attempt(
        self,
        task_key: Any,
        strategy: Any,
        ok: bool,
        *,
        note: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        key = str(task_key or "").strip() or "task"
        text = _strategy_text(strategy)
        norm = normalize_strategy(text)
        if not norm:
            return {"ok": False, "error": "strategy text required"}
        sid = sha12(norm)
        ts = float(now if now is not None else time.time())
        task = self._task(key, create=True)
        task["attempts"].append(
            {"strategy_id": sid, "strategy": text, "ok": bool(ok), "note": str(note or ""), "ts": ts}
        )
        failures = task["failures"]
        rec = failures.get(sid) if isinstance(failures.get(sid), dict) else {"count": 0, "text": text, "note": ""}
        if ok:
            rec = {"count": 0, "text": text, "note": str(note or ""), "succeeded": True, "last_ok_ts": ts}
        else:
            if rec.get("succeeded"):
                rec["count"] = 0
            rec["succeeded"] = False
            rec["count"] = int(rec.get("count") or 0) + 1
            rec["text"] = text
            rec["note"] = str(note or "")
            rec["last_fail_ts"] = ts
        failures[sid] = rec
        self._save()
        count = 0 if ok else int(rec.get("count") or 0)
        return {
            "ok": True,
            "task_key": key,
            "strategy": text,
            "strategy_id": sid,
            "succeeded": bool(ok),
            "failures": count,
            "failure_limit": self.failure_limit,
            "blocked": bool(count >= self.failure_limit),
            "pivot_required": bool(count >= self.failure_limit),
        }

    def forbidden(self, task_key: Any) -> list[dict[str, Any]]:
        key = str(task_key or "").strip() or "task"
        task = self._task(key)
        failures = task.get("failures") if isinstance(task.get("failures"), dict) else {}
        out: list[dict[str, Any]] = []
        for sid, rec in failures.items():
            if not isinstance(rec, dict):
                continue
            count = int(rec.get("count") or 0)
            if count >= self.failure_limit and not rec.get("succeeded"):
                text = str(rec.get("text") or sid)
                out.append(
                    {
                        "strategy": text,
                        "text": text,
                        "strategy_id": sid,
                        "failures": count,
                        "note": str(rec.get("note") or ""),
                    }
                )
        out.sort(key=lambda item: (-int(item.get("failures") or 0), item.get("strategy") or ""))
        return out

    def pivot_required(self, task_key: Any) -> bool:
        return bool(self.forbidden(task_key))

    def check(self, task_key: Any, strategy: Any) -> dict[str, Any]:
        key = str(task_key or "").strip() or "task"
        text = _strategy_text(strategy)
        norm = normalize_strategy(text)
        if not norm:
            return {"ok": False, "allowed": False, "blocked": True, "reason": "empty_strategy", "task_key": key}
        blocked = self.forbidden(key)
        if blocked:
            for entry in blocked:
                if normalize_strategy(entry["strategy"]) == norm:
                    return {
                        "ok": True,
                        "allowed": False,
                        "blocked": True,
                        "reason": "twice_failed_strategy",
                        "task_key": key,
                        "strategy": text,
                        "matched": entry["strategy"],
                        "similarity": 1.0,
                        "failure_count": entry["failures"],
                        "failure_limit": self.failure_limit,
                        "pivot_required": True,
                        "message": (
                            f"strategy already failed {entry['failures']}x; repetition is forbidden — "
                            "pick an orthogonal approach"
                        ),
                    }
            best: dict[str, Any] | None = None
            for entry in blocked:
                sim = strategy_similarity(text, entry["strategy"])
                if sim >= self.similarity_threshold and (best is None or sim > float(best.get("similarity") or 0.0)):
                    best = {
                        "matched": entry["strategy"],
                        "similarity": round(sim, 3),
                        "failure_count": entry["failures"],
                    }
            if best is not None:
                return {
                    "ok": True,
                    "allowed": False,
                    "blocked": True,
                    "reason": "non_orthogonal_to_failed_strategy",
                    "task_key": key,
                    "strategy": text,
                    "matched": best["matched"],
                    "similarity": best["similarity"],
                    "failure_count": best["failure_count"],
                    "failure_limit": self.failure_limit,
                    "pivot_required": True,
                    "message": (
                        f"strategy is not orthogonal to twice-failed {best['matched']!r} "
                        f"(similarity {best['similarity']:.2f}); choose a different approach"
                    ),
                }
        task = self._task(key)
        failures = task.get("failures") if isinstance(task.get("failures"), dict) else {}
        rec = failures.get(sha12(norm)) if isinstance(failures.get(sha12(norm)), dict) else {}
        count = int(rec.get("count") or 0) if rec else 0
        return {
            "ok": True,
            "allowed": True,
            "blocked": False,
            "reason": "orthogonal" if blocked else "allowed",
            "task_key": key,
            "strategy": text,
            "failure_count": count,
            "failure_limit": self.failure_limit,
            "retry_warning": bool(count == 1 and not rec.get("succeeded")),
            "pivot_required": bool(blocked),
            "similarity": 0.0,
        }

    def is_blocked(self, task_key: Any, strategy: Any) -> bool:
        return bool(self.check(task_key, strategy).get("blocked"))

    def choose(self, task_key: Any, candidates: Iterable[Any]) -> dict[str, Any]:
        key = str(task_key or "").strip() or "task"
        allowed: list[Any] = []
        blocked: list[dict[str, Any]] = []
        for cand in candidates or ():
            res = self.check(key, cand)
            if res.get("blocked"):
                blocked.append(
                    {
                        "candidate": cand,
                        "strategy": _strategy_text(cand),
                        "reason": res.get("reason", ""),
                        "matched": res.get("matched", ""),
                        "similarity": res.get("similarity", 0.0),
                    }
                )
            else:
                allowed.append(cand)
        return {
            "ok": bool(allowed),
            "task_key": key,
            "allowed": allowed,
            "blocked": blocked,
            "candidate": allowed[0] if allowed else None,
            "reason": "orthogonal" if allowed else "no_orthogonal_candidate",
            "pivot_required": self.pivot_required(key),
        }

    def respawn(
        self,
        task_key: Any,
        *,
        goal: str = "",
        notes: str = "",
        keep: Iterable[Any] = (),
        now: float | None = None,
    ) -> dict[str, Any]:
        key = str(task_key or "").strip() or "task"
        forbidden = self.forbidden(key)
        task = self._task(key)
        failures = task.get("failures") if isinstance(task.get("failures"), dict) else {}
        failed_attempts = [
            {
                "strategy": str(rec.get("text") or sid),
                "failures": int(rec.get("count") or 0),
                "note": str(rec.get("note") or ""),
            }
            for sid, rec in failures.items()
            if isinstance(rec, dict) and not rec.get("succeeded") and int(rec.get("count") or 0) > 0
        ]
        return fresh_mind_respawn(
            key,
            goal=goal,
            notes=notes,
            failed=forbidden,
            failed_attempts=failed_attempts,
            keep=keep,
            reason="twice_failed",
            now=now,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "ok": True,
            "failure_limit": self.failure_limit,
            "similarity_threshold": self.similarity_threshold,
            "tasks": copy.deepcopy(self._tasks),
        }


# ── 12s non-blocking "3-Vibe Sketch (A/B/C)" ─────────────────────────────────
_CREATIVE_RE = re.compile(
    r"\b(design|redesign|landing|brand|branding|logo|naming|name|tagline|slogan|hero|layout|palette|"
    r"theme|creative|vibe|vibes|aesthetic|concept|brainstorm|style|styleguide|moodboard|wireframe|"
    r"illustration|illustrate|storyboard|poster|thumbnail|cover|copywriting)\b",
    re.IGNORECASE,
)
THREE_VIBE_PRESETS: tuple[dict[str, str], ...] = (
    {
        "key": "A",
        "name": "Clean & Minimal",
        "direction": "Stripped-back, high-clarity: generous whitespace, one focal point, zero decorative noise.",
    },
    {
        "key": "B",
        "name": "Warm & Editorial",
        "direction": "Human and tactile: warm neutral palette, story-first hierarchy, considered typography.",
    },
    {
        "key": "C",
        "name": "Bold & Experimental",
        "direction": "Distinctive and kinetic: strong contrast, unexpected layout rhythm, one memorable signature moment.",
    },
)


def is_open_creative_task(goal: Any, *, kind: str = "", explicit: bool | None = None) -> bool:
    """Heuristic gate for the 3-Vibe Sketch: creative goal or explicit flag/kind."""
    if explicit is not None:
        return bool(explicit)
    kind_low = str(kind or "").lower()
    if any(k in kind_low for k in ("creative", "design", "ideation", "brainstorm", "sketch", "open")):
        return True
    return bool(_CREATIVE_RE.search(str(goal or "")))


def build_three_vibe_sketch(
    goal: Any,
    *,
    context: str = "",
    open_creative: bool | None = None,
    deadline_s: float = SKETCH_DEADLINE_S,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the three A/B/C vibe directions for an open creative task."""
    del now
    goal_s = " ".join(str(goal or "").split())
    if not goal_s:
        return {"ok": False, "error": "goal required", "offered": False, "kind": "three_vibe_sketch"}
    if not is_open_creative_task(goal_s, explicit=open_creative):
        return {
            "ok": True,
            "offered": False,
            "started": False,
            "kind": "three_vibe_sketch",
            "label": SKETCH_LABEL,
            "goal": goal_s,
            "reason": "not_open_creative",
            "non_blocking": True,
            "blocks": False,
            "vibes": [],
            "choices": [],
        }
    try:
        dl = float(deadline_s)
    except (TypeError, ValueError):
        dl = SKETCH_DEADLINE_S
    if dl <= 0:
        dl = SKETCH_DEADLINE_S
    dl = min(dl, SKETCH_DEADLINE_S)
    vibes: list[dict[str, str]] = []
    for preset in THREE_VIBE_PRESETS:
        vibes.append(
            {
                "key": preset["key"],
                "name": preset["name"],
                "direction": preset["direction"],
                "prompt": f"{goal_s} — {preset['name']}: {preset['direction']}",
            }
        )
    dl_s = int(dl) if float(dl).is_integer() else dl
    prompt = (
        f"{SKETCH_LABEL} for: {goal_s}\n"
        + "\n".join(f"{v['key']}) {v['name']} — {v['direction']}" for v in vibes)
        + f"\nReply A, B, C, or skip. Non-blocking: default vibe A after {dl_s}s."
    )
    return {
        "ok": True,
        "offered": True,
        "started": False,
        "kind": "three_vibe_sketch",
        "label": SKETCH_LABEL,
        "goal": goal_s,
        "context": str(context or ""),
        "deadline_s": dl,
        "non_blocking": True,
        "blocks": False,
        "vibes": vibes,
        "choices": ["A", "B", "C", "skip"],
        "prompt": prompt,
    }


def start_three_vibe_sketch(
    goal: Any,
    *,
    context: str = "",
    open_creative: bool | None = None,
    deadline_s: float = SKETCH_DEADLINE_S,
    now: float | None = None,
) -> dict[str, Any]:
    """Start a non-blocking sketch window; returns immediately with ``deadline_at``."""
    now_f = float(now if now is not None else time.time())
    sketch = build_three_vibe_sketch(
        goal,
        context=context,
        open_creative=open_creative,
        deadline_s=deadline_s,
        now=now_f,
    )
    if not sketch.get("ok") or not sketch.get("offered"):
        return sketch
    sketch["started"] = True
    sketch["status"] = "pending"
    sketch["started_at"] = now_f
    sketch["deadline_at"] = now_f + float(sketch.get("deadline_s") or SKETCH_DEADLINE_S)
    return sketch


def settle_three_vibe_sketch(
    sketch: Mapping[str, Any] | None,
    *,
    choice: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Settle a sketch: explicit A/B/C/skip wins; otherwise wait until 12s then default to A."""
    if not isinstance(sketch, Mapping):
        return {"ok": False, "error": "sketch state required"}
    if not sketch.get("offered"):
        return {
            "ok": True,
            "settled": True,
            "offered": False,
            "timed_out": False,
            "choice": None,
            "chosen": None,
            "note": "sketch was not offered",
        }
    now_f = float(now if now is not None else time.time())
    vibes = [v for v in (sketch.get("vibes") or []) if isinstance(v, Mapping)]
    by_key = {str(v.get("key") or "").upper(): v for v in vibes}
    raw_choice = "" if choice is None else str(choice).strip()
    if raw_choice:
        up = raw_choice.upper()
        if up in ("SKIP", "NONE", "AUTO"):
            return {
                "ok": True,
                "settled": True,
                "waiting": False,
                "timed_out": False,
                "choice": "skip",
                "chosen": None,
                "skipped": True,
                "defaulted": False,
                "non_blocking": True,
            }
        if up not in by_key:
            return {"ok": False, "error": f"unknown vibe choice {raw_choice!r}; expected A, B, C or skip"}
        return {
            "ok": True,
            "settled": True,
            "waiting": False,
            "timed_out": False,
            "choice": up,
            "chosen": dict(by_key[up]),
            "skipped": False,
            "defaulted": False,
            "non_blocking": True,
        }
    deadline_raw = sketch.get("deadline_at")
    try:
        deadline_at = float(deadline_raw) if deadline_raw is not None else None
    except (TypeError, ValueError):
        deadline_at = None
    if deadline_at is None:
        try:
            started = float(sketch.get("started_at"))
        except (TypeError, ValueError):
            started = now_f
        deadline_at = started + float(sketch.get("deadline_s") or SKETCH_DEADLINE_S)
    if now_f < deadline_at:
        return {
            "ok": True,
            "settled": False,
            "waiting": True,
            "timed_out": False,
            "choice": None,
            "chosen": None,
            "remaining_s": round(deadline_at - now_f, 3),
            "non_blocking": True,
        }
    default_key = str(vibes[0].get("key") or "A").upper() if vibes else "A"
    return {
        "ok": True,
        "settled": True,
        "waiting": False,
        "timed_out": True,
        "choice": default_key,
        "chosen": dict(by_key[default_key]) if default_key in by_key else None,
        "skipped": False,
        "defaulted": True,
        "non_blocking": True,
        "note": "12s sketch window elapsed — proceeding with default vibe without blocking",
    }


# ── Silent Apprentice review_signals preference pills ────────────────────────
_SIGNAL_KIND_ALIASES: dict[str, str] = {
    "accept": "accept", "accepted": "accept", "approve": "accept", "approved": "accept", "ok": "accept",
    "reject": "reject", "rejected": "reject", "decline": "reject", "declined": "reject", "denied": "reject",
    "edit": "edit", "edited": "edit", "modify": "edit", "modified": "edit",
    "correct": "correct", "corrected": "correct", "correction": "correct",
    "undo": "undo", "undone": "undo",
    "preference": "preference", "prefer": "preference", "choice": "choice", "selected": "choice",
}

_FILLER_PHRASES: tuple[str, ...] = (
    "very ", "really ", "just ", "actually ", "basically ", "utilize", "in order to",
    "please note", "it is important to note", "as you know", "i think",
)
_DIRECTIVE_ALWAYS_RE = re.compile(
    r"^\s*(?:please\s+)?(?:always|from\s+now\s+on|i\s+prefer|prefer)\b[:,]?\s*(.+?)\s*$",
    re.IGNORECASE,
)
_DIRECTIVE_NEVER_RE = re.compile(
    r"^\s*(?:please\s+)?(?:never|do\s+not|don'?t|avoid|stop)\b[:,]?\s*(.+?)\s*$",
    re.IGNORECASE,
)
_KEY_LABELS: dict[str, dict[str, str]] = {
    "style.indent": {
        "spaces": "Use spaces for indentation",
        "tabs": "Use tabs for indentation",
    },
    "style.quotes": {
        "double": "Use double quotes",
        "single": "Use single quotes",
    },
    "style.semicolons": {
        "always": "Prefer semicolons at line ends",
        "never": "Omit trailing semicolons",
    },
    "style.concise": {"true": "Keep prose concise — cut filler words"},
    "style.terse": {"true": "Prefer terse, direct output"},
    "tone": {
        "direct": "Be direct in replies",
        "warm": "Use a warm, friendly tone",
        "concise": "Keep replies concise",
        "formal": "Use a formal tone",
    },
    "package_manager": {
        "npm": "Use npm as the package manager",
        "pnpm": "Use pnpm as the package manager",
        "uv": "Use uv as the Python package manager",
        "pip": "Use pip as the Python package manager",
    },
}


def _first_str(mapping: Mapping[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        val = mapping.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


def normalize_review_signal(signal: Any, *, now: float | None = None) -> dict[str, Any]:
    """Normalize a ``review_signals`` event from the host/runner into one stable shape."""
    now_f = float(now if now is not None else time.time())
    if not isinstance(signal, Mapping):
        return {
            "kind": "unknown", "target": "", "before": "", "after": "", "text": str(signal or ""),
            "key": "", "value": "", "scope": "", "ts": now_f,
        }
    raw_kind = signal.get("kind") or signal.get("type") or signal.get("signal") or signal.get("event") or ""
    kind = _SIGNAL_KIND_ALIASES.get(str(raw_kind).strip().lower(), "")
    if not kind:
        if signal.get("accepted") is True or signal.get("approved") is True:
            kind = "accept"
        elif signal.get("rejected") is True or signal.get("declined") is True:
            kind = "reject"
        elif signal.get("undone") is True or signal.get("undo") is True:
            kind = "undo"
        elif "before" in signal and "after" in signal and _to_text(signal.get("before")) != _to_text(signal.get("after")):
            kind = "edit"
        elif signal.get("key") and signal.get("value") is not None:
            kind = "preference"
        else:
            kind = str(raw_kind).strip().lower() or "unknown"
    target = _first_str(signal, ("target", "ref", "id", "item", "artifact", "name", "file", "path", "choice_id"))
    before = _to_text(signal.get("before")) if signal.get("before") is not None else ""
    after = _to_text(signal.get("after")) if signal.get("after") is not None else ""
    text = _first_str(signal, ("text", "comment", "message", "instruction", "note", "correction", "reason"))
    key = _to_text(signal.get("key") or signal.get("slot") or signal.get("preference_key")).strip()
    value_raw = signal.get("value") if signal.get("value") is not None else signal.get("preference_value")
    value = _to_text(value_raw).strip()
    ts_raw = signal.get("ts") or signal.get("timestamp") or signal.get("created_at") or now_f
    try:
        ts = float(ts_raw)
    except (TypeError, ValueError):
        ts = now_f
    scope = _first_str(signal, ("scope", "scope_id", "session", "session_key", "session_id"))
    return {
        "kind": kind,
        "target": target,
        "before": before,
        "after": after,
        "text": text,
        "key": key,
        "value": value,
        "scope": scope,
        "ts": ts,
    }


def _label_for_preference(key: str, value: str) -> str:
    kl = str(key or "").strip().lower()
    vl = str(value or "").strip()
    table = _KEY_LABELS.get(kl)
    if table and vl.lower() in table:
        return table[vl.lower()]
    if kl and vl:
        return f"Prefer {kl} = {vl}"
    if vl:
        return _title_label(vl)
    return _title_label(kl) or "Preference"


def _space_width(text: str) -> int:
    widths = [len(m.group(1)) for line in str(text or "").splitlines() if (m := re.match(r"^( +)\S", line))]
    return min(widths) if widths else 0


def _leading_ws_counts(text: str) -> tuple[int, int]:
    tabs = 0
    spaces = 0
    for line in str(text or "").splitlines():
        if re.match(r"^\t+\S", line):
            tabs += 1
        elif re.match(r"^ +\S", line):
            spaces += 1
    return tabs, spaces


def _char_overlap(a: str, b: str) -> float:
    ta = set(_tokens(a))
    tb = set(_tokens(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / float(min(len(ta), len(tb)))


def _signal_preference_candidates(sig: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Infer preference candidates (``key``, ``value``, ``label``, ``explicit``) from one signal."""
    cands: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(key: str, value: str, label: str, explicit: bool) -> None:
        key_s = str(key or "").strip().lower().replace(" ", "_")
        val_s = str(value or "").strip()
        if not key_s or not val_s:
            return
        sig_pair = (key_s, val_s.lower())
        if sig_pair in seen:
            return
        seen.add(sig_pair)
        cands.append({"key": key_s, "value": val_s if len(val_s) > 24 else val_s.lower(), "label": label, "explicit": bool(explicit)})

    if sig.get("key") and sig.get("value"):
        key = str(sig.get("key") or "").strip().lower().replace(" ", "_")
        value = str(sig.get("value") or "").strip()
        add(key, value, _label_for_preference(key, value), True)

    text = str(sig.get("text") or "").strip()
    if text:
        m = _DIRECTIVE_ALWAYS_RE.match(text)
        if m:
            phrase = m.group(1).strip().rstrip(".!?")
            add("pref." + _slug_key(phrase), phrase, _title_label(phrase), True)
        else:
            m = _DIRECTIVE_NEVER_RE.match(text)
            if m:
                phrase = m.group(1).strip().rstrip(".!?")
                add("avoid." + _slug_key(phrase), phrase, _title_label(text), True)

    before = str(sig.get("before") or "")
    after = str(sig.get("after") or "")
    if sig.get("kind") in ("edit", "correct") and before and after and before != after:
        before_t, after_t = _leading_ws_counts(before)
        if before_t > 0 and after_t == 0 and _leading_ws_counts(after)[1] > 0:
            add("style.indent", "spaces", _KEY_LABELS["style.indent"]["spaces"], False)
        elif _leading_ws_counts(before)[1] > 0 and after_t > 0 and before_t == 0:
            add("style.indent", "tabs", _KEY_LABELS["style.indent"]["tabs"], False)
        else:
            width_before, width_after = _space_width(before), _space_width(after)
            if width_before > 0 and width_after > 0 and width_before != width_after:
                add("style.indent_width", str(width_after), f"Use {width_after}-space indentation", False)

        b_dq, b_sq = before.count('"'), before.count("'")
        a_dq, a_sq = after.count('"'), after.count("'")
        if a_dq > b_dq and a_sq <= b_sq and b_sq > 0:
            add("style.quotes", "double", _KEY_LABELS["style.quotes"]["double"], False)
        elif a_sq > b_sq and a_dq <= b_dq and b_dq > 0:
            add("style.quotes", "single", _KEY_LABELS["style.quotes"]["single"], False)

        b_semi = sum(1 for line in before.splitlines() if line.rstrip().endswith(";"))
        a_semi = sum(1 for line in after.splitlines() if line.rstrip().endswith(";"))
        if a_semi > b_semi and a_semi > 0:
            add("style.semicolons", "always", _KEY_LABELS["style.semicolons"]["always"], False)
        elif b_semi > a_semi and b_semi > 0:
            add("style.semicolons", "never", _KEY_LABELS["style.semicolons"]["never"], False)

        before_low, after_low = before.lower(), after.lower()
        removed = [f for f in _FILLER_PHRASES if f in before_low and f not in after_low]
        if removed and len(after.strip()) < len(before.strip()):
            add("style.concise", "true", _KEY_LABELS["style.concise"]["true"], False)
        elif (
            len(before.strip()) >= 20
            and len(after.strip()) <= int(len(before.strip()) * 0.65)
            and _char_overlap(before, after) >= 0.5
        ):
            add("style.terse", "true", _KEY_LABELS["style.terse"]["true"], False)
    return cands


def apprentice_state_path(swarm_dir: Any) -> Path | None:
    return _state_path(swarm_dir, "apprentice.json")


class PreferenceApprentice:
    """Silent Apprentice: observes review signals, proposes and accepts preference pills."""

    def __init__(
        self,
        *,
        swarm_dir: str | os.PathLike[str] | None = None,
        home: str | os.PathLike[str] | None = None,
        state_path: str | os.PathLike[str] | None = None,
        min_evidence: int = 2,
        now_fn: Any = None,
    ) -> None:
        self.state_path = Path(state_path) if state_path is not None else apprentice_state_path(swarm_dir)
        self.home = home
        try:
            self.min_evidence = max(1, int(min_evidence))
        except (TypeError, ValueError):
            self.min_evidence = 2
        self._now_fn = now_fn if callable(now_fn) else time.time
        data = _read_json(self.state_path, {"version": 1, "observations": [], "pills": {}})
        obs = data.get("observations")
        pills = data.get("pills")
        self._observations: list[dict[str, Any]] = [o for o in obs if isinstance(o, dict)] if isinstance(obs, list) else []
        self._pills: dict[str, dict[str, Any]] = (
            {str(k): v for k, v in pills.items() if isinstance(v, dict)} if isinstance(pills, dict) else {}
        )
        self._conflicts: list[dict[str, Any]] = []

    def _now(self) -> float:
        try:
            return float(self._now_fn())
        except Exception:
            return time.time()

    def _save(self) -> None:
        if self.state_path is None:
            return
        _write_json(
            self.state_path,
            {"version": 1, "observations": self._observations[-1000:], "pills": self._pills},
        )

    def observe(self, signal: Any, *, now: float | None = None) -> dict[str, Any]:
        sig = normalize_review_signal(signal, now=now if now is not None else self._now())
        cands = _signal_preference_candidates(sig)
        self._observations.append({"signal": sig, "candidates": cands})
        if len(self._observations) > 1000:
            self._observations = self._observations[-1000:]
        self._save()
        return {"ok": True, "signal": sig, "candidate_count": len(cands), "candidates": cands}

    def observe_many(self, signals: Iterable[Any], *, now: float | None = None) -> list[dict[str, Any]]:
        return [self.observe(sig, now=now) for sig in (signals or ())]

    def pending_pills(self) -> list[dict[str, Any]]:
        pending = [copy.deepcopy(p) for p in self._pills.values() if p.get("status") == "pending"]
        pending.sort(key=lambda p: (-float(p.get("confidence") or 0.0), str(p.get("id") or "")))
        return pending

    def all_pills(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(p) for p in self._pills.values()]

    def conflicts(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._conflicts)

    def propose_pills(self, *, min_evidence: int | None = None) -> list[dict[str, Any]]:
        try:
            min_ev = max(1, int(self.min_evidence if min_evidence is None else min_evidence))
        except (TypeError, ValueError):
            min_ev = 2
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        reject_counts: dict[str, dict[str, Any]] = {}
        for obs in self._observations:
            sig = obs.get("signal") if isinstance(obs.get("signal"), Mapping) else {}
            cands = obs.get("candidates") if isinstance(obs.get("candidates"), list) else _signal_preference_candidates(sig)
            for cand in cands:
                if not isinstance(cand, Mapping):
                    continue
                key = str(cand.get("key") or "").strip().lower()
                value = str(cand.get("value") or "").strip()
                if not key or not value:
                    continue
                gk = (key, value.lower())
                group = groups.setdefault(
                    gk,
                    {
                        "key": key,
                        "value": value if len(value) > 24 else value.lower(),
                        "label": str(cand.get("label") or _label_for_preference(key, value)),
                        "count": 0,
                        "explicit": False,
                    },
                )
                group["count"] = int(group["count"]) + 1
                group["explicit"] = bool(group["explicit"] or cand.get("explicit"))
                if cand.get("label"):
                    group["label"] = str(cand["label"])
            if sig.get("kind") == "reject" and sig.get("target"):
                target_raw = str(sig["target"]).strip()
                tkey = target_raw.lower()
                rec = reject_counts.setdefault(tkey, {"count": 0, "raw": target_raw})
                rec["count"] += 1
        for tkey, rec in reject_counts.items():
            if rec["count"] >= min_ev:
                key = "avoid." + _slug_key(tkey)
                groups[(key, tkey)] = {
                    "key": key,
                    "value": rec["raw"],
                    "label": f"Avoid {rec['raw']}",
                    "count": rec["count"],
                    "explicit": False,
                }

        now = self._now()
        proposals: list[dict[str, Any]] = []
        for (key, value_norm), group in sorted(groups.items()):
            threshold = 1 if group["explicit"] else min_ev
            if int(group["count"]) < threshold:
                continue
            confidence = 0.95 if group["explicit"] else round(min(0.95, 0.5 + 0.15 * int(group["count"])), 2)
            pid = "pill-" + sha12(f"{key}={value_norm}")
            proposals.append(
                {
                    "id": pid,
                    "key": key,
                    "value": group["value"],
                    "label": group["label"],
                    "count": int(group["count"]),
                    "explicit": bool(group["explicit"]),
                    "confidence": confidence,
                }
            )

        by_key: dict[str, list[dict[str, Any]]] = {}
        for prop in proposals:
            by_key.setdefault(prop["key"], []).append(prop)
        conflicts: list[dict[str, Any]] = []
        for key, props in sorted(by_key.items()):
            values = sorted({str(p["value"]).lower() for p in props})
            if len(values) > 1:
                conflicts.append(
                    {
                        "key": key,
                        "values": values,
                        "pills": [p["id"] for p in props],
                    }
                )

        for prop in proposals:
            pid = prop["id"]
            existing = self._pills.get(pid)
            if existing is None:
                self._pills[pid] = {
                    "id": pid,
                    "key": prop["key"],
                    "value": prop["value"],
                    "label": prop["label"],
                    "pill_text": prop["label"],
                    "text": prop["label"],
                    "kind": "preference_pill",
                    "confidence": prop["confidence"],
                    "evidence": prop["count"],
                    "explicit": prop["explicit"],
                    "status": "pending",
                    "actions": ["accept", "dismiss"],
                    "created_at": now,
                    "updated_at": now,
                }
            else:
                existing["label"] = prop["label"]
                existing["pill_text"] = prop["label"]
                existing["text"] = prop["label"]
                existing["evidence"] = prop["count"]
                existing["confidence"] = max(float(existing.get("confidence") or 0.0), prop["confidence"])
                existing["explicit"] = bool(existing.get("explicit") or prop["explicit"])
                existing["updated_at"] = now
        self._conflicts = conflicts
        self._save()
        return self.pending_pills()

    def get_pill(self, pill_id: Any) -> dict[str, Any] | None:
        pill = self._pills.get(str(pill_id or ""))
        return copy.deepcopy(pill) if isinstance(pill, dict) else None

    def accept_pill(self, pill_id: Any, *, home: Any = None, now: float | None = None) -> dict[str, Any]:
        pill = self._pills.get(str(pill_id or ""))
        if not isinstance(pill, dict):
            return {"ok": False, "error": f"unknown pill {pill_id!r}"}
        use_home = home if home is not None else self.home
        if pill.get("status") == "accepted":
            return {
                "ok": True,
                "accepted": True,
                "already": True,
                "pill": copy.deepcopy(pill),
                "taste_path": str(_wiki.taste_path(use_home)),
                "written": False,
            }
        res = _wiki.add_taste_preference(pill.get("label") or "", home=use_home, slot=str(pill.get("key") or ""))
        if not res.get("ok"):
            return {
                "ok": False,
                "error": res.get("error") or "could not write taste.md",
                "pill": copy.deepcopy(pill),
                "taste_path": str(_wiki.taste_path(use_home)),
            }
        pill["status"] = "accepted"
        pill["accepted_at"] = float(now if now is not None else self._now())
        self._save()
        return {
            "ok": True,
            "accepted": True,
            "already": False,
            "pill": copy.deepcopy(pill),
            "taste_path": res.get("path"),
            "written": bool(res.get("written")),
            "duplicate": bool(res.get("duplicate")),
        }

    def dismiss_pill(self, pill_id: Any, *, now: float | None = None) -> dict[str, Any]:
        pill = self._pills.get(str(pill_id or ""))
        if not isinstance(pill, dict):
            return {"ok": False, "error": f"unknown pill {pill_id!r}"}
        pill["status"] = "dismissed"
        pill["dismissed_at"] = float(now if now is not None else self._now())
        self._save()
        return {"ok": True, "dismissed": True, "pill": copy.deepcopy(pill)}

    def state(self) -> dict[str, Any]:
        return {
            "ok": True,
            "observations": len(self._observations),
            "pills": copy.deepcopy(list(self._pills.values())),
            "pending": self.pending_pills(),
            "conflicts": copy.deepcopy(self._conflicts),
            "state_path": str(self.state_path) if self.state_path is not None else "",
        }


def build_fork_request(
    items: Iterable[Any],
    *,
    prompt: str = "",
    reason: str = "preference_conflict",
) -> dict[str, Any]:
    """Build a ``ctx.fork_session`` request for a silent preference probe (no main-context pollution)."""
    pills: list[dict[str, Any]] = []
    for item in items or ():
        if isinstance(item, Mapping):
            pills.append(
                {
                    "id": item.get("id"),
                    "key": item.get("key"),
                    "value": item.get("value"),
                    "label": item.get("label") or item.get("text") or "",
                }
            )
    labels = [str(p.get("label") or p.get("id") or "") for p in pills] or [str(x) for x in items or ()]
    prompt_s = str(prompt or "").strip()
    if not prompt_s:
        prompt_s = "Which preference should I keep: " + " vs ".join(f"'{lab}'" for lab in labels if lab) + "?"
    choices = [str(p.get("id")) for p in pills if p.get("id") is not None] + ["skip"]
    return {
        "ok": True,
        "action": "fork_session",
        "kind": "silent_apprentice",
        "reason": str(reason or "preference_conflict"),
        "silent": True,
        "merge_back": "preference_pill_only",
        "prompt": prompt_s,
        "pills": pills,
        "choices": choices,
    }


def maybe_fork_session(ctx: Any, request: Mapping[str, Any]) -> dict[str, Any]:
    """Call ``ctx.fork_session`` when the host exposes it; never raise."""
    fn = getattr(ctx, "fork_session", None) if ctx is not None else None
    if not callable(fn):
        return {"ok": True, "called": False, "request": dict(request), "skipped": "ctx.fork_session unavailable"}
    try:
        result = fn(dict(request))
    except TypeError:
        try:
            result = fn(str(request.get("prompt") or ""))
        except Exception as exc:
            return {"ok": False, "called": False, "error": str(exc), "request": dict(request)}
    except Exception as exc:
        return {"ok": False, "called": False, "error": str(exc), "request": dict(request)}
    return {"ok": True, "called": True, "request": dict(request), "result": result}


def run_apprentice_cycle(
    review_signals: Iterable[Any],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    state_path: str | os.PathLike[str] | None = None,
    ctx: Any = None,
    min_evidence: int = 2,
    now: float | None = None,
    fork_on_conflict: bool = True,
) -> dict[str, Any]:
    """One Silent Apprentice cycle: observe signals, propose pills, emit fork requests on conflict."""
    fixed_now = float(now) if now is not None else None
    apprentice = PreferenceApprentice(
        swarm_dir=swarm_dir,
        home=home,
        state_path=state_path,
        min_evidence=min_evidence,
        now_fn=(lambda: fixed_now) if fixed_now is not None else time.time,
    )
    observed = apprentice.observe_many(review_signals or (), now=fixed_now)
    pending = apprentice.propose_pills()
    conflicts = apprentice.conflicts()
    all_pills = apprentice.all_pills()
    forks: list[dict[str, Any]] = []
    if conflicts:
        for conflict in conflicts:
            key = conflict["key"]
            wanted = {str(v).lower() for v in conflict.get("values") or []}
            items = [
                p
                for p in all_pills
                if p.get("key") == key and str(p.get("value") or "").lower() in wanted
            ]
            request = build_fork_request(items, reason=f"preference_conflict:{key}")
            if fork_on_conflict and ctx is not None:
                call = maybe_fork_session(ctx, request)
            else:
                call = {
                    "ok": True,
                    "called": False,
                    "request": request,
                    "skipped": "no ctx" if ctx is None else "fork_on_conflict disabled",
                }
            forks.append({"key": key, "request": request, "call": call})
    return {
        "ok": True,
        "observed": len(observed),
        "pills": pending,
        "pending": pending,
        "conflicts": conflicts,
        "forks": forks,
        "state_path": str(apprentice.state_path) if apprentice.state_path is not None else "",
        "taste_path": str(_wiki.taste_path(home)),
    }


def preference_pills_from_signals(
    review_signals: Iterable[Any],
    *,
    swarm_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    state_path: str | os.PathLike[str] | None = None,
    min_evidence: int = 2,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Convenience: pending preference pills inferred from a list of review signals."""
    fixed_now = float(now) if now is not None else None
    apprentice = PreferenceApprentice(
        swarm_dir=swarm_dir,
        home=home,
        state_path=state_path,
        min_evidence=min_evidence,
        now_fn=(lambda: fixed_now) if fixed_now is not None else time.time,
    )
    apprentice.observe_many(review_signals or (), now=fixed_now)
    return apprentice.propose_pills(min_evidence=min_evidence)


# ── dead-source / paywall rerouting ──────────────────────────────────────────
_DEAD_STATUS = frozenset({404, 410, 451, 502, 503, 504})
_DEAD_ERROR_MARKERS: tuple[str, ...] = (
    "404", "not found", "gone", "dead link", "connection refused", "timed out", "timeout",
    "name or service not known", "no such host", "unreachable", "dns",
)
_DEAD_BODY_MARKERS: tuple[str, ...] = (
    "404 not found", "page not found", "this page doesn't exist", "no longer available",
    "this page does not exist",
)
_PAYWALL_MARKERS: tuple[str, ...] = (
    "paywall", "subscribe to read", "subscribe to continue", "subscription required",
    "sign in to read", "login to read", "create a free account to read",
    "this article is for subscribers", "premium content", "metered paywall",
)


def classify_source_failure(*, status: Any = None, error: Any = "", body: Any = "") -> dict[str, Any]:
    """Classify a fetch result as dead source, paywall, or healthy/retryable."""
    try:
        status_i = int(status) if status not in (None, "") else None
    except (TypeError, ValueError):
        status_i = None
    err_low = str(error or "").lower()
    body_low = str(body or "").lower()[:8000]
    paywall = any(m in body_low or m in err_low for m in _PAYWALL_MARKERS) or (
        status_i in (401, 402, 403) and any(m in body_low + err_low for m in ("subscribe", "sign in", "login", "premium"))
    )
    dead = (
        status_i in _DEAD_STATUS
        or any(m in err_low for m in _DEAD_ERROR_MARKERS)
        or any(m in body_low for m in _DEAD_BODY_MARKERS)
    )
    if paywall:
        dead = False
    return {
        "dead": bool(dead),
        "paywall": bool(paywall),
        "status": status_i,
        "retryable": bool(status_i in (429, 500, 502, 503, 504)),
    }


def reroute_source(
    source: Any,
    *,
    status: Any = None,
    error: Any = "",
    body: Any = "",
    alternatives: Iterable[Any] = (),
    cache_hit: bool = False,
) -> dict[str, Any]:
    """Recommend the next move when a source is dead or paywalled (no silent retry loop)."""
    flags = classify_source_failure(status=status, error=error, body=body)
    source_s = str(source or "").strip()
    alts = [str(a).strip() for a in (alternatives or ()) if str(a).strip() and str(a).strip() != source_s]
    if not (flags["dead"] or flags["paywall"]):
        return {
            "ok": True,
            "source": source_s,
            "action": "continue",
            "reroute": False,
            "kind": "",
            "suggestions": [],
            "next_steps": [],
            "cached_extract_available": bool(cache_hit),
            **flags,
        }
    kind = "paywall" if flags["paywall"] else "dead_source"
    if flags["paywall"]:
        next_steps = [
            "use the cached extract if one exists for this source" if cache_hit else "try the cached extract store by source SHA-256",
            "try an open-access mirror or the official documentation alternative",
            "ask the user for the full text",
        ]
    else:
        next_steps = [
            "try the next alternative source",
            "check the extract cache / an archive copy",
            "ask the user to confirm the source URL",
        ]
    return {
        "ok": True,
        "source": source_s,
        "action": "reroute",
        "reroute": True,
        "kind": kind,
        "suggestions": alts,
        "next_steps": next_steps + ([f"try alternative: {alt}" for alt in alts[:3]]),
        "cached_extract_available": bool(cache_hit),
        "message": f"source is {'paywalled' if flags['paywall'] else 'dead'}; rerouting instead of retrying blindly",
        **flags,
    }


__all__ = [
    "FAILURE_LIMIT",
    "MAX_RECRUITS_DEFAULT",
    "ORTHOGONAL_THRESHOLD",
    "PivotPolicy",
    "PreferenceApprentice",
    "SKETCH_DEADLINE_S",
    "SKETCH_LABEL",
    "SpecialistRecruiter",
    "THREE_VIBE_PRESETS",
    "apprentice_state_path",
    "build_fork_request",
    "build_three_vibe_sketch",
    "classify_source_failure",
    "enforce_orthogonal_pivot",
    "fresh_mind_respawn",
    "is_open_creative_task",
    "make_specialist_role",
    "maybe_fork_session",
    "normalize_review_signal",
    "normalize_strategy",
    "preference_pills_from_signals",
    "recruit_specialist",
    "recruited_roles_path",
    "reroute_source",
    "run_apprentice_cycle",
    "settle_three_vibe_sketch",
    "start_three_vibe_sketch",
    "strategies_are_orthogonal",
    "strategy_similarity",
    "strategy_tokens",
]
