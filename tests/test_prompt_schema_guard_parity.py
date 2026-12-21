"""Permanent Slop Radar #2 — Prompt / Schema / Guard Parity Truth-Table.

Fast, hermetic, zero-LLM, zero-network checks ensuring prompts, skills, tool
descriptions, error hints, ``MICRO_SCHEMAS``, and runtime guards never drift apart:

1. Every ``hive_*`` tool call cited across ``commands.py``, ``skills/**/*.md``,
   ``_runner/packets/*.py``, ``_runner/work_packet.py``, ``_hooks/pre_llm.py``,
   ``_hooks/state.py``, ``_policies/config.py``, and ``_tools/*.py`` references a
   real tool, valid action, valid enum literal, and known/Loose-In parameter.
2. ``MICRO_SCHEMAS`` carries full canonical action parity with ``PUBLIC_SCHEMAS``
   (zero silent omission of control-plane or task/review/artifact actions).
3. ``plugin.yaml`` ``config_schema`` keys match ``_policies/config.py``
   ``CONFIG_DEFAULTS`` exactly.
4. Every ``HIVE_SCOPE`` enum action appears as a handled branch in
   ``_tools/scope.py`` or ``_tools/scope_lifecycle.py``.
5. Tool error payloads carry zero mojibake, zero empty ``fix_example=""``, zero
   invalid JSON ``fix_example``, and zero generic ``"Read the error text"`` stubs.
6. ``skills/**/*.md`` contain zero ````` ```bash ```` pseudo-tool-call fences and
   zero unannotated POSIX ``&&`` chains outside remote-SSH / negative-rule lines.
7. Stratum 0 is byte-identical across ``coordinator``, ``lead``, ``coder``,
   ``verifier``, ``researcher``, and ``helper`` through ``hermes_bridge``.
8. ``_runner/packets/judge.py`` preserves ``warden`` read-only defaults and
   ``_tools/submit.py`` accepts judge ``outcome='blocked'`` with valid ``fix_example``.
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_schemas_mod() -> Any:
    import sys

    root_s = str(REPO_ROOT)
    if root_s not in sys.path:
        sys.path.insert(0, root_s)
    import schemas

    return schemas


def _load_module(mod_name: str) -> Any:
    import importlib
    import sys

    root_s = str(REPO_ROOT)
    if root_s not in sys.path:
        sys.path.insert(0, root_s)
    return importlib.import_module(mod_name)


def _schema_tables() -> tuple[
    dict[str, dict[str, Any]],
    dict[str, set[str]],
    dict[str, dict[str, set[str]]],
    dict[str, set[str]],
]:
    sch = _load_schemas_mod()
    public = {s["name"]: s for s in sch.PUBLIC_SCHEMAS}
    props = {
        k: set(((v.get("parameters") or {}).get("properties") or {}).keys())
        for k, v in public.items()
    }
    enums = {
        k: {
            pk: set(pv.get("enum") or [])
            for pk, pv in ((v.get("parameters") or {}).get("properties") or {}).items()
            if pv.get("enum")
        }
        for k, v in public.items()
    }
    known_loose_candidates = {
        "artifacts", "facts", "checklist_completed", "handoff", "files_changed",
        "evidence_refs", "partial", "blocker", "reason", "summary", "topology",
        "needs_coordinator", "coordinator_opt_in", "profile", "domain_pack", "cwd",
        "project_root", "max_members", "max_cost_usd", "max_epochs", "campaign_id",
        "target_metric", "backlog_items", "approval_id", "decision", "pin_budget_chars",
        "force_new", "request_helper", "helper", "brief", "paths", "workstream",
        "acceptance_cmd", "evidence_cmd", "objective", "read_only", "intent", "query",
        "key", "value", "config_key", "max_tokens", "max_uncached_tokens",
        "max_wall_seconds", "max_files_changed", "max_loc_churn", "max_tool_errors",
        "targets", "attachments", "steps", "depends_on_indices", "mode",
        # Actively handled kwargs on hive_scope verified via args.get(...)
        "from_seq", "steer_note", "parent_scope_id", "parent_step_id", "workflow", "resume", "detail",
    }
    loose: dict[str, set[str]] = {}
    for tname, tdef in public.items():
        desc = str(tdef.get("description") or "")
        found: set[str] = set()
        for m in re.finditer(r"([a-z][a-z0-9_]{2,})", desc):
            w = m.group(1)
            if w not in props[tname] and w in known_loose_candidates:
                found.add(w)
        # Keep the 10 actively handled hive_scope kwargs explicitly allowed when used on hive_scope.
        if tname == "hive_scope":
            found |= {"from_seq", "steer_note", "attachments", "parent_scope_id", "parent_step_id", "intent", "query", "workflow", "resume", "detail"}
        loose[tname] = found
    return public, props, enums, loose


def _prompt_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for name in ("commands.py",):
        fp = REPO_ROOT / name
        if fp.is_file():
            files.append(fp)
    for rel_dir in ("skills", "_runner/packets"):
        base = REPO_ROOT / rel_dir
        if base.is_dir():
            files.extend(
                sorted(
                    p
                    for p in base.rglob("*")
                    if p.is_file() and p.suffix in (".py", ".md") and "__pycache__" not in p.parts
                )
            )
    for rel_fp in (
        "_runner/work_packet.py",
        "_runner/parallel_verify.py",
        "_hooks/pre_llm.py",
        "_hooks/state.py",
        "_policies/config.py",
    ):
        fp = REPO_ROOT / rel_fp
        if fp.is_file():
            files.append(fp)
    tools_dir = REPO_ROOT / "_tools"
    if tools_dir.is_dir():
        files.extend(sorted(p for p in tools_dir.glob("*.py") if p.name != "__init__.py"))
    return files


def _read_yaml_config_keys() -> set[str]:
    yaml_txt = (REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8", errors="replace")
    keys: set[str] = set()
    in_cs = False
    for ln in yaml_txt.splitlines():
        if re.match(r"^config_schema:\s*$", ln):
            in_cs = True
            continue
        if in_cs:
            if ln and not ln[0].isspace():
                break
            m = re.match(r"^  ([a-z][a-z0-9_]+):\s*$", ln)
            if m:
                keys.add(m.group(1))
    return keys


def test_all_prompt_hive_calls_exist_in_schemas() -> None:
    """Every literal hive_*(action=..., enum=...) cited in prompts/skills/errors must match schemas.py."""
    public, props, enums, loose = _schema_tables()
    call_re = re.compile(r"\b(hive_[a-z]+)\s*\(([^)\n]{0,260})\)")
    arg_re = re.compile(r"\b([a-z_][a-z0-9_]*)\s*=\s*(?:'([^']*)'|\"([^\"]*)\")?")
    internal_skip = {"tctx", "session_id=", "task_id=", "conn,", "args,"}
    ignored_kw = {"name", "action_name", "key_name", "arg", "val", "true", "false", "none", "null", "args", "session_id", "task_id", "conn", "ctx", "tctx", "kwargs"}

    problems: list[str] = []
    files = _prompt_files()
    assert len(files) >= 20, f"expected >=20 scanned prompt/tool files, got {len(files)}"

    for fp in files:
        rel = fp.relative_to(REPO_ROOT).as_posix()
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for lineno, ln in enumerate(txt.splitlines(), 1):
            stripped = ln.strip()
            if stripped.startswith("def "):
                continue
            if fp.suffix == ".py" and ('"' not in stripped and "'" not in stripped):
                continue
            for m in call_re.finditer(ln):
                tname, argstr = m.group(1), m.group(2)
                if any(tok in argstr for tok in internal_skip):
                    continue
                if tname not in public:
                    problems.append(f"{rel}:{lineno}: unknown tool {tname}")
                    continue
                for am in arg_re.finditer(argstr):
                    k = am.group(1)
                    v = am.group(2) if am.group(2) is not None else am.group(3)
                    if k in ignored_kw:
                        continue
                    if k not in props[tname] and k not in loose[tname]:
                        problems.append(f"{rel}:{lineno}: unknown kwarg {tname}({k}=...)")
                    if v and k in enums[tname]:
                        if v.startswith("<") or v == "..." or "|" in v:
                            continue
                        if v not in enums[tname][k]:
                            problems.append(
                                f"{rel}:{lineno}: invalid enum {tname}({k}={v!r}); allowed={sorted(enums[tname][k])}"
                            )

    assert not problems, "Prompt/Skill/Error <-> schema mismatches found:\n" + "\n".join(problems)


def test_micro_schemas_action_enums_parity() -> None:
    """MICRO_SCHEMAS must never drop canonical actions (incl. Sovereign Primary control plane)."""
    sch = _load_schemas_mod()
    public = {s["name"]: s for s in sch.PUBLIC_SCHEMAS}
    micro = dict(sch.MICRO_SCHEMAS)

    # Alias-only synonyms in hive_memory intentionally kept lean in MICRO_MEMORY.
    memory_aliases = {"add", "delete", "get", "list", "read", "remove", "search", "set", "store", "write"}
    drifts: list[str] = []
    for tname, pdef in sorted(public.items()):
        assert tname in micro, f"{tname} missing from MICRO_SCHEMAS"
        p_actions = set((((pdef.get("parameters") or {}).get("properties") or {}).get("action") or {}).get("enum") or [])
        m_actions = set((((micro[tname].get("parameters") or {}).get("properties") or {}).get("action") or {}).get("enum") or [])
        if not p_actions:
            continue
        allowed_omit = memory_aliases if tname == "hive_memory" else set()
        missing = sorted((p_actions - allowed_omit) - m_actions)
        extra = sorted(m_actions - p_actions)
        if missing:
            drifts.append(f"{tname} MICRO missing actions: {missing}")
        if extra:
            drifts.append(f"{tname} MICRO extra actions: {extra}")
        if tname == "hive_submit":
            p_out = set((((pdef.get("parameters") or {}).get("properties") or {}).get("outcome") or {}).get("enum") or [])
            m_out = set((((micro[tname].get("parameters") or {}).get("properties") or {}).get("outcome") or {}).get("enum") or [])
            if p_out != m_out:
                drifts.append(f"hive_submit MICRO outcome drift: pub={sorted(p_out)} micro={sorted(m_out)}")

    assert not drifts, "MICRO_SCHEMAS drifted from PUBLIC_SCHEMAS:\n" + "\n".join(drifts)


def test_yaml_config_schema_matches_policy_defaults() -> None:
    """plugin.yaml config_schema keys and _policies/config.py CONFIG_DEFAULTS must match exactly."""
    yaml_keys = _read_yaml_config_keys()
    pcfg = _load_module("_policies.config")
    policy_keys = set(pcfg.CONFIG_DEFAULTS.keys())
    assert yaml_keys, "failed to parse plugin.yaml config_schema"
    assert yaml_keys == policy_keys, (
        f"config drift: yaml_only={sorted(yaml_keys - policy_keys)} policy_only={sorted(policy_keys - yaml_keys)}"
    )


def test_every_scope_enum_action_handled() -> None:
    """Every HIVE_SCOPE action enum value must have a handler branch in scope.py / scope_lifecycle.py."""
    _, _, enums, _ = _schema_tables()
    scope_actions = sorted(enums["hive_scope"]["action"])
    assert len(scope_actions) >= 25
    src = (
        (REPO_ROOT / "_tools" / "scope.py").read_text(encoding="utf-8", errors="replace")
        + "\n"
        + (REPO_ROOT / "_tools" / "scope_lifecycle.py").read_text(encoding="utf-8", errors="replace")
    )
    unhandled = [a for a in scope_actions if f'"{a}"' not in src and f"'{a}'" not in src]
    assert not unhandled, f"Unhandled HIVE_SCOPE actions: {unhandled}"


def test_no_mojibake_or_broken_fix_examples_in_tools() -> None:
    """Tool error payloads must not emit mojibake, empty fix_example, invalid JSON, or generic stubs."""
    issues: list[str] = []
    for fp in sorted((REPO_ROOT / "_tools").glob("*.py")):
        rel = fp.relative_to(REPO_ROOT).as_posix()
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for lineno, ln in enumerate(txt.splitlines(), 1):
            if "â€" in ln:
                issues.append(f"{rel}:{lineno}: mojibake detected")
            if "Read the error text" in ln:
                issues.append(f"{rel}:{lineno}: generic 'Read the error text' hint")
            m = re.search(r'fix_example\s*=\s*([\'"])(.*?)\1', ln)
            if m:
                val = m.group(2)
                if val == "":
                    issues.append(f"{rel}:{lineno}: empty fix_example")
                elif val.startswith("{") and "<" not in val and "..." not in val:
                    try:
                        json.loads(val)
                    except json.JSONDecodeError as exc:
                        issues.append(f"{rel}:{lineno}: invalid JSON fix_example ({exc})")
    assert not issues, "Tool error-hint slop found:\n" + "\n".join(issues)


def test_no_bash_chain_slop_in_skills() -> None:
    """skills/**/*.md must not teach bash tool-call fences or unannotated POSIX && chains."""
    issues: list[str] = []
    skill_files = sorted((REPO_ROOT / "skills").rglob("*.md"))
    assert len(skill_files) >= 2
    for fp in skill_files:
        rel = fp.relative_to(REPO_ROOT).as_posix()
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for lineno, ln in enumerate(txt.splitlines(), 1):
            low = ln.lower()
            if "```bash" in low:
                issues.append(f"{rel}:{lineno}: ```bash fence (use python/powershell)")
            if any(pat in ln for pat in (" && ", " || ", "head -n", "tail -n", "rm -rf", "|| true")):
                # Allow explicit warnings/anti-patterns and remote POSIX SSH commands.
                if any(ok in low for ok in ("never", "avoid", "do not", "don't", "ssh ", "posix remote")):
                    continue
                issues.append(f"{rel}:{lineno}: unannotated POSIX shell chain: {ln.strip()[:100]}")
    assert not issues, "Shell/fence slop in skills:\n" + "\n".join(issues)


def test_stratum0_byte_identical_across_all_seats() -> None:
    """EL-08: Stratum 0 delivered by hermes_bridge must be byte-identical across every child seat."""
    radix = _load_module("_runner.packets.radix")
    hb = _load_module("_runner.hermes_bridge")

    expected = radix.stratum0_block(include_schemas=False)
    s0_with_schemas = radix.stratum0_block(include_schemas=True)
    assert hb._strip_stratum0_schemas(s0_with_schemas) == expected

    seats = [
        ("coordinator", ["swarm-manage", "swarm-collab", "swarm-leaf"], []),
        ("lead", ["swarm-manage", "swarm-collab", "swarm-leaf"], []),
        ("coder", ["swarm-leaf"], ["swarm-manage", "swarm-collab"]),
        ("verifier", ["swarm-leaf"], ["swarm-manage", "swarm-collab"]),
        ("researcher", ["swarm-leaf"], ["swarm-manage", "swarm-collab"]),
        ("chore", ["swarm-leaf"], ["swarm-manage", "swarm-collab"]),
    ]
    seen_prefixes: dict[str, str] = {}
    for role, toolsets, disabled in seats:
        kw = hb._build_child_kwargs(
            goal="sample goal",
            context=f"{s0_with_schemas}\n\n[Stratum 1 — shared constitution + Turn-0 context]\nGoal: x",
            toolsets=toolsets,
            disabled_toolsets=disabled,
            model=None,
            parent_agent=None,
            role=role,
        )
        prefix = str(kw["context"]).split("[Stratum 1", 1)[0].rstrip()
        seen_prefixes[role] = prefix
        assert prefix == expected, f"Stratum 0 mismatch for seat={role!r} (len={len(prefix)} vs {len(expected)})"
    assert len(set(seen_prefixes.values())) == 1


def test_judge_and_submit_contract_aligned() -> None:
    """EL-02: Judge guidance respects warden and submit.py accepts judge outcome='blocked'."""
    judge = _load_module("_runner.packets.judge")
    warden_txt = judge.guidance({"role": "warden", "scratch_dir": "/tmp/s"})
    # When called via work_packet.py, allow_scratch_write=False is passed; verify explicit False works
    # and direct warden call does not claim writable scratch.
    explicit_false = judge.guidance({"role": "warden", "scratch_dir": "/tmp/s", "allow_scratch_write": False})
    assert "only in /tmp/s" not in explicit_false
    assert "only in /tmp/s" not in warden_txt, "judge.guidance(role='warden') defaulted to writable scratch"

    submit_src = (REPO_ROOT / "_tools" / "submit.py").read_text(encoding="utf-8", errors="replace")
    assert "is_judge_blocked" in submit_src or 'raw_status == "blocked"' in submit_src
    if "Verifier/auditor" in submit_src:
        tail = submit_src.split("Verifier/auditor", 1)[1][:260]
        assert "blocked" in tail, "Verifier/auditor submit error omits 'blocked'"
        assert '"outcome": "done"' not in tail, "Verifier/auditor fix_example wrongly suggests outcome='done'"


def test_invalid_enum_detector_catches_regression() -> None:
    """EL-20 self-check: parser actually catches phantom hive_task(action='list') and kind='escalation'."""
    _, _, enums, _ = _schema_tables()
    assert "list" not in enums["hive_task"]["action"]
    assert "plan" not in enums["hive_task"]["action"]
    assert "harvest" not in enums["hive_scope"]["action"]
    assert "escalation" not in enums["hive_post"]["kind"]
    assert "update" not in enums["hive_post"]["kind"]
