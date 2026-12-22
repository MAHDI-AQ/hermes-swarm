"""Wave 30.1B — Concurrent ``@coder || @spec_test_author`` overlap and pre-computed verify bundle.

This module owns the Pod B half of the v0.30 speed physics:

* :func:`plan_parallel_verify` decides when a scope launches with concrete
  requirements/interfaces (pinned verbatim spec file, CLI contract, schema, API
  spec, or a ``DESIGN_CONTRACT`` with ``requires_verdict=True`` and at most two
  cohesive builder slices) and therefore deserves a concurrent black-box
  obligation-test author.
* :func:`maybe_dispatch_spec_tester` spawns the lightweight read-only
  ``@spec_test_author`` burst at ``t = 0`` (concurrently with ``@coder``) into an
  isolated scratch workspace.  It reuses an existing role profile (``researcher``)
  whose allowed paths are restricted to the scratch directory; it never edits a
  role profile table and never touches project source.
* :func:`precompute_verify_bundle` runs deterministic Python (< 3 s, zero LLM
  tokens) once builder worktree edits exist: the builder's declared
  ``evidence_cmd`` / unit suite, a pre-written ``obligation_probe.py`` when
  present, ``git diff --stat`` + a bounded unified diff, and the test-integrity
  tamper scan.  The result is a frozen :class:`PrecomputedVerifyBundle`.
* :func:`bundle_to_packet_fields` / :func:`bundle_from_packet_fields` round-trip
  the bundle through JSON-safe step packet fields, and
  :func:`render_verify_bundle` renders the compact judge prompt section that
  carries the *already executed in Python* transcripts.
* **Short-circuit helper for Pod A:** :func:`short_circuit_retry_decision`
  (alias :func:`should_short_circuit_retry`) inspects a pre-computed bundle and
  returns a deterministic routing decision.  Call it right after
  :func:`precompute_verify_bundle`: a clear builder-test or obligation-probe
  failure returns ``{"short_circuit": True, "retry": True, "route": "builder",
  "failure_text": ...}`` so the exact failing traceback can be routed straight
  back to ``@coder`` without burning a verifier LLM turn; ``short_circuit=False``
  means wake ``@verifier`` with the rendered bundle.

Everything here is stdlib-only and fail-safe: public entry points never raise.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

def _load_verify_contracts() -> Any:
    """Resolve ``verify_contracts`` canonically so ``isinstance(..., PrecomputedVerifyBundle)`` never splits."""
    try:  # package import (production + _kit loader)
        from . import verify_contracts as _mod

        return _mod
    except Exception:
        pass
    contracts_path = (Path(__file__).resolve().parent / "verify_contracts.py").resolve()
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        mfile = getattr(mod, "__file__", None)
        if not mfile or os.path.basename(str(mfile)) != "verify_contracts.py":
            continue
        try:
            if Path(mfile).resolve() == contracts_path:
                return mod
        except Exception:
            continue
    for mod_name in ("_runner.verify_contracts", "verify_contracts"):
        try:
            return importlib.import_module(mod_name)
        except Exception:
            continue
    spec = importlib.util.spec_from_file_location("_runner.verify_contracts", contracts_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_runner.verify_contracts"] = mod
    spec.loader.exec_module(mod)
    return mod


_verify_contracts = _load_verify_contracts()
ParallelVerifyPlan = _verify_contracts.ParallelVerifyPlan
PrecomputedVerifyBundle = _verify_contracts.PrecomputedVerifyBundle

__all__ = [
    "plan_parallel_verify",
    "maybe_dispatch_spec_tester",
    "precompute_verify_bundle",
    "bundle_to_packet_fields",
    "bundle_from_packet_fields",
    "render_verify_bundle",
    "short_circuit_retry_decision",
    "should_short_circuit_retry",
    "SPEC_TEST_AUTHOR_LANE",
    "SPEC_TEST_AUTHOR_ROLE_PROFILE",
    "OBLIGATION_PROBE_FILENAME",
    "PROBE_MAX_TOOL_CALLS",
]

SPEC_TEST_AUTHOR_LANE = "spec_test_author"
SPEC_TEST_AUTHOR_ROLE_PROFILE = "researcher"
OBLIGATION_PROBE_FILENAME = "obligation_probe.py"
PROBE_MAX_TOOL_CALLS = 0  # 0 = unlimited (VER-REDESIGN-01; opt in explicitly via config)
PROBE_MIN_TOOL_CALLS = 0

MAX_DIFF_CHARS = 20_000
MAX_STAT_CHARS = 4_000
MAX_TEST_OUTPUT_CHARS = 6_000
MAX_PROBE_OUTPUT_CHARS = 6_000
MAX_PASSING_TEST_OUTPUT_CHARS = 800
MAX_SPEC_FILE_CHARS = 16_000
MAX_SPEC_TOTAL_CHARS = 56_000
DEFAULT_CMD_TIMEOUT_S = 25.0
DEFAULT_PROBE_TIMEOUT_S = 20.0
DEFAULT_GIT_TIMEOUT_S = 20.0

_SPEC_PATH_KEYS: tuple[str, ...] = (
    "pin_sources",
    "spec_sources",
    "spec_file",
    "spec_path",
    "spec_file_path",
    "requirements_file",
    "requirements_path",
    "api_spec",
    "api_spec_path",
    "openapi",
    "openapi_path",
    "schema_file",
    "schema_path",
    "cli_contract_path",
    "contract_file",
    "contract_path",
)
_SPEC_INLINE_KEYS: tuple[str, ...] = (
    "cli_contract",
    "cli_spec",
    "api_spec_text",
    "openapi_text",
    "json_schema",
    "schema_definition",
)
_DESIGN_CONTRACT_KEYS: tuple[str, ...] = ("design_contract", "DESIGN_CONTRACT")
_SPEC_LOOKS_LIKE_PATH_RE = re.compile(
    r"(?:[/\\])|\.(?:md|markdown|txt|rst|json|ya?ml|toml|ini|cfg|spec|contract)\b",
    re.I,
)
try:
    from _policies.profiles import (
        COORDINATOR_ROLE_NAMES as _COORDINATOR_ROLE_NAMES,
        JUDGE_ROLE_NAMES as _JUDGE_ROLE_NAMES,
    )
except Exception:
    try:
        from .._policies.profiles import (  # type: ignore[no-redef]
            COORDINATOR_ROLE_NAMES as _COORDINATOR_ROLE_NAMES,
            JUDGE_ROLE_NAMES as _JUDGE_ROLE_NAMES,
        )
    except Exception:
        _JUDGE_ROLE_NAMES = frozenset(
            {"verifier", "critic", "breaker", "auditor", "security", "judge", "reviewer", "warden"}
        )
        _COORDINATOR_ROLE_NAMES = frozenset({"coordinator", "orchestrator", "manager"})


# ---------------------------------------------------------------------------
# tolerant module / data helpers
# ---------------------------------------------------------------------------


def _load_bus() -> Any:
    """Resolve the plugin bus module in package, _kit-loaded and bare modes."""
    with contextlib.suppress(Exception):
        from .. import bus as _bus  # type: ignore

        return _bus
    with contextlib.suppress(Exception):
        import bus as _bus  # type: ignore

        return _bus
    for name, mod in list(sys.modules.items()):
        if name.endswith(".bus") or name == "bus":
            if str(getattr(mod, "__file__", "")).replace("\\", "/").endswith("/bus.py"):
                return mod
    return None


def _load_bus_attr(name: str, default: Any = None) -> Any:
    bus = _load_bus()
    if bus is None:
        return default
    return getattr(bus, name, default)


def _load_work_packet() -> Any:
    with contextlib.suppress(Exception):
        from . import work_packet as mod  # type: ignore

        return mod
    with contextlib.suppress(Exception):
        import work_packet as mod  # type: ignore

        return mod
    return None


def _jload(raw: Any, default: Any = None) -> Any:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (list, tuple)):
        return list(raw)
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return default
        try:
            val = json.loads(txt)
            return val if val is not None else default
        except Exception:
            return default
    return default


def _as_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return dict(obj)
    if hasattr(obj, "keys"):
        with contextlib.suppress(Exception):
            return {k: obj[k] for k in obj.keys()}
    return {}


def _scope_spec(scope: Any) -> dict[str, Any]:
    """Return the scope's ``loop_spec`` dict from either JSON text or a direct mapping."""
    sc = _as_dict(scope)
    spec = _jload(sc.get("loop_spec_json"), None)
    if isinstance(spec, dict):
        return spec
    direct = _jload(sc.get("loop_spec"), None)
    if isinstance(direct, dict):
        return direct
    return {}


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    txt = str(value or "").strip().lower()
    return txt in ("1", "true", "yes", "y", "on", "required")


def _profile_for(role: str) -> Any:
    """Resolve a role profile without importing heavy runner state early."""
    bus = _load_bus()
    policies = getattr(bus, "_policies", None) if bus is not None else None
    fn = getattr(policies, "resolve_role_profile", None) if policies is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return fn(str(role or "coder"))
    with contextlib.suppress(Exception):
        from .. import policies as pol  # type: ignore

        return pol.resolve_role_profile(str(role or "coder"))
    return None


def _is_coordinator_role(role: str) -> bool:
    low = str(role or "").strip().lower()
    if low in _COORDINATOR_ROLE_NAMES:
        return True
    bus = _load_bus()
    policies = getattr(bus, "_policies", None) if bus is not None else None
    fn = getattr(policies, "is_coordinator_role", None) if policies is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(low))
    return False


def _is_judge_role(role: str) -> bool:
    low = str(role or "").strip().lower()
    if low in _JUDGE_ROLE_NAMES:
        return True
    prof = _profile_for(low)
    return bool(getattr(prof, "can_judge", False))


def _is_builder_step(step: dict[str, Any]) -> bool:
    pkt = _jload(step.get("work_packet_json"), {})
    if not isinstance(pkt, dict):
        pkt = {}
    if pkt.get("spec_test_author") or str(pkt.get("role") or "").strip().lower() == SPEC_TEST_AUTHOR_LANE:
        return False
    role = str(step.get("role_profile") or pkt.get("role") or "coder").strip().lower()
    if role == SPEC_TEST_AUTHOR_LANE:
        return False
    status = str(step.get("status") or "pending").strip().lower()
    if status in ("skipped", "cancelled", "canceled") or pkt.get("cancelled"):
        return False
    prof = _profile_for(role)
    if prof is not None:
        if bool(getattr(prof, "can_judge", False)):
            return False
        if _is_coordinator_role(str(getattr(prof, "name", role))):
            return False
        return bool(getattr(prof, "allow_write_by_default", False))
    if _is_judge_role(role) or _is_coordinator_role(role):
        return False
    return role not in ("researcher", "documenter", "analyst", "synthesizer", "librarian")


def _step_row(conn: Any, scope_id: str, step: Any) -> dict[str, Any] | None:
    if isinstance(step, dict):
        return dict(step)
    sid = int(step or 0)
    if sid <= 0:
        return None
    bus = _load_bus()
    fn = getattr(bus, "step_get", None) if bus is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            row = fn(conn, scope_id, sid)
            if isinstance(row, dict):
                return row
    with contextlib.suppress(Exception):
        r = conn.execute("SELECT * FROM steps WHERE scope_id=? AND step_id=?", (scope_id, sid)).fetchone()
        if r is not None:
            return dict(r)
    return None


def _steps_for_scope(conn: Any, scope_id: str, steps: Any = None) -> list[dict[str, Any]]:
    if isinstance(steps, (list, tuple)) and steps:
        out = [s for s in (_step_row(conn, scope_id, x) for x in steps) if isinstance(s, dict)]
        if out:
            return out
    bus = _load_bus()
    fn = getattr(bus, "step_list", None) if bus is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            rows = fn(conn, scope_id)
            if isinstance(rows, list):
                return [dict(r) for r in rows if isinstance(r, dict)]
    with contextlib.suppress(Exception):
        rows = conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
        return [dict(r) for r in rows]
    return []


def _scope_row(conn: Any, scope: Any, scope_id: str = "") -> dict[str, Any]:
    sc = _as_dict(scope)
    if sc:
        return sc
    sid = str(scope_id or "").strip()
    if sid:
        bus = _load_bus()
        fn = getattr(bus, "scope_get", None) if bus is not None else None
        if callable(fn):
            with contextlib.suppress(Exception):
                row = fn(conn, sid)
                if isinstance(row, dict):
                    return row
        with contextlib.suppress(Exception):
            r = conn.execute("SELECT * FROM scopes WHERE scope_id=?", (sid,)).fetchone()
            if r is not None:
                return dict(r)
    return {}


def _project_root_of(scope: dict[str, Any], steps: list[dict[str, Any]] | None = None) -> str:
    spec = _scope_spec(scope)
    cand = str(spec.get("project_root") or scope.get("project_root") or spec.get("cwd") or "").strip()
    if cand:
        return cand
    for st in steps or []:
        pkt = _jload((st or {}).get("work_packet_json"), {})
        if isinstance(pkt, dict):
            val = str(pkt.get("project_root") or pkt.get("cwd") or "").strip()
            if val:
                return val
    return ""


def _path_from_entry(raw: Any) -> str:
    if isinstance(raw, dict):
        for key in ("path", "file", "source", "src", "href"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""
    if isinstance(raw, (str, os.PathLike)):
        return str(raw).strip()
    return ""


def _resolve_spec_path(raw: str, project_root: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    p = Path(txt)
    if not p.is_absolute():
        if project_root:
            p = Path(project_root) / p
    with contextlib.suppress(OSError):
        if p.is_file():
            return str(p.resolve())
    return ""


def _collect_spec_sources(scope: dict[str, Any], steps: list[dict[str, Any]]) -> tuple[list[str], bool, bool, str]:
    """Return ``(spec_paths, concrete_interface, design_contract_requires_verdict, project_root)``."""
    spec = _scope_spec(scope)
    project_root = _project_root_of(scope, steps)
    packets: list[dict[str, Any]] = []
    for st in steps:
        pkt = _jload((st or {}).get("work_packet_json"), {})
        if isinstance(pkt, dict):
            packets.append(pkt)
    found: list[str] = []
    seen: set[str] = set()

    def _add_entry(entry: Any) -> None:
        raw = _path_from_entry(entry)
        if not raw:
            return
        resolved = _resolve_spec_path(raw, project_root)
        if not resolved:
            return
        key = os.path.normcase(resolved)
        if key in seen:
            return
        seen.add(key)
        found.append(resolved)

    concrete = False
    requires_verdict = False
    has_design_contract = False

    containers: list[dict[str, Any]] = [scope, spec, *packets]
    for container in containers:
        for key in _SPEC_PATH_KEYS:
            val = container.get(key)
            if val is None:
                continue
            if isinstance(val, (list, tuple, set)):
                for entry in val:
                    _add_entry(entry)
            else:
                _add_entry(val)
        for key in _SPEC_INLINE_KEYS:
            val = container.get(key)
            if val is None:
                continue
            if isinstance(val, str):
                txt = val.strip()
                if not txt:
                    continue
                resolved = _resolve_spec_path(txt, project_root)
                if resolved:
                    _add_entry(resolved)
                else:
                    concrete = True
            elif isinstance(val, (dict, list, tuple)) and val:
                concrete = True
        for key in _DESIGN_CONTRACT_KEYS:
            val = container.get(key)
            if val is None or val is False or val == "":
                continue
            if isinstance(val, dict):
                if not val:
                    continue
                has_design_contract = True
                if _truthy(
                    val.get("requires_verdict", val.get("requires_verdicts", val.get("verdict_required")))
                ):
                    requires_verdict = True
            elif isinstance(val, str):
                if not val.strip():
                    continue
                has_design_contract = True
                if re.search(r"requires_verdict\s*[:=]\s*(?:true|1|yes|required)\b", val, re.I):
                    requires_verdict = True
            else:
                has_design_contract = bool(val)
        if container is spec and _truthy(container.get("requires_verdict")):
            requires_verdict = True

    if found:
        concrete = True
    if has_design_contract and requires_verdict:
        concrete = True
    return found, concrete, bool(has_design_contract and requires_verdict), project_root


def _spec_tester_step(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    for st in steps:
        pkt = _jload((st or {}).get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            pkt = {}
        lane = str(st.get("lane_key") or st.get("name") or "").strip().lower()
        if (
            pkt.get("spec_test_author")
            or str(pkt.get("role") or "").strip().lower() == SPEC_TEST_AUTHOR_LANE
            or lane == SPEC_TEST_AUTHOR_LANE
        ):
            return dict(st)
    return None


# ---------------------------------------------------------------------------
# frozen seam 1: plan_parallel_verify
# ---------------------------------------------------------------------------


def _explicit_adversarial_posture(scope: Mapping[str, Any], step_rows: list[dict[str, Any]]) -> bool:
    """True only when adversarial posture or spec-tester opt-in is explicitly declared."""
    spec = _scope_spec(dict(scope))
    containers: list[dict[str, Any]] = [dict(scope), spec]
    admission = spec.get("admission")
    if isinstance(admission, dict) and admission.get("allow_spec_tester") is True:
        return True
    for container in containers:
        posture = str(container.get("posture") or container.get("verification_posture") or "").strip().lower()
        if posture == "adversarial":
            return True
        for flag in ("allow_spec_tester", "enable_spec_tester", "parallel_spec_tester"):
            val = container.get(flag)
            if val is True or str(val or "").strip().lower() in ("1", "true", "yes", "on"):
                return True
    for st in step_rows or ():
        pkt = _jload((st or {}).get("work_packet_json"), {})
        if isinstance(pkt, dict):
            if str(pkt.get("posture") or pkt.get("verification_posture") or "").strip().lower() == "adversarial":
                return True
            if pkt.get("enable_spec_tester") is True or pkt.get("allow_spec_tester") is True:
                return True
    return False


def _summarize_passing_output(text: Any, limit: int = MAX_PASSING_TEST_OUTPUT_CHARS) -> str:
    """Trim noisy green test stdout to concise summary lines while keeping failures intact."""
    raw = str(text or "").strip()
    if len(raw) <= limit:
        return raw
    lines = raw.splitlines()
    # Keep last few non-empty summary lines (e.g., pytest '42 passed in 0.8s').
    tail_lines = [ln for ln in lines[-12:] if ln.strip()]
    tail = "\n".join(tail_lines)
    if len(tail) >= limit:
        return tail[-limit:]
    head_budget = max(80, limit - len(tail) - 48)
    head = "\n".join(lines[:3])[:head_budget].rstrip()
    omitted = max(0, len(raw) - len(head) - len(tail))
    return f"{head}\n...[passing output trimmed: {omitted} chars]...\n{tail}"


def _workspace_hygiene_warnings(candidate_dir: str) -> tuple[str, ...]:
    """Flag accidental untracked ``.swarm/`` plugin state inside a candidate worktree."""
    if not candidate_dir or not os.path.isdir(candidate_dir):
        return ()
    swarm_dir = Path(candidate_dir) / ".swarm"
    if not swarm_dir.exists():
        return ()
    # Only warn if untracked in git (don't penalize repos with committed .swarm/ fixtures).
    rc, status_txt, _ = _git(candidate_dir, ["status", "--porcelain", "--", ".swarm"], timeout=5.0)
    if rc == 0 and any(ln.startswith("??") for ln in (status_txt or "").splitlines()):
        return ("workspace_hygiene: untracked .swarm/ directory left inside candidate worktree",)
    return ()


def plan_parallel_verify(conn: Any, scope: Any, steps: Any) -> ParallelVerifyPlan:
    """Decide whether this launch should run ``@coder || @spec_test_author`` at t=0.

    v0.31.0 Razor default: disabled unless explicit adversarial posture
    (``posture="adversarial"`` or explicit ``enable_spec_tester``/``allow_spec_tester``
    opt-in) is declared alongside concrete requirements and at most two cohesive
    builder slices. Never raises.
    """
    try:
        scope_id = str(_as_dict(scope).get("scope_id") or "").strip()
        sc = _scope_row(conn, scope, scope_id)
        step_rows = _steps_for_scope(conn, str(sc.get("scope_id") or scope_id), steps)
        spec_sources, concrete, dc_requires_verdict, _project_root = _collect_spec_sources(sc, step_rows)
        if not _explicit_adversarial_posture(sc, step_rows):
            return ParallelVerifyPlan(enabled=False, spec_sources=tuple(spec_sources), spec_tester_step_id=None)
        builders = [st for st in step_rows if _is_builder_step(st)]
        if not concrete:
            return ParallelVerifyPlan(enabled=False, spec_sources=tuple(spec_sources), spec_tester_step_id=None)
        if not (1 <= len(builders) <= 2):
            return ParallelVerifyPlan(enabled=False, spec_sources=tuple(spec_sources), spec_tester_step_id=None)
        existing = _spec_tester_step(step_rows)
        existing_id = int(existing.get("step_id") or 0) if isinstance(existing, dict) else None
        # A requires_verdict design contract is also valid concrete interface evidence;
        # keep the variable referenced so static analyzers see the decision input.
        _ = dc_requires_verdict
        return ParallelVerifyPlan(
            enabled=True,
            spec_sources=tuple(spec_sources),
            spec_tester_step_id=existing_id if existing_id and existing_id > 0 else None,
        )
    except Exception:
        return ParallelVerifyPlan()


# ---------------------------------------------------------------------------
# scope scratch + spec brief helpers
# ---------------------------------------------------------------------------


def _safe_slug(value: str, fallback: str = "scope") -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(value or "").strip())
    return cleaned.strip("_-.") or fallback


def scope_scratch_dir(scope: Any, conn: Any = None, scope_id: str = "", lane_key: str = SPEC_TEST_AUTHOR_LANE) -> str:
    """Resolve (without creating) the isolated scope scratch directory.

    Priority: explicit ``loop_spec`` scratch keys (``scope_scratch`` /
    ``scope_scratch_dir`` / ``spec_probe_dir`` / ``obligation_scratch_dir`` /
    ``scratch_dir``), then the bus owner-partitioned scratch root, then a
    hermetic per-scope temp fallback.
    """
    sc = _as_dict(scope)
    sid = str(scope_id or sc.get("scope_id") or "").strip()
    spec = _scope_spec(sc)
    for key in ("scope_scratch", "scope_scratch_dir", "spec_probe_dir", "obligation_scratch_dir", "scratch_dir"):
        raw = spec.get(key) or sc.get(key)
        if isinstance(raw, str) and raw.strip():
            return str(Path(raw.strip()))
    bus = _load_bus()
    fn = getattr(bus, "scratch_root_for_owner", None) if bus is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            owner = str(sc.get("owner_session") or "").strip()
            return str(fn(owner, sid or "scope", lane_key))
    home = str(os.environ.get("HERMES_HOME") or "").strip()
    base = Path(home) / "cache" / "scratch" if home else Path(tempfile.gettempdir()) / "hermes-swarm-scratch"
    return str(base / _safe_slug(sid or "scope"))


def _probe_path_for_scope(scope: Any, conn: Any, scope_id: str) -> str:
    scratch = scope_scratch_dir(scope, conn, scope_id)
    return os.path.join(scratch, OBLIGATION_PROBE_FILENAME)


def _read_spec_text(spec_sources: tuple[str, ...] | list[str]) -> str:
    chunks: list[str] = []
    total = 0
    for raw in spec_sources or ():
        path = str(raw or "").strip()
        if not path:
            continue
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        text = text.strip()
        if not text:
            continue
        room = max(0, MAX_SPEC_TOTAL_CHARS - total)
        if room <= 0:
            break
        snippet = text[: min(MAX_SPEC_FILE_CHARS, room)]
        block = f"--- PINNED SPEC (verbatim): {path} ---\n{snippet}"
        chunks.append(block)
        total += len(block)
    return "\n\n".join(chunks)


def _spec_requirement_notes(scope: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    """Inline concrete requirements (CLI contract / schema / API / DESIGN_CONTRACT) for the brief."""
    spec = _scope_spec(scope)
    notes: list[str] = []
    containers: list[dict[str, Any]] = [spec]
    for st in steps:
        pkt = _jload((st or {}).get("work_packet_json"), {})
        if isinstance(pkt, dict):
            containers.append(pkt)
    seen: set[str] = set()
    for container in containers:
        for key in ("cli_contract", "cli_spec", "api_spec_text", "openapi_text", "json_schema", "schema_definition") + _DESIGN_CONTRACT_KEYS:
            val = container.get(key)
            if val is None or val is False or val == "":
                continue
            if isinstance(val, (dict, list, tuple)):
                try:
                    text = json.dumps(val, ensure_ascii=False, sort_keys=True)
                except Exception:
                    text = str(val)
            else:
                text = str(val)
            text = text.strip()
            if not text:
                continue
            block = f"{key}: {text[:4000]}"
            if block in seen:
                continue
            seen.add(block)
            notes.append(block)
    return "\n".join(notes)[:12_000]


def _spec_test_author_brief(
    *,
    probe_path: str,
    scratch_dir: str,
    spec_sources: tuple[str, ...] | list[str],
    scope: dict[str, Any],
    steps: list[dict[str, Any]],
) -> str:
    specs = _read_spec_text(spec_sources)
    notes = _spec_requirement_notes(scope, steps)
    spec_block = specs or "(No standalone spec file was found; derive every obligation from the contract below.)"
    contract_block = ("\n\nConcrete requirements/interfaces:\n" + notes) if notes else ""
    return (
        "Scratch-write-only @spec_test_author burst — run concurrently with @coder at t=0.\n"
        f"Author a standalone black-box Obligation & Precedence Probe at: {probe_path}\n"
        f"Work only inside your isolated scratch workspace ({scratch_dir}); never read from or edit the project source tree.\n\n"
        "Tool budget: at most 6 tool calls (target 4-6). Do not explore the repo, do not read project source, "
        "do not write extra files: write the probe in one write_file call, optionally run one smoke check, "
        "then finish with a single hive_submit.\n\n"
        "Probe contract (strict):\n"
        "- Standalone Python script, stdlib only, runnable as `python obligation_probe.py <candidate_dir>` "
        "(the candidate tree is also passed as the first argument and cwd).\n"
        "- Exit code 0 iff every obligation below holds on the candidate tree; non-zero with a clear "
        "message naming the violated obligation, input, observed value and expected behavior otherwise.\n"
        "- Cover every requirement, error code, boundary and multi-violation error precedence: when one input "
        "violates two rules at once, assert the implementation reports the error for the rule that comes first "
        "in the spec's stated sequential order (never a later condition pre-scanned out of order).\n"
        "- Keep it deterministic and fast (no network, no sleeps > 0.2s, no massive fuzzing); inspect/import "
        "the candidate only from the supplied candidate_dir.\n\n"
        "Pinned verbatim spec:\n" + spec_block + contract_block
    )


def maybe_dispatch_spec_tester(
    ctx: Any,
    conn: Any,
    scope: Any,
    scope_id: str,
    builders: Any,
    plan: ParallelVerifyPlan | None = None,
) -> dict[str, Any] | None:
    """Spawn the lightweight ``@spec_test_author`` lane at t=0 (concurrent with @coder).

    Returns the dispatch result dict, or ``None`` when the plan is disabled or the
    lane already exists.  Reuses the existing ``researcher`` role profile with
    ``allowed_paths`` restricted to the isolated scratch directory.
    """
    try:
        sid = str(scope_id or _as_dict(scope).get("scope_id") or "").strip()
        if not sid:
            return None
        sc = _scope_row(conn, scope, sid)
        step_rows = _steps_for_scope(conn, sid)
        if plan is None:
            plan = plan_parallel_verify(conn, sc, step_rows)
        if not plan.enabled:
            return None
        existing = _spec_tester_step(step_rows)
        scratch_dir = scope_scratch_dir(sc, conn, sid)
        probe_path = os.path.join(scratch_dir, OBLIGATION_PROBE_FILENAME)
        if existing is not None:
            status = str(existing.get("status") or "pending").lower()
            existing_pkt = _jload(existing.get("work_packet_json"), {}) or {}
            if isinstance(existing_pkt, dict) and existing_pkt.get("obligation_probe_path"):
                probe_path = str(existing_pkt.get("obligation_probe_path"))
                scratch_dir = str(Path(probe_path).parent)
            if status in ("active", "waiting", "done") or str(existing.get("child_session") or "").strip():
                return {
                    "ok": True,
                    "already_dispatched": True,
                    "action": "spec_test_author_existing",
                    "scope_id": sid,
                    "step_id": int(existing.get("step_id") or 0),
                    "lane_key": SPEC_TEST_AUTHOR_LANE,
                    "role_profile": SPEC_TEST_AUTHOR_ROLE_PROFILE,
                    "obligation_probe_path": probe_path,
                    "spec_sources": list(plan.spec_sources),
                    "probe_tool_call_budget": {"min": PROBE_MIN_TOOL_CALLS, "max": PROBE_MAX_TOOL_CALLS},
                    "spawn": None,
                }
            step_id = int(existing.get("step_id") or 0)
        else:
            step_id = 0

        with contextlib.suppress(OSError):
            os.makedirs(scratch_dir, exist_ok=True)

        if step_id <= 0:
            brief = _spec_test_author_brief(
                probe_path=probe_path,
                scratch_dir=scratch_dir,
                spec_sources=plan.spec_sources,
                scope=sc,
                steps=step_rows,
            )
            packet: dict[str, Any] = {
                "role": SPEC_TEST_AUTHOR_LANE,
                "spec_test_author": True,
                "objective": brief,
                "spec_sources": list(plan.spec_sources),
                "obligation_probe_path": probe_path,
                "probe_tool_call_budget": {"min": PROBE_MIN_TOOL_CALLS, "max": PROBE_MAX_TOOL_CALLS},
                "max_tool_calls": PROBE_MAX_TOOL_CALLS,
                "scratch_dir": scratch_dir,
                "workspace_root": scratch_dir,
                "worktree_path": scratch_dir,
                "cwd": scratch_dir,
                "read_only": False,
                "allowed_paths": [scratch_dir, os.path.join(scratch_dir, "*"), probe_path],
                "project_source_read_only": True,
                "isolation": "scratch_only",
            }
            project_root = _project_root_of(sc, step_rows)
            if project_root:
                packet["project_root"] = project_root
            spec = _scope_spec(sc)
            if isinstance(spec, dict):
                for key in ("base_sha", "git_base_sha"):
                    if spec.get(key):
                        packet["base_sha"] = str(spec[key])
                        break
            step_create = _load_bus_attr("step_create")
            if not callable(step_create):
                return None
            step_id = int(
                step_create(
                    conn,
                    sid,
                    SPEC_TEST_AUTHOR_LANE,
                    role_profile=SPEC_TEST_AUTHOR_ROLE_PROFILE,
                    lane_key=SPEC_TEST_AUTHOR_LANE,
                    work_packet=packet,
                    requires_verdict=0,
                    evidence_cmd="",
                )
                or 0
            )
            if step_id <= 0:
                return None

        try:
            spawn_res = _spawn_step(ctx, conn, sid, int(step_id))
        except Exception as exc:
            spawn_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {
            "ok": not (isinstance(spawn_res, dict) and spawn_res.get("ok") is False),
            "action": "spec_test_author_dispatched",
            "scope_id": sid,
            "step_id": int(step_id),
            "lane_key": SPEC_TEST_AUTHOR_LANE,
            "role_profile": SPEC_TEST_AUTHOR_ROLE_PROFILE,
            "obligation_probe_path": probe_path,
            "scratch_dir": scratch_dir,
            "spec_sources": list(plan.spec_sources),
            "probe_tool_call_budget": {"min": PROBE_MIN_TOOL_CALLS, "max": PROBE_MAX_TOOL_CALLS},
            "allowed_paths": [scratch_dir, os.path.join(scratch_dir, "*"), probe_path],
            "spawn": spawn_res,
        }
    except Exception as exc:
        return {"ok": False, "action": "spec_test_author_dispatch_failed", "error": f"{type(exc).__name__}: {exc}"}


def _spawn_step(ctx: Any, conn: Any, scope_id: str, step_id: int) -> dict[str, Any]:
    """Indirection over ``spawn.spawn_step`` so tests can simulate overlapping dispatch."""
    try:
        from .spawn import spawn_step  # type: ignore
    except Exception:
        spawn_step = None
    if spawn_step is None:
        with contextlib.suppress(Exception):
            import spawn as mod  # type: ignore

            spawn_step = getattr(mod, "spawn_step", None)
    if spawn_step is None:
        return {"ok": False, "error": "spawn_step unavailable"}
    return spawn_step(ctx, conn, scope_id, int(step_id))


# ---------------------------------------------------------------------------
# frozen seam 2: deterministic Python pre-computation bundle
# ---------------------------------------------------------------------------


def _scrubbed_git_env() -> dict[str, str]:
    drop = {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX",
        "GIT_IMPLICIT_WORK_TREE", "GIT_SUPER_PREFIX",
    }
    env = {str(k): str(v) for k, v in os.environ.items() if str(k).upper() not in drop}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(cwd: str, args: list[str], *, timeout: float = DEFAULT_GIT_TIMEOUT_S) -> tuple[int, str, str]:
    if not cwd:
        return -1, "", "no cwd"
    exe = shutil.which("git") or "git"
    cmd = [exe, "-c", "core.quotepath=false"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": max(1.0, float(timeout)),
        "env": _scrubbed_git_env(),
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(cmd, **kw)
        return int(proc.returncode), proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", f"git timeout after {timeout}s"
    except Exception as exc:
        return -1, "", f"{type(exc).__name__}: {exc}"


def _bounded_output(text: Any, limit: int = 6000) -> str:
    raw = str(text or "")
    if len(raw) <= limit:
        return raw
    head = max(400, limit // 4)
    tail = max(400, limit - head - 40)
    return raw[:head] + "\n...[output truncated]...\n" + raw[-tail:]


def _bounded_diff(raw: str, limit: int = MAX_DIFF_CHARS) -> tuple[str, bool]:
    text = str(raw or "")
    if len(text) <= limit:
        return text, False
    kept = text[:limit].rstrip()
    for marker in ("\ndiff --git ", "\n@@ "):
        cut = kept.rfind(marker)
        if cut > limit // 2:
            kept = kept[:cut].rstrip()
            break
    return kept, True


def _test_integrity_findings(diff_text: str) -> tuple[str, ...]:
    wp = _load_work_packet()
    fn = getattr(wp, "test_integrity_findings", None) if wp is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return tuple(str(x) for x in (fn(diff_text) or []) if str(x).strip())
    return ()


def _candidate_context(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    target_step: Any,
    builders: Any,
) -> tuple[dict[str, Any] | None, str, str]:
    """Return ``(target_step_row, candidate_dir, project_root)``."""
    step_rows = _steps_for_scope(conn, scope_id)
    target = _step_row(conn, scope_id, target_step) if target_step is not None else None
    if target is not None:
        pkt = _jload(target.get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            pkt = {}
        role = str(target.get("role_profile") or "").strip().lower()
        if _is_judge_role(role):
            v_target = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
            if v_target > 0:
                real = _step_row(conn, scope_id, v_target)
                if real is not None:
                    target = real
    project_root = _project_root_of(scope, step_rows)
    cand_dir = ""
    if target is not None:
        pkt = _jload(target.get("work_packet_json"), {})
        if isinstance(pkt, dict):
            cand_dir = str(pkt.get("worktree_path") or pkt.get("candidate_dir") or "").strip()
            if not cand_dir:
                cs = str(target.get("child_session") or "").strip()
                if cs:
                    member_fn = _load_bus_attr("member_row")
                    if callable(member_fn):
                        with contextlib.suppress(Exception):
                            m = member_fn(conn, scope_id, cs) or {}
                            cand_dir = str(m.get("worktree_path") or "").strip()
    if not cand_dir:
        extra_steps: list[dict[str, Any]] = []
        if isinstance(builders, (list, tuple)):
            for b in builders:
                row = _step_row(conn, scope_id, b)
                if row is not None:
                    extra_steps.append(row)
        for st in extra_steps or step_rows:
            pkt = _jload(st.get("work_packet_json"), {})
            if isinstance(pkt, dict):
                wt = str(pkt.get("worktree_path") or "").strip()
                if wt:
                    cand_dir = wt
                    break
    if not cand_dir:
        cand_dir = project_root
    return target, cand_dir, project_root


def _quote_exe(exe: str) -> str:
    """Platform-safe executable quoting (list2cmdline on Windows cmd.exe, shlex.quote on POSIX)."""
    if os.name == "nt":
        return subprocess.list2cmdline([exe])
    return shlex.quote(exe)


def _run_builder_tests(cmd: str, candidate_dir: str, timeout_s: float) -> tuple[int, str]:
    if not cmd:
        return -1, ""
    if not candidate_dir or not os.path.isdir(candidate_dir):
        return -1, f"candidate directory not found: {candidate_dir}"
    exec_cmd = str(cmd)
    if shutil.which("python") is None:
        repl = _quote_exe(sys.executable) if sys.executable else "python3"
        exec_cmd = re.sub(r"(^|[;&|]\s*)python(?=\s|$)", lambda m: f"{m.group(1)}{repl}", exec_cmd)
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "CI": "1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONUTF8": "1",
    }
    run_kw: dict[str, Any] = {
        "shell": True,
        "cwd": str(candidate_dir),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": max(1.0, float(timeout_s)),
        "env": env,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        run_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc_obj = None
    try:
        proc_obj = subprocess.Popen(
            exec_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **{k: v for k, v in run_kw.items() if k not in ("capture_output", "timeout")},
        )
        stdout_s, stderr_s = proc_obj.communicate(timeout=max(1.0, float(timeout_s)))
        out = (stdout_s or "") + (("\n" + stderr_s) if stderr_s else "")
        return int(proc_obj.returncode or 0), _bounded_output(out, MAX_TEST_OUTPUT_CHARS)
    except subprocess.TimeoutExpired as exc:
        if proc_obj is not None:
            if os.name == "nt":
                tk_kw: dict[str, Any] = {
                    "capture_output": True,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "timeout": 5.0,
                    "check": False,
                }
                if hasattr(subprocess, "CREATE_NO_WINDOW"):
                    tk_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
                with contextlib.suppress(Exception):
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc_obj.pid)], **tk_kw)
            with contextlib.suppress(Exception):
                proc_obj.kill()
            with contextlib.suppress(Exception):
                proc_obj.communicate(timeout=2.0)
        partial = ""
        for stream in (exc.stdout, exc.stderr):
            if stream:
                partial += stream.decode("utf-8", "replace") if isinstance(stream, bytes) else str(stream)
        return 124, _bounded_output(f"timeout after {timeout_s}s\n{partial}", MAX_TEST_OUTPUT_CHARS)
    except Exception as exc:
        return -1, f"{type(exc).__name__}: {exc}"


def _run_obligation_probe(probe_path: str, candidate_dir: str, timeout_s: float) -> tuple[int, str]:
    if not probe_path or not os.path.isfile(probe_path):
        return -1, f"obligation probe not found: {probe_path}"
    if not candidate_dir or not os.path.isdir(candidate_dir):
        return -1, f"candidate directory not found: {candidate_dir}"
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "SWARM_OBLIGATION_PROBE": "1",
        "SWARM_CANDIDATE_DIR": str(candidate_dir),
    }
    try:
        p_kw: dict[str, Any] = {
            "cwd": str(candidate_dir),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": max(1.0, float(timeout_s)),
            "env": env,
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            p_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run([sys.executable, "-B", str(probe_path), str(candidate_dir)], **p_kw)
        out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return int(proc.returncode), _bounded_output(out, MAX_PROBE_OUTPUT_CHARS)
    except subprocess.TimeoutExpired as exc:
        partial = ""
        for stream in (exc.stdout, exc.stderr):
            if stream:
                partial += stream.decode("utf-8", "replace") if isinstance(stream, bytes) else str(stream)
        return 124, _bounded_output(f"timeout after {timeout_s}s\n{partial}", MAX_PROBE_OUTPUT_CHARS)
    except Exception as exc:
        return -1, f"{type(exc).__name__}: {exc}"


def _find_probe_path(
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    spec_step: Any,
    step_rows: list[dict[str, Any]],
) -> str:
    candidates: list[str] = []
    if spec_step is not None:
        row = _step_row(conn, scope_id, spec_step)
        if row is not None:
            pkt = _jload(row.get("work_packet_json"), {})
            if isinstance(pkt, dict):
                for key in ("obligation_probe_path", "probe_path"):
                    val = str(pkt.get(key) or "").strip()
                    if val:
                        candidates.append(val)
    spec_row = _spec_tester_step(step_rows)
    if spec_row is not None:
        pkt = _jload(spec_row.get("work_packet_json"), {})
        if isinstance(pkt, dict):
            for key in ("obligation_probe_path", "probe_path"):
                val = str(pkt.get(key) or "").strip()
                if val:
                    candidates.append(val)
    candidates.append(_probe_path_for_scope(scope, conn, scope_id))
    project_root = _project_root_of(scope, step_rows)
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw)
        if not p.is_absolute() and project_root:
            p = Path(project_root) / p
        if p.is_file():
            return str(p)
    return candidates[-1] if candidates else ""


def _collect_diff(
    candidate_dir: str,
    base_sha: str,
    *,
    timeout_s: float = DEFAULT_GIT_TIMEOUT_S,
) -> tuple[str, str, str, str]:
    """Return ``(diff_stat, unified_diff, full_scan_diff, candidate_head)``."""
    if not candidate_dir or not os.path.isdir(candidate_dir):
        return "", "", "", ""
    rc, head, _ = _git(candidate_dir, ["rev-parse", "HEAD"], timeout=timeout_s)
    head = head.strip() if rc == 0 else ""
    base = str(base_sha or "").strip()
    if not base and head:
        rc_mb, out_mb, _ = _git(candidate_dir, ["rev-parse", "--verify", "HEAD^"], timeout=timeout_s)
        if rc_mb == 0 and out_mb.strip():
            base = out_mb.strip()
    if not base and head:
        rc_mb, out_mb, _ = _git(candidate_dir, ["merge-base", "HEAD", "HEAD"], timeout=timeout_s)
        if rc_mb == 0 and out_mb.strip() and out_mb.strip() != head:
            base = out_mb.strip()
    rc_st, status_txt, _ = _git(candidate_dir, ["status", "--porcelain"], timeout=timeout_s)
    dirty = bool(rc_st == 0 and status_txt.strip())

    if not base and (head or dirty):
        # Diff everything staged/unstaged against the empty tree of an unborn repo.
        rc_stat, stat_txt, _ = _git(candidate_dir, ["diff", "--stat", "--no-color"], timeout=timeout_s)
        rc_diff, diff_txt, _ = _git(candidate_dir, ["diff", "-U2", "--no-color", "--no-ext-diff"], timeout=timeout_s)
        rc_scan, scan_txt, _ = _git(candidate_dir, ["diff", "-U0", "--no-color"], timeout=timeout_s)
        if rc_stat == 0 and rc_diff == 0 and diff_txt:
            return stat_txt[:MAX_STAT_CHARS].strip(), _bounded_diff(diff_txt)[0], scan_txt or diff_txt, head
        return stat_txt[:MAX_STAT_CHARS].strip(), _bounded_diff(diff_txt)[0], scan_txt or diff_txt, head

    if not base:
        return "", "", "", head

    if dirty:
        rc_stat, stat_txt, _ = _git(candidate_dir, ["diff", "--stat", "--no-color", base, "--"], timeout=timeout_s)
        rc_diff, diff_txt, _ = _git(
            candidate_dir, ["diff", "-U2", "--no-color", "--no-ext-diff", base, "--"], timeout=timeout_s
        )
        rc_scan, scan_txt, _ = _git(candidate_dir, ["diff", "-U0", "--no-color", base, "--"], timeout=timeout_s)
        # Include untracked new files (git diff omits them) so a dirty builder worktree
        # still presents the complete change to the verifier.
        rc_u, untracked, _ = _git(
            candidate_dir, ["ls-files", "--others", "--exclude-standard"], timeout=timeout_s
        )
        if rc_u == 0 and str(untracked or "").strip():
            added_diff: list[str] = []
            added_stat: list[str] = []
            for rel in str(untracked).splitlines()[:60]:
                rel = rel.strip().replace("\\", "/")
                if not rel:
                    continue
                fp = Path(candidate_dir) / rel
                try:
                    if not fp.is_file() or fp.stat().st_size > 400_000:
                        continue
                    body = fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                lines = body.splitlines()
                hunk = (
                    f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n"
                    f"@@ -0,0 +1,{max(1, len(lines))} @@\n"
                    + "".join(f"+{ln}\n" for ln in lines)
                )
                added_diff.append(hunk)
                added_stat.append(f" {rel} | {len(lines)} +")
            if added_diff:
                diff_txt = (str(diff_txt or "").rstrip("\n") + "\n" + "\n".join(added_diff)).lstrip("\n")
                scan_txt = (str(scan_txt or "").rstrip("\n") + "\n" + "\n".join(added_diff)).lstrip("\n")
                stat_txt = (str(stat_txt or "").rstrip("\n") + "\n" + "\n".join(added_stat)).lstrip("\n")
        if rc_diff != 0 and head:
            rc_stat, stat_txt, _ = _git(
                candidate_dir, ["diff", "--stat", "--no-color", f"{base}..{head}"], timeout=timeout_s
            )
            rc_diff, diff_txt, _ = _git(
                candidate_dir, ["diff", "-U2", "--no-color", "--no-ext-diff", f"{base}..{head}"], timeout=timeout_s
            )
            rc_scan, scan_txt, _ = _git(candidate_dir, ["diff", "-U0", "--no-color", f"{base}..{head}"], timeout=timeout_s)
    else:
        rc_stat, stat_txt, _ = _git(candidate_dir, ["diff", "--stat", "--no-color", f"{base}..{head}"], timeout=timeout_s)
        rc_diff, diff_txt, _ = _git(
            candidate_dir, ["diff", "-U2", "--no-color", "--no-ext-diff", f"{base}..{head}"], timeout=timeout_s
        )
        rc_scan, scan_txt, _ = _git(candidate_dir, ["diff", "-U0", "--no-color", f"{base}..{head}"], timeout=timeout_s)
    stat = stat_txt[:MAX_STAT_CHARS].strip() if rc_stat == 0 else ""
    diff = str(diff_txt or "") if rc_diff == 0 else ""
    scan = str(scan_txt or "") if rc_scan == 0 else ""
    bounded_diff, _clipped = _bounded_diff(diff)
    return stat, bounded_diff, scan or diff or bounded_diff, head


def _resolve_base_sha(scope: dict[str, Any], target: dict[str, Any] | None, builders: Any) -> str:
    spec = _scope_spec(scope)
    candidates: list[Any] = []
    if target is not None:
        pkt = _jload(target.get("work_packet_json"), {})
        if isinstance(pkt, dict):
            candidates.extend([pkt.get("base_sha"), pkt.get("git_base_sha")])
        candidates.append(target.get("git_base_sha"))
    candidates.extend([spec.get("base_sha"), spec.get("git_base_sha")])
    if isinstance(builders, (list, tuple)):
        for b in builders:
            if not isinstance(b, dict):
                continue
            pkt = _jload(b.get("work_packet_json"), {})
            if isinstance(pkt, dict):
                candidates.append(pkt.get("base_sha"))
            candidates.append(b.get("git_base_sha"))
    for val in candidates:
        txt = str(val or "").strip()
        if txt:
            return txt
    return ""


def _resolve_test_cmd(conn: Any, scope_id: str, scope: dict[str, Any], target: dict[str, Any] | None, builders: Any) -> str:
    cmds: list[str] = []
    if target is not None:
        pkt = _jload(target.get("work_packet_json"), {})
        if isinstance(pkt, dict):
            cmds.extend(
                [
                    target.get("evidence_cmd"),
                    pkt.get("evidence_cmd"),
                    pkt.get("acceptance_cmd"),
                    pkt.get("test_cmd"),
                    pkt.get("unit_test_cmd"),
                ]
            )
    if isinstance(builders, (list, tuple)):
        for b in builders:
            row = b if isinstance(b, dict) else {}
            if not row and isinstance(b, int):
                row = _step_row(conn, scope_id, b) or {}
            if isinstance(row, dict) and row:
                pkt = _jload(row.get("work_packet_json"), {})
                if isinstance(pkt, dict):
                    cmds.append(str(row.get("evidence_cmd") or ""))
                    cmds.append(str(pkt.get("evidence_cmd") or ""))
                    cmds.append(str(pkt.get("acceptance_cmd") or ""))
    for cmd in cmds:
        text = str(cmd or "").strip()
        if text:
            return text
    # No declared command: fall back to the repo's own suite only when a test suite is present.
    candidate_dir = ""
    if target is not None:
        pkt = _jload(target.get("work_packet_json"), {})
        if isinstance(pkt, dict):
            candidate_dir = str(pkt.get("worktree_path") or pkt.get("candidate_dir") or "").strip()
    if candidate_dir and os.path.isdir(candidate_dir):
        has_tests = False
        with contextlib.suppress(OSError):
            root = Path(candidate_dir)
            if (root / "tests").is_dir():
                has_tests = True
            else:
                has_tests = any(root.glob("test_*.py")) or any(root.glob("**/test_*.py"))
        if has_tests and importlib.util.find_spec("pytest") is not None:
            return f"{_quote_exe(sys.executable)} -m pytest -q --tb=short -p no:cacheprovider"
    return ""


WEB_UI_EXTENSIONS: frozenset[str] = frozenset({".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".css"})
HTML_EXTENSIONS: frozenset[str] = frozenset({".html", ".htm"})
_DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$", re.MULTILINE)


@dataclasses.dataclass(frozen=True)
class _BundleWithVisualQA(PrecomputedVerifyBundle):
    """Frozen PrecomputedVerifyBundle carrying optional web-UI visual QA results."""

    visual_qa: dict[str, Any] | None = None


def _load_oracles_builtins() -> Any:
    """Lazy-load ``_oracles.builtins`` without breaking stdlib-only imports."""
    with contextlib.suppress(Exception):
        from .._oracles import builtins as mod  # type: ignore

        return mod
    with contextlib.suppress(Exception):
        return importlib.import_module("_oracles.builtins")
    for name, mod in list(sys.modules.items()):
        if (name.endswith("._oracles.builtins") or name == "_oracles.builtins") and str(
            getattr(mod, "__file__", "")
        ).replace("\\", "/").endswith("/_oracles/builtins.py"):
            return mod
    return None


def _is_non_code_scope(scope: dict[str, Any] | None) -> bool:
    """True when *scope* is a non-code / knowledge-work / folderless scope."""
    if not isinstance(scope, dict):
        return False
    ls = _scope_spec(scope)
    if ls.get("is_non_code") or ls.get("folderless"):
        return True
    dom = str(ls.get("domain") or ls.get("domain_pack") or scope.get("domain_profile") or "").strip().lower()
    if not dom or dom == "auto":
        return False
    bus = _load_bus()
    pol = getattr(bus, "_policies", None) if bus is not None else None
    fn = getattr(pol, "is_non_code_domain", None) if pol is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(dom))
    return dom in ("research", "writing", "planning", "design", "docs", "ops")


def _candidate_web_ui_files(
    candidate_dir: str,
    diff_text: str,
    target_step: dict[str, Any] | None,
    builders: Any,
) -> dict[str, list[str]]:
    """Collect existing web/HTML UI deliverable paths from diff, step packets, or candidate dir."""
    raw_paths: list[str] = []
    for _a, b in _DIFF_FILE_RE.findall(str(diff_text or "")):
        raw_paths.append(b.strip())
    steps_to_scan: list[dict[str, Any]] = []
    if isinstance(target_step, dict):
        steps_to_scan.append(target_step)
    if isinstance(builders, (list, tuple)):
        for b in builders:
            if isinstance(b, dict):
                steps_to_scan.append(b)
    for st in steps_to_scan:
        pkt = _jload(st.get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            continue
        for key in ("allowed_paths", "review_paths", "files_changed"):
            vals = pkt.get(key)
            if isinstance(vals, (list, tuple)):
                raw_paths.extend(str(v).strip() for v in vals if str(v or "").strip())
    base = Path(candidate_dir) if candidate_dir and os.path.isdir(candidate_dir) else None
    if not raw_paths and base is not None:
        skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist"}
        with contextlib.suppress(OSError):
            for child in list(base.iterdir())[:60]:
                if child.is_file() and child.suffix.lower() in HTML_EXTENSIONS:
                    raw_paths.append(child.name)
                elif child.is_dir() and child.name not in skip_dirs:
                    for sub in list(child.iterdir())[:40]:
                        if sub.is_file() and sub.suffix.lower() in HTML_EXTENSIONS:
                            raw_paths.append(f"{child.name}/{sub.name}")
    html_files: list[str] = []
    ui_files: list[str] = []
    seen: set[str] = set()
    for rel in raw_paths:
        clean = str(rel or "").strip().replace("\\", "/")
        if not clean or clean in seen:
            continue
        ext = os.path.splitext(clean)[1].lower()
        if ext not in WEB_UI_EXTENSIONS:
            continue
        seen.add(clean)
        abs_p = (base / clean) if (base is not None and not os.path.isabs(clean)) else Path(clean)
        if ext in HTML_EXTENSIONS:
            html_files.append(str(abs_p) if abs_p.is_file() else clean)
        else:
            ui_files.append(clean)
    return {"html": html_files, "ui": ui_files}


def _maybe_run_visual_qa(
    scope: dict[str, Any],
    scope_id: str,
    candidate_dir: str,
    diff_text: str,
    target_step: dict[str, Any] | None,
    builders: Any,
    *,
    timeout_s: float = 25.0,
) -> dict[str, Any] | None:
    """Run ``_oracles.builtins.run_visual_check`` when web UI deliverables apply and gate is on."""
    if _is_non_code_scope(scope) or not candidate_dir or not os.path.isdir(candidate_dir):
        return None
    found = _candidate_web_ui_files(candidate_dir, diff_text, target_step, builders)
    html_files = found.get("html") or []
    ui_files = found.get("ui") or []
    if not html_files and not ui_files:
        return None
    builtins_mod = _load_oracles_builtins()
    if builtins_mod is None:
        return None
    manifest = _jload(scope.get("oracle_manifest_json"), None)
    gate_fn = getattr(builtins_mod, "visual_qa_gate", None)
    if callable(gate_fn):
        try:
            if not bool(gate_fn(manifest)):
                return None
        except Exception:
            return None
    run_fn = getattr(builtins_mod, "run_visual_check", None)
    if not callable(run_fn):
        return None
    existing_html = [p for p in html_files if os.path.isfile(p)]
    if not existing_html:
        return {
            "required": True,
            "has_ui_files": True,
            "html_files": [],
            "ui_files": ui_files[:12],
            "ok": True,
            "skipped": True,
            "degraded": False,
            "reason": "no static HTML entrypoint; verify via headless browser render check",
            "errors": [],
            "resource_errors": [],
            "screenshots": {},
        }
    try:
        v_res = run_fn(
            {},
            manifest,
            {"html": existing_html},
            Path(candidate_dir),
            timeout_s=max(8.0, float(timeout_s)),
            require=True,
            options={"scope_id": scope_id},
        )
    except Exception as exc:
        return {
            "required": True,
            "has_ui_files": True,
            "html_files": [os.path.basename(p) for p in existing_html[:8]],
            "ui_files": ui_files[:12],
            "ok": True,
            "skipped": True,
            "degraded": True,
            "reason": f"visual_qa error: {type(exc).__name__}: {exc}"[:240],
            "errors": [],
            "resource_errors": [],
            "screenshots": {},
        }
    meta = dict((v_res or {}).get("meta") or {})
    return {
        "required": True,
        "has_ui_files": True,
        "html_files": [os.path.basename(p) for p in existing_html[:8]],
        "ui_files": ui_files[:12],
        "ok": bool(meta.get("ok", True)),
        "skipped": bool(meta.get("skipped")),
        "degraded": bool(meta.get("degraded") or (v_res or {}).get("degraded")),
        "backend": str(meta.get("backend") or ""),
        "reason": str(meta.get("reason") or "")[:240],
        "errors": list(meta.get("errors") or [])[:5],
        "resource_errors": list(meta.get("resource_errors") or [])[:5],
        "screenshots": dict(meta.get("screenshots") or {}),
    }


def _resolve_verify_timeout(ctx: Any, scope: dict[str, Any] | None, key: str, default: float) -> float:
    """Resolve optional verifier timeout from ctx/config or scope loop_spec (<=0 falls back to default)."""
    raw = None
    if ctx is not None:
        cfg = getattr(ctx, "config", None)
        if isinstance(cfg, dict) and key in cfg:
            raw = cfg.get(key)
        elif hasattr(ctx, "get_config"):
            with contextlib.suppress(Exception):
                raw = ctx.get_config(key, None)
        elif isinstance(ctx, dict) and key in ctx:
            raw = ctx.get(key)
    if raw is None and isinstance(scope, dict):
        lp = _jload(scope.get("loop_spec_json"), {})
        if isinstance(lp, dict) and key in lp:
            raw = lp.get(key)
    try:
        val = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        return float(default)
    return val if val > 0.0 else float(default)


def precompute_verify_bundle(
    conn: Any,
    scope: Any,
    scope_id: str,
    target_step: Any,
    *,
    builders: Any = None,
    spec_step: Any = None,
    ctx: Any = None,
) -> PrecomputedVerifyBundle:
    """Deterministically pre-execute builder tests, obligation probe and diff.

    Zero LLM tokens, bounded time and bounded outputs; missing paths/timeouts are
    recorded as rc/output text instead of raising.
    """
    try:
        sid = str(scope_id or _as_dict(scope).get("scope_id") or "").strip()
        sc = _scope_row(conn, scope, sid)
        step_rows = _steps_for_scope(conn, sid)
        target, candidate_dir, _project_root = _candidate_context(conn, sc, sid, target_step, builders)
        base_sha = _resolve_base_sha(sc, target, builders)
        if not base_sha and target is not None:
            pkt = _jload(target.get("work_packet_json"), {})
            if isinstance(pkt, dict):
                base_sha = str(pkt.get("base_sha") or "").strip()

        # (c) git diff --stat + bounded unified diff + tamper scan + workspace hygiene
        git_timeout = _resolve_verify_timeout(ctx, sc, "verifier_git_timeout_s", DEFAULT_GIT_TIMEOUT_S)
        cmd_timeout = _resolve_verify_timeout(ctx, sc, "verifier_cmd_timeout_s", DEFAULT_CMD_TIMEOUT_S)
        probe_timeout = _resolve_verify_timeout(ctx, sc, "verifier_probe_timeout_s", DEFAULT_PROBE_TIMEOUT_S)
        diff_stat, unified_diff, scan_diff, _head = _collect_diff(candidate_dir, base_sha, timeout_s=git_timeout)
        tamper = tuple(dict.fromkeys((*_test_integrity_findings(scan_diff), *_workspace_hygiene_warnings(candidate_dir))))

        # (a) builder declared evidence_cmd / unit suite
        test_cmd = _resolve_test_cmd(conn, sid, sc, target, builders)
        if test_cmd:
            test_rc, test_output = _run_builder_tests(test_cmd, candidate_dir, cmd_timeout)
            if int(test_rc) == 0:
                test_output = _summarize_passing_output(test_output, MAX_PASSING_TEST_OUTPUT_CHARS)
        else:
            test_rc, test_output = -1, ""

        # (b) pre-written obligation_probe.py when applicable
        probe_path = _find_probe_path(conn, sc, sid, spec_step, step_rows)
        if probe_path and os.path.isfile(probe_path):
            probe_rc, probe_output = _run_obligation_probe(probe_path, candidate_dir, probe_timeout)
            if int(probe_rc) == 0:
                probe_output = _summarize_passing_output(probe_output, MAX_PASSING_TEST_OUTPUT_CHARS)
            obligation_script = probe_path
        else:
            probe_rc, probe_output, obligation_script = None, "", ""

        visual_qa = _maybe_run_visual_qa(
            sc,
            sid,
            candidate_dir,
            scan_diff or unified_diff,
            target,
            builders,
            timeout_s=probe_timeout,
        )
        if visual_qa is not None:
            return _BundleWithVisualQA(
                diff_stat=str(diff_stat or "")[:MAX_STAT_CHARS],
                unified_diff=str(unified_diff or "")[:MAX_DIFF_CHARS],
                builder_test_cmd=str(test_cmd or ""),
                builder_test_rc=int(test_rc),
                builder_test_output=str(test_output or "")[:MAX_TEST_OUTPUT_CHARS],
                obligation_script_path=str(obligation_script or ""),
                obligation_rc=(int(probe_rc) if probe_rc is not None else None),
                obligation_output=str(probe_output or "")[:MAX_PROBE_OUTPUT_CHARS],
                tamper_warnings=tuple(tamper),
                visual_qa=visual_qa,
            )

        return PrecomputedVerifyBundle(
            diff_stat=str(diff_stat or "")[:MAX_STAT_CHARS],
            unified_diff=str(unified_diff or "")[:MAX_DIFF_CHARS],
            builder_test_cmd=str(test_cmd or ""),
            builder_test_rc=int(test_rc),
            builder_test_output=str(test_output or "")[:MAX_TEST_OUTPUT_CHARS],
            obligation_script_path=str(obligation_script or ""),
            obligation_rc=(int(probe_rc) if probe_rc is not None else None),
            obligation_output=str(probe_output or "")[:MAX_PROBE_OUTPUT_CHARS],
            tamper_warnings=tuple(tamper),
        )
    except Exception as exc:
        return PrecomputedVerifyBundle(
            builder_test_rc=-1,
            builder_test_output=f"precompute error: {type(exc).__name__}: {exc}"[:MAX_TEST_OUTPUT_CHARS],
        )


# ---------------------------------------------------------------------------
# frozen seam 3: packet round-trip + judge prompt rendering
# ---------------------------------------------------------------------------


def bundle_from_packet_fields(fields: Any) -> PrecomputedVerifyBundle:
    """Coerce packet fields (dict) or an existing bundle into a PrecomputedVerifyBundle."""
    if isinstance(fields, PrecomputedVerifyBundle):
        return fields
    if isinstance(fields, dict) and "precomputed_verify_bundle" in fields:
        nested = fields.get("precomputed_verify_bundle")
        if isinstance(nested, (dict, PrecomputedVerifyBundle)):
            return bundle_from_packet_fields(nested)
    if not isinstance(fields, dict) and fields is not None and any(
        hasattr(fields, k)
        for k in ("builder_test_cmd", "builder_test_rc", "obligation_script_path", "obligation_rc", "tamper_warnings")
    ):
        fields = {
            "diff_stat": getattr(fields, "diff_stat", ""),
            "unified_diff": getattr(fields, "unified_diff", ""),
            "builder_test_cmd": getattr(fields, "builder_test_cmd", ""),
            "builder_test_rc": getattr(fields, "builder_test_rc", -1),
            "builder_test_output": getattr(fields, "builder_test_output", ""),
            "obligation_script_path": getattr(fields, "obligation_script_path", ""),
            "obligation_rc": getattr(fields, "obligation_rc", None),
            "obligation_output": getattr(fields, "obligation_output", ""),
            "tamper_warnings": getattr(fields, "tamper_warnings", ()),
        }
    if isinstance(fields, dict):

        def _s(key: str) -> str:
            val = fields.get(key)
            return "" if val is None else str(val)

        def _i(key: str, default: int = -1) -> int:
            try:
                return int(fields.get(key, default))
            except (TypeError, ValueError):
                return default

        rc_raw = fields.get("obligation_rc")
        try:
            obligation_rc: int | None = None if rc_raw is None or rc_raw == "" else int(rc_raw)
        except (TypeError, ValueError):
            obligation_rc = None
        raw_warnings = fields.get("tamper_warnings") or ()
        if isinstance(raw_warnings, str):
            raw_warnings = [raw_warnings] if raw_warnings.strip() else []
        warnings = tuple(str(w).strip() for w in raw_warnings if str(w or "").strip())
        raw_vqa = fields.get("visual_qa")
        vqa = dict(raw_vqa) if isinstance(raw_vqa, dict) else None
        if vqa is not None:
            return _BundleWithVisualQA(
                diff_stat=_s("diff_stat"),
                unified_diff=_s("unified_diff"),
                builder_test_cmd=_s("builder_test_cmd"),
                builder_test_rc=_i("builder_test_rc", -1),
                builder_test_output=_s("builder_test_output"),
                obligation_script_path=_s("obligation_script_path"),
                obligation_rc=obligation_rc,
                obligation_output=_s("obligation_output"),
                tamper_warnings=warnings,
                visual_qa=vqa,
            )
        return PrecomputedVerifyBundle(
            diff_stat=_s("diff_stat"),
            unified_diff=_s("unified_diff"),
            builder_test_cmd=_s("builder_test_cmd"),
            builder_test_rc=_i("builder_test_rc", -1),
            builder_test_output=_s("builder_test_output"),
            obligation_script_path=_s("obligation_script_path"),
            obligation_rc=obligation_rc,
            obligation_output=_s("obligation_output"),
            tamper_warnings=warnings,
        )
    return PrecomputedVerifyBundle()


def bundle_to_packet_fields(bundle: Any) -> dict[str, Any]:
    """JSON-safe field dict for the ``precomputed_verify_bundle`` step packet key."""
    b = bundle_from_packet_fields(bundle)
    out: dict[str, Any] = {
        "diff_stat": str(b.diff_stat or ""),
        "unified_diff": str(b.unified_diff or ""),
        "builder_test_cmd": str(b.builder_test_cmd or ""),
        "builder_test_rc": int(b.builder_test_rc if b.builder_test_rc is not None else -1),
        "builder_test_output": str(b.builder_test_output or ""),
        "obligation_script_path": str(b.obligation_script_path or ""),
        "obligation_rc": (None if b.obligation_rc is None else int(b.obligation_rc)),
        "obligation_output": str(b.obligation_output or ""),
        "tamper_warnings": [str(w) for w in (b.tamper_warnings or ())],
    }
    vqa = getattr(b, "visual_qa", None)
    if isinstance(vqa, dict) and vqa:
        out["visual_qa"] = dict(vqa)
    return out


def render_verify_bundle(bundle: Any) -> str:
    """Compact judge prompt section carrying the already-executed deterministic bundle."""
    try:
        b = bundle_from_packet_fields(bundle)
        vqa = getattr(b, "visual_qa", None)
        has_vqa = isinstance(vqa, dict) and bool(vqa)
        if not any(
            [
                str(b.diff_stat or "").strip(),
                str(b.unified_diff or "").strip(),
                str(b.builder_test_cmd or "").strip(),
                str(b.obligation_script_path or "").strip(),
                tuple(b.tamper_warnings or ()),
                has_vqa,
            ]
        ):
            return ""
        lines: list[str] = [
            "Precomputed Verify Bundle — ALREADY EXECUTED IN PYTHON (0 LLM tokens):",
            "Directive: The unit tests, obligation probe and unified diff below were ALREADY executed and are included here. "
            "Do NOT re-read unchanged files, do NOT re-run already-green test suites unless testing one uncovered edge hypothesis, "
            "and do NOT build massive secondary fuzzers when obligations are proven. Audit the diff against the spec in "
            "1-3 tool calls max and call hive_submit(outcome='pass'|'fail'|'needs_info'|'blocked', ...).",
        ]
        if b.diff_stat.strip():
            lines.append("Diff stat (ALREADY EXECUTED IN PYTHON):\n" + b.diff_stat.strip()[:MAX_STAT_CHARS])
        if b.unified_diff.strip():
            lines.append(
                "Unified diff base..candidate (ALREADY EXECUTED IN PYTHON):\n```diff\n"
                + b.unified_diff.strip()[:MAX_DIFF_CHARS]
                + "\n```"
            )
        if b.builder_test_cmd.strip():
            status = "GREEN (rc=0)" if b.builder_tests_green else f"FAILED (rc={b.builder_test_rc})"
            out_txt = (
                _summarize_passing_output(b.builder_test_output, MAX_PASSING_TEST_OUTPUT_CHARS)
                if b.builder_tests_green
                else b.builder_test_output.strip()[:MAX_TEST_OUTPUT_CHARS]
            )
            lines.append(
                f"Builder tests (ALREADY EXECUTED IN PYTHON): {status}\n$ {b.builder_test_cmd.strip()}"
                + (f"\n{out_txt}" if out_txt else "")
            )
        if b.has_obligation:
            status = "GREEN (rc=0)" if b.obligation_green else f"FAILED (rc={b.obligation_rc})"
            probe_txt = (
                _summarize_passing_output(b.obligation_output, MAX_PASSING_TEST_OUTPUT_CHARS)
                if b.obligation_green
                else b.obligation_output.strip()[:MAX_PROBE_OUTPUT_CHARS]
            )
            lines.append(
                f"Obligation probe (ALREADY EXECUTED IN PYTHON): {status}\n$ python {Path(b.obligation_script_path).name} <candidate_dir>"
                + (f"\n{probe_txt}" if probe_txt else "")
            )
        if b.tamper_warnings:
            lines.append(
                "[TEST-TAMPER ALERT] test integrity scan findings (ALREADY EXECUTED IN PYTHON):\n"
                + "\n".join(f"- {w}" for w in list(b.tamper_warnings)[:8])
            )
        if has_vqa and isinstance(vqa, dict):
            status = (
                "SKIPPED"
                if vqa.get("skipped")
                else ("GREEN" if vqa.get("ok") else "FAILED")
            )
            detail_bits: list[str] = []
            if vqa.get("backend"):
                detail_bits.append(f"backend={vqa['backend']}")
            if vqa.get("reason"):
                detail_bits.append(str(vqa["reason"]))
            shots = vqa.get("screenshots") or {}
            if isinstance(shots, dict) and shots:
                detail_bits.append("screenshots=" + ", ".join(f"{k}:{v}" for k, v in list(shots.items())[:4]))
            errs = list(vqa.get("errors") or []) + list(vqa.get("resource_errors") or [])
            if errs:
                detail_bits.append("errors=" + "; ".join(str(e)[:120] for e in errs[:3]))
            lines.append(
                f"Visual QA (ALREADY EXECUTED IN PYTHON): {status}"
                + (f"\n" + " | ".join(detail_bits) if detail_bits else "")
            )
        failures = b.failures()
        if failures:
            lines.append("Deterministic failures (route to builder as a retry):\n" + "\n".join(f"- {f}" for f in failures[:8]))
        return "\n\n".join(lines)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# deterministic short-circuit retry decision (for Pod A)
# ---------------------------------------------------------------------------


def short_circuit_retry_decision(bundle: Any) -> dict[str, Any]:
    """Decide whether a pre-computed bundle should short-circuit a verifier wake.

    * Clear builder-test or obligation-probe failure → ``short_circuit=True``,
      ``retry=True``, ``route='builder'`` and ``failure_text`` carries the exact
      command + failed output/traceback so Pod A can route it straight back to
      ``@coder`` without spending a verifier turn.
    * Tamper warnings without a deterministic failure → ``short_circuit=False``,
      ``route='verifier'`` (the judge must adjudicate test edits).
    * All green / no failures → ``short_circuit=False``, ``route='verifier'``.
    """
    try:
        b = bundle_from_packet_fields(bundle)
        failures = list(b.failures())
        hard_reasons: list[str] = []
        sources: list[str] = []
        text_parts: list[str] = []
        if b.builder_test_cmd and b.builder_test_rc not in (0, -1):
            hard_reasons.append(f"builder tests failed (rc={b.builder_test_rc}): {b.builder_test_cmd}")
            sources.append("builder_test")
            body = str(b.builder_test_output or "").strip()[:MAX_TEST_OUTPUT_CHARS]
            text_parts.append(
                f"Builder tests failed (rc={b.builder_test_rc}): {b.builder_test_cmd}"
                + (f"\n{body}" if body else "")
            )
        if b.has_obligation and b.obligation_rc is not None and b.obligation_rc not in (0, -1):
            hard_reasons.append(
                f"obligation probe failed (rc={b.obligation_rc}): {b.obligation_script_path}"
            )
            sources.append("obligation_probe")
            body = str(b.obligation_output or "").strip()[:MAX_PROBE_OUTPUT_CHARS]
            text_parts.append(
                f"Obligation probe failed (rc={b.obligation_rc}): {b.obligation_script_path}"
                + (f"\n{body}" if body else "")
            )
        if hard_reasons:
            failure_text = _bounded_output("\n\n".join(text_parts), 5000)
            return {
                "ok": True,
                "short_circuit": True,
                "retry": True,
                "route": "builder",
                "target": "builder",
                "verifier_needed": False,
                "source": sources[0] if sources else "",
                "sources": sources,
                "reasons": hard_reasons,
                "failures": failures,
                "failure_text": failure_text,
            }
        if b.tamper_warnings:
            return {
                "ok": True,
                "short_circuit": False,
                "retry": False,
                "route": "verifier",
                "target": "verifier",
                "verifier_needed": True,
                "source": "tamper",
                "sources": ["tamper"],
                "reasons": ["test tamper warnings require verifier adjudication"],
                "failures": failures,
                "failure_text": "",
            }
        return {
            "ok": True,
            "short_circuit": False,
            "retry": False,
            "route": "verifier",
            "target": "verifier",
            "verifier_needed": True,
            "source": "",
            "sources": [],
            "reasons": [],
            "failures": [],
            "failure_text": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "short_circuit": False,
            "retry": False,
            "route": "verifier",
            "target": "verifier",
            "verifier_needed": True,
            "source": "",
            "sources": [],
            "reasons": [],
            "failures": [],
            "failure_text": "",
            "error": f"{type(exc).__name__}: {exc}",
        }


#: Alias kept for callers that prefer a boolean-ish name.
should_short_circuit_retry = short_circuit_retry_decision
