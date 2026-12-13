"""Scenario scaffolding: one numbered row of the Wave 4 table per module."""

from __future__ import annotations

import contextlib
import json
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from ..harness import Room
from ..metrics import Metrics


@dataclass
class Case:
    """Collects the assertions and the honesty notes a scenario produces."""

    room: Room
    number: int
    title: str
    row: str
    profile: str = "P5"
    checks: list[tuple[str, bool, str]] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    skipped_metrics: tuple[str, ...] = ()
    extras: dict[str, Any] = field(default_factory=dict)
    survival_override: float | None = None
    survival_detail: dict[str, Any] = field(default_factory=dict)
    strict_close: bool = False
    #: The scenario's own result is already terminal (the scope was cancelled or closed by the
    #: action under test), so ``finish`` must not close it again. Asking the close gate to bless
    #: a deliberately parked lane would (correctly) refuse, and that refusal is governance, not
    #: a production gap. Set from the scenario body (``case.skip_close = True``) or the
    #: ``Scenario`` declaration.
    skip_close: bool = False

    # -- assertions --------------------------------------------------------
    def check(self, name: str, ok: Any, detail: str = "") -> bool:
        passed = bool(ok)
        self.checks.append((name, passed, str(detail)[:600]))
        return passed

    def gap(self, text: str) -> None:
        self.gaps.append(str(text)[:600])

    def note(self, text: str) -> None:
        self.notes.append(str(text)[:600])

    @property
    def failed_checks(self) -> list[str]:
        return [f"{name}: {detail}" if detail else name for name, ok, detail in self.checks if not ok]

    # -- finish ------------------------------------------------------------
    def metrics(self) -> Metrics:
        survival, detail = (self.survival_override, dict(self.survival_detail))
        if survival is None:
            survival, detail = self.room.survival()
        self.survival_detail = detail
        return self.room.metrics(self.profile, survival=float(survival), skipped=self.skipped_metrics, extras=self.extras)

    def scope_terminal_state(self) -> dict[str, Any]:
        """The scope row's terminal fields, as the harness reads them for a skipped close."""
        row = None
        with contextlib.suppress(Exception):
            row = self.room.conn.execute(
                "SELECT state, closed_by, closed_ts FROM scopes WHERE scope_id=?",
                (self.room.scope_id,),
            ).fetchone()
        if row is None:
            return {"state": "", "closed_by": "", "closed_ts": None}
        return {
            "state": str(row["state"] or ""),
            "closed_by": str(row["closed_by"] or ""),
            "closed_ts": row["closed_ts"],
        }

    def finish(self) -> "Outcome":
        """Close the swarm if still open, prove survival, and freeze the metrics."""
        if self.skip_close:
            # The scenario already left the scope terminal (a partial harvest cancels it), so
            # there is nothing left to close. Asking the gate to ratify work the operator
            # deliberately parked would (correctly) refuse — that refusal is governance, not a
            # production gap. Assert the terminal state instead of force-closing for teardown.
            terminal = self.scope_terminal_state()
            self.check("scope_terminal", terminal.get("state") == "closed", str(terminal)[:300])
            self.extras["close"] = {"skipped": True, **terminal}
        elif not self.survival_override:
            coordinated = self.room.wrap_up()
            if coordinated.get("coordinated"):
                self.extras["coordinator_closeout"] = coordinated["coordinated"]
            closed = self.room.close_scope(summary=f"swarmbench scenario {self.number}: {self.title}")
            refusal = ""
            if not closed.get("ok"):
                refusal = str(closed.get("error") or closed.get("open") or closed.get("unverified"))[:300]
                closed = self.room.close_scope(summary=f"swarmbench scenario {self.number} (forced)", force=True)
                if self.strict_close:
                    self.check("close_clean", False, refusal[:200])
                elif (
                    closed.get("ok")
                    and closed.get("verified")
                    and not self.failed_checks
                    and "independent verification" not in refusal.lower()
                ):
                    # The gate refused because this row deliberately leaves plan lanes unfinished —
                    # a failed builder, capacity the scenario never runs, a judge it never spins up —
                    # and the forced close still lands verified. That refusal is correct governance,
                    # not a production gap, so it is kept as a note in the record instead of a
                    # finding. A forced close that lands *unverified* still records a gap.
                    self.note(
                        "close gate refused a clean close (correct governance: unfinished plan lanes); "
                        "teardown force-closed verified: " + refusal
                    )
                else:
                    self.gap("close gate refused a clean close; the scenario had to force it: " + refusal)
            else:
                self.check("close_clean", True)
            self.extras["close"] = {
                k: closed.get(k) for k in ("ok", "closed", "already", "verified", "closed_by") if k in closed
            }
            if refusal:
                self.extras["close"]["gate_refused"] = refusal
        metrics = self.metrics()
        if not self.checks or any(not ok for _n, ok, _d in self.checks) or metrics.violations():
            metrics.extras["turns"] = [
                {"who": t.who, "tool": t.tool, "decision": t.decision, "ok": t.ok, "result": t.result}
                for t in self.room.turns
            ]
        steps = [
            {k: s.get(k) for k in ("step_id", "name", "role_profile", "status", "child_session", "attempt")}
            for s in self.room.step_rows()
        ]
        return Outcome(
            number=self.number,
            title=self.title,
            row=self.row,
            profile=self.profile,
            checks=list(self.checks),
            gaps=list(self.gaps),
            notes=list(self.notes),
            metrics=metrics,
            survival_detail=dict(self.survival_detail),
            steps=steps,
        )


@dataclass
class Scenario:
    number: int
    title: str
    row: str
    kind: str
    run: Callable[[Room, Case], None]
    profile: str = "P5"
    strict_close: bool = False
    #: See ``Case.skip_close``: the scenario's own action leaves the scope terminal.
    skip_close: bool = False

    def execute(self, root: Path) -> "Outcome":
        room = Room(root, kind=self.kind)
        case = Case(
            room=room,
            number=self.number,
            title=self.title,
            row=self.row,
            profile=self.profile,
            strict_close=self.strict_close,
            skip_close=self.skip_close,
        )
        with room:
            try:
                self.run(room, case)
            except Exception as exc:  # a crash is a failed scenario, not a crashed suite
                case.check("scenario_completed", False, f"{type(exc).__name__}: {exc}")
                case.note(traceback.format_exc(limit=6))
            return case.finish()


@dataclass
class Outcome:
    number: int
    title: str
    row: str
    profile: str
    checks: list[tuple[str, bool, str]]
    gaps: list[str]
    notes: list[str]
    metrics: Metrics
    survival_detail: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)

    @property
    def failed_checks(self) -> list[str]:
        return [f"{name}: {detail}" if detail else name for name, ok, detail in self.checks if not ok]

    @property
    def violations(self) -> dict[str, str]:
        return self.metrics.violations()

    @property
    def passed(self) -> bool:
        return not self.failed_checks and not self.violations

    def failure_text(self) -> str:
        parts = [*self.failed_checks, *(f"{k}: {v}" for k, v in self.violations.items())]
        return "; ".join(parts)

    def evidence_detail(self, limit: int = 7900) -> str:
        """Valid JSON under *limit* characters — shrink the checks before truncating the string."""

        def _payload(detail_cap: int | None) -> dict[str, Any]:
            if detail_cap is None:
                checks: Any = {"checks_omitted": len(self.checks), "checks_failed": len(self.failed_checks)}
            else:
                checks = [{"name": n, "ok": ok, "detail": d[:detail_cap]} for n, ok, d in self.checks]
            return {
                "scenario": self.number,
                "title": self.title,
                "plan_row": self.row,
                "metrics": self.metrics.as_dict(),
                "checks": checks,
                "survival": self.survival_detail,
                "production_gaps": self.gaps,
                "notes": self.notes,
            }

        for detail_cap in (600, 120, 0, None):
            text = json.dumps(_payload(detail_cap), sort_keys=True)
            if len(text) <= limit:
                return text
        return json.dumps(_payload(None), sort_keys=True)[:limit]


    def title_for_finding(self) -> str:
        state = "holds" if self.passed else "regressed"
        return f"SwarmBench {self.number:02d} {state}: {self.title}"[:200]

    def repro(self) -> str:
        return (
            "python -m pytest packages/plugin/tests/swarmbench "
            f"-q -k scenario_{self.number:02d}"
        )


def require(condition: Any, message: str) -> None:
    """Fail the scenario body with a readable message (turns into a failed check)."""
    if not condition:
        raise AssertionError(message)


def as_json(payload: Any, limit: int = 4000) -> str:
    try:
        return json.dumps(payload, indent=2, sort_keys=True, default=str)[:limit]
    except (TypeError, ValueError):
        return repr(payload)[:limit]


def sel(room: Room, name: str) -> dict[str, Any]:
    return dict(room.lane_steps().get(name) or {})


def tool_payload(room: Room, member: str, tool: str, args: Mapping[str, Any]) -> dict[str, Any]:
    return room.act(member, tool, dict(args))
