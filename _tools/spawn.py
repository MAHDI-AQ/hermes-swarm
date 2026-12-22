"""Swarm tools submodule: spawn."""
from __future__ import annotations

import contextlib, importlib, json, os, re, time
from typing import Any

from ._ref import tools_ref as _t


def _reconcile_children_max(ctx: Any = None) -> dict[str, Any]:
    """Make the advertised child-turn cap equal the one the runner semaphore enforces.

    ``bus.limits()['children_max']`` is only a mirror. The leaf semaphore acquires
    ``_max_concurrent_children_cap(ctx)`` = the plugin config knob
    (``max_concurrent_children`` / ``delegation.max_concurrent_children``). Calling
    ``bus.set_limits(children_max=N)`` on its own used to change the advertised number while the
    semaphore kept a different one. Config is the single source of truth: every spawn re-publishes
    the runner's resolved value, so ``limits()`` and ``_effective_leaf_concurrency_cap(ctx)`` agree.
    Fail-safe: never raises, returns {} when the runner helper is unavailable.
    """
    cap_fn = getattr(_t._driver, "_max_concurrent_children_cap", None)
    if not callable(cap_fn):
        return {}
    try:
        cap = max(0, int(cap_fn(ctx) or 0))
    except Exception:
        return {}
    try:
        current = int(_t._bus.limits().get("children_max") or 0)
    except Exception:
        current = None
    if current == cap:
        return {"children_max": cap, "children_max_source": "config", "updated": False}
    try:
        _t._bus.set_limits(children_max=cap, source="config")
    except Exception as exc:
        _t.logger.debug("children_max reconcile skipped: %s", exc)
        return {"children_max": cap, "children_max_source": "config", "updated": False}
    return {"children_max": cap, "children_max_source": "config", "updated": True}


def _agent_depth(conn: Any, root_swarm_id: str, session_id: str, *, cap: int = 64) -> int:
    """Number of agent levels below the primary/root owner (root owner = 0, coordinator = 1, ...)."""
    sid = str(session_id or "").strip()
    finder = getattr(_t._bus, "roster_find_in_tree", None)
    if not sid or not root_swarm_id or not callable(finder):
        return 0
    row = finder(conn, root_swarm_id, sid)
    depth, seen = 0, set()
    while row is not None and depth < cap:
        cs = str(row.get("child_session") or "").strip()
        if cs and cs in seen:
            break
        if cs:
            seen.add(cs)
        depth += 1
        parent = str(row.get("parent_session") or row.get("root_parent_session_id") or "").strip()
        if not parent or parent in seen:
            break
        row = finder(conn, root_swarm_id, parent)
    return depth


def _concise_dispatch_objective(raw: str, *, limit: int = 160) -> str:
    """Return a clean single-line summary of the first non-empty line in a spawn brief."""
    for raw_ln in str(raw or "").splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("```") or set(ln) <= set("-=*_"):
            continue
        ln = re.sub(r"^(?:#+\s*|[-*+]\s+|\d+\.\s+|>\s+)+", "", ln).strip()
        ln = " ".join(ln.split())
        if ln:
            if len(ln) <= limit:
                return ln
            cut = ln[: max(1, limit - 1)].rsplit(" ", 1)[0].strip()
            if not cut or len(cut) < limit // 2:
                cut = ln[: max(1, limit - 1)].rstrip()
            return f"{cut}…"
    return "Active lane"

def _record_spawn_dispatch_msg(
    conn: Any,
    scope_id: str,
    *,
    sender_session: str,
    lane_name: str,
    role_profile: str,
    objective: str,
    child_session: str = "",
    step_id: int = 0,
) -> None:
    """Record a 1-line dispatch notice on the board when a teammate launches (zero duplicate wake)."""
    try:
        target_sess: str | None = None
        cs = str(child_session or "").strip()
        if not cs and step_id > 0:
            st_row = conn.execute(
                "SELECT child_session FROM steps WHERE scope_id = ? AND step_id = ?",
                (scope_id, int(step_id)),
            ).fetchone()
            if st_row and st_row["child_session"]:
                cs = str(st_row["child_session"]).strip()
        if not cs:
            m_hit = _t._bus.resolve_member(conn, scope_id, lane_name)
            if isinstance(m_hit, dict) and m_hit.get("child_session"):
                cs = str(m_hit["child_session"]).strip()
        if cs and _t._bus.member_row(conn, scope_id, cs) is not None:
            target_sess = cs
        sender_label = (_t._caller_name(conn, scope_id, sender_session) or "primary").lstrip("@") or "primary"
        concise_obj = _concise_dispatch_objective(objective, limit=160)
        dispatch_body = f"Assigned @{lane_name} ({role_profile}) — {concise_obj}"
        wake_kw = {"wake_target": False} if _t._BUS_CAPS.has(_t._bus.post_msg, "wake_target") else {}
        if _t._BUS_CAPS.has(_t._bus.post_msg, "wake_exempt"):
            wake_kw["wake_exempt"] = 1
        msg_ref = _t._bus.post_msg(
            conn,
            scope_id,
            sender_session or "owner",
            sender_label,
            "info",
            dispatch_body,
            to_session=target_sess,
            parse_mentions=False,
            **wake_kw,
        )
        # Belt-and-suspenders: advance the spawned seat's wake/cursor floor past its own
        # assignment echo so it can never trigger unread_tail_drain or replay on turn end.
        disp_id = int(getattr(msg_ref, "id", 0) or (msg_ref.get("id") if isinstance(msg_ref, dict) else 0) or 0)
        if disp_id > 0 and target_sess:
            adv_fn = getattr(_t._bus, "roster_advance_wake_seq", None)
            if callable(adv_fn):
                with contextlib.suppress(Exception):
                    adv_fn(conn, scope_id, target_sess, disp_id)
        _t._driver.signal_board_event()
    except Exception:
        pass

_SPAWN_BATCH_SHARED_KEYS = (
    "scope_id",
    "parent_scope_id",
    "workstream",
    "model_tier",
    "ephemeral",
    "acceptance_cmd",
    "evidence_cmd",
    "tier",
    "domain",
)

_COORDINATOR_FIRST_MSG = (
    "[swarm] Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
    "— Primary stays Vision-Only and never spawns specialists directly."
)

#: Flat-pocket allowance (v26.0 Wave 3.3). A ``P3`` pocket preset has no ``@coordinator``
#: seat, so Primary *is* its control plane and dispatches the pocket's own specialist
#: lanes itself. Every preset that carries a control seat keeps the Vision-Only guard.
_POCKET_PROFILE = "P3"


def _pocket_specialist_allowance(conn: Any, scope_id: str, scope_row: dict) -> dict[str, Any] | None:
    """Allowance record for a flat P3 pocket scope; ``None`` means "not a pocket".

    ``{"allowed": True}`` lets Primary dispatch one of the pocket's own specialist lanes.
    ``{"allowed": False}`` means the pocket's specialist seats are already filled, so the
    caller gets a typed refusal instead of the coordinator-first redirect (a pocket has no
    coordinator seat to spawn). Nothing here relaxes a preset with a coordinator seat.
    """
    mod = _profiles_module()
    if mod is None or not scope_id or not isinstance(scope_row, dict):
        return None
    try:
        spec = _t._driver._json_loads(scope_row.get("loop_spec_json"), {})
        if not isinstance(spec, dict):
            return None
        name = str(mod.normalise_profile(spec.get("profile")) or "")
        is_primary_direct_pocket = (
            str(spec.get("profile_source") or "").strip().lower() == "primary_direct"
            and str(spec.get("launch_mode") or "").strip().lower() == "primary_direct"
            and not bool(spec.get("needs_coordinator"))
        )
        if name != _POCKET_PROFILE and not is_primary_direct_pocket:
            return None
        seats = int((mod.profile_spec(name) or {}).get("seats") or 0)
        explicit_cap = int(spec.get("pocket_max_specialists") or 0)
        allowance = max(1, seats - 1, explicit_cap)  # the pocket's specialist seats (primary excluded)
    except Exception:
        return None
    live = 0
    try:
        for row in _t._bus.roster_list(conn, scope_id) or []:
            role = str((row or {}).get("role_profile") or "").strip().lower()
            state = str((row or {}).get("state") or "").strip().lower()
            if not role or state in ("retired", "dormant", "done") or _t._driver.is_coordinator_role(role):
                continue
            live += 1
    except Exception:
        return None
    out: dict[str, Any] = {
        "profile": name,
        "live_specialists": live,
        "allowance": allowance,
        "allowed": live < allowance,
    }
    if out["allowed"]:
        out["note"] = f"a flat {name} pocket has no @coordinator seat; Primary dispatches its specialists"
    return out


_JUDGE_WRITE_VERB_RE = re.compile(
    r"^\s*(?:please\s+|task\s*:\s*)?(create|write|implement|scaffold|generate|build)\b([^\n.;:!?]{0,200})",
    re.IGNORECASE,
)
_JUDGE_WRITE_TARGET_RE = re.compile(
    r"(?:[\w./-]+\.(?:py|js|mjs|cjs|ts|tsx|jsx|html|css|json|yaml|yml|toml|rs|go|java|rb|sh|ps1)\b|"
    r"\b(?:files?|scripts?|modules?|tooling|docs|readme|package\.json|source\s+files?|deliverables?)\b)",
    re.IGNORECASE,
)
_JUDGE_SCRATCH_ONLY_RE = re.compile(
    r"\b(?:scratch_dir|qa_output|/tmp/|probe|report|verdict|summary|evidence|findings)\b",
    re.IGNORECASE,
)


def _judge_objective_requests_source_writes(objective: str) -> str:
    """Return a refusal reason if a read-only judge brief opens with deliverable-creation verbs."""
    text = str(objective or "").strip()
    if not text:
        return ""
    m = _JUDGE_WRITE_VERB_RE.match(text)
    if not m:
        return ""
    verb = m.group(1).lower()
    tail = m.group(2) or ""
    if not _JUDGE_WRITE_TARGET_RE.search(tail):
        return ""
    # Allow explicit scratch-only probes/reports (e.g. "Write a report in SCRATCH_DIR").
    if _JUDGE_SCRATCH_ONLY_RE.search(tail) and not re.search(
        r"\b(?:scripts/|js/|src/|lib/|tests/|package\.json|readme|tooling)\b",
        tail,
        re.IGNORECASE,
    ):
        return ""
    return (
        f"judge objective starts with file-creation verb {verb!r} targeting deliverable(s) "
        f"({tail.strip()[:80]!r}); read-only judges cannot write project files."
    )


def _find_active_auto_verifier_for_round(
    conn: Any,
    scope_id: str,
    depends_on: list[int],
    review_paths: list[str],
) -> dict[str, Any] | None:
    """Return an active/pending baton_engine auto-verifier step covering the same round."""
    try:
        rows = conn.execute(
            "SELECT step_id, name, role_profile, status, depends_on_json, child_session, work_packet_json "
            "FROM steps WHERE scope_id = ? AND status IN ('active', 'pending') ORDER BY step_id ASC",
            (scope_id,),
        ).fetchall()
    except Exception:
        return None
    req_deps = {int(d) for d in (depends_on or []) if int(d) > 0}
    req_rp = {str(p or "").strip().lower() for p in (review_paths or []) if str(p or "").strip()}
    for row in rows or ():
        r = dict(row) if hasattr(row, "keys") else {}
        role_low = str(r.get("role_profile") or "").strip().lower()
        if not role_low:
            continue
        try:
            if not _t._driver.resolve_role_profile(role_low).can_judge:
                continue
        except Exception:
            continue
        pkt = _t._driver._json_loads(r.get("work_packet_json"), {})
        if not isinstance(pkt, dict) or not (pkt.get("baton_engine") or pkt.get("auto_verifier") or pkt.get("round_verifier")):
            continue
        ex_deps_raw = _t._driver._json_loads(r.get("depends_on_json"), [])
        ex_deps = {int(x) for x in ex_deps_raw if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0} if isinstance(ex_deps_raw, list) else set()
        ex_rp = {str(p or "").strip().lower() for p in (pkt.get("review_paths") or []) if str(p or "").strip()}
        deps_match = (not req_deps and not ex_deps) or (bool(req_deps) and (req_deps <= ex_deps or not ex_deps)) or bool(pkt.get("round_verifier"))
        rp_match = (not req_rp) or (not ex_rp) or bool(req_rp & ex_rp)
        if deps_match and rp_match:
            return r
    return None


_CAPACITY_SENTINEL = object()
_capacity_module_cache: Any = _CAPACITY_SENTINEL
_profiles_module_cache: Any = _CAPACITY_SENTINEL


def _capacity_module() -> Any:
    """Import ``_bus.capacity`` in package or bare import mode (fail-safe)."""
    global _capacity_module_cache
    if _capacity_module_cache is _CAPACITY_SENTINEL:
        try:
            if __package__:
                parent = __package__.rsplit(".", 1)[0]
                _capacity_module_cache = importlib.import_module(f"{parent}._bus.capacity")
            else:  # pragma: no cover - bare import mode
                _capacity_module_cache = importlib.import_module("_bus.capacity")
        except Exception:
            _capacity_module_cache = None
    return _capacity_module_cache


def _profiles_module() -> Any:
    """Import ``_bus.profiles`` in package or bare import mode (fail-safe)."""
    global _profiles_module_cache
    if _profiles_module_cache is _CAPACITY_SENTINEL:
        try:
            if __package__:
                parent = __package__.rsplit(".", 1)[0]
                _profiles_module_cache = importlib.import_module(f"{parent}._bus.profiles")
            else:  # pragma: no cover - bare import mode
                _profiles_module_cache = importlib.import_module("_bus.profiles")
        except Exception:
            _profiles_module_cache = None
    return _profiles_module_cache


def _profile_check(role_names: Any) -> dict[str, Any]:
    """Advisory check of the requested role(s) against the configured profile preset.

    The profile is a preset, never a cap: an unmapped role is reported as a custom
    seat and a wave larger than the preset composition is reported as an overage.
    Neither is ever an error and no role count is enforced here.
    """
    mod = _profiles_module()
    if mod is None:
        return {}
    try:
        roles = [role_names] if isinstance(role_names, str) else list(role_names or [])
        preset = mod.current_profile(_t._runtime_cfg() or {})
        check = mod.validate_seats(preset, roles)
        spec = mod.profile_spec(preset.name)
    except Exception:
        return {}
    out: dict[str, Any] = {
        "name": spec.get("name"),
        "display_name": spec.get("display_name"),
        "seats": spec.get("seats"),
        "requested": check.get("requested"),
        "custom_roles": check.get("custom_roles"),
        "overage": check.get("overage"),
        "within_preset": check.get("within_preset"),
        "caps_roles": False,
        "note": check.get("note"),
    }
    if len(roles) == 1:
        try:
            seat = mod.seat_for_role(preset, roles[0])
        except Exception:
            seat = None
        out["seat_known"] = seat is not None
        if seat is not None:
            out["seat"] = seat.to_dict()
    return out


def _capacity_brief(root_id: str) -> dict[str, Any]:
    cap = _capacity_module()
    if cap is None or not root_id:
        return {}
    try:
        snap = cap.board_capacity(root_id)
    except Exception:
        return {}
    return {
        key: snap.get(key)
        for key in (
            "profile",
            "configured",
            "active",
            "active_sessions",
            "decode_slots",
            "context_limit",
            "tps_class",
            "parked",
            "queued",
            "latency_class",
            "wait_p95",
        )
    }


def _capacity_admit(
    args: dict[str, Any],
    *,
    root_id: str,
    scope_id: str,
    step_id: int,
    profile: Any,
    depth: int,
    session_id: str,
) -> Any:
    """Acquire one logical active session before a teammate is launched.

    Returns ``None`` when no governor is available, or when the host/config has not
    configured capacity at all (the plugin must not invent a ceiling): the spawn
    then proceeds exactly as if the governor were absent. Capacity integration must
    never block a spawn on its own failure.
    """
    cap = _capacity_module()
    if cap is None or not root_id or int(step_id or 0) <= 0:
        return None
    try:
        governor = cap.REGISTRY.peek(root_id)
        configured = (
            bool(governor.configured)
            if governor is not None
            else bool(cap.capacity_config().configured)
        )
        if not configured:
            return None
    except Exception:
        return None
    role_name = str(getattr(profile, "name", "") or "")
    try:
        slot_class = cap.slot_class_for(
            role_name,
            depth=int(depth or 0),
            can_judge=bool(getattr(profile, "can_judge", False)),
            is_coordinator=bool(_t._driver.is_coordinator_role(role_name)),
        )
        return cap.admit(
            root_id,
            cap.agent_key(scope_id, step_id),
            role=role_name,
            slot_class=slot_class,
            context_budget=_t._int(args.get("context_budget"), 0, low=0),
            workload=_t._text(args.get("workload"), "workload", limit=32).strip(),
            essential=_t._parse_bool(args.get("essential"), False),
            priority=_t._int(args.get("priority"), 0),
            parent_id=session_id,
            session_id=session_id,
        )
    except Exception as exc:
        _t.logger.warning("capacity admission skipped: %s", exc)
        return None


def _hive_spawn_batch(
    args: dict[str, Any],
    raw_items: list[Any],
    *,
    session_id: str = "",
    task_id: str = "",
    **kwargs: Any,
) -> str:
    """Launch a whole wave in one hive_spawn call: {ok, spawned, skipped_existing, errors}."""
    entries: list[tuple[int, dict[str, Any], Any]] = []
    errors: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            errors.append({"index": idx, "error": "each worker must be an object {name, role, brief}"})
            continue
        it = dict(item)
        try:
            role_raw = _t._text(it.get("role") if it.get("role") is not None else it.get("role_profile"), "role").strip()
            brief_raw = _t._text(it.get("brief") or it.get("objective") or it.get("goal"), "brief", limit=65536).strip()
            nm = _t._text(it.get("name"), "name", limit=128).strip()
        except (ValueError, OverflowError, TypeError) as exc:
            errors.append({"index": idx, "error": str(exc), "error_code": "invalid_param"})
            continue
        if not role_raw or not brief_raw:
            errors.append(
                {
                    "index": idx,
                    **({"name": nm} if nm else {}),
                    "error": "each worker needs role and brief (and a short unique name)",
                    "error_code": "missing_param",
                }
            )
            continue
        try:
            prof = _t._driver.get_role_profile(role_raw, strict=True)
        except ValueError as exc:
            errors.append({"index": idx, **({"name": nm} if nm else {}), "error": str(exc), "error_code": "invalid_param"})
            continue
        if not nm:
            it["name"] = prof.name
        entries.append((idx, it, prof))
    if not entries:
        return _t._fail(
            "workers must contain at least one valid {name, role, brief} entry",
            errors=errors,
            next="Pass workers=[{name:'api', role:'coder', brief:'...', paths:['src/api/']}, ...].",
        )
    seen_names: set[str] = set()
    for idx, it, _ in entries:
        low_nm = str(it.get("name") or "").strip().lstrip("@").lower()
        if low_nm in seen_names:
            return _t._fail(
                f"duplicate teammate name {it.get('name')!r} in workers; names must be unique",
                error_code="invalid_param",
                index=idx,
            )
        seen_names.add(low_nm)

    gate_msg, gate_code = _t._batch_primary_gate(args, session_id, [p for _, _, p in entries])
    if gate_msg:
        return _t._fail(gate_msg, error_code=gate_code or "coordinator_required", **({"errors": errors} if errors else {}))

    # Iter 2B (EL-02): when a batch spawns read-only judge/verifier seat(s) alongside
    # sibling writer seat(s) and the judge omits explicit depends_on, auto-wire the judge
    # behind all sibling writers so judges never race builders on an empty tree.
    writer_names: list[str] = [
        str(it.get("name") or "").strip().lstrip("@")
        for _, it, prof in entries
        if not bool(getattr(prof, "can_judge", False))
        and not _t._driver.is_coordinator_role(prof.name)
        and str(it.get("name") or "").strip().lstrip("@")
    ]
    auto_wired_deps: dict[str, list[str]] = {}
    if writer_names:
        for _, it, prof in entries:
            if not bool(getattr(prof, "can_judge", False)):
                continue
            existing_deps = it.get("depends_on")
            if isinstance(existing_deps, (list, tuple)) and any(str(d or "").strip() for d in existing_deps):
                continue
            if isinstance(existing_deps, str) and existing_deps.strip():
                continue
            j_name = str(it.get("name") or prof.name).strip().lstrip("@")
            it["depends_on"] = list(writer_names)
            auto_wired_deps[j_name] = list(writer_names)

    ordered_entries, cycle_names = _t._order_batch_by_deps(entries)
    if cycle_names:
        cyc_disp = ", ".join(f"@{c}" for c in cycle_names[:8])
        return _t._fail(
            f"depends_on cycle detected involving {cyc_disp}",
            error_code="invalid_param",
            cycle=cycle_names,
            next="Break circular depends_on references between workers and retry.",
        )

    shared: dict[str, Any] = {
        k: args[k] for k in _SPAWN_BATCH_SHARED_KEYS if args.get(k) is not None and args.get(k) != ""
    }
    spawned: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    batch_scope = str(shared.get("scope_id") or "")
    extra_fields: dict[str, Any] = {}
    for idx, it, prof in ordered_entries:
        sub_args = {**shared, **{k: v for k, v in it.items() if k not in ("workers", "team")}}
        try:
            res = json.loads(hive_spawn(sub_args, session_id=session_id, task_id=task_id, **kwargs))
        except Exception as exc:
            res = {"ok": False, "error": f"internal error: {exc}"}
        name_out = str(res.get("name") or it.get("name") or prof.name)
        if res.get("ok"):
            res_scope = str(res.get("scope_id") or "")
            if res_scope and not shared.get("scope_id") and not shared.get("parent_scope_id"):
                shared["scope_id"] = res_scope
            batch_scope = batch_scope or res_scope
            if res.get("auto_opened_scope"):
                extra_fields["auto_opened_scope"] = True
                if res.get("orchestration_guidance"):
                    extra_fields["orchestration_guidance"] = res["orchestration_guidance"]
            row = {
                "name": name_out,
                "role": str(res.get("role") or prof.name),
                "step_id": int(res.get("step_id") or 0),
                "status": str(res.get("status") or ""),
            }
            if res.get("waiting_on"):
                row["waiting_on"] = res["waiting_on"]
            if res.get("port_lease"):
                row["port_lease"] = res["port_lease"]
            if res.get("inherited_mcp"):
                row["inherited_mcp"] = list(res["inherited_mcp"])
            if res.get("dropped_toolsets"):
                row["dropped_toolsets"] = list(res["dropped_toolsets"])
            (skipped if res.get("deduped") else spawned).append(row)
        else:
            errors.append(
                {
                    "index": idx,
                    "name": name_out,
                    "error": str(res.get("error") or "spawn failed"),
                    **({"error_code": res["error_code"]} if res.get("error_code") else {}),
                }
            )
    ok = bool(spawned or skipped)
    profile_check = _profile_check([p.name for _, _, p in entries]) if entries else {}
    payload: dict[str, Any] = {
        "ok": ok,
        **({"profile": profile_check} if profile_check else {}),
        **({"scope_id": batch_scope} if batch_scope else {}),
        "spawned": spawned,
        "skipped_existing": skipped,
        "errors": errors,
        **({"auto_wired_depends_on": auto_wired_deps} if auto_wired_deps else {}),
        **extra_fields,
    }
    if ok:
        payload["next"] = (
            "Fix the failed entries and resend only those workers."
            if errors
            else "End your turn cleanly to let teammates work; you will wake when updates arrive."
        )
        return json.dumps(payload)
    first_err = errors[0] if errors else {}
    return _t._fail(
        f"no teammates launched: {first_err.get('error') or 'all workers failed'}",
        **{k: v for k, v in payload.items() if k != "ok"},
        **({"error_code": first_err["error_code"]} if first_err.get("error_code") else {}),
    )

def hive_spawn(args: dict, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    try:
        args = _t._unwrap_args(args, strict=True)
    except ValueError as exc:
        return _t._fail(str(exc), error_code="invalid_param")
    # Single source of truth for the child-turn concurrency cap: publish the runner semaphore's
    # value before any spawn so the advertised limits can never drift from what is enforced.
    _reconcile_children_max(kwargs.get("ctx") or _t.get_ctx())
    raw_workers = args.get("workers") if args.get("workers") is not None else args.get("team")
    if isinstance(raw_workers, str) and raw_workers.strip().startswith("["):
        with contextlib.suppress(Exception):
            raw_workers = json.loads(raw_workers)
    if isinstance(raw_workers, dict):
        raw_workers = [raw_workers]
    if isinstance(raw_workers, (list, tuple)) and raw_workers:
        return _hive_spawn_batch(args, list(raw_workers), session_id=session_id, task_id=task_id, **kwargs)
    try:
        raw_role_pre = args.get("role") if args.get("role") is not None else args.get("role_profile")
        role_pre = _t._text(raw_role_pre, "role").strip()
    except (ValueError, OverflowError, TypeError) as exc:
        return _t._fail(str(exc), error_code="invalid_param")
    with _t._open_tool_ctx(args, session_id, create_for_owner=False, require_scope=False, allow_missing_conn=True, kwargs=kwargs) as tctx:
        if tctx.error:
            return tctx.error
        try:
            if tctx.conn is None:
                if _t._text(args.get("scope_id"), "scope_id").strip() or _t._text(args.get("parent_scope_id"), "parent_scope_id").strip():
                    return _t._fail("Not authorized to access the requested scope.")
                _t._check_opt_in_before_open(session_id, args)
                if not role_pre:
                    return _t._fail("role is required", next="Pass role='coordinator'|'coder'|'verifier'|'breaker'|'researcher'|...")
                pre_profile = _t._driver.get_role_profile(role_pre, strict=True)
                if not _t._driver.is_coordinator_role(pre_profile.name):
                    return _t._fail(_COORDINATOR_FIRST_MSG, error_code="coordinator_required")
                if not tctx.reopen_for_owner(session_id):
                    return _t._fail("Not authorized to access the requested scope.")
            return _hive_spawn_body(tctx, session_id=session_id, task_id=task_id, **kwargs)
        except ValueError as exc:
            return _t._fail(str(exc))
        except Exception as exc:
            _t.logger.warning("hive_spawn failed: %s", exc)
            return _t._fail(f"internal error: {exc}")

def _hive_spawn_body(tctx: _ToolCtx, *, session_id: str = "", task_id: str = "", **kwargs: Any) -> str:
    args, conn, db_file = tctx.args, tctx.conn, tctx.db_file
    ctx = kwargs.get("ctx") or _t.get_ctx()
    raw_role = args.get("role") if args.get("role") is not None else args.get("role_profile")
    role_raw = _t._text(raw_role, "role").strip()
    if not role_raw:
        return _t._fail("role is required", next="Pass role='coordinator'|'coder'|'verifier'|'breaker'|'researcher'|...")
    profile = _t._driver.get_role_profile(role_raw, strict=True)
    scope_id = _t._resolve_scope_id(conn, args, session_id, prefer_owned=True)
    auto_opened_scope = False
    if not scope_id:
        if not _t._text(args.get("parent_scope_id"), "parent_scope_id").strip() and not _t._driver.is_coordinator_role(profile.name):
            return _t._fail(
                "[swarm] Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
                "— Primary stays Vision-Only and never spawns specialists directly."
            )
        goal_fallback = _t._text(args.get("goal") or args.get("brief") or args.get("objective"), "brief", limit=65536).strip()
        open_args: dict[str, Any] = {
            "goal": goal_fallback or "Team coordination scope",
            "constraints": _t._text(args.get("constraints"), "constraints", limit=65536).strip(),
            "acceptance": _t._text(args.get("acceptance"), "acceptance", limit=65536).strip(),
        }
        if args.get("workstream"):
            open_args["workstream"] = args["workstream"]
        if args.get("tier"):
            open_args["tier"] = args["tier"]
        if args.get("domain"):
            open_args["domain"] = args["domain"]
        for extra_k in ("brief", "objective", "paths", "allowed_paths", *_t._WS_ROOT_KEYS):
            if args.get(extra_k):
                open_args[extra_k] = args[extra_k]
        opened = _t._open_scope_impl(
            conn,
            open_args,
            session_id=session_id,
            ctx=ctx,
            auto_reuse_existing=True,
        )
        scope_id = str(opened.get("scope_id") or "")
        if not scope_id:
            return _t._fail("failed to auto-open coordination scope")
        auto_opened_scope = not bool(opened.get("reused_existing"))

    raw_brief = (
        args.get("brief")
        if args.get("brief") is not None
        else (args.get("objective") if args.get("objective") is not None else args.get("goal"))
    )
    objective = _t._text(raw_brief, "brief", limit=65536).strip()
    if not objective:
        return _t._fail("brief is required", next="Pass a complete, self-contained assignment brief.")

    step_id = _t._int(args.get("step_id"), 0, low=0)
    paths_raw = args.get("paths") if args.get("paths") is not None else args.get("allowed_paths")
    allowed_paths = _t._str_list(paths_raw)
    explicit_review_paths = _t._str_list(args.get("review_paths"))
    acceptance_cmd = _t._text(args.get("acceptance_cmd") or args.get("evidence_cmd"), "acceptance_cmd", limit=2000).strip()
    raw_deps = args.get("depends_on")
    depends_on: list[int] = []
    if raw_deps is not None:
        if isinstance(raw_deps, str):
            s_dep = raw_deps.strip()
            if s_dep.startswith("[") and s_dep.endswith("]"):
                try:
                    parsed_dep = json.loads(s_dep)
                    dep_items = list(parsed_dep) if isinstance(parsed_dep, list) else [x.strip() for x in s_dep.split(",") if x.strip()]
                except Exception:
                    dep_items = [x.strip() for x in s_dep.split(",") if x.strip()]
            else:
                dep_items = [x.strip() for x in s_dep.split(",") if x.strip()]
        elif isinstance(raw_deps, (list, tuple)):
            dep_items = list(raw_deps)
        else:
            raise ValueError(f"depends_on must be a list of step IDs or @names, got {type(raw_deps).__name__}")
        for d_item in dep_items:
            if isinstance(d_item, bool):
                continue
            resolved_dep = _t._resolve_step_id_ref(conn, scope_id, d_item)
            if resolved_dep <= 0:
                return _t._fail(f"depends_on target {d_item!r} not found", next="Pass @name of a previously spawned teammate.")
            if resolved_dep not in depends_on:
                depends_on.append(resolved_dep)
    lane_name = _t._text(args.get("name"), "name", limit=128).strip() or profile.name
    model_tier = _t._text(args.get("model_tier"), "model_tier", limit=32).strip()
    ephemeral = bool(_t._parse_bool(args.get("ephemeral"), False))
    read_only: bool | None = _t._parse_bool(args.get("read_only"), None)
    if profile.can_judge:
        # Verifier write ban: a can_judge role may never be handed source write, whatever
        # read_only= says. Its toolset stays read-only.
        if read_only is False:
            return _t._fail(
                f"role {profile.name!r} is a judge and stays read-only; hive_spawn(read_only=false) "
                "is not permitted for verifier/auditor/breaker/critic/security roles.",
                error_code="verifier_write_forbidden",
                next="Spawn a coder to make the change and a separate judge lane to verify it.",
            )
        read_only = True
        downgraded_paths_warning = ""
        if allowed_paths:
            return _t._fail(
                f"role {profile.name!r} is a read-only judge; paths={allowed_paths!r} cannot be assigned "
                "as writable paths (zero silent downgrade per EL-02).",
                error_code="judge_write_paths_forbidden",
                next=(
                    "Pass review_paths=[...] for read-only judge review scope, or spawn a writable "
                    "coder/tooling lane to create or modify project files."
                ),
            )
        _judge_obj_err = _judge_objective_requests_source_writes(objective)
        if _judge_obj_err:
            return _t._fail(
                _judge_obj_err,
                error_code="judge_write_objective_forbidden",
                next=(
                    "Spawn a writable coder/tooling lane to create or modify deliverables, "
                    "and keep this judge step strictly read-only (verify/review/audit/test)."
                ),
            )
    else:
        downgraded_paths_warning = ""
    workstream = _t._text(args.get("workstream"), "workstream", limit=128).strip()
    race_group = _t._text(args.get("race_group"), "race_group", limit=128).strip()
    max_attempts_arg = _t._int(args.get("max_attempts"), 0, low=0)
    contract_schema_arg = _t._parse_json_dict_arg(args.get("contract_schema"))
    required_fields_arg = _t._str_list(args.get("required_fields"))
    if race_group and read_only is None and profile.name in ("librarian", "briefer", "verifier"):
        read_only = True

    eff = _t._driver.resolve_effective_write_policy(profile, allowed_paths=allowed_paths, read_only=read_only)
    # v0.36.1 (Bug #2, EL-02): never silently strip explicit paths=[...] into review_paths
    # on a read-only non-judge role (briefer, researcher, stewards, etc.) when read_only is None.
    if not profile.can_judge and allowed_paths and read_only is None and not eff.can_write:
        return _t._fail(
            f"role {profile.name!r} is read-only by default; paths={allowed_paths!r} cannot be assigned "
            "as writable paths without read_only=false (zero silent strip per EL-02).",
            error_code="readonly_role_write_paths_forbidden",
            next=(
                "Pass read_only=false to explicitly grant scoped writes, pass review_paths=[...] "
                "for read-only inspection, or choose a writable role (e.g. coder, writer, analyst)."
            ),
        )
    if race_group and eff.can_write:
        return _t._fail("race_group is only allowed for read-only steps (set read_only=true or use a read-only role)")
    review_paths = list(dict.fromkeys([*explicit_review_paths, *(eff.review_paths if not eff.can_write else [])]))
    if not eff.can_write and not review_paths and depends_on:
        # Auto-inherit upstream writer roots into judge review_paths (VER-REDESIGN-05).
        inherited_rp: list[str] = []
        for dep_sid in depends_on:
            dep_row = _t._driver._step_fetch(conn, scope_id, int(dep_sid))
            if not dep_row:
                continue
            dep_pkt = _t._driver._json_loads(dep_row.get("work_packet_json"), {})
            if isinstance(dep_pkt, dict):
                for key_rp in ("allowed_paths", "paths", "files_changed"):
                    vals_rp = dep_pkt.get(key_rp)
                    if isinstance(vals_rp, list):
                        for vp in vals_rp:
                            sp = str(vp or "").strip()
                            if sp and sp not in inherited_rp:
                                inherited_rp.append(sp)
        if inherited_rp:
            review_paths = inherited_rp
    scope_row = _t._bus.scope_get(conn, scope_id) or {}
    scope_lp = _t._driver._json_loads(scope_row.get("loop_spec_json"), {})
    if not isinstance(scope_lp, dict):
        scope_lp = {}
    lp_proj = str(scope_lp.get("project_root") or "").strip()
    lp_cwd = str(scope_lp.get("cwd") or "").strip()
    if not (lp_proj and lp_cwd):
        va_sp = _t._driver._json_loads(scope_row.get("vision_anchor_json"), {})
        scope_goal = str(va_sp.get("goal") or "").strip() if isinstance(va_sp, dict) else ""
        existing_ws = lp_proj or lp_cwd or next(
            (str(scope_lp.get(k) or "").strip() for k in _t._WS_ROOT_KEYS if str(scope_lp.get(k) or "").strip()),
            "",
        )
        if not existing_ws:
            existing_ws = _t._extract_explicit_workspace_root(
                args,
                texts=(args.get("goal"), objective, scope_goal),
                paths=allowed_paths,
            )
        if existing_ws:
            lp_changed = False
            if not lp_proj:
                scope_lp["project_root"] = existing_ws
                lp_proj = existing_ws
                lp_changed = True
            if not lp_cwd:
                scope_lp["cwd"] = existing_ws
                lp_cwd = existing_ws
                lp_changed = True
            if lp_changed:
                try:
                    lp_dump = json.dumps(scope_lp)
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE scopes SET loop_spec_json = ? WHERE scope_id = ?",
                            (lp_dump, scope_id),
                        ),
                    )
                    scope_row["loop_spec_json"] = lp_dump
                except Exception:
                    pass
    part_owner_sp = _t._partition_owner_for_scope(conn, scope_row)
    scratch_dir = _t._driver._lane_scratch_dir(
        scope_id,
        lane_name,
        root_owner_session=part_owner_sp,
        db_path=str(db_file or _t._conn_db_file(conn)),
    )
    spawn_allowed_paths = list(allowed_paths) if eff.can_write else []
    if eff.can_write and spawn_allowed_paths and scratch_dir and scratch_dir not in spawn_allowed_paths:
        spawn_allowed_paths.append(scratch_dir)

    # ── Wave 3.4A (TOOL-06): a dev-server port lease per lane ─────────────────
    # A writer that starts a dev server binds the pair leased to its lane; a judge verifying a web
    # app is handed the exact localhost URL of the candidate lane instead of guessing.
    port_lease: dict[str, Any] = {}
    port_lease_verify = False
    if eff.can_write and not _t._driver.is_coordinator_role(profile.name):
        with contextlib.suppress(Exception):
            port_lease = dict(_t.allocate_lane_port(scope_id, lane_name) or {})
    elif profile.can_judge:
        target_lane = str(
            args.get("verify_of_lane") or args.get("target") or args.get("verify_of") or ""
        ).strip().lstrip("@")
        if not target_lane:
            tgt_step = _t._int(args.get("verify_of_step"), 0, low=0) or _t._int(args.get("target_step_id"), 0, low=0)
            if tgt_step > 0:
                trow = _t._driver._step_fetch(conn, scope_id, int(tgt_step)) or {}
                target_lane = str(trow.get("lane_key") or trow.get("name") or "").strip().lstrip("@")
        if target_lane:
            with contextlib.suppress(Exception):
                port_lease = dict(_t.lane_port_lease(scope_id, target_lane) or {})
                port_lease_verify = bool(port_lease)

    # ── Wave 3.4A (TOOL-05): multimodal image handoff for vision roles ───────
    # Only paths are persisted; the data URLs are built at launch time in the runner so the bus
    # never stores megabytes of base64 per step.
    image_paths: list[str] = []
    image_hints: list[str] = []
    image_skipped: list[dict[str, Any]] = []
    raw_images = (
        args.get("images")
        if args.get("images") is not None
        else (
            args.get("attachments")
            if args.get("attachments") is not None
            else (args.get("image") or args.get("screenshot") or args.get("screenshots") or args.get("screenshot_path"))
        )
    )
    if raw_images:
        try:
            with contextlib.suppress(Exception):
                handoff = _t.image_handoff_blocks(raw_images, profile=profile)
                image_paths = list(handoff.get("paths") or [])
                image_hints = list(handoff.get("hints") or [])
                image_skipped = list(handoff.get("skipped") or [])
        except ValueError:
            image_skipped = [{"reason": "unparsable attachments"}]

    sc_state = str(scope_row.get("state") or "").strip().lower()
    if sc_state in ("closed", "cancelled"):
        can_reopen = sc_state == "closed" and str(scope_row.get("closed_by") or "").strip().lower() != "cancelled"
        hint = (
            " Call hive_scope(action='reopen', reason=...) or hive_post(to='@coordinator', ...) first."
            if can_reopen
            else ""
        )
        return _t._fail(f"Scope {scope_id} is {sc_state}; cannot spawn new teammates.{hint}")

    root_id = str(scope_row.get("root_swarm_id") or scope_id)
    root_scope = _t._bus.scope_get(conn, root_id) if root_id != scope_id else scope_row
    root_owner = str((root_scope or scope_row).get("owner_session") or "")
    scope_owner = str(scope_row.get("owner_session") or "")
    canon_caller = _t._canonical_session(conn, scope_id, session_id) if session_id else ""
    if not canon_caller:
        return _t._fail(
            "Caller session_id is required to spawn teammates.",
            error_code="unauthorized",
        )
    if canon_caller not in {root_owner, scope_owner}:
        caller_m = _t._bus.member_row(conn, scope_id, canon_caller) or _t._bus.roster_find_in_tree(conn, root_id, canon_caller)
        if caller_m is None:
            return _t._fail(
                "Caller is not authorized to spawn teammates in this scope.",
                error_code="unauthorized",
            )
        c_role = str(caller_m.get("role_profile") or "").strip().lower()
        if not _t._driver.is_coordinator_role(c_role):
            return _t._fail(
                f"Only @coordinator or @lead may spawn teammates (your role is {c_role or 'worker'!r}). "
                "Post spawn requests to @coordinator via hive_post.",
                error_code="unauthorized",
            )
    pocket_allowance: dict[str, Any] | None = None
    if (
        session_id
        and root_owner
        and canon_caller == root_owner
        and not scope_row.get("parent_scope_id")
        and not _t._driver.is_coordinator_role(profile.name)
    ):
        # v26.0 Wave 3.3: a flat P3 pocket has no coordinator seat. Primary dispatches the
        # pocket's own specialist lanes; every other preset keeps the Vision-Only guard.
        pocket_allowance = _pocket_specialist_allowance(conn, scope_id, scope_row)
        if pocket_allowance is None:
            coord_row = _t._latest_scope_coordinator(conn, scope_id, exclude_session=root_owner)
            if coord_row is None:
                return _t._fail(
                    "[swarm] Spawn @coordinator first via hive_spawn(name='coordinator', role='coordinator', brief=...) "
                    "— Primary stays Vision-Only and never spawns specialists directly."
                )
            cname = str(coord_row["role_name"] or "coordinator")
            return _t._fail(
                f"@{cname} is leading this swarm. Primary stays Vision-Only — route tasks to @{cname} "
                f"via hive_post(to='@{cname}', message=...) instead of spawning specialists directly."
            )
        if not pocket_allowance.get("allowed"):
            _pk_name = str(pocket_allowance.get("profile") or _POCKET_PROFILE)
            return _t._fail(
                f"This {_pk_name} pocket already runs its {pocket_allowance['allowance']} "
                "specialist seats; add work with hive_post(to='@name', message=...) instead of a new lane.",
                error_code="pocket_full",
                pocket_allowance=pocket_allowance,
            )
    _t._driver.remember_scope_owner(root_id)

    created_here = step_id == 0
    if not created_here:
        if depends_on and _t._has_dag_cycle(conn, scope_id, int(step_id), depends_on):
            return _t._fail(
                "Circular depends_on detected; use declarative 'edges' with max_loops for cycles.",
                error_code="dag_cycle",
            )
        existing_step = _t._driver._step_fetch(conn, scope_id, step_id)
        if not existing_step:
            return _t._fail(f"No matching task found for @{lane_name}; pick a distinct teammate name.")
        ex_status = str(existing_step.get("status") or "").strip().lower()
        ex_role = str(existing_step.get("role_profile") or "").strip().lower()
        ex_cs = str(existing_step.get("child_session") or "").strip()
        ex_m = _t._bus.member_row(conn, scope_id, ex_cs) if ex_cs else None
        ex_state = str((ex_m or {}).get("state") or "").strip().lower()
        ex_live = bool(ex_cs and ex_m is not None and ex_state != "retired")
        ex_lane_lbl = str((ex_m or {}).get("role_name") or existing_step.get("lane_key") or existing_step.get("name") or "").strip().lower()
        role_compat = not ex_role or (
            _t._driver.is_coordinator_role(ex_role) == _t._driver.is_coordinator_role(profile.name)
            and _t._driver.resolve_role_profile(ex_role).can_judge == profile.can_judge
        )
        if (
            ex_status == "done"
            and ex_live
            and not ex_cs.startswith("spawning:")
            and ex_lane_lbl == lane_name.lower()
            and role_compat
            and callable(getattr(_t._bus, "step_reassign_warm", None))
        ):
            return _t._launch_warm_reassignment(
                conn,
                scope_id=scope_id,
                root_id=root_id,
                lane_name=lane_name,
                profile=profile,
                objective=objective,
                spawn_allowed_paths=spawn_allowed_paths,
                eff=eff,
                scratch_dir=scratch_dir,
                lp_proj=lp_proj,
                lp_cwd=lp_cwd,
                acceptance_cmd=acceptance_cmd,
                model_tier=model_tier,
                ephemeral=ephemeral,
                read_only=read_only,
                workstream=workstream,
                review_paths=review_paths,
                depends_on=depends_on,
                caller_session=canon_caller or session_id or root_owner or "owner",
                ctx=ctx,
                auto_opened_scope=auto_opened_scope,
            )
        if ex_status in ("done", "skipped"):
            return _t._fail(
                f"Task @{lane_name} has already finished ({ex_status}); choose a distinct teammate name for new work."
            )
        if ex_status == "active":
            return _t._fail(
                f"@{lane_name} is already active"
                + (f" (assigned to @{ex_m.get('role_name') or ex_cs})" if ex_m or ex_cs else "")
                + "; message them via hive_post or pick a distinct name."
            )
        if ex_role and _t._driver.is_coordinator_role(ex_role) != _t._driver.is_coordinator_role(profile.name):
            return _t._fail(
                f"@{lane_name} already exists with role {ex_role!r}, incompatible with {profile.name!r}; "
                "choose a distinct name."
            )
        if ex_status == "waiting" and ex_role and ex_role != profile.name.lower():
            return _t._fail(
                f"@{lane_name} is paused with role {ex_role!r}, incompatible with {profile.name!r}; "
                "choose a distinct name."
            )
        active_conflict = conn.execute(
            "SELECT step_id FROM steps "
            "WHERE scope_id = ? AND step_id != ? AND LOWER(lane_key) = LOWER(?) AND status = 'active' LIMIT 1",
            (scope_id, int(step_id), lane_name),
        ).fetchone()
        if active_conflict is not None:
            return _t._fail(
                f"@{lane_name} is already active in this swarm; message them via hive_post or choose a distinct name."
            )
        if ex_live and (
            str(ex_m.get("role_name") or "").strip().lower() not in ("", lane_name.lower())
            or str(ex_m.get("role_profile") or ex_role or "").strip().lower() not in ("", profile.name.lower())
        ):
            return _t._fail(
                f"@{lane_name} is already assigned to @{ex_m.get('role_name') or ex_cs}; "
                "choose a distinct name."
            )
    adopted_step = False
    want_fresh = bool(
        _t._parse_bool(
            args.get("fresh") if args.get("fresh") is not None else args.get("force_fresh"),
            False,
        )
    )
    if created_here and not race_group and not want_fresh:
        find_open = getattr(_t._bus, "find_existing_open_step_for_lane", None)
        existing_open: dict[str, Any] | None = None
        if callable(find_open):
            with contextlib.suppress(Exception):
                existing_open = find_open(conn, scope_id, lane_name)
        if existing_open:
            ex_open_st = str(existing_open.get("status") or "").strip().lower()
            ex_open_role = str(existing_open.get("role_profile") or "").strip().lower()
            ex_open_id = int(existing_open.get("step_id") or 0)
            ex_open_cs = str(existing_open.get("child_session") or "").strip()
            ex_open_pkt = _t._driver._json_loads(existing_open.get("work_packet_json"), {})
            if ex_open_role and ex_open_role != profile.name.lower():
                return _t._fail(
                    f"@{lane_name} already has open task #{ex_open_id} with role {ex_open_role!r}; choose a distinct name.",
                    error_code="conflict",
                    step_id=ex_open_id,
                )
            if (
                ex_open_st == "pending"
                and not ex_open_cs
                and not (isinstance(ex_open_pkt, dict) and ex_open_pkt.get("auto_spawn_on_ready"))
            ):
                # C1: Adopt unassigned planned/split pending step and launch it!
                step_id = ex_open_id
                created_here = False
                adopted_step = True
            else:
                return json.dumps(
                    {
                        "ok": True,
                        "deduped": True,
                        "scope_id": scope_id,
                        "step_id": ex_open_id,
                        "name": lane_name,
                        "role": ex_open_role or profile.name,
                        "status": {"active": "already_active", "pending": "queued"}.get(ex_open_st, ex_open_st or "open"),
                        "launched": ex_open_st == "active",
                        "next": (
                            f"@{lane_name} already has open task #{ex_open_id} ({ex_open_st}); "
                            f"add work via hive_post(to='@{lane_name}', message=...) instead of spawning again."
                        ),
                    }
                )
        if created_here:
            adopt_cand = _t._find_adoptable_pending_step(
                conn,
                scope_id,
                lane_name,
                allowed_paths,
                profile.name,
                project_root=lp_proj or lp_cwd,
            )
            if adopt_cand is not None:
                step_id = int(adopt_cand["step_id"])
                created_here = False
                adopted_step = True
        if created_here and profile.can_judge:
            auto_ver = _find_active_auto_verifier_for_round(conn, scope_id, depends_on, review_paths)
            if auto_ver is not None:
                av_id = int(auto_ver["step_id"])
                av_st = str(auto_ver.get("status") or "").strip().lower()
                av_name = str(auto_ver.get("name") or lane_name)
                av_role = str(auto_ver.get("role_profile") or profile.name)
                av_cs = str(auto_ver.get("child_session") or "").strip()
                if av_st == "active" or av_cs:
                    return json.dumps(
                        {
                            "ok": True,
                            "deduped": True,
                            "reused_active_verifier": True,
                            "scope_id": scope_id,
                            "step_id": av_id,
                            "name": av_name,
                            "role": av_role,
                            "status": "already_active",
                            "launched": True,
                            "next": (
                                f"Active auto-verifier @{av_name} (step #{av_id}) is already verifying this round; "
                                "wait for its verdict instead of spawning a duplicate judge."
                            ),
                        }
                    )
                step_id = av_id
                created_here = False
                adopted_step = True
    depth_limit = int(getattr(_t._bus, "DEPTH_LIMIT", 0) or 0)
    parent_depth = _agent_depth(conn, root_id, canon_caller or session_id)
    child_depth = parent_depth + 1
    if created_here and depth_limit > 0:
        # hive_spawn must honor the same depth policy as hive_scope: max_spawn_depth=4 allows
        # levels 1..4 below the primary and makes depth-4 teammates leaves.
        if child_depth > depth_limit:
            return _t._fail(
                f"spawn depth {child_depth} exceeds max_spawn_depth={depth_limit}; "
                f"depth-{depth_limit} helpers are leaves and cannot spawn further teammates. "
                "Route the work through your parent coordinator or the primary owner.",
                error_code="depth_limit",
                depth=child_depth,
                max_spawn_depth=depth_limit,
            )
    raw_iso_sp = _t._text(args.get("isolation_mode") or args.get("isolation"), "isolation_mode", limit=32).strip().lower()
    lane_lookup = lane_name.lstrip("@").strip() or lane_name
    if created_here and not race_group and not want_fresh:
        row_wm = conn.execute(
            "SELECT * FROM roster WHERE scope_id = ? AND state != 'retired' "
            "AND (LOWER(TRIM(COALESCE(role_name, ''))) = LOWER(?) OR child_session = ?) "
            "ORDER BY started_ts DESC LIMIT 1",
            (scope_id, lane_lookup, lane_name),
        ).fetchone()
        if row_wm is not None:
            wm_cs = str(row_wm["child_session"] or "").strip()
            wm_state = str(row_wm["state"] or "").strip().lower()
            wm_role = str(row_wm["role_profile"] or "").strip().lower()
            if (
                wm_cs
                and not wm_cs.startswith("spawning:")
                and wm_state not in ("retired", "spawning")
                and callable(getattr(_t._bus, "step_reassign_warm", None))
            ):
                if wm_role and (
                    _t._driver.is_coordinator_role(wm_role) != _t._driver.is_coordinator_role(profile.name)
                    or _t._driver.resolve_role_profile(wm_role).can_judge != profile.can_judge
                ):
                    return _t._fail(
                        f"@{lane_name} already exists with role {wm_role!r}, incompatible with {profile.name!r}; "
                        "choose a distinct name.",
                        error_code="conflict",
                    )
                return _t._launch_warm_reassignment(
                    conn,
                    scope_id=scope_id,
                    root_id=root_id,
                    lane_name=lane_lookup,
                    profile=profile,
                    objective=objective,
                    spawn_allowed_paths=spawn_allowed_paths,
                    eff=eff,
                    scratch_dir=scratch_dir,
                    lp_proj=lp_proj,
                    lp_cwd=lp_cwd,
                    acceptance_cmd=acceptance_cmd,
                    model_tier=model_tier,
                    ephemeral=ephemeral,
                    read_only=read_only,
                    workstream=workstream,
                    review_paths=review_paths,
                    depends_on=depends_on,
                    caller_session=canon_caller or session_id or root_owner or "owner",
                    ctx=ctx,
                    auto_opened_scope=auto_opened_scope,
                    isolation_mode=raw_iso_sp,
                )
        elif not want_fresh and callable(getattr(_t._bus, "step_reassign_warm", None)):
            row_ret = conn.execute(
                "SELECT * FROM roster WHERE scope_id = ? AND state = 'retired' "
                "AND (LOWER(TRIM(COALESCE(role_name, ''))) = LOWER(?) OR child_session = ?) "
                "ORDER BY started_ts DESC LIMIT 1",
                (scope_id, lane_lookup, lane_name),
            ).fetchone()
            if row_ret is not None:
                ret_d = dict(row_ret)
                ret_cs = str(ret_d.get("child_session") or "").strip()
                ret_tip = str(ret_d.get("tip_session_id") or "").strip()
                ret_role = str(ret_d.get("role_profile") or "").strip().lower()
                has_live_sess = bool(
                    (ret_tip and not ret_tip.startswith("spawning:"))
                    or (ret_cs and not ret_cs.startswith("spawning:"))
                )
                role_compat_ret = (not ret_role) or (
                    _t._driver.is_coordinator_role(ret_role) == _t._driver.is_coordinator_role(profile.name)
                    and _t._driver.resolve_role_profile(ret_role).can_judge == profile.can_judge
                )
                if has_live_sess and role_compat_ret and ret_cs and not ret_cs.startswith("spawning:"):
                    revive_fn = getattr(_t._bus, "roster_revive", None)
                    revived_ok = False
                    if callable(revive_fn):
                        rev_kw: dict[str, Any] = {}
                        rev_params = _t._bus_fn_params(revive_fn)
                        if "reason" in rev_params:
                            rev_kw["reason"] = "hive_spawn_revive"
                        if "by_session" in rev_params:
                            rev_kw["by_session"] = canon_caller or session_id or root_owner or "owner"
                        rev_res = revive_fn(conn, scope_id, ret_cs, **rev_kw)
                        revived_ok = bool(rev_res.get("ok")) if isinstance(rev_res, dict) else bool(rev_res)
                    else:
                        def _revive_fallback_tx() -> int:
                            cur = conn.execute(
                                "UPDATE roster SET state = 'waiting', stopped_ts = NULL, pending_wake = 0, last_seen_ts = ? "
                                "WHERE scope_id = ? AND child_session = ? AND state = 'retired'",
                                (time.time(), scope_id, ret_cs),
                            )
                            return int(cur.rowcount or 0)

                        revived_ok = bool(_t._driver._db_write(conn, _revive_fallback_tx))
                    if revived_ok:
                        if hasattr(_t._driver, "clear_intentional_cancel"):
                            for clr_sid in dict.fromkeys(x for x in (ret_cs, ret_tip) if x):
                                with contextlib.suppress(Exception):
                                    _t._driver.clear_intentional_cancel(clr_sid, scope_id=scope_id)
                        return _t._launch_warm_reassignment(
                            conn,
                            scope_id=scope_id,
                            root_id=root_id,
                            lane_name=str(ret_d.get("role_name") or lane_lookup).strip() or lane_lookup,
                            profile=profile,
                            objective=objective,
                            spawn_allowed_paths=spawn_allowed_paths,
                            eff=eff,
                            scratch_dir=scratch_dir,
                            lp_proj=lp_proj,
                            lp_cwd=lp_cwd,
                            acceptance_cmd=acceptance_cmd,
                            model_tier=model_tier,
                            ephemeral=ephemeral,
                            read_only=read_only,
                            workstream=workstream,
                            review_paths=review_paths,
                            depends_on=depends_on,
                            caller_session=canon_caller or session_id or root_owner or "owner",
                            ctx=ctx,
                            auto_opened_scope=auto_opened_scope,
                            revived=True,
                            isolation_mode=raw_iso_sp,
                        )
    wt_info: dict[str, Any] = {}
    allow_dep_install = bool(_t._parse_bool(args.get("allow_dep_install"), False))
    if (created_here or adopted_step) and eff.can_write and not _t._driver.is_coordinator_role(profile.name):
        raw_iso = _t._text(args.get("isolation_mode") or args.get("isolation"), "isolation_mode", limit=32).strip().lower()
        iso_mode = raw_iso
        if not iso_mode and profile.name in ("ops", "devops", "verifier", "auditor"):
            iso_mode = "shared_claims"
        if not iso_mode:
            iso_mode = _t._read_isolation_mode()
        wt_proj = str(lp_proj or lp_cwd or "").strip()
        if iso_mode in ("worktree", "auto") and wt_proj and hasattr(_t._driver, "provision_worker_worktree"):
            with contextlib.suppress(Exception):
                prov_kw: dict[str, Any] = {}
                if allow_dep_install and _t._BUS_CAPS.has(_t._driver.provision_worker_worktree, "allow_dep_install"):
                    prov_kw["allow_dep_install"] = True
                # SILENT-06: branch from the scope's recorded base (fork/resume) when it has one,
                # and record the row against the live connection (SILENT-02).
                base_fn = getattr(_t._driver, "worktree_base_sha", None)
                wt_base = ""
                if callable(base_fn):
                    with contextlib.suppress(Exception):
                        lp_dict = scope_lp if isinstance(scope_lp, dict) else {}
                        wt_base = str(base_fn(wt_proj, lp_dict.get("git_base_sha")) or "")
                if wt_base and _t._BUS_CAPS.has(_t._driver.provision_worker_worktree, "base_sha"):
                    prov_kw["base_sha"] = wt_base
                if _t._BUS_CAPS.has(_t._driver.provision_worker_worktree, "conn"):
                    prov_kw["conn"] = conn
                cand_wt = _t._driver.provision_worker_worktree(wt_proj, _t._bus_root_for_conn(conn), scope_id, lane_name, **prov_kw)
                if isinstance(cand_wt, dict) and cand_wt.get("mode") == "worktree" and cand_wt.get("worktree_path"):
                    wt_info = cand_wt
    # Wave 2.1 (VER-01): a read-only judge gets a detached inspection worktree at the tree under
    # review, hydrated for real test runs, instead of a launch pointed at the stale project_root.
    # The shared binding also covers warm/wake paths (_runner.spawn); doing it here means the step
    # packet already carries the path when the launcher reads it.
    if (created_here or adopted_step) and profile.can_judge and not eff.can_write and not _t._driver.is_coordinator_role(profile.name):
        bind_fn = getattr(_t._driver, "bind_judge_workspace", None)
        if callable(bind_fn):
            with contextlib.suppress(Exception):
                target_arg = int(args.get("verify_of_step") or args.get("target_step_id") or 0)
                jb = bind_fn(
                    conn,
                    scope_id,
                    lane_key=lane_name,
                    profile=profile,
                    packet={
                        "objective": objective,
                        "project_root": lp_proj,
                        "verify_of_step": target_arg,
                        "target_step_id": target_arg,
                    },
                    project_root=lp_proj or lp_cwd,
                    bus_root=_t._bus_root_for_conn(conn),
                    target_step_id=target_arg,
                )
                if isinstance(jb, dict) and jb.get("worktree_path"):
                    wt_info = {
                        "worktree_path": jb["worktree_path"],
                        "branch_name": "",
                        "base_sha": str(jb.get("base_sha") or ""),
                        "judge_worktree": True,
                        "candidate_sha": str(jb.get("candidate_sha") or ""),
                    }
    if created_here:
        if profile.can_judge:
            req_verdict = False
        elif "requires_verdict" in args and args["requires_verdict"] is not None:
            req_verdict = bool(args["requires_verdict"])
        else:
            req_verdict = False
        step_id = _t._driver._create_step(
            conn,
            scope_id,
            name=lane_name,
            role_profile=profile.name,
            objective=objective,
            allowed_paths=spawn_allowed_paths,
            acceptance_cmd=acceptance_cmd,
            depends_on=depends_on,
            requires_verdict=req_verdict,
            lane_key=lane_name,
            race_group=race_group,
            extra_packet={
                "model_tier": model_tier,
                "ephemeral": ephemeral,
                "scratch_dir": scratch_dir,
                **({"project_root": lp_proj} if lp_proj else {}),
                **({"cwd": lp_cwd} if lp_cwd else {}),
                **({"read_only": read_only} if read_only is not None else {}),
                **({"workstream": workstream} if workstream else {}),
                **({"race_group": race_group} if race_group else {}),
                **({"review_paths": review_paths} if review_paths else {}),
                **({"contract_schema": contract_schema_arg} if contract_schema_arg else {}),
                **({"required_fields": required_fields_arg} if required_fields_arg else {}),
                **({"worktree_path": wt_info["worktree_path"], "branch_name": wt_info["branch_name"], "base_sha": wt_info.get("base_sha", "")} if wt_info else {}),
                **({"judge_worktree": True, "review_tree": {"candidate_sha": wt_info.get("candidate_sha", ""), "base_sha": wt_info.get("base_sha", "")}} if (wt_info and wt_info.get("judge_worktree")) else {}),
                **({"allow_dep_install": True} if allow_dep_install else {}),
                **({"port_lease": port_lease} if port_lease else {}),
                **({"verify_port_lease": True} if port_lease_verify else {}),
                **({"image_attachments": image_paths} if image_paths else {}),
                **({"image_hints": image_hints} if image_hints else {}),
            },
        )
        if max_attempts_arg > 0:
            with contextlib.suppress(Exception):
                _t._driver._db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET max_attempts = ? WHERE scope_id = ? AND step_id = ?",
                        (max_attempts_arg, scope_id, int(step_id)),
                    ),
                )
    elif adopted_step and step_id > 0:
        def _adopt_step_tx() -> None:
            sets = ["name = ?", "lane_key = ?", "role_profile = ?"]
            params_ad: list[Any] = [lane_name, lane_name, profile.name]
            if acceptance_cmd:
                sets.append("evidence_cmd = ?")
                params_ad.append(acceptance_cmd)
            if depends_on:
                sets.append("depends_on_json = ?")
                params_ad.append(json.dumps(depends_on))
            if max_attempts_arg > 0:
                sets.append("max_attempts = ?")
                params_ad.append(max_attempts_arg)
            params_ad.extend([scope_id, int(step_id)])
            conn.execute(
                f"UPDATE steps SET {', '.join(sets)} WHERE scope_id = ? AND step_id = ?",
                tuple(params_ad),
            )

        _t._driver._db_write(conn, _adopt_step_tx)

    spawn_overrides: dict[str, Any] = {
        "role_profile": profile.name,
        "lane_key": lane_name,
        "ephemeral": ephemeral,
        "caller_session": session_id,
        **({"queue_if_unmet": True} if (created_here or adopted_step) else {"explicit_step_id": True}),
    }
    if spawn_allowed_paths:
        spawn_overrides["allowed_paths"] = spawn_allowed_paths
    if model_tier:
        spawn_overrides["model_tier"] = model_tier
    max_tokens_arg = _t._int(args.get("max_tokens"), 0, low=0)
    if max_tokens_arg:
        spawn_overrides["max_tokens"] = max_tokens_arg
    if read_only is not None:
        spawn_overrides["read_only"] = read_only
    if workstream:
        spawn_overrides["workstream"] = workstream
    if race_group:
        spawn_overrides["race_group"] = race_group
    if wt_info:
        spawn_overrides["worktree_path"] = wt_info["worktree_path"]
    if not created_here and (objective or adopted_step):
        retry_pkt: dict[str, Any] = {}
        # Clear stale judge/requeue metadata on re-launch so prior attempt state never leaks.
        for _stale_key in ("review_paths", "precomputed_verify_bundle", "judge_paths_warning"):
            retry_pkt[_stale_key] = None
        if objective:
            retry_pkt["objective"] = objective
        if spawn_allowed_paths:
            retry_pkt["allowed_paths"] = spawn_allowed_paths
        if workstream:
            retry_pkt["workstream"] = workstream
        if model_tier:
            retry_pkt["model_tier"] = model_tier
        if scratch_dir:
            retry_pkt["scratch_dir"] = scratch_dir
        if read_only is not None:
            retry_pkt["read_only"] = read_only
        if review_paths:
            retry_pkt["review_paths"] = review_paths
        if contract_schema_arg:
            retry_pkt["contract_schema"] = contract_schema_arg
        if required_fields_arg:
            retry_pkt["required_fields"] = required_fields_arg
        if wt_info:
            retry_pkt["worktree_path"] = wt_info["worktree_path"]
            retry_pkt["branch_name"] = wt_info["branch_name"]
            retry_pkt["base_sha"] = wt_info.get("base_sha", "")
            if wt_info.get("judge_worktree"):
                retry_pkt["judge_worktree"] = True
        if port_lease:
            retry_pkt["port_lease"] = port_lease
            if port_lease_verify:
                retry_pkt["verify_port_lease"] = True
        if image_paths:
            retry_pkt["image_attachments"] = image_paths
            retry_pkt["image_hints"] = image_hints
        # Refresh depends_on for re-launched/requeued judges when newer builders finished.
        if profile.can_judge and not depends_on and step_id > 0:
            try:
                _b_rows = conn.execute(
                    "SELECT step_id, role_profile FROM steps WHERE scope_id = ? AND status = 'done' AND step_id != ? ORDER BY step_id ASC",
                    (scope_id, int(step_id)),
                ).fetchall()
                _done_builders: list[int] = []
                for _br in _b_rows or ():
                    _br_role = str((_br["role_profile"] if hasattr(_br, "keys") else _br[1]) or "").strip().lower()
                    if not _br_role or _t._driver.is_coordinator_role(_br_role):
                        continue
                    try:
                        if _t._driver.resolve_role_profile(_br_role).can_judge:
                            continue
                    except Exception:
                        pass
                    _done_builders.append(int(_br["step_id"] if hasattr(_br, "keys") else _br[0]))
                if _done_builders:
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET depends_on_json = ? WHERE scope_id = ? AND step_id = ?",
                            (json.dumps(_done_builders), scope_id, int(step_id)),
                        ),
                    )
            except Exception as _dep_exc:
                _t.logger.warning("requeue judge depends_on refresh failed (%s#%s): %s", scope_id, step_id, _dep_exc)
        if retry_pkt:
            with contextlib.suppress(Exception):
                _t._driver._update_step_packet(conn, scope_id, int(step_id), retry_pkt)
    # B4: Auto-transfer matching claims held by spawning coordinator/owner to step:{step_id} before spawn_step.
    if eff.can_write and not _t._driver.is_coordinator_role(profile.name) and spawn_allowed_paths and step_id > 0:
        _t._auto_transfer_caller_claims(
            conn,
            scope_id,
            [x for x in (canon_caller, session_id, scope_owner, root_owner) if x],
            f"step:{step_id}",
            spawn_allowed_paths,
            scratch_dir=scratch_dir,
            project_root=lp_proj or lp_cwd,
        )
    # V25.8 logical capacity governor: acquire one active session before launch.
    # Spawns queue (with a position) instead of failing when the engine is full;
    # a helper with no slot, or a context no profile can hold, is a typed
    # fallback — context is never truncated and roles are never capped.
    cap_result = _capacity_admit(
        args,
        root_id=root_id,
        scope_id=scope_id,
        step_id=int(step_id or 0),
        profile=profile,
        depth=child_depth,
        session_id=session_id,
    )
    cap_mod = _capacity_module()
    if cap_result is not None and cap_mod is not None:
        if cap_result.status == cap_mod.STATUS_QUEUED:
            marker = {
                "position": int(cap_result.position or 0),
                "slot_class": cap_result.slot_class,
                "context_budget": int(cap_result.context_budget or 0),
                "reason": cap_result.reason,
                "profile": cap_result.profile,
            }
            with contextlib.suppress(Exception):
                _t._driver._update_step_packet(conn, scope_id, int(step_id), {"capacity_queued": marker})
            with contextlib.suppress(Exception):
                _t._driver.signal_board_event()
            queued_payload: dict[str, Any] = {
                "ok": True,
                "scope_id": scope_id,
                "step_id": int(step_id),
                "name": lane_name,
                "role": profile.name,
                "status": "queued",
                "launched": False,
                "queued": True,
                "queue": "capacity",
                "position": int(cap_result.position or 0),
                "capacity_reason": cap_result.reason,
                "capacity": _capacity_brief(root_id),
                "next": (
                    "No logical capacity slot is free yet. This is a queue, not a failure: keep doing "
                    "work that needs no new teammate and retry hive_spawn with the same name later. "
                    "Do not poll in a loop."
                ),
            }
            if cap_result.detail.get("required_profile"):
                queued_payload["required_profile"] = cap_result.detail["required_profile"]
            if auto_opened_scope:
                queued_payload["auto_opened_scope"] = True
                queued_payload["orchestration_guidance"] = _t._DYNAMIC_ORCHESTRATION_GUIDANCE
            return json.dumps(queued_payload)
        if cap_result.status in (
            cap_mod.STATUS_FALLBACK,
            cap_mod.STATUS_DEADLOCK,
            cap_mod.STATUS_CAPACITY_FULL,
        ):
            if created_here:
                with contextlib.suppress(Exception):
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "DELETE FROM steps WHERE scope_id = ? AND step_id = ? AND status = 'pending' "
                            "AND (child_session IS NULL OR child_session = '')",
                            (scope_id, int(step_id)),
                        ),
                    )
            capacity_error = cap_result.fallback or (
                cap_result.detail.get("fallback")
                or "Capacity is unavailable for this teammate right now."
            )
            return _t._fail(
                capacity_error,
                error_code=f"capacity_{cap_result.status}",
                capacity_reason=cap_result.reason,
                fallback=capacity_error,
                capacity=_capacity_brief(root_id),
                next=(
                    "Do the work in the calling lane, split the task, or retry after a teammate reports. "
                    "Context is never truncated to fit a profile."
                ),
            )
        if cap_result.status == cap_mod.STATUS_GRANTED:
            with contextlib.suppress(Exception):
                _t._driver._update_step_packet(
                    conn,
                    scope_id,
                    int(step_id),
                    {"capacity_agent_id": cap_mod.agent_key(scope_id, step_id)},
                )
    res = _t._driver.spawn_step(ctx, conn, scope_id, step_id, **spawn_overrides)
    if isinstance(res, dict) and not res.get("ok") and port_lease and not port_lease_verify:
        # The lease belonged to a launch that never happened; free it for the retry.
        with contextlib.suppress(Exception):
            _t.release_lane_port(scope_id, lane_name)
    if isinstance(res, dict) and res.get("ok"):
        wt_cs = str(res.get("child_session") or "").strip()
        if wt_cs and step_id > 0 and eff.can_write and spawn_allowed_paths:
            _t._auto_transfer_caller_claims(
                conn,
                scope_id,
                [f"step:{step_id}", *(x for x in (canon_caller, session_id) if x)],
                wt_cs,
                spawn_allowed_paths,
                scratch_dir=scratch_dir,
                project_root=lp_proj or lp_cwd,
            )
        if wt_info:
            try:
                wt_cs = str(res.get("child_session") or "").strip()
                if wt_cs:
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND child_session = ?",
                            (wt_info["worktree_path"], scope_id, wt_cs),
                        ),
                    )
                else:
                    _t._driver._db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND LOWER(TRIM(COALESCE(role_name, ''))) = LOWER(?) AND state != 'retired'",
                            (wt_info["worktree_path"], scope_id, lane_name),
                        ),
                    )
            except Exception as wt_exc:
                _t.logger.warning("Failed to persist roster.worktree_path for %s/%s: %s", scope_id, lane_name, wt_exc)
        _t._resolve_watchdog_pause_if_owner(conn, scope_id, scope_row, session_id)
        sup_fn = getattr(_t._bus, "step_supersede_lane_failures", None)
        if callable(sup_fn) and step_id > 0:
            with contextlib.suppress(Exception):
                sup_fn(conn, scope_id, lane_name, int(step_id), child_session=str(res.get("child_session") or ""))
        is_queued = bool(res.get("queued"))
        if (
            not bool(res.get("launched"))
            and not bool(res.get("reused"))
            and cap_result is not None
            and cap_mod is not None
            and cap_result.status == cap_mod.STATUS_GRANTED
        ):
            # Planned but not launched (e.g. waiting on dependencies): the slot
            # must not be held by a lane that is not running yet.
            with contextlib.suppress(Exception):
                cap_mod.release_agent(root_id, cap_mod.agent_key(scope_id, step_id), mode="park")
        if bool(res.get("launched")) and not is_queued and not bool(res.get("reused")):
            _record_spawn_dispatch_msg(
                conn,
                str(res.get("scope_id") or scope_id),
                sender_session=canon_caller or session_id or root_owner or "owner",
                lane_name=str(res.get("lane_key") or lane_name),
                role_profile=str(res.get("role_profile") or profile.name),
                objective=objective,
                child_session=str(res.get("child_session") or ""),
                step_id=int(res.get("step_id") or step_id),
            )
        slim: dict[str, Any] = {
            "ok": True,
            "scope_id": res.get("scope_id") or scope_id,
            "step_id": int(res.get("step_id") or step_id),
            "name": str(res.get("lane_key") or lane_name),
            "role": str(res.get("role_profile") or profile.name),
            "status": "queued" if is_queued else ("reused" if res.get("reused") else ("launched" if res.get("launched") else "planned")),
            "launched": bool(res.get("launched")),
            "next": "End your turn cleanly to let teammates work; you will wake when updates arrive.",
        }
        profile_check = _profile_check(profile.name)
        if profile_check:
            slim["profile"] = profile_check
        if pocket_allowance:
            slim["pocket_allowance"] = pocket_allowance
        if is_queued:
            slim["queued"] = True
            if res.get("waiting_on"):
                slim["waiting_on"] = res["waiting_on"]
        if race_group:
            slim["race_group"] = race_group
        if port_lease:
            slim["port_lease"] = {
                "port": int(port_lease.get("port") or 0),
                "extra": int(port_lease.get("extra") or 0),
                "url": str(port_lease.get("url") or ""),
            }
        if image_paths:
            slim["image_attachments"] = list(image_paths)
        if image_skipped:
            slim["image_skipped"] = list(image_skipped)
        # TOOL-01/TOOL-08: tell the caller which parent MCP servers came along and which were
        # dropped, instead of leaving inheritance invisible.
        inherited_mcp = list(res.get("inherited_mcp") or [])
        dropped_toolsets = list(res.get("dropped_toolsets") or [])
        if inherited_mcp:
            slim["inherited_mcp"] = inherited_mcp
        if dropped_toolsets:
            slim["dropped_toolsets"] = dropped_toolsets
        if wt_info:
            slim["worktree_path"] = wt_info["worktree_path"]
            slim["branch_name"] = wt_info["branch_name"]
        if res.get("reused"):
            slim["reused"] = True
        if auto_opened_scope:
            slim["auto_opened_scope"] = True
            slim["orchestration_guidance"] = _t._DYNAMIC_ORCHESTRATION_GUIDANCE
        if adopted_step:
            slim["adopted_step"] = True
        if downgraded_paths_warning:
            slim["downgraded_paths_warning"] = downgraded_paths_warning
        # LCK-05 / ORA-03: auto-supersede untouched auto_placeholder pending steps when a real step launches.
        if step_id > 0 and not (
            bool(profile.is_coordinator)
            if hasattr(profile, "is_coordinator")
            else bool(_t._driver.is_coordinator_role(profile.name))
        ):
            with contextlib.suppress(Exception):
                _ph_rows = conn.execute(
                    "SELECT step_id, work_packet_json FROM steps "
                    "WHERE scope_id = ? AND step_id != ? AND status = 'pending' "
                    "AND (child_session IS NULL OR child_session = '')",
                    (scope_id, int(step_id)),
                ).fetchall()
                _sup_ids: list[int] = []
                for _phr in _ph_rows:
                    _ph_pkt = _t._driver._json_loads(_phr["work_packet_json"], {})
                    if not isinstance(_ph_pkt, dict) or not _ph_pkt.get("auto_placeholder"):
                        continue
                    _ph_role = str(_ph_pkt.get("role_profile") or "").strip().lower()
                    if bool(profile.can_judge) == bool(_t._driver.resolve_role_profile(_ph_role).can_judge if _ph_role else False):
                        _ph_pkt["superseded_by_step_id"] = int(step_id)
                        _sup_ids.append(int(_phr["step_id"]))
                        _t._driver._db_write(
                            conn,
                            lambda _sid_p=int(_phr["step_id"]), _pj=json.dumps(_ph_pkt, ensure_ascii=False): conn.execute(
                                "UPDATE steps SET status = 'skipped', work_packet_json = ? "
                                "WHERE scope_id = ? AND step_id = ? AND status = 'pending'",
                                (_pj, scope_id, _sid_p),
                            ),
                        )
                if _sup_ids:
                    slim["superseded_placeholders"] = _sup_ids
        return json.dumps(slim)
    if (
        isinstance(res, dict)
        and not res.get("ok")
        and cap_result is not None
        and cap_mod is not None
        and cap_result.status == cap_mod.STATUS_GRANTED
    ):
        # The lease was granted for a launch that never happened: give it back.
        with contextlib.suppress(Exception):
            cap_mod.release_agent(root_id, cap_mod.agent_key(scope_id, step_id), mode="retire")
    if (
        created_here
        and isinstance(res, dict)
        and not res.get("ok")
        and not res.get("deferred_to_parent")
    ):
        try:
            cur = _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "DELETE FROM steps WHERE scope_id = ? AND step_id = ? "
                    "AND status = 'pending' AND (child_session IS NULL OR child_session = '')",
                    (scope_id, int(step_id)),
                ),
            )
            if cur.rowcount:
                res["cleaned_up_step"] = True
        except Exception:
            pass
    if isinstance(res, dict):
        err_payload = dict(res)
        err_payload.pop("launch_spec", None)
        if auto_opened_scope:
            err_payload["auto_opened_scope"] = True
        return json.dumps(err_payload)
    return json.dumps(res)
