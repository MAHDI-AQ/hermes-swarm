"""Execution engine & outer loop driver for hermes-swarm v7.0."""

from __future__ import annotations

import contextlib
import dataclasses
import inspect
import json
import logging
import os
import threading
import time
import weakref
from typing import Any

from . import bus as _bus

logger = logging.getLogger(__name__)

WORK_PACKET_MAX_CHARS = 4400  # <= 1,100 tokens (under 1,200-token hard cap)
SCOPE_DIGEST_MAX_CHARS = 600

try:
    from agent.subagent_lifecycle import (
        SubagentLaunchRequest,
        SubagentLifecycleError,
        bind_subagent_parent as _bind_subagent_parent,
        get_active_subagent_parent as _get_active_subagent_parent,
    )
except ImportError:  # pragma: no cover - standalone test environments
    SubagentLaunchRequest = None  # type: ignore[assignment]
    SubagentLifecycleError = RuntimeError  # type: ignore[assignment,misc]
    _get_active_subagent_parent = None  # type: ignore[assignment]

    @contextlib.contextmanager
    def _bind_subagent_parent(_parent: Any):
        yield

try:
    from tools.calls import suppress_post_tool_call_hook as _suppress_post_tool_call_hook
except ImportError:  # pragma: no cover - standalone test environments
    @contextlib.contextmanager
    def _suppress_post_tool_call_hook(_suppress: bool = True):
        yield

_ROOT_OWNERS_LOCK = threading.Lock()
_ROOT_OWNERS: dict[str, Any] = {}


def remember_scope_owner(root_swarm_id: str) -> bool:
    """Capture a weakref to the root (depth 0) AIAgent for safe async wave advancement."""
    if not root_swarm_id or not callable(_get_active_subagent_parent):
        return False
    parent = _get_active_subagent_parent()
    if parent is None or int(getattr(parent, "_delegate_depth", 0) or 0) != 0:
        return False
    try:
        ref: Any = weakref.ref(parent)
    except TypeError:
        ref = lambda p=parent: p
    with _ROOT_OWNERS_LOCK:
        _ROOT_OWNERS[str(root_swarm_id)] = ref
    return True


@contextlib.contextmanager
def bind_scope_owner(root_swarm_id: str):
    """Temporarily bind the remembered root AIAgent if it is still open and alive."""
    with _ROOT_OWNERS_LOCK:
        ref = _ROOT_OWNERS.get(str(root_swarm_id or ""))
    root = ref() if callable(ref) else None
    if root is not None and getattr(root, "persistence", None) is not None:
        with _bind_subagent_parent(root):
            yield root
        return
    yield None


@dataclasses.dataclass(frozen=True)
class RoleProfile:
    """Capability & policy profile for a swarm role."""

    name: str
    allowed_toolsets: tuple[str, ...]
    allow_write: bool
    allow_mutating_shell: bool
    allowed_path_globs: tuple[str, ...]
    default_model_tier: str
    max_attempts: int
    ephemeral: bool
    hermes_role: str = "leaf"


ROLE_PROFILES: dict[str, RoleProfile] = {
    "coordinator": RoleProfile(
        name="coordinator",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="reasoning",
        max_attempts=2,
        ephemeral=False,
        hermes_role="orchestrator",
    ),
    "lead": RoleProfile(
        name="lead",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="reasoning",
        max_attempts=2,
        ephemeral=False,
        hermes_role="orchestrator",
    ),
    "briefer": RoleProfile(
        name="briefer",
        allowed_toolsets=("swarm-leaf", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="fast",
        max_attempts=2,
        ephemeral=True,
        hermes_role="leaf",
    ),
    "coder": RoleProfile(
        name="coder",
        allowed_toolsets=("swarm-leaf", "file", "terminal"),
        allow_write=True,
        allow_mutating_shell=True,
        allowed_path_globs=("**",),
        default_model_tier="coding",
        max_attempts=2,
        ephemeral=True,
        hermes_role="leaf",
    ),
    "documenter": RoleProfile(
        name="documenter",
        allowed_toolsets=("swarm-leaf", "file", "terminal"),
        allow_write=True,
        allow_mutating_shell=True,
        allowed_path_globs=("docs/**", "*.md", "**/*.md"),
        default_model_tier="fast",
        max_attempts=2,
        ephemeral=True,
        hermes_role="leaf",
    ),
    "verifier": RoleProfile(
        name="verifier",
        allowed_toolsets=("swarm-leaf", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="coding",
        max_attempts=1,
        ephemeral=True,
        hermes_role="leaf",
    ),
    "refinery": RoleProfile(
        name="refinery",
        allowed_toolsets=("swarm-leaf", "file", "terminal"),
        allow_write=True,
        allow_mutating_shell=True,
        allowed_path_globs=("**",),
        default_model_tier="coding",
        max_attempts=2,
        ephemeral=True,
        hermes_role="leaf",
    ),
}

ROLE_ALIASES: dict[str, str] = {
    # Orchestration
    "orchestrator": "coordinator",
    "sub-coordinator": "lead",
    "manager": "lead",
    "supervisor": "lead",
    "cto": "coordinator",
    # Read-only research / briefing / design
    "librarian": "briefer",
    "researcher": "briefer",
    "architect": "briefer",
    "strategist": "briefer",
    "analyst": "briefer",
    "planner": "briefer",
    "scout": "briefer",
    "explorer": "briefer",
    "reader": "briefer",
    # Implementation
    "engineer": "coder",
    "developer": "coder",
    "builder": "coder",
    "implementer": "coder",
    "specialist": "coder",
    "worker": "coder",
    "leaf": "coder",
    # Docs
    "docs": "documenter",
    "writer": "documenter",
    "technical-writer": "documenter",
    # Verification
    "judge": "verifier",
    "reviewer": "verifier",
    "auditor": "verifier",
    "tester": "verifier",
    "qa": "verifier",
    # Integration
    "integrator": "refinery",
    "merger": "refinery",
}


def get_role_profile(role_name: str, *, strict: bool = False) -> RoleProfile:
    """Resolve a canonical or aliased role name to its RoleProfile."""
    key = (role_name or "").strip().lower()
    canonical = ROLE_ALIASES.get(key, key)
    if canonical in ROLE_PROFILES:
        return ROLE_PROFILES[canonical]
    if strict:
        valid = ", ".join(sorted(ROLE_PROFILES))
        raise ValueError(f"unknown role_profile {role_name!r} (expected one of: {valid})")
    return ROLE_PROFILES["coder"]


def intersect_toolsets(
    requested: tuple[str, ...] | list[str],
    parent_enabled: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None,
) -> tuple[str, ...]:
    """Intersect requested toolsets with parent.enabled_toolsets when non-None.

    Prevents ``SubagentLifecycleError("Requested toolsets would broaden parent permissions.")``
    when the parent session restricted its toolsets.
    """
    req = tuple(str(t) for t in requested if t)
    if parent_enabled is None:
        return req
    allowed = {str(t) for t in parent_enabled}
    return tuple(t for t in req if t in allowed)


def _json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if not raw or not isinstance(raw, str):
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(path.strip()))


def _step_fetch(conn: Any, scope_id: str, step_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND step_id = ?",
        (scope_id, int(step_id)),
    ).fetchone()
    return dict(row) if row is not None else None


def _steps_in_scope(conn: Any, scope_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _reopen_closing_scope(conn: Any, scope_id: str) -> None:
    """Reopen a 'closing' (not permanently closed) scope for Wave 2+ steps."""
    conn.execute(
        "UPDATE scopes SET state = 'open' WHERE scope_id = ? AND state = 'closing' AND closed_ts IS NULL",
        (scope_id,),
    )


def _create_step(
    conn: Any,
    scope_id: str,
    *,
    name: str,
    role_profile: str,
    objective: str,
    allowed_paths: list[str] | tuple[str, ...] = (),
    out_of_scope: str = "",
    acceptance_cmd: str = "",
    depends_on: list[int] | tuple[int, ...] = (),
    requires_verdict: bool = False,
    max_attempts: int | None = None,
    lane_key: str = "",
    extra_packet: dict[str, Any] | None = None,
) -> int:
    """Create a step via ``bus.step_create`` (signature-adapted) or direct SQL fallback."""
    _reopen_closing_scope(conn, scope_id)
    profile = get_role_profile(role_profile)
    attempts = int(max_attempts if max_attempts is not None else profile.max_attempts)
    lane = (lane_key or name or profile.name).strip()
    packet = {
        "objective": objective.strip(),
        "allowed_paths": [str(p) for p in allowed_paths if p],
        "out_of_scope": out_of_scope.strip(),
        "acceptance_cmd": acceptance_cmd.strip(),
        "lane_key": lane,
    }
    if extra_packet:
        packet.update(extra_packet)
    deps = [int(d) for d in depends_on if d is not None]

    fn = getattr(_bus, "step_create", None)
    if callable(fn):
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            candidates = {
                "name": name or lane,
                "role_profile": profile.name,
                "kind": profile.name,
                "max_attempts": attempts,
                "depends_on": deps,
                "depends_on_json": json.dumps(deps),
                "work_packet": packet,
                "work_packet_json": json.dumps(packet),
                "requires_verdict": 1 if requires_verdict else 0,
                "evidence_cmd": acceptance_cmd.strip(),
                "lane_key": lane,
            }
            kwargs = {k: v for k, v in candidates.items() if has_varkw or k in params}
            # Avoid passing both depends_on and depends_on_json unless accepted
            if "depends_on" in kwargs and "depends_on_json" in kwargs and not has_varkw:
                kwargs.pop("depends_on_json", None)
            if "work_packet" in kwargs and "work_packet_json" in kwargs and not has_varkw:
                kwargs.pop("work_packet_json", None)
            res = fn(conn, scope_id, **kwargs)
            if isinstance(res, int):
                return res
            if isinstance(res, dict) and "step_id" in res:
                return int(res["step_id"])
        except Exception as exc:
            logger.debug("bus.step_create adapter fallback: %s", exc)

    cur = conn.execute(
        """
        INSERT INTO steps (
            scope_id, name, role_profile, kind, status, attempt, max_attempts,
            depends_on_json, work_packet_json, requires_verdict, evidence_cmd, lane_key
        ) VALUES (?, ?, ?, ?, 'pending', 1, ?, ?, ?, ?, ?, ?)
        """,
        (
            scope_id,
            name or lane,
            profile.name,
            profile.name,
            attempts,
            json.dumps(deps),
            json.dumps(packet),
            1 if requires_verdict else 0,
            acceptance_cmd.strip(),
            lane,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def _update_step_packet(conn: Any, scope_id: str, step_id: int, patch: dict[str, Any]) -> None:
    row = _step_fetch(conn, scope_id, step_id)
    if not row:
        return
    packet = _json_loads(row.get("work_packet_json"), {})
    packet.update(patch)
    conn.execute(
        "UPDATE steps SET work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
        (json.dumps(packet), scope_id, int(step_id)),
    )
    conn.commit()


def _clip(text: str, limit: int) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 3)].rstrip() + "..."


def compile_work_packet(conn: Any, scope_id: str, step: dict | int) -> str:
    """Compile a self-contained <=1,200-token work packet for a step.

    Never instructs leaves to call ``hive_status()``, ``hive_scope()``, or ``hive_spawn()``.
    """
    step_dict = _step_fetch(conn, scope_id, step) if isinstance(step, int) else dict(step)
    if step_dict is None:
        raise ValueError(f"step {step} not found in scope {scope_id}")

    scope = _bus.scope_get(conn, scope_id) or {}
    vision = _json_loads(scope.get("vision_anchor_json"), {})
    packet = _json_loads(step_dict.get("work_packet_json"), {})

    step_id = int(step_dict.get("step_id") or 0)
    role_profile = str(step_dict.get("role_profile") or "coder")
    profile = get_role_profile(role_profile)
    attempt = max(1, int(step_dict.get("attempt") or 1))
    lane_key = str(step_dict.get("lane_key") or packet.get("lane_key") or step_dict.get("name") or profile.name)

    objective = str(packet.get("objective") or step_dict.get("name") or "")
    allowed_paths = packet.get("allowed_paths") or list(profile.allowed_path_globs) or ["(read-only)"]
    out_of_scope = str(packet.get("out_of_scope") or vision.get("constraints") or "Do not edit outside allowed_paths.")
    acceptance_cmd = str(step_dict.get("evidence_cmd") or packet.get("acceptance_cmd") or vision.get("acceptance") or "")
    failure_delta = str(packet.get("failure_delta") or packet.get("last_failure") or "")

    # Briefer context_pack pointers in this scope (latest 3), plus parent scope inheritance
    ctx_rows = list(
        conn.execute(
            "SELECT name, body, meta_json FROM artifacts "
            "WHERE scope_id = ? AND type = 'context_pack' ORDER BY id DESC LIMIT 3",
            (scope_id,),
        ).fetchall()
    )
    parent_scope_id = str(scope.get("parent_scope_id") or "").strip()
    if parent_scope_id and len(ctx_rows) < 3:
        need = 3 - len(ctx_rows)
        ctx_rows.extend(
            conn.execute(
                "SELECT name, body, meta_json FROM artifacts "
                "WHERE scope_id = ? AND type = 'context_pack' ORDER BY id DESC LIMIT ?",
                (parent_scope_id, need),
            ).fetchall()
        )
    context_ptrs: list[str] = []
    for r in ctx_rows:
        rd = dict(r)
        meta = _json_loads(rd.get("meta_json"), {})
        paths = meta.get("paths") or meta.get("files") or ""
        snippet = _clip(str(rd.get("body") or ""), 460)
        ptr = f"{rd.get('name', 'context_pack')}" + (f" [{paths}]" if paths else "") + (f": {snippet}" if snippet else "")
        context_ptrs.append(ptr)

    if profile.name == "verifier":
        output_schema = (
            f"hive_submit(status='done', verdict='PASS'|'FAIL', "
            f"step_id={step_id}, scope_id='{scope_id}', summary='...', evidence_refs=['<cmd>'])"
        )
    elif profile.name in ("coordinator", "lead"):
        output_schema = (
            f"Use hive_scope/hive_spawn/hive_wake inside scope_id='{scope_id}'; "
            f"close child scopes with hive_scope(action='close'), then submit your own step via "
            f"hive_submit(status='done', step_id={step_id}, scope_id='{scope_id}', summary='...')."
        )
    elif profile.name == "briefer":
        output_schema = (
            f"hive_submit(status='done', step_id={step_id}, scope_id='{scope_id}', "
            f"summary='<compact structured brief: layout, key files/symbols, constraints, "
            f"recommended role split & acceptance commands>')"
        )
    else:
        output_schema = (
            f"Run acceptance_cmd as your FINAL step AFTER all file edits, then call "
            f"hive_submit(status='done'|'fail'|'blocked', step_id={step_id}, "
            f"scope_id='{scope_id}', summary='...', files_changed=[...], evidence_refs=['<cmd>'])."
        )

    if profile.name in ("coordinator", "lead"):
        lead_playbook = (
            "COORDINATOR PLAYBOOK: Discover tools via tool_describe(['hive_scope','hive_spawn','hive_wake',"
            "'hive_submit','hive_escalate','hive_inbox','hive_post','hive_claim']). "
            "(a) Briefer-first: on every project/task, first launch a briefer "
            "(hive_spawn(role_profile='briefer', name='env-briefer', ...)) to explore the environment/codebase "
            "and produce a context_pack brief — NEVER bloat your own context reading every file or coding directly; "
            "(b) design task-fitted specialist roles via descriptive name (e.g. architect, researcher, strategist, "
            "storage-engineer, cli-developer, readme-documenter) mapped to capability profiles (briefer for read-only "
            "research/architecture/strategy, coder with disjoint allowed_paths & quoteless acceptance_cmd, documenter "
            "for docs, lead for nested child scopes via hive_scope(action='open', parent_scope_id=...)); give each "
            "build lane a lane-local acceptance_cmd verifiable from its own files (reserve full-suite "
            "unittest/pytest for the test lane and final verifier); downstream workers inherit context_pack briefs "
            "automatically; "
            "(c) pass scope_id explicitly for child scopes; cancel obsolete pending steps with "
            "hive_wake(target='<step_id>', action='cancel'); wait cleanly with hive_wake(target='*', action='wait', "
            "timeout_s=60) — NEVER sleep (repeat if timed_out=true with active/waiting steps); "
            "(d) Python auto-spawns fresh verifiers, retries failures, triggers 2-Fail Freeze, and runs refinery "
            "for multi-mutator scopes; "
            "(e) close child scopes with hive_scope(action='close') then call hive_submit(status='done', ...). "
            "RULE: Never write code directly as Coordinator/Lead — delegate to specialists."
        )
        recovery_rules = (
            f"{lead_playbook} "
            f"If blocked, call hive_escalate(action='open', step_id={step_id}, scope_id='{scope_id}', "
            f"question='...', tried='...'). Check mail via hive_inbox(scope_id='{scope_id}')."
        )
    elif profile.name == "briefer":
        recovery_rules = (
            "BRIEFER PLAYBOOK: Explore the environment, directory structure, existing files, tests, and constraints "
            "read-only; then call hive_submit(status='done', ...) with a compact structured brief. Your summary is "
            "stored automatically as a context_pack injected into downstream workers. "
            f"If blocked, call hive_escalate(action='open', step_id={step_id}, scope_id='{scope_id}', "
            f"question='...', tried='...'). Check mail only via hive_inbox(scope_id='{scope_id}'). "
            "Do NOT spawn children or call scope-management tools."
        )
    else:
        recovery_rules = (
            f"If blocked or a command fails repeatedly, call hive_escalate(action='open', "
            f"step_id={step_id}, scope_id='{scope_id}', question='...', tried='...'). "
            f"Check mail only via hive_inbox(scope_id='{scope_id}'). "
            f"Do NOT spawn children or call scope-management tools."
        )

    lines = [
        f"[WORK PACKET] scope_id={scope_id} | step_id={step_id} | role={profile.name} | lane={lane_key} | attempt={attempt}",
        f"vision_anchor.goal: {_clip(str(vision.get('goal') or ''), 320)}",
        f"vision_anchor.constraints: {_clip(str(vision.get('constraints') or 'none'), 240)}",
        f"objective: {_clip(objective, 1100)}",
        f"allowed_paths: {', '.join(str(p) for p in allowed_paths[:12])}",
        f"out_of_scope: {_clip(out_of_scope, 300)}",
        f"acceptance_cmd: {_clip(acceptance_cmd or 'none specified', 260)}",
        f"output_schema: {output_schema}",
        f"recovery: {recovery_rules}",
    ]
    if context_ptrs:
        lines.insert(6, "context_pack: " + _clip(" | ".join(context_ptrs), 1100))
    if failure_delta:
        lines.insert(6, "prior_failure_delta: " + _clip(failure_delta, 700))

    text = "\n".join(lines)
    return _clip(text, WORK_PACKET_MAX_CHARS)


def _resolve_model_tier(ctx: Any, tier_name: str) -> tuple[str | None, str | None]:
    if ctx is None or not hasattr(ctx, "get_config"):
        return None, None
    try:
        tiers = ctx.get_config("swarm_model_tiers", {}) or {}
    except Exception:
        return None, None
    if not isinstance(tiers, dict):
        return None, None
    entry = tiers.get(tier_name)
    if isinstance(entry, dict):
        model = str(entry.get("model") or "").strip() or None
        provider = str(entry.get("provider") or "").strip() or None
        return model, provider
    if isinstance(entry, str) and entry.strip():
        raw = entry.strip()
        if "/" in raw and ":" not in raw:
            prov, mod = raw.split("/", 1)
            return mod.strip() or None, prov.strip() or None
        return raw, None
    return None, None


def _parent_enabled_toolsets(ctx: Any, overrides: dict[str, Any]) -> Any:
    if "parent_enabled_toolsets" in overrides:
        return overrides["parent_enabled_toolsets"]
    if ctx is None:
        return None
    cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
    agent = getattr(cli_ref, "agent", None) if cli_ref is not None else None
    if agent is not None:
        return getattr(agent, "enabled_toolsets", None)
    return None


def _resolve_parent_session(ctx: Any, scope: dict) -> str | None:
    if ctx is not None:
        cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
        agent = getattr(cli_ref, "agent", None) if cli_ref is not None else None
        sid = getattr(agent, "session_id", None)
        if sid:
            return str(sid)
    return str(scope.get("owner_session") or "") or None


def _bridge_kanban(
    *,
    scope_id: str,
    step_id: int,
    title: str,
    body: str,
    model: str | None,
    provider: str | None,
    owner_session: str | None,
) -> dict[str, Any]:
    """Optional bridge into hermes_cli.kanban_db when durable=True."""
    try:
        from hermes_cli import kanban_db
        from hermes_cli import kanban_db_connect
    except Exception as exc:
        return {"ok": False, "error": f"kanban_db unavailable: {exc}"}

    try:
        db_file = kanban_db.kanban_db_path()
        db_file.parent.mkdir(parents=True, exist_ok=True)
        conn_fn = getattr(kanban_db, "connect", None) or kanban_db_connect.connect
        with contextlib.closing(conn_fn(db_file)) as kconn:
            task_id = kanban_db.create_task(
                kconn,
                title=title[:200],
                body=body,
                idempotency_key=f"hive:{scope_id}:{step_id}",
                model_override=model,
                provider_override=provider,
                session_id=owner_session,
            )
        return {"ok": True, "kanban_task_id": task_id}
    except Exception as exc:
        logger.debug("kanban bridge skipped: %s", exc)
        return {"ok": False, "error": str(exc)}


def _claim_prefix_for(pattern: str) -> str:
    """Extract the concrete normalized path prefix before the first wildcard.

    Returns '' when the pattern has no concrete prefix (e.g. '*.py', '**', '.').
    """
    raw = (pattern or "").strip()
    if not raw:
        return ""
    cut = len(raw)
    for ch in "*?[":
        idx = raw.find(ch)
        if idx != -1 and idx < cut:
            cut = idx
    prefix = raw[:cut]
    if cut < len(raw):
        # Trim partial filename segment before wildcard if slash exists, else no prefix
        last_sep = max(prefix.rfind("/"), prefix.rfind("\\"))
        if last_sep == -1:
            return ""
        prefix = prefix[:last_sep]
    prefix = prefix.rstrip("/\\")
    if not prefix or prefix in (".", ".."):
        return ""
    # Guard Windows bare drive letter like "C:"
    if len(prefix) == 2 and prefix[1] == ":":
        return ""
    return _norm_path(prefix)


def _release_holder_claims(conn: Any, scope_id: str, holder: str) -> int:
    """Release all claims held by a session or step pre-holder via bus.claim_release_all."""
    if not holder:
        return 0
    fn = getattr(_bus, "claim_release_all", None)
    if callable(fn):
        try:
            return int(fn(conn, scope_id, holder))
        except Exception as exc:
            logger.debug("bus.claim_release_all fallback: %s", exc)
    cur = conn.execute(
        "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
        (scope_id, holder),
    )
    conn.commit()
    return int(cur.rowcount or 0)


def _release_prebound_claims(conn: Any, scope_id: str, pre_holder: str, bound_claims: list[str]) -> int:
    """Release temporary step:<id> claims if a launch failed before child_session bound."""
    if not bound_claims or not pre_holder.startswith("step:"):
        return 0
    return _release_holder_claims(conn, scope_id, pre_holder)


def spawn_step(ctx: Any, conn: Any, scope_id: str, step_id: int, **overrides: Any) -> dict:
    """Validate budget & dependencies, pre-bind claims, compile packet, and launch step."""
    scope = _bus.scope_get(conn, scope_id)
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    if scope.get("state") == "closed" or scope.get("closed_ts"):
        return {"ok": False, "error": f"scope {scope_id!r} is closed"}
    if scope.get("state") == "closing":
        _reopen_closing_scope(conn, scope_id)
        conn.commit()

    step = _step_fetch(conn, scope_id, step_id)
    if not step:
        return {"ok": False, "error": f"step {step_id} not found in scope {scope_id!r}"}

    # Budget check
    budget = _bus.budget_check(conn, scope.get("root_swarm_id") or scope_id, scope_id)
    if not budget.get("ok", True):
        return {
            "ok": False,
            "error": budget.get("reason") or budget.get("error") or "member budget exhausted",
            "budget": budget,
        }

    # Dependency check
    deps = _json_loads(step.get("depends_on_json"), [])
    if deps:
        placeholders = ",".join("?" for _ in deps)
        dep_rows = conn.execute(
            f"SELECT step_id, status FROM steps WHERE scope_id = ? AND step_id IN ({placeholders})",
            (scope_id, *[int(d) for d in deps]),
        ).fetchall()
        by_id = {int(r["step_id"]): r["status"] for r in dep_rows}
        unmet = [int(d) for d in deps if by_id.get(int(d)) not in ("done", "skipped")]
        if unmet:
            return {"ok": False, "error": f"unmet step dependencies: {unmet}", "unmet_dependencies": unmet}

    role_name = str(overrides.get("role_profile") or step.get("role_profile") or "coder")
    profile = get_role_profile(role_name)
    packet = _json_loads(step.get("work_packet_json"), {})
    lane_key = str(overrides.get("lane_key") or step.get("lane_key") or packet.get("lane_key") or step.get("name") or profile.name)

    # Pre-bind exclusive claims for concrete paths or glob prefixes when role writes
    allowed_paths = list(overrides.get("allowed_paths") or packet.get("allowed_paths") or [])
    pre_holder = str(step.get("child_session") or f"step:{step_id}")
    bound_claims: list[str] = []
    if profile.allow_write and allowed_paths:
        concrete = list(dict.fromkeys(p for p in (_claim_prefix_for(str(x)) for x in allowed_paths) if p))
        if concrete:
            conflicts = _bus.claim_conflicts_prefix(conn, scope_id, pre_holder, concrete)
            if conflicts:
                return {
                    "ok": False,
                    "error": f"claim conflict on {conflicts[0].get('item')} (held by {conflicts[0].get('holder_session')})",
                    "conflicts": conflicts,
                }
            for item in concrete:
                res = _bus.claim_upsert(conn, scope_id, item, pre_holder, ttl=600)
                if not res.get("ok", True):
                    return {
                        "ok": False,
                        "error": f"claim failed for {item}: held by {res.get('held_by') or res.get('holder_session')}",
                        "claim": res,
                    }
                bound_claims.append(item)

    tier_name = str(overrides.get("model_tier") or packet.get("model_tier") or profile.default_model_tier)
    model, provider = _resolve_model_tier(ctx, tier_name)
    if overrides.get("model"):
        model = str(overrides["model"])
    if overrides.get("provider"):
        provider = str(overrides["provider"])

    parent_enabled = _parent_enabled_toolsets(ctx, overrides)
    toolsets = intersect_toolsets(profile.allowed_toolsets, parent_enabled)

    work_packet = compile_work_packet(conn, scope_id, step)
    goal_text = str(packet.get("objective") or step.get("name") or f"Execute step {step_id}")
    tag_prefix = f"[{scope_id}#{step_id}]"
    tagged_goal = goal_text if goal_text.startswith(tag_prefix) else f"{tag_prefix} {goal_text}"
    next_attempt = max(1, int(step.get("attempt") or 1))

    durable_info: dict[str, Any] | None = None
    if overrides.get("durable") or packet.get("durable"):
        durable_info = _bridge_kanban(
            scope_id=scope_id,
            step_id=step_id,
            title=f"[{scope_id}] {lane_key}: {goal_text}",
            body=work_packet,
            model=model,
            provider=provider,
            owner_session=scope.get("owner_session"),
        )

    launch_spec = {
        "goal": tagged_goal,
        "context": work_packet,
        "role": profile.hermes_role,
        "role_profile": profile.name,
        "model": model,
        "provider": provider,
        "allowed_toolsets": list(toolsets),
        "lane_key": lane_key,
        "scope_id": scope_id,
        "step_id": step_id,
        "attempt": next_attempt,
    }

    if ctx is None:
        return {
            "ok": True,
            "launched": False,
            "mode": "spec_only",
            "scope_id": scope_id,
            "step_id": step_id,
            "role_profile": profile.name,
            "lane_key": lane_key,
            "allowed_toolsets": list(toolsets),
            "bound_claims": bound_claims,
            "launch_spec": launch_spec,
            **({"kanban": durable_info} if durable_info else {}),
        }

    launch_errors: list[str] = []
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)
    lifecycle = getattr(ctx, "subagent_lifecycle", None)
    if lifecycle is not None and SubagentLaunchRequest is not None:
        corr_id = f"hive:{scope_id}:{step_id}:a{next_attempt}:{int(time.time() * 1000)}"
        req = SubagentLaunchRequest(
            goal=tagged_goal,
            context=work_packet,
            role=profile.hermes_role,
            model=model,
            provider=provider,
            allowed_toolsets=toolsets,
            parent_session_id=None,
            correlation_id=corr_id,
            metadata={
                "scope_id": scope_id,
                "step_id": step_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "attempt": next_attempt,
            },
        )
        cur_parent = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
        cur_depth = int(getattr(cur_parent, "_delegate_depth", 0) or 0) if cur_parent is not None else 0
        if cur_parent is not None and cur_depth == 0:
            remember_scope_owner(root_swarm_id)

        def _do_launch() -> Any:
            with _suppress_post_tool_call_hook(False):
                return lifecycle.launch(req)

        try:
            if cur_parent is None or cur_depth > 0:
                with _ROOT_OWNERS_LOCK:
                    has_remembered = root_swarm_id in _ROOT_OWNERS
                with bind_scope_owner(root_swarm_id) as bound_root:
                    if bound_root is None and (cur_depth > 0 or has_remembered):
                        _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
                        _notify_parent(
                            ctx,
                            scope,
                            f"[Step Ready] scope={scope_id} step={step_id} ({lane_key}) awaits parent spawn.",
                        )
                        return {
                            "ok": False,
                            "launched": False,
                            "deferred_to_parent": True,
                            "error": "root parent agent unavailable/closed; notified owner via inject_message",
                            "scope_id": scope_id,
                            "step_id": step_id,
                            "role_profile": profile.name,
                            "lane_key": lane_key,
                            "launch_spec": launch_spec,
                            **({"kanban": durable_info} if durable_info else {}),
                        }
                    handle = _do_launch()
            else:
                handle = _do_launch()

            handle_dict = handle.to_dict() if hasattr(handle, "to_dict") else dict(handle)
            subagent_id = str(handle_dict.get("subagent_id") or "")
            conn.execute(
                "UPDATE steps SET subagent_id = ?, lane_key = ? WHERE scope_id = ? AND step_id = ?",
                (subagent_id, lane_key, scope_id, int(step_id)),
            )
            _update_step_packet(conn, scope_id, step_id, {"_handle": handle_dict, "lane_key": lane_key})
            return {
                "ok": True,
                "launched": True,
                "mode": "subagent_lifecycle",
                "scope_id": scope_id,
                "step_id": step_id,
                "subagent_id": subagent_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "allowed_toolsets": list(toolsets),
                "bound_claims": bound_claims,
                **({"kanban": durable_info} if durable_info else {}),
            }
        except SubagentLifecycleError as exc:
            logger.debug("subagent_lifecycle.launch fallback (%s): %s", scope_id, exc)
            launch_errors.append(f"subagent_lifecycle: {exc}")
        except Exception as exc:
            logger.warning("subagent_lifecycle.launch error (%s): %s", scope_id, exc)
            launch_errors.append(f"subagent_lifecycle: {exc}")
    else:
        launch_errors.append("subagent_lifecycle unavailable")

    dispatch_fn = getattr(ctx, "dispatch_tool", None)
    if callable(dispatch_fn):
        try:
            raw = dispatch_fn(
                "delegate_task",
                {"tasks": [{"goal": tagged_goal, "context": work_packet}]},
            )
            parsed = _json_loads(raw, {})
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                launch_errors.append(f"delegate_task: {parsed.get('error') or 'failed'}")
            else:
                subagent_id = str(parsed.get("subagent_id") or "")
                if not subagent_id and isinstance(parsed.get("tasks"), list) and parsed["tasks"]:
                    subagent_id = str(parsed["tasks"][0].get("subagent_id") or "")
                if subagent_id:
                    conn.execute(
                        "UPDATE steps SET subagent_id = ?, lane_key = ? WHERE scope_id = ? AND step_id = ?",
                        (subagent_id, lane_key, scope_id, int(step_id)),
                    )
                    conn.commit()
                return {
                    "ok": True,
                    "launched": True,
                    "mode": "delegate_task",
                    "scope_id": scope_id,
                    "step_id": step_id,
                    "subagent_id": subagent_id or None,
                    "role_profile": profile.name,
                    "lane_key": lane_key,
                    "allowed_toolsets": list(toolsets),
                    "bound_claims": bound_claims,
                    "delegate_result": parsed or raw,
                    **({"kanban": durable_info} if durable_info else {}),
                }
        except Exception as exc:
            launch_errors.append(f"delegate_task: {exc}")
    else:
        launch_errors.append("delegate_task unavailable")

    _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
    return {
        "ok": False,
        "launched": False,
        "error": "; ".join(launch_errors) or "no live launch path available",
        "scope_id": scope_id,
        "step_id": step_id,
        "role_profile": profile.name,
        "lane_key": lane_key,
        "launch_spec": launch_spec,
        **({"kanban": durable_info} if durable_info else {}),
    }


def _resolve_target(conn: Any, scope_id: str, target: str) -> dict[str, Any]:
    """Resolve target (step_id, child_session, role_name, lane_key) in a scope."""
    ref = (target or "").strip()
    if not ref:
        raise ValueError("target is required")

    if ref.isdigit():
        step = _step_fetch(conn, scope_id, int(ref))
        if step:
            packet = _json_loads(step.get("work_packet_json"), {})
            return {
                "step_id": int(step["step_id"]),
                "child_session": step.get("child_session") or "",
                "subagent_id": step.get("subagent_id") or "",
                "role_name": step.get("lane_key") or step.get("name") or "",
                "handle": packet.get("_handle"),
            }

    # Try bus.resolve_member first if present
    resolver = getattr(_bus, "resolve_member", None)
    if callable(resolver):
        with contextlib.suppress(Exception):
            member = resolver(conn, scope_id, ref)
            if isinstance(member, dict):
                cs = str(member.get("child_session") or "")
                step_row = conn.execute(
                    "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                    (scope_id, cs),
                ).fetchone()
                packet = _json_loads(step_row["work_packet_json"], {}) if step_row else {}
                return {
                    "step_id": int(step_row["step_id"]) if step_row else 0,
                    "child_session": cs,
                    "subagent_id": str(member.get("subagent_id") or (step_row["subagent_id"] if step_row else "") or ""),
                    "role_name": str(member.get("role_name") or ""),
                    "handle": packet.get("_handle"),
                }

    rows = conn.execute("SELECT * FROM roster WHERE scope_id = ?", (scope_id,)).fetchall()
    low = ref.lower()
    for r in rows:
        rd = dict(r)
        cs = str(rd.get("child_session") or "")
        rn = str(rd.get("role_name") or "").lower()
        if cs == ref or cs.endswith(ref) or rn == low or str(rd.get("subagent_id") or "") == ref:
            step_row = conn.execute(
                "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                (scope_id, cs),
            ).fetchone()
            packet = _json_loads(step_row["work_packet_json"], {}) if step_row else {}
            return {
                "step_id": int(step_row["step_id"]) if step_row else 0,
                "child_session": cs,
                "subagent_id": str(rd.get("subagent_id") or (step_row["subagent_id"] if step_row else "") or ""),
                "role_name": str(rd.get("role_name") or ""),
                "handle": packet.get("_handle"),
            }

    step_row = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND (LOWER(lane_key) = ? OR LOWER(name) = ?) ORDER BY step_id DESC LIMIT 1",
        (scope_id, low, low),
    ).fetchone()
    if step_row:
        sd = dict(step_row)
        packet = _json_loads(sd.get("work_packet_json"), {})
        return {
            "step_id": int(sd["step_id"]),
            "child_session": str(sd.get("child_session") or ""),
            "subagent_id": str(sd.get("subagent_id") or ""),
            "role_name": str(sd.get("lane_key") or sd.get("name") or ""),
            "handle": packet.get("_handle"),
        }

    raise ValueError(f"no member or step matching {target!r} in scope {scope_id!r}")


def wake_member(
    ctx: Any,
    conn: Any,
    scope_id: str,
    target: str,
    action: str,
    message: str = "",
    *,
    timeout_s: int = 30,
) -> dict:
    """Execute steer, continue, cancel, retire, or wait directly without 2-step JSON copy-paste."""
    act = (action or "").strip().lower()
    if act not in ("steer", "continue", "cancel", "retire", "wait"):
        return {"ok": False, "error": "action must be one of: steer, continue, cancel, retire, wait"}

    if act == "wait":
        timeout = max(1, min(int(timeout_s or 30), 60))
        ref = (target or "").strip() or "*"
        wild = ref in ("*", "all", "any")
        target_step_id = 0
        target_child = ""
        if not wild:
            try:
                t_info = _resolve_target(conn, scope_id, ref)
                target_step_id = int(t_info.get("step_id") or 0)
                target_child = str(t_info.get("child_session") or "")
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        deadline = time.monotonic() + timeout
        scope_init = _bus.scope_get(conn, scope_id) or {}
        steps_init = _steps_in_scope(conn, scope_id)
        init_snap = tuple(
            (int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1))
            for s in steps_init
        )
        init_target_state: tuple[str, int] | None = None
        if not wild and target_step_id:
            st0 = _step_fetch(conn, scope_id, target_step_id)
            if st0 is not None:
                init_target_state = (str(st0.get("status") or ""), int(st0.get("attempt") or 1))
        timed_out = False

        while True:
            scope_now = _bus.scope_get(conn, scope_id) or {}
            scope_state = str(scope_now.get("state") or "open")
            steps_now = _steps_in_scope(conn, scope_id)
            if scope_state in ("closed", "closing") or scope_now.get("closed_ts"):
                break
            if wild:
                non_terminal = any(
                    str(s.get("status") or "") in ("pending", "active", "waiting")
                    for s in steps_now
                )
                if not steps_now or not non_terminal:
                    break
                cur_snap = tuple(
                    (int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1))
                    for s in steps_now
                )
                if cur_snap != init_snap:
                    break
            elif target_step_id:
                st = _step_fetch(conn, scope_id, target_step_id)
                if st is None:
                    break
                cur_state = (str(st.get("status") or ""), int(st.get("attempt") or 1))
                if cur_state[0] in ("done", "skipped", "failed") or (
                    init_target_state is not None and cur_state != init_target_state
                ):
                    break
            elif target_child:
                rrow = conn.execute(
                    "SELECT state FROM roster WHERE scope_id = ? AND child_session = ?",
                    (scope_id, target_child),
                ).fetchone()
                if rrow is None or str(rrow["state"] or "") != "active":
                    break
            if time.monotonic() >= deadline:
                timed_out = True
                break
            time.sleep(0.4)

        scope_now = _bus.scope_get(conn, scope_id) or {}
        steps_now = _steps_in_scope(conn, scope_id)
        return {
            "ok": True,
            "action": "wait",
            "scope_id": scope_id,
            "target": ref,
            "timed_out": timed_out,
            "scope_state": str(scope_now.get("state") or "open"),
            "steps": [
                {
                    "step_id": int(s["step_id"]),
                    "name": s.get("name") or "",
                    "role_profile": s.get("role_profile") or "",
                    "status": s.get("status") or "",
                    "attempt": int(s.get("attempt") or 1),
                }
                for s in steps_now[:25]
            ],
        }

    try:
        info = _resolve_target(conn, scope_id, target)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    child_session = info["child_session"]
    subagent_id = info["subagent_id"]
    handle = info["handle"]
    lifecycle = getattr(ctx, "subagent_lifecycle", None) if ctx is not None else None
    scope_row = _bus.scope_get(conn, scope_id) or {}
    root_swarm_id = str(scope_row.get("root_swarm_id") or scope_id)

    def _run_bound(fn: Any) -> Any:
        cur_parent = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
        cur_depth = int(getattr(cur_parent, "_delegate_depth", 0) or 0) if cur_parent is not None else 0
        if cur_parent is None or cur_depth > 0:
            with bind_scope_owner(root_swarm_id):
                return fn()
        return fn()

    if act == "steer":
        if not (message or "").strip():
            return {"ok": False, "error": "message is required for action='steer'"}
        if not child_session and not subagent_id:
            return {"ok": False, "error": f"target {target!r} has no active session or subagent_id to steer"}
        msg_id = 0
        if child_session:
            msg_id = _bus.post_msg(
                conn,
                scope_id,
                sender_session="coordinator",
                sender_name="lead",
                kind="steer",
                body=message.strip(),
                to_session=child_session,
            )
        steered = False
        method = "bus_steer"
        if lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                steered = bool(_run_bound(lambda: lifecycle.steer(handle, message.strip())))
                if steered:
                    method = "subagent_lifecycle.steer"
        if not steered and ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(
                    lambda: ctx.dispatch_tool(
                        "delegate_task",
                        {"action": "steer", "subagent_id": subagent_id, "message": message.strip()},
                    )
                )
                steered = True
                method = "delegate_task.steer"
        return {
            "ok": True,
            "action": "steer",
            "scope_id": scope_id,
            "target": info["role_name"] or child_session or target,
            "delivered": steered,
            "method": method,
            "message_id": msg_id,
        }

    if act == "continue":
        if not subagent_id:
            return {"ok": False, "error": f"target {target!r} has no recorded subagent_id to continue"}
        if ctx is not None and hasattr(ctx, "dispatch_tool"):
            def _do_continue() -> Any:
                with _suppress_post_tool_call_hook(False):
                    return ctx.dispatch_tool(
                        "delegate_task",
                        {"action": "continue", "subagent_id": subagent_id, "message": message or "Continue your step."},
                    )

            try:
                raw = _run_bound(_do_continue)
            except Exception as exc:
                return {
                    "ok": False,
                    "action": "continue",
                    "scope_id": scope_id,
                    "subagent_id": subagent_id,
                    "error": f"delegate_task continue failed: {exc}",
                }

            parsed = _json_loads(raw, {})
            if isinstance(parsed, dict) and (parsed.get("ok") is False or parsed.get("error")):
                return {
                    "ok": False,
                    "action": "continue",
                    "scope_id": scope_id,
                    "subagent_id": subagent_id,
                    "error": str(parsed.get("error") or "delegate_task continue failed"),
                    "result": parsed,
                }
            if child_session:
                conn.execute(
                    "UPDATE roster SET state = 'active', last_seen_ts = ? WHERE scope_id = ? AND child_session = ?",
                    (time.time(), scope_id, child_session),
                )
                conn.commit()
            return {
                "ok": True,
                "action": "continue",
                "scope_id": scope_id,
                "subagent_id": subagent_id,
                "result": parsed or raw,
            }
        return {"ok": False, "error": "ctx.dispatch_tool unavailable for continue"}

    if act == "cancel":
        cancelled = False
        method = "none"
        if lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                res = _run_bound(lambda: lifecycle.cancel(handle, reason=message or "cancelled by scope lead"))
                cancelled = bool(getattr(res, "accepted", False))
                method = "subagent_lifecycle.cancel"
        if not cancelled and ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(lambda: ctx.dispatch_tool("delegate_task", {"action": "stop", "subagent_id": subagent_id}))
                cancelled = True
                method = "delegate_task.stop"
        if child_session:
            conn.execute(
                "UPDATE roster SET state = 'idle', stopped_ts = ? WHERE scope_id = ? AND child_session = ?",
                (time.time(), scope_id, child_session),
            )
            conn.commit()
        target_step_id = int(info.get("step_id") or 0)
        if target_step_id:
            st_row = _step_fetch(conn, scope_id, target_step_id)
            if st_row and str(st_row.get("status") or "") == "pending":
                _mark_step_terminal(conn, scope_id, target_step_id, "skipped")
                _release_holder_claims(conn, scope_id, f"step:{target_step_id}")
                if not cancelled:
                    cancelled = True
                    method = "step_skipped"
        return {
            "ok": True,
            "action": "cancel",
            "scope_id": scope_id,
            "subagent_id": subagent_id or None,
            "cancelled": cancelled,
            "method": method,
        }

    # retire
    if lifecycle is not None and handle:
        with contextlib.suppress(Exception):
            _run_bound(lambda: lifecycle.cancel(handle, reason=message or "retired"))
    elif ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
        with contextlib.suppress(Exception):
            _run_bound(lambda: ctx.dispatch_tool("delegate_task", {"action": "stop", "subagent_id": subagent_id}))

    retire_fn = getattr(_bus, "roster_retire", None)
    if callable(retire_fn) and child_session:
        try:
            sig = inspect.signature(retire_fn)
            if "reason" in sig.parameters:
                retire_fn(conn, scope_id, child_session, reason=message or "retired")
            else:
                retire_fn(conn, scope_id, child_session)
        except Exception:
            _retire_sql(conn, scope_id, child_session)
    elif child_session:
        _retire_sql(conn, scope_id, child_session)

    return {
        "ok": True,
        "action": "retire",
        "scope_id": scope_id,
        "target": info["role_name"] or child_session or target,
        "retired": True,
    }


def _retire_sql(conn: Any, scope_id: str, child_session: str) -> None:
    now = time.time()
    conn.execute(
        "UPDATE roster SET state = 'retired', stopped_ts = COALESCE(stopped_ts, ?) WHERE scope_id = ? AND child_session = ?",
        (now, scope_id, child_session),
    )
    conn.execute(
        "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
        (scope_id, child_session),
    )
    conn.commit()


def _has_verifier_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> bool:
    rows = conn.execute(
        "SELECT step_id, work_packet_json FROM steps WHERE scope_id = ? AND role_profile = 'verifier'",
        (scope_id,),
    ).fetchall()
    for r in rows:
        pkt = _json_loads(r["work_packet_json"], {})
        if int(pkt.get("verify_of_step") or 0) == int(step_id) and int(pkt.get("verify_of_attempt") or 0) == int(attempt):
            return True
    return False


def _latest_verdict_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'verdict' ORDER BY id DESC LIMIT 1",
        (scope_id, int(step_id), int(attempt)),
    ).fetchone()
    return dict(row) if row is not None else None


def _compile_scope_digest(conn: Any, scope: dict, steps: list[dict]) -> str:
    done = sum(1 for s in steps if s.get("status") == "done")
    total = len(steps)
    failed = [s.get("name") or s.get("step_id") for s in steps if s.get("status") in ("failed", "waiting")]
    goal = _clip(str(_json_loads(scope.get("vision_anchor_json"), {}).get("goal") or ""), 180)
    parts = [f"Scope {scope['scope_id']} (tier {scope.get('tier','B')}): {done}/{total} steps done."]
    if goal:
        parts.append(f"Goal: {goal}")
    if failed:
        parts.append(f"Attention: {', '.join(str(x) for x in failed[:4])}")
    return _clip(" ".join(parts), SCOPE_DIGEST_MAX_CHARS)


def _notify_parent(ctx: Any, scope: dict, text: str) -> None:
    route_key = str(_json_loads(scope.get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
    target_key = route_key or str(scope.get("owner_session") or "")
    if ctx is not None and hasattr(ctx, "inject_message") and target_key:
        with contextlib.suppress(Exception):
            ctx.inject_message(text, session_key=target_key)


def _has_delta_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'delta' LIMIT 1",
        (scope_id, int(step_id), int(attempt)),
    ).fetchone()
    return row is not None


def _has_open_escalation(step: dict) -> bool:
    esc = _json_loads(step.get("escalation_json"), {})
    return isinstance(esc, dict) and esc.get("state") == "open"


def _mark_step_terminal(conn: Any, scope_id: str, step_id: int, status: str) -> None:
    fn = getattr(_bus, "step_mark_done", None)
    if callable(fn):
        try:
            fn(conn, scope_id, step_id, status=status)
            return
        except TypeError:
            fn(conn, scope_id, step_id)
            return
        except Exception as exc:
            logger.debug("bus.step_mark_done fallback: %s", exc)
    conn.execute(
        "UPDATE steps SET status = ?, ended_ts = COALESCE(ended_ts, ?) WHERE scope_id = ? AND step_id = ?",
        (status, time.time(), scope_id, int(step_id)),
    )
    conn.commit()


def _crashed_verifier_count(conn: Any, scope_id: str, target_step_id: int, target_attempt: int) -> int:
    rows = conn.execute(
        "SELECT work_packet_json FROM steps WHERE scope_id = ? AND role_profile = 'verifier' AND status = 'skipped'",
        (scope_id,),
    ).fetchall()
    count = 0
    for r in rows:
        pkt = _json_loads(r["work_packet_json"], {})
        tid = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
        tatt = int(pkt.get("verify_of_attempt") or 1)
        if tid == int(target_step_id) and tatt == int(target_attempt):
            count += 1
    return count


def _escalate_freeze(
    ctx: Any,
    conn: Any,
    scope: dict,
    step_id: int,
    attempt: int,
    max_attempts: int,
    reason: str,
    retry_res: dict,
) -> dict:
    scope_id = str(scope["scope_id"])
    parent_scope_id = scope.get("parent_scope_id")
    freeze_msg = (
        f"[2-Fail Freeze] scope={scope_id} step={step_id} froze after {attempt}/{max_attempts} "
        f"attempts: {_clip(reason, 250)}"
    )
    if parent_scope_id:
        _bus.post_msg(
            conn,
            parent_scope_id,
            sender_session=scope.get("owner_session") or scope_id,
            sender_name=scope_id,
            kind="need_decision",
            body=freeze_msg,
        )
        parent_scope = _bus.scope_get(conn, str(parent_scope_id))
        if parent_scope and parent_scope.get("owner_session"):
            _notify_parent(ctx, parent_scope, freeze_msg)
    _notify_parent(ctx, scope, freeze_msg)
    return {
        "ok": True,
        "action": "frozen_escalated",
        "scope_id": scope_id,
        "step_id": int(step_id),
        "retry": retry_res,
    }


def _retire_member_preserving_waiting(conn: Any, scope_id: str, child_session: str, summary: str = "") -> None:
    """Retire a prior attempt's member without marking waiting steps as failed."""
    if not child_session:
        return
    retire_fn = getattr(_bus, "roster_retire", None)
    if callable(retire_fn):
        try:
            sig = inspect.signature(retire_fn)
            kw: dict[str, Any] = {}
            if "fail_waiting" in sig.parameters:
                kw["fail_waiting"] = False
            if "summary" in sig.parameters:
                kw["summary"] = summary
            elif "reason" in sig.parameters:
                kw["reason"] = summary
            retire_fn(conn, scope_id, child_session, **kw)
            return
        except Exception as exc:
            logger.debug("bus.roster_retire fallback: %s", exc)
    now = time.time()
    conn.execute(
        "UPDATE roster SET state = 'retired', stopped_ts = COALESCE(stopped_ts, ?), last_seen_ts = ? "
        "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
        (now, now, scope_id, child_session),
    )
    conn.execute(
        "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
        (scope_id, child_session),
    )
    conn.commit()


def _retry_or_freeze_coder(
    ctx: Any,
    conn: Any,
    scope: dict,
    target_step_id: int,
    reason: str,
    *,
    failure_delta: str,
    attempt_hint: int = 1,
) -> dict:
    scope_id = str(scope["scope_id"])
    cur_step = _step_fetch(conn, scope_id, target_step_id)
    prev_holder = str((cur_step or {}).get("child_session") or "").strip()
    retry_res = _bus.step_retry_or_freeze(conn, scope_id, target_step_id, reason)
    frozen = bool(
        retry_res.get("action") == "freeze"
        or retry_res.get("frozen")
        or retry_res.get("escalated")
        or retry_res.get("status") == "waiting"
    )
    if not frozen:
        if prev_holder:
            _release_holder_claims(conn, scope_id, prev_holder)
            row = conn.execute(
                "SELECT state FROM roster WHERE scope_id = ? AND child_session = ?",
                (scope_id, prev_holder),
            ).fetchone()
            if row and str(row["state"] or "") != "retired":
                _retire_member_preserving_waiting(conn, scope_id, prev_holder, summary="retired before retry")
        _release_holder_claims(conn, scope_id, f"step:{int(target_step_id)}")
        conn.execute(
            "UPDATE steps SET child_session = NULL, subagent_id = NULL WHERE scope_id = ? AND step_id = ?",
            (scope_id, int(target_step_id)),
        )
        _update_step_packet(conn, scope_id, int(target_step_id), {"failure_delta": failure_delta})
        spawn_res = spawn_step(ctx, conn, scope_id, int(target_step_id))
        return {
            "ok": True,
            "action": "retried_coder",
            "scope_id": scope_id,
            "step_id": int(target_step_id),
            "retry": retry_res,
            "spawn": spawn_res,
        }
    max_attempts = int(retry_res.get("max_attempts") or 2)
    att = int(retry_res.get("attempt") or attempt_hint)
    return _escalate_freeze(ctx, conn, scope, target_step_id, att, max_attempts, reason, retry_res)


def on_step_completed(ctx: Any, conn: Any, scope_id: str, step_id: int) -> dict:
    """Deterministic Python outer loop driven by subagent_stop / hive_submit."""
    scope = _bus.scope_get(conn, scope_id)
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    if scope.get("state") in ("closed", "closing") or scope.get("closed_ts"):
        return {"ok": True, "action": "noop", "reason": "scope_closed"}

    step = _step_fetch(conn, scope_id, step_id)
    if not step:
        return {"ok": False, "error": f"step {step_id} not found"}

    tier = str(scope.get("tier") or "B").upper()
    role = str(step.get("role_profile") or "coder")
    status = str(step.get("status") or "")
    attempt = max(1, int(step.get("attempt") or 1))
    packet = _json_loads(step.get("work_packet_json"), {})

    # 1a. Crashed coder/documenter/refinery -> retry or 2-Fail Freeze (Defect #1 & P1-3)
    if role in ("coder", "documenter", "refinery") and status == "failed":
        crash_reason = "refinery_crashed" if role == "refinery" else "worker_crashed"
        return _retry_or_freeze_coder(
            ctx,
            conn,
            scope,
            int(step_id),
            crash_reason,
            failure_delta=f"Previous {role} crashed or exited with failure without submitting ({crash_reason}).",
            attempt_hint=attempt,
        )

    # 1b. Tier B/C coder/documenter submitted (done or waiting on requires_verdict) -> auto-create & spawn fresh verifier
    if (
        role in ("coder", "documenter")
        and status in ("done", "waiting")
        and tier in ("B", "C")
        and _has_delta_for(conn, scope_id, step_id, attempt)
        and not _has_open_escalation(step)
    ):
        if not _has_verifier_for(conn, scope_id, step_id, attempt):
            v_step_id = _create_step(
                conn,
                scope_id,
                name=f"verify-{step.get('lane_key') or step_id}",
                role_profile="verifier",
                objective=(
                    f"Independently verify step {step_id} ({step.get('lane_key') or step.get('name')}) "
                    f"attempt {attempt}. Run acceptance checks and submit PASS or FAIL verdict."
                ),
                acceptance_cmd=str(step.get("evidence_cmd") or packet.get("acceptance_cmd") or ""),
                lane_key=f"verify-{step_id}-a{attempt}",
                extra_packet={
                    "verify_of_step": int(step_id),
                    "target_step_id": int(step_id),
                    "verify_of_attempt": int(attempt),
                    "coder_session": step.get("child_session") or "",
                },
            )
            spawn_res = spawn_step(ctx, conn, scope_id, v_step_id)
            return {
                "ok": True,
                "action": "spawned_verifier",
                "scope_id": scope_id,
                "verified_step_id": int(step_id),
                "verifier_step_id": v_step_id,
                "spawn": spawn_res,
            }

    # 2. Verifier completed or crashed -> handle crash replacement, PASS, or FAIL (retry / 2-Fail Freeze)
    if role == "verifier":
        target_step_id = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
        target_attempt = int(packet.get("verify_of_attempt") or 1)
        if status == "failed":
            # Defect #2: mark crashed verifier terminal ('skipped') so it never blocks Refinery or scope_close
            _mark_step_terminal(conn, scope_id, int(step_id), "skipped")
            if target_step_id:
                target_step = _step_fetch(conn, scope_id, target_step_id)
                max_v_attempts = max(1, int((target_step or {}).get("max_attempts") or 2))
                crashed_count = _crashed_verifier_count(conn, scope_id, target_step_id, target_attempt)
                if crashed_count < max_v_attempts:
                    t_pkt = _json_loads((target_step or {}).get("work_packet_json"), {})
                    v_step_id = _create_step(
                        conn,
                        scope_id,
                        name=f"verify-{(target_step or {}).get('lane_key') or target_step_id}",
                        role_profile="verifier",
                        objective=(
                            f"Independently verify step {target_step_id} ({(target_step or {}).get('lane_key') or target_step_id}) "
                            f"attempt {target_attempt} (replacement after verifier crash). Run acceptance checks and submit PASS or FAIL."
                        ),
                        acceptance_cmd=str((target_step or {}).get("evidence_cmd") or t_pkt.get("acceptance_cmd") or ""),
                        lane_key=f"verify-{target_step_id}-a{target_attempt}-r{crashed_count + 1}",
                        extra_packet={
                            "verify_of_step": target_step_id,
                            "target_step_id": target_step_id,
                            "verify_of_attempt": target_attempt,
                            "coder_session": (target_step or {}).get("child_session") or "",
                        },
                    )
                    spawn_res = spawn_step(ctx, conn, scope_id, v_step_id)
                    return {
                        "ok": True,
                        "action": "replaced_crashed_verifier",
                        "scope_id": scope_id,
                        "verified_step_id": target_step_id,
                        "verifier_step_id": v_step_id,
                        "spawn": spawn_res,
                    }
                return _retry_or_freeze_coder(
                    ctx,
                    conn,
                    scope,
                    target_step_id,
                    "verifier_crashed",
                    failure_delta="Verification crashed repeatedly (verifier_crashed); re-verify/re-submit.",
                    attempt_hint=target_attempt,
                )
        elif target_step_id:
            verdict_art = _latest_verdict_for(conn, scope_id, target_step_id, target_attempt)
            verdict_val = ""
            reason = ""
            if verdict_art:
                meta = _json_loads(verdict_art.get("meta_json"), {})
                verdict_val = str(meta.get("verdict") or verdict_art.get("name") or "").upper()
                reason = str(verdict_art.get("body") or "")
            if "FAIL" in verdict_val:
                return _retry_or_freeze_coder(
                    ctx,
                    conn,
                    scope,
                    target_step_id,
                    reason or "verifier failed",
                    failure_delta=reason or "Previous verifier attempt failed.",
                    attempt_hint=target_attempt,
                )

    # 3. Check if all steps in scope are terminal (done/skipped) using atomic CAS helpers (Defect #5)
    steps = _steps_in_scope(conn, scope_id)
    open_steps = [s for s in steps if s.get("status") not in ("done", "skipped")]
    if not open_steps and steps:
        if tier in ("B", "C"):
            claim_ref_fn = getattr(_bus, "scope_claim_refinery", None)
            if callable(claim_ref_fn):
                coder_cmds = [
                    str(s.get("evidence_cmd") or "").strip()
                    for s in steps
                    if s.get("role_profile") in ("coder", "documenter") and str(s.get("evidence_cmd") or "").strip()
                ]
                ref_cmd = " && ".join(dict.fromkeys(coder_cmds)) if coder_cmds else ""
                ref_kwargs: dict[str, Any] = {
                    "work_packet": {
                        "objective": f"Integrate verified changes for scope {scope_id} and run final suite.",
                        "acceptance_cmd": ref_cmd,
                        "lane_key": "refinery",
                    },
                }
                sig = inspect.signature(claim_ref_fn)
                if "require_multi_mutator" in sig.parameters:
                    ref_kwargs["require_multi_mutator"] = True
                ref_id = claim_ref_fn(conn, scope_id, **ref_kwargs)
                if ref_id and ref_cmd:
                    conn.execute(
                        "UPDATE steps SET evidence_cmd = ? WHERE scope_id = ? AND step_id = ?",
                        (ref_cmd, scope_id, int(ref_id)),
                    )
                    conn.commit()
            else:
                ref_id = None
            if ref_id:
                spawn_res = spawn_step(ctx, conn, scope_id, int(ref_id))
                return {
                    "ok": True,
                    "action": "spawned_refinery",
                    "scope_id": scope_id,
                    "refinery_step_id": int(ref_id),
                    "spawn": spawn_res,
                }

        claim_dig_fn = getattr(_bus, "scope_claim_digest", None)
        claimed_digest = bool(claim_dig_fn(conn, scope_id)) if callable(claim_dig_fn) else True
        if not claimed_digest:
            return {
                "ok": True,
                "action": "noop",
                "reason": "digest_or_refinery_already_claimed",
                "scope_id": scope_id,
            }

        digest = _compile_scope_digest(conn, scope, steps)
        target_scope = scope.get("parent_scope_id") or scope_id
        with contextlib.suppress(Exception):
            conn.execute(
                """
                INSERT OR REPLACE INTO artifacts
                    (scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts)
                VALUES (?, 0, 1, ?, 'scope_digest', ?, '{}', '', ?, ?)
                """,
                (target_scope, f"scope_digest:{scope_id}", digest, scope.get("owner_session") or scope_id, time.time()),
            )
            conn.commit()
        _notify_parent(ctx, scope, f"[Scope Ready] {digest}")
        return {
            "ok": True,
            "action": "scope_digest_ready",
            "scope_id": scope_id,
            "digest": digest,
        }

    ready = _bus.step_ready(conn, scope_id) if hasattr(_bus, "step_ready") else []
    return {
        "ok": True,
        "action": "step_completed",
        "scope_id": scope_id,
        "step_id": int(step_id),
        "ready_step_ids": [int(s["step_id"]) for s in ready if isinstance(s, dict) and "step_id" in s],
    }
