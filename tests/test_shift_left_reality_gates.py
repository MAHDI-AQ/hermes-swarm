"""Permanent Shift-Left Reality Gates (R1, R2, R4, R5) — Lane G1.

Fast, hermetic, zero-LLM, zero-network checks preventing "designed-but-broken-in-reality"
drift across Backend<->Desktop contracts, config lockstep & liveness, runtime module
reachability, hollow stubs, MICRO<=FULL schema parity, workflows/topologies, and steward SQL.
"""

from __future__ import annotations

import ast
import importlib
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_SKIP_PARTS = {
    ".git",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    "tests",
    "docs",
    "desktop-src",
    "desktop",
    "scripts",
}


def _prod_py_files() -> list[Path]:
    out: list[Path] = []
    for p in sorted(REPO_ROOT.rglob("*.py")):
        rel = p.relative_to(REPO_ROOT)
        if any(part in _SKIP_PARTS or part.startswith(".venv") or part.startswith("venv") for part in rel.parts):
            continue
        out.append(p)
    return out


def _js_src_files() -> list[Path]:
    return sorted((REPO_ROOT / "desktop-src" / "src").glob("*.js"))


# --------------------------------------------------------------------------- #
# R1 — Backend <-> Desktop routes, /say actions, slice_revs, receipt & badges
# --------------------------------------------------------------------------- #
def _extract_mounted_routes() -> set[str]:
    """Parse ``router.api_route(...)`` and ``router.<method>(...)`` in dashboard/plugin_api.py."""
    src = (REPO_ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="dashboard/plugin_api.py")
    routes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("api_route", "get", "post", "put", "delete", "patch", "websocket"):
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    routes.add(node.args[0].value)
    return routes


def _extract_routes_write_actions() -> set[str]:
    """Extract handled ``action`` strings from dashboard/routes_write.py."""
    src = (REPO_ROOT / "dashboard" / "routes_write.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="dashboard/routes_write.py")
    actions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "action":
            for op, comp in zip(node.ops, node.comparators):
                if isinstance(op, ast.Eq) and isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                    actions.add(comp.value)
                elif isinstance(op, ast.In) and isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                    for elt in comp.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            actions.add(elt.value)
    return actions


def test_r1_gateway_routes_and_say_actions_parity() -> None:
    """Every Desktop REST/WS path & /say action must match a mounted backend handler."""
    mounted = _extract_mounted_routes()
    assert len(mounted) >= 15, f"Expected >= 15 mounted routes in plugin_api.py, got {sorted(mounted)}"

    # Check literal paths passed to ctx.rest / rest / ctx.socket in desktop-src/src/*.js
    rest_re = re.compile(r"""(?:ctx\.rest|(?<![.\w])rest|ctx\.socket)\s*\(\s*['"`](/[^'"`?$]+)""")
    missing_routes: list[str] = []
    for fp in _js_src_files():
        rel = fp.relative_to(REPO_ROOT).as_posix()
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for i, ln in enumerate(txt.splitlines(), 1):
            if ln.strip().startswith("//"):
                continue
            for m in rest_re.finditer(ln):
                path = m.group(1).rstrip("/") or "/"
                if path not in mounted:
                    missing_routes.append(f"{rel}:{i} -> {path}")
    assert not missing_routes, f"Desktop calls unmounted backend routes: {missing_routes}"

    # Check /say actions sent by Desktop against routes_write.py handlers.
    handled = _extract_routes_write_actions()
    assert "say" in handled or "step_control" in handled
    say_block_re = re.compile(r"""['"`]/say['"`][^;]{0,300}?action\s*:\s*['"]([a-z0-9_]+)['"]""", re.S)
    missing_actions: list[str] = []
    for fp in _js_src_files():
        rel = fp.relative_to(REPO_ROOT).as_posix()
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for m in say_block_re.finditer(txt):
            act = m.group(1)
            if act not in handled:
                ln = txt.count("\n", 0, m.start()) + 1
                missing_actions.append(f"{rel}:{ln} -> action={act!r}")
    # Also verify approve_all chip action in 07f-reversibility.js is handled server-side.
    rev_txt = (REPO_ROOT / "desktop-src" / "src" / "07f-reversibility.js").read_text(encoding="utf-8")
    if "action: 'approve_all'" in rev_txt and "approve_all" not in handled:
        # Allowed only while client maps approve_all -> land_workstream / wake.
        if "bodyPayload = { action: 'approve_all'" in rev_txt:
            missing_actions.append("desktop-src/src/07f-reversibility.js -> action='approve_all'")
    assert not missing_actions, f"Desktop sends unhandled /say actions: {missing_actions}"


def test_r1_slice_revs_shipped_receipt_and_badge_parity() -> None:
    """Backend slice_revs, completion_receipt, and bug_hunter proof strings stay aligned with UI."""
    # 1. slice_revs parity between _board/{projection,base_slices}.py and desktop-src/src/01-state.js.
    proj_src = (REPO_ROOT / "_board" / "projection.py").read_text(encoding="utf-8")
    base_src = (REPO_ROOT / "_board" / "base_slices.py").read_text(encoding="utf-8")
    state_js = (REPO_ROOT / "desktop-src" / "src" / "01-state.js").read_text(encoding="utf-8")
    emitted_revs = set(re.findall(r'slice_revs\[\s*"([a-z_]+)"\s*\]', proj_src))
    m_base = re.search(r"def _compute_slice_revs\b[\s\S]{0,4000}", base_src)
    assert m_base, "Could not locate _compute_slice_revs in _board/base_slices.py"
    emitted_revs |= set(re.findall(r'"([a-z_]+)"\s*:\s*_slice_hash', m_base.group(0)))
    assert len(emitted_revs) >= 6, f"Expected >= 6 emitted slice_revs keys, got {sorted(emitted_revs)}"
    m_rec = re.search(r"(?:function\s+reconcileStateData|const\s+reconcileStateData\s*=)[\s\S]{0,4500}", state_js)
    assert m_rec, "Could not locate reconcileStateData in 01-state.js"
    rec_body = m_rec.group(0)
    # Every critical slice key emitted by projection.py must be read inside reconcileStateData.
    required_revs = emitted_revs & {
        "overview",
        "board",
        "members",
        "activity",
        "graph",
        "files",
        "blackboard",
        "steps",
        "claims",
        "artifacts",
        "scopes",
        "budget",
        "waiting_reason",
        "reversibility",
        "scope_metrics",
    }
    missing_revs = sorted(k for k in required_revs if k not in rec_body)
    assert not missing_revs, f"01-state.js reconcileStateData drops slice_revs keys: {missing_revs}"

    # 2. ShippedSummaryCard receipt hydration in _board/projection.py.
    assert re.search(r'"completion_receipt"\s*:', proj_src), (
        "_board/projection.py does not populate 'completion_receipt' on /state for ShippedSummaryCard"
    )
    ov_js = (REPO_ROOT / "desktop-src" / "src" / "07b-overview-workstreams.js").read_text(encoding="utf-8")
    assert "completion_receipt" in ov_js and "proof_capsule" in ov_js

    # 3. bug_hunter proof regex parity (05a-telemetry-hud.js vs _board/members_liveness.py).
    hud_js = (REPO_ROOT / "desktop-src" / "src" / "05a-telemetry-hud.js").read_text(encoding="utf-8")
    m_bug = re.search(r"bug_hunter[\s\S]{0,220}?/([^/\n]+)/i", hud_js)
    assert m_bug, "Could not locate bug_hunter regex in 05a-telemetry-hud.js"
    pat = re.compile(m_bug.group(1), re.IGNORECASE)
    for sample in ("1 issue(s) flagged", "2 defect(s) caught in QA"):
        assert pat.search(sample), f"bug_hunter regex /{m_bug.group(1)}/i fails to match backend proof {sample!r}"


# --------------------------------------------------------------------------- #
# R2 — Full 3-way config default lockstep + runtime key liveness
# --------------------------------------------------------------------------- #
def _norm_default(val: Any) -> Any:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val) if float(val) != int(val) else int(val)
    return val


def _extract_hooks_cfg_get_defaults() -> dict[str, Any]:
    """Extract literal fallback defaults from ``_cfg_get("key", default)`` in _hooks/config.py."""
    src = (REPO_ROOT / "_hooks" / "config.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="_hooks/config.py")
    defaults: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_cfg_get":
            if len(node.args) >= 2 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                key = node.args[0].value
                arg1 = node.args[1]
                if isinstance(arg1, ast.Constant) and arg1.value is not None:
                    defaults[key] = arg1.value
    return defaults


def test_r2_full_three_way_config_lockstep_and_liveness() -> None:
    """ALL plugin.yaml config_schema keys match _policies/config.py & _hooks/config.py and are live."""
    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    schema: dict[str, Any] = manifest["config_schema"]
    from _policies import config as pcfg

    # 1. Exact key set and default parity across ALL keys (not just 4 spot-checks!).
    assert set(schema) == set(pcfg.CONFIG_DEFAULTS), (
        f"config_schema vs CONFIG_DEFAULTS diff: "
        f"yaml_only={sorted(set(schema) - set(pcfg.CONFIG_DEFAULTS))}, "
        f"pol_only={sorted(set(pcfg.CONFIG_DEFAULTS) - set(schema))}"
    )
    drifted_pol = [
        f"{k}: yaml={schema[k].get('default')!r} vs pol={pcfg.CONFIG_DEFAULTS[k]!r}"
        for k in sorted(schema)
        if _norm_default(schema[k].get("default")) != _norm_default(pcfg.CONFIG_DEFAULTS[k])
    ]
    assert not drifted_pol, f"plugin.yaml vs _policies/config.py default drift: {drifted_pol}"

    # 2. _hooks/config.py _cfg_get() fallback defaults must match plugin.yaml (catches rsi_mode drift!).
    hook_defaults = _extract_hooks_cfg_get_defaults()
    drifted_hook = [
        f"{k}: yaml={schema[k].get('default')!r} vs hook={hook_defaults[k]!r}"
        for k in sorted(hook_defaults)
        if k in schema and _norm_default(schema[k].get("default")) != _norm_default(hook_defaults[k])
    ]
    assert not drifted_hook, f"plugin.yaml vs _hooks/config.py _cfg_get() default drift: {drifted_hook}"

    # 3. Runtime config-key liveness (shrinking allowlist of reserved/preserved keys).
    preserved_allowlist = {"auto_model_routing", "sandbox_backend", "swarm_max_members"}
    def_only = {"_policies/config.py", "_hooks/config.py", "_hooks/state.py", "schemas.py"}
    py_texts = {
        p.relative_to(REPO_ROOT).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in _prod_py_files()
        if p.relative_to(REPO_ROOT).as_posix() not in def_only
    }
    dead_keys = sorted(
        k
        for k in schema
        if k not in preserved_allowlist and not any(k in txt for txt in py_texts.values())
    )
    assert not dead_keys, f"config_schema keys never read outside definition modules: {dead_keys}"


# --------------------------------------------------------------------------- #
# R4 — AST Runtime Module Reachability Graph + Non-Hollow Stub Guard
# --------------------------------------------------------------------------- #
_RUNTIME_ROOTS = {
    "__init__.py",
    "dashboard/plugin_api.py",
    "commands.py",
    "tools.py",
    "bus.py",
    "board_state.py",
    "watchdog.py",
    "hooks.py",
    "schemas.py",
    "policies.py",
    "intent_guard.py",
    "loop_driver.py",
    "event_hub.py",
    "runtime_state.py",
    "store_schema.py",
    "path_utils.py",
    "domain_packs.py",
    "playbooks.py",
    "legacy_v6_migrate.py",
}
_REACHABILITY_ALLOWLIST = {
    "_runner/v30_contracts.py",  # Intentional backward-compat re-export shim (W4-B).
}
_HOLLOW_STUB_ALLOWLIST = {
    ("_runner/hermes_bridge.py", "_persist_session_activity_if_due"),
    ("_runner/proc_tree.py", "spawn_capture_active"),
    ("commands.py", "_eval_runner"),
}


def test_r4_runtime_module_reachability_graph() -> None:
    """Every non-test prod .py module must be referenced by another prod module or be a root."""
    files = _prod_py_files()
    texts = {p.relative_to(REPO_ROOT).as_posix(): p.read_text(encoding="utf-8", errors="replace") for p in files}
    word_sets = {rel: set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", txt)) for rel, txt in texts.items()}
    unreachable: list[str] = []
    for p in files:
        rel = p.relative_to(REPO_ROOT).as_posix()
        if p.name == "__init__.py" or rel in _RUNTIME_ROOTS or rel in _REACHABILITY_ALLOWLIST:
            continue
        stem = p.stem
        pkg_mod = rel[:-3].replace("/", ".")
        referenced = any(o != rel and (stem in word_sets[o] or pkg_mod in texts[o]) for o in texts)
        if not referenced:
            unreachable.append(rel)
    assert not unreachable, f"Unreferenced prod Python modules (test-only/dead?): {unreachable}"


def test_r4_no_new_hollow_stubs() -> None:
    """Ban new single-statement pass / trivial constant-return stubs in prod Python."""
    stubs: set[tuple[str, str]] = set()
    for p in _prod_py_files():
        rel = p.relative_to(REPO_ROOT).as_posix()
        src = p.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("__") and node.name.endswith("__"):
                continue
            decs = [ast.unparse(d) for d in node.decorator_list]
            if any("abstractmethod" in d or "overload" in d for d in decs):
                continue
            body = list(node.body)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                body = body[1:]
            if len(body) != 1:
                continue
            stmt = body[0]
            is_stub = isinstance(stmt, ast.Pass)
            if isinstance(stmt, ast.Return):
                v = stmt.value
                is_stub = (
                    v is None
                    or (isinstance(v, ast.Constant) and v.value in (None, False, True, "", 0))
                    or (isinstance(v, ast.Dict) and not v.keys)
                    or (isinstance(v, ast.List) and not v.elts)
                )
            if is_stub:
                stubs.add((rel, node.name))
    new_stubs = sorted(stubs - _HOLLOW_STUB_ALLOWLIST)
    assert not new_stubs, f"New hollow stubs found in prod Python: {new_stubs}"


# --------------------------------------------------------------------------- #
# R5 — MICRO<=FULL schema parity, workflows, topologies & steward SQL literals
# --------------------------------------------------------------------------- #
def test_r5_micro_schemas_strict_subset_of_full() -> None:
    """Every MICRO_* schema must be a strict subset of its matching HIVE_* FULL schema."""
    import schemas

    full_map = {s["name"]: s for s in schemas.PUBLIC_SCHEMAS}
    micro_map = dict(schemas.MICRO_SCHEMAS)
    assert set(micro_map) == set(full_map), (
        f"Schema name mismatch: micro_only={sorted(set(micro_map) - set(full_map))}, "
        f"full_only={sorted(set(full_map) - set(micro_map))}"
    )
    violations: list[str] = []
    for name in sorted(micro_map):
        m_props = (micro_map[name].get("parameters") or {}).get("properties") or {}
        f_props = (full_map[name].get("parameters") or {}).get("properties") or {}
        extra = sorted(set(m_props) - set(f_props))
        if extra:
            violations.append(f"{name}: MICRO has props missing from FULL: {extra}")
        for pk, m_spec in m_props.items():
            if pk not in f_props:
                continue
            f_spec = f_props[pk]
            if "enum" in m_spec and "enum" in f_spec:
                m_en = set(m_spec["enum"])
                f_en = set(f_spec["enum"])
                if not (m_en <= f_en):
                    violations.append(f"{name}.{pk}: MICRO enum values missing from FULL: {sorted(m_en - f_en)}")
    assert not violations, "MICRO vs FULL schema split-brain:\n" + "\n".join(violations)


def test_r5_shipped_workflows_and_topologies_resolve() -> None:
    """All shipped YAML workflows load cleanly and all default_topology choices resolve."""
    from _bus import steps_dag
    from _protocols import topologies

    wf_dir = REPO_ROOT / "skills" / "swarm" / "workflows"
    yaml_files = sorted(wf_dir.glob("*.yaml"))
    assert len(yaml_files) >= 7, f"Expected >= 7 shipped workflows, found {len(yaml_files)}"
    catalog = steps_dag.workflow_catalog()
    cat_names = {
        str(item.get("name") or item.get("id") or "")
        for item in (catalog if isinstance(catalog, list) else [])
        if isinstance(item, dict)
    }
    missing_wf: list[str] = []
    for yf in yaml_files:
        stem = yf.stem
        loaded = steps_dag.load_workflow(stem)
        if not isinstance(loaded, dict) or not loaded.get("steps"):
            missing_wf.append(f"{stem} (load_workflow failed)")
        elif stem not in cat_names:
            missing_wf.append(f"{stem} (missing from workflow_catalog)")
    assert not missing_wf, f"Shipped workflows not loadable via steps_dag: {missing_wf}"

    manifest = yaml.safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    topo_choices = list(manifest["config_schema"]["default_topology"]["choices"])
    bad_topos: list[str] = []
    for ch in topo_choices:
        if ch in ("auto", "solo", "minimal"):
            continue
        resolved = topologies.normalize_topology(ch, strict=True)
        if not resolved or str(resolved).lower() == "solo":
            bad_topos.append(f"{ch!r} -> {resolved!r}")
    assert not bad_topos, f"plugin.yaml default_topology choices collapse to solo/None: {bad_topos}"


def test_r5_steward_dispatcher_sql_literals_match_emitters() -> None:
    """_stewards/dispatcher.py must query real emitted event_type & verdict kind literals."""
    src = (REPO_ROOT / "_stewards" / "dispatcher.py").read_text(encoding="utf-8")
    assert "span.tool_execution" in src or "middleware.tool_execution" in src, (
        "@alchemist in _stewards/dispatcher.py does not query real emitted tool_execution event_types"
    )
    assert "scope.undo" in src, (
        "@calibrator in _stewards/dispatcher.py does not query real emitted 'scope.undo' event_type"
    )
    assert re.search(r"LOWER\(kind\)\s*(?:=\s*'verdict'|IN\s*\([^)]*'verdict')", src), (
        "@coach/@calibrator in _stewards/dispatcher.py should match canonical LOWER(kind) = 'verdict' / IN ('verdict', ...)"
    )
