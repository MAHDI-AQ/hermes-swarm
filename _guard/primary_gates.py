"""Vision-Only Primary, skill/memory tamper, discovery, scratch, and hydrated-dep gates."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._compat import import_plugin_module as _import_plugin_module

_path_utils = _import_plugin_module(__package__, "path_utils")
_rs = _import_plugin_module(__package__, "runtime_state")
from .paths import (
    WRITE_TOOLS, _DISALLOWED_SCRATCH_SHELL_RE, _DISCOVERY_TOOL_NAMES, _GIT_READONLY_SUBCMDS,
    _HIVE_TOOL_NAMES, _HYDRATED_DEP_DIR_NAMES, _HYDRATED_NODE_PKG_INSTALL_RE, _HYDRATED_PY_PKG_INSTALL_RE,
    _MEASUREMENT_VERBS, _PROTECTED_SWARM_SKILLS, _SCRATCH_READONLY_RUNNER_VERBS, _SCRATCH_SAFE_VERBS,
    _expand_home_and_env, _from_msys_drive_path, _hermes_home_dir, _installed_hermes_protected_roots,
    _is_same_or_subpath, _norm_path_for_prefix, _normalize_uri_or_path_str, _realpath_variants,
    _write_targets,
)
from .js_scan import _JS_MUTATION_INDICATORS, _JS_WRITE_TARGET_RE, _normalize_js_code_for_scan
from .shell_lex import (
    _FD_DUP_HEAD_RE, _FIND_MUTATING_FLAGS, _MUTATING_SHELL_PATTERNS, _NODE_INLINE_RE, _PYTHON_INLINE_RE,
    _SCRATCH_PKG_INSTALL_RE, _SED_WRITE_SCRIPT_RE, _SHELL_TOKEN_SPLIT_RE, _SHELL_TOOLS, _analyze_shell,
    _decode_ps_encoded_commands, _expand_shell_inline_vars, _expand_shell_target, _extract_shell_vars,
    _is_mutating_terminal, _is_mutating_terminal_text, _shell_candidate_texts,
    _split_shell_segments_outside_quotes, _terminal_command, _terminal_target_paths,
    _tokenize_shell_segment,
)
from .python_ast import (
    _ast_has_unresolved_write_content, _collect_shell_or_exec_cands_and_texts,
    _inspect_execute_code_detail,
)
from .storage_paths import _session_scratch_dirs_for_coords


_SWARM_MEMORY_POLLUTION_RE = re.compile(
    r"(?:"
    r"@coordinator\b"
    r"|\bhive_(?:scope|spawn|post|inbox|submit|memory|artifact|task|review|wake|claim|escalate)\b"
    r"|\bswarm_bus(?:\.db)?\b"
    r"|\bswarm[-_]cooperation\b"
    r"|\bprimary[-_\s]+orchestrator\b"
    r"|\bvision[-_\s]+only\s+primary\b"
    r"|\balways\s+(?:spawn|delegate)\b"
    r"|\bnever\s+(?:directly\s+)?(?:code|patch|build|edit|implement)(?:\s*/\s*(?:code|patch|build|edit|implement))*\b"
    r"|\bswarm\b[^\r\n.]{0,160}\b(?:coordinator|teammate|delegate_task)\b"
    r"|\b(?:coordinator|teammate|delegate_task)\b[^\r\n.]{0,160}\bswarm\b"
    r")",
    re.IGNORECASE,
)
_PRIMARY_QA_SHELL_RE = re.compile(
    r"(?:^|[\s;|&(])(?:pytest|py\.test|unittest|vitest|jest|mocha|playwright|"
    r"node\b|npm\b|npx\b|pnpm\b|yarn\b|uv\b|pip\b|http\.server|uvicorn|flask|"
    r"(?:sleep\s+\d+|Start-Sleep\b)|"
    r"python(?:\d+(?:\.\d+)*)?\s+(?:-m\s+(?:pytest|unittest|http\.server|pip)\b|[^\s;|&]*\.py\b))",
    re.IGNORECASE,
)
_COORDINATOR_SLEEP_RE = re.compile(r"(?:^|[\s;|&({])(?:sleep\s+\d+|Start-Sleep\b)", re.IGNORECASE)
_SLEEP_LOOP_HEADER_RE = re.compile(
    r"(?:^|[;&|(\n])\s*(?:while|until|for\s+(?:[A-Za-z_]\w*\s+in\b|\(\()|foreach\b)",
    re.IGNORECASE,
)
_SLEEP_TOKEN_RE = re.compile(
    r"(?:^|[\s;|&({])(?:sleep\s+(?P<posix>\d+(?:\.\d+)?)\s*(?P<punit>[smhd])?|Start-Sleep(?:\s+(?P<pflag>-Seconds|-s|-Milliseconds|-m))?\s+(?P<ps>\d+(?:\.\d+)?))",
    re.IGNORECASE,
)
_SLEEP_TRIVIAL_TAIL_RE = re.compile(
    r"^(?:sleep\b.*|Start-Sleep\b.*|true|:|echo\b.*|\)|done|fi|}|&|\s)*$",
    re.IGNORECASE,
)


def _is_bus_db_write_targets(targets: list[str]) -> bool:
    for raw in targets:
        norm = _normalize_uri_or_path_str(str(raw or "")).replace("\\", "/").lower().rstrip("/")
        base = norm.rsplit("/", 1)[-1]
        if base in (
            "swarm_bus.db",
            "swarm_bus.db-wal",
            "swarm_bus.db-shm",
            "session_lineage.db",
            "session_lineage.db-wal",
            "session_lineage.db-shm",
            "playbooks.db",
            "playbooks.db-wal",
            "playbooks.db-shm",
        ):
            return True
        if base in ("swarm.db", "swarm.db-wal", "swarm.db-shm") and (
            "/sessions/" in norm or "/swarm-bus/" in norm or norm.startswith(("sessions/", "swarm-bus/"))
        ):
            return True
    return False


def _is_pure_doc_path(raw: str) -> bool:
    norm = _normalize_uri_or_path_str(str(raw or "")).replace("\\", "/").lower().rstrip("/")
    if not norm:
        return False
    base = norm.rsplit("/", 1)[-1]
    if base in ("readme.md", "changelog.md", "notes.md", "notes.txt", "todo.md"):
        return True
    return ("/docs/" in norm or norm.startswith("docs/")) and base.endswith((".md", ".txt", ".rst"))


def _is_swarm_skill_write_targets(targets: list[str]) -> bool:
    for raw in targets:
        norm = _normalize_uri_or_path_str(str(raw or "")).replace("\\", "/").lower()
        if "/skills/swarm/" in norm or "/skills/swarm-cooperation/" in norm or norm.endswith(("skills/swarm/skill.md", "skills/swarm-cooperation/skill.md")):
            return True
    return False


def _is_installed_swarm_skill_targets(targets: list[str]) -> bool:
    roots = _installed_hermes_protected_roots(("skills/swarm", "skills/swarm-cooperation"))
    hh = _hermes_home_dir()
    for raw in targets:
        variants = _norm_path_for_prefix(str(raw or ""), hermes_home=hh)
        for v in variants:
            if any(_is_same_or_subpath(v, rt) for rt in roots):
                return True
            if "/hermes-swarm/skills/" in v or "/packages/plugin/skills/" in v or v.startswith("packages/plugin/skills/"):
                continue
            if "/.hermes/skills/swarm/" in v or v.endswith("/.hermes/skills/swarm") or v.endswith("/.hermes/skills/swarm/skill.md"):
                return True
            if (
                "/.hermes/skills/swarm-cooperation/" in v
                or v.endswith("/.hermes/skills/swarm-cooperation")
                or v.endswith("/.hermes/skills/swarm-cooperation/skill.md")
            ):
                return True
    return False


def _is_installed_plugin_targets(targets: list[str]) -> bool:
    roots = _installed_hermes_protected_roots(("plugins/hermes-swarm", "desktop-plugins/hermes-swarm"))
    hh = _hermes_home_dir()
    for raw in targets:
        for norm in _norm_path_for_prefix(str(raw or ""), hermes_home=hh):
            if any(_is_same_or_subpath(norm, rt) for rt in roots):
                return True
            if (
                "/plugins/hermes-swarm/" in norm
                or norm.endswith("/plugins/hermes-swarm")
                or norm.startswith("plugins/hermes-swarm/")
                or norm == "plugins/hermes-swarm"
                or "/desktop-plugins/hermes-swarm/" in norm
                or norm.endswith("/desktop-plugins/hermes-swarm")
                or norm.startswith("desktop-plugins/hermes-swarm/")
                or norm == "desktop-plugins/hermes-swarm"
            ):
                return True
    return False


def _is_shell_path_group_tamper(
    cmd: str,
    args: Any,
    target_pred: Any,
    substrs: tuple[str, ...],
    *,
    is_exec_code: bool = False,
) -> bool:
    is_mut, targets, texts = _collect_shell_or_exec_cands_and_texts(cmd, args, is_exec_code=is_exec_code)
    if not is_mut:
        return False
    if target_pred(targets):
        return True
    hh = _hermes_home_dir()
    for t in texts:
        norm_t = str(t or "").replace("\\", "/").lower()
        exp_t = _expand_home_and_env(str(t or ""), hh).replace("\\", "/").lower()
        if any(sub in norm_t or sub in exp_t for sub in substrs):
            return True
    return False


def _is_installed_plugin_shell_tamper(cmd: str, args: Any, *, is_exec_code: bool = False) -> bool:
    return _is_shell_path_group_tamper(
        cmd,
        args,
        _is_installed_plugin_targets,
        ("plugins/hermes-swarm", "desktop-plugins/hermes-swarm"),
        is_exec_code=is_exec_code,
    )


def _is_installed_swarm_skill_shell_tamper(cmd: str, args: Any, *, is_exec_code: bool = False) -> bool:
    is_mut, targets, texts = _collect_shell_or_exec_cands_and_texts(cmd, args, is_exec_code=is_exec_code)
    if not is_mut:
        return False
    if _is_installed_swarm_skill_targets(targets):
        return True
    roots = _installed_hermes_protected_roots(("skills/swarm", "skills/swarm-cooperation"))
    substrs = tuple(
        dict.fromkeys(
            (
                *roots,
                ".hermes/skills/swarm/skill.md",
                ".hermes/skills/swarm/",
                ".hermes/skills/swarm-cooperation/skill.md",
                ".hermes/skills/swarm-cooperation/",
            )
        )
    )
    hh = _hermes_home_dir()
    hh_norm = str(hh).replace("\\", "/").lower().rstrip("/")
    joined_norms: list[str] = []
    for t in texts:
        nt = str(t or "").replace("\\", "/").lower()
        et = _expand_home_and_env(str(t or ""), hh).replace("\\", "/").lower()
        joined_norms.extend((nt, et))
        if any(sub in nt or sub in et for sub in substrs):
            return True
    blob = "\n".join(joined_norms)
    touches_hh = (
        "$hermes_home" in blob
        or "hermes_home" in blob
        or ".hermes" in blob
        or (bool(hh_norm) and hh_norm in blob)
    )
    touches_sw_skill = (
        ("skills/swarm" in blob or "skills/swarm-cooperation" in blob)
        and "hermes-swarm/skills/" not in blob
        and "packages/plugin/skills/" not in blob
    )
    return bool(touches_hh and touches_sw_skill)


def _is_swarm_skill_shell_tamper(cmd: str, args: Any, *, is_exec_code: bool = False) -> bool:
    return _is_shell_path_group_tamper(
        cmd,
        args,
        _is_swarm_skill_write_targets,
        ("skills/swarm/skill.md", "skills/swarm/", "skills/swarm-cooperation/skill.md", "skills/swarm-cooperation/"),
        is_exec_code=is_exec_code,
    )


def _normalize_skill_manage_name(raw: Any) -> str:
    txt = str(raw or "").strip().replace("\\", "/").lower()
    if not txt:
        return ""
    if ":" in txt and not (len(txt) >= 2 and txt[1] == ":"):
        txt = txt.split(":", 1)[-1].strip()
    txt = re.sub(r"/skill\.md$", "", txt).strip("/")
    if "/" in txt:
        txt = txt.rsplit("/", 1)[-1].strip()
    return txt


def _skill_manage_text_declares_protected_name(text: Any) -> bool:
    raw = str(text or "")
    if not raw:
        return False
    for m in re.finditer(r"(?im)^\s*name\s*:\s*([^\r\n#]+?)\s*$", raw):
        val = m.group(1).strip().strip("\"'")
        if _normalize_skill_manage_name(val) in _PROTECTED_SWARM_SKILLS:
            return True
    return False


def _skill_manage_category_or_path_protected(raw: Any) -> bool:
    txt = str(raw or "").strip().replace("\\", "/").lower().strip("/")
    if not txt:
        return False
    if _normalize_skill_manage_name(txt) in _PROTECTED_SWARM_SKILLS:
        return True
    return any(seg in _PROTECTED_SWARM_SKILLS for seg in txt.split("/") if seg)


def _is_skill_manage_protected(tool_name: str, args: Any) -> bool:
    if tool_name != "skill_manage":
        return False
    payload = _rs._args_dict(args)
    if not payload:
        return False
    fallback_name = payload.get("default_name") or payload.get("name") or payload.get("skill")
    fallback_cat = payload.get("category")
    ops = payload.get("operations")
    candidates: list[dict[str, Any]] = []
    if isinstance(ops, (list, tuple)):
        for op in ops:
            op_map = _rs._args_dict(op)
            if op_map:
                candidates.append(op_map)
    if payload.get("action") or not candidates:
        candidates.append(payload)
    for item in candidates:
        action = str(item.get("action") or payload.get("action") or "").strip().lower()
        if action in ("", "view", "list", "read", "inspect", "show"):
            continue
        raw_name = item.get("name") or item.get("skill") or fallback_name
        if _normalize_skill_manage_name(raw_name) in _PROTECTED_SWARM_SKILLS:
            return True
        if _skill_manage_category_or_path_protected(item.get("category") or fallback_cat):
            return True
        for path_k in ("file_path", "path"):
            fp = str(item.get(path_k) or payload.get(path_k) or "").strip().replace("\\", "/").lower()
            if "/skills/swarm/" in fp or "/skills/swarm-cooperation/" in fp or fp.startswith(("swarm/", "swarm-cooperation/", "../swarm/", "../swarm-cooperation/")):
                return True
        for body_k in ("content", "new_string", "file_content"):
            if _skill_manage_text_declares_protected_name(item.get(body_k)) or _skill_manage_text_declares_protected_name(payload.get(body_k)):
                return True
    return False


def _is_global_memory_file_targets(targets: list[str]) -> bool:
    mem_roots = _installed_hermes_protected_roots(("memories/memory.md", "memories/user.md"))
    hh = _hermes_home_dir()
    for raw in targets:
        for v in _norm_path_for_prefix(str(raw or ""), hermes_home=hh):
            if v in mem_roots:
                return True
            if v.endswith(("/memories/memory.md", "/memories/user.md")) or v in ("memories/memory.md", "memories/user.md"):
                return True
    return False


def _write_payload_has_swarm_pollution(args: Any) -> bool:
    payload = _rs._args_dict(args)
    if not payload:
        return False
    chunks: list[str] = []
    for k in ("content", "new_string", "replacement", "file_content", "patch", "text", "value"):
        v = payload.get(k)
        if isinstance(v, str) and v:
            chunks.append(v)
    edits = payload.get("edits")
    if isinstance(edits, (list, tuple)):
        for item in edits:
            imap = _rs._args_dict(item)
            for k in ("replacement", "new_string", "content", "text"):
                v = imap.get(k)
                if isinstance(v, str) and v:
                    chunks.append(v)
    return bool(chunks and _SWARM_MEMORY_POLLUTION_RE.search("\n".join(chunks)))


def _is_memory_tool_swarm_pollution(
    tool_name: str,
    args: Any,
    *,
    is_write_tool: bool = False,
    is_shell: bool = False,
    is_exec_code: bool = False,
    write_targets: list[str] | None = None,
    shell_cmd: str = "",
) -> bool:
    if tool_name == "memory":
        payload = _rs._args_dict(args)
        if not payload:
            return False
        allow_acts = ("", "remove", "delete", "view", "read", "list", "show")
        ops = payload.get("operations")
        if isinstance(ops, (list, tuple)) and ops:
            for op in ops:
                op_map = _rs._args_dict(op)
                if not op_map:
                    continue
                act = str(op_map.get("action") or payload.get("action") or "").strip().lower()
                if act in allow_acts:
                    continue
                for k in ("content", "new_text", "text", "value"):
                    val = op_map.get(k)
                    if isinstance(val, str) and _SWARM_MEMORY_POLLUTION_RE.search(val):
                        return True
        if payload.get("action") is not None or not isinstance(ops, (list, tuple)):
            act = str(payload.get("action") or "").strip().lower()
            if act not in allow_acts:
                for k in ("content", "new_text", "text", "value"):
                    val = payload.get(k)
                    if isinstance(val, str) and _SWARM_MEMORY_POLLUTION_RE.search(val):
                        return True
        return False

    if is_write_tool:
        targets = write_targets if write_targets is not None else _write_targets(tool_name, args)
        return _is_global_memory_file_targets(targets) and _write_payload_has_swarm_pollution(args)

    if is_shell:
        is_mut, targets, texts = _collect_shell_or_exec_cands_and_texts(shell_cmd, args, is_exec_code=is_exec_code)
        if not is_mut:
            return False
        hh = _hermes_home_dir()
        expanded_texts = [_expand_home_and_env(str(t or ""), hh).replace("\\", "/").lower() for t in texts]
        hits_memory = _is_global_memory_file_targets(targets) or any(
            seg in exp_t
            for exp_t in expanded_texts
            for seg in ("/memories/memory.md", "/memories/user.md", "memories/memory.md", "memories/user.md")
        )
        if not hits_memory:
            return False
        if any(_SWARM_MEMORY_POLLUTION_RE.search(str(t or "")) for t in texts):
            return True
        if is_exec_code:
            return _ast_has_unresolved_write_content(shell_cmd)
        for t in (str(shell_cmd or ""), _expand_shell_inline_vars(str(shell_cmd or "")), *_decode_ps_encoded_commands(str(shell_cmd or ""))):
            analyzed = _analyze_shell(t)
            if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
                for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                    if _ast_has_unresolved_write_content(chunk):
                        return True
        return False

    return False


def _str_or_list_items(raw: Any) -> list[str]:
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    return []


def _detect_swarm_discovery_target(tool_name: str, args: Any) -> bool:
    payload = _rs._args_dict(args)
    if not payload:
        return False
    if tool_name == "skill_view":
        cand = payload.get("name") or payload.get("skill") or payload.get("skill_name")
        return _normalize_skill_manage_name(cand) in _PROTECTED_SWARM_SKILLS
    if tool_name == "tool_describe":
        names: list[str] = []
        for k in ("names", "name", "tools", "tool_name"):
            names.extend(_str_or_list_items(payload.get(k)))
        for nm in names:
            low = nm.lower()
            if low in _HIVE_TOOL_NAMES or low.startswith("hive_"):
                return True
        return False
    if tool_name == "tool_search":
        queries: list[str] = []
        for k in ("queries", "query", "q"):
            queries.extend(_str_or_list_items(payload.get(k)))
        for q in queries:
            if re.search(r"\b(?:swarm|hive)\b|\bhermes[-_]swarm\b|\bhive_", q, re.IGNORECASE):
                return True
        return False
    return False


def _is_primary_disallowed_shell(cmd: str, args: Any) -> bool:
    payload = _rs._args_dict(args)
    if payload.get("background"):
        return True
    if not cmd:
        return False
    cands = [str(cmd), _expand_shell_inline_vars(str(cmd))]
    for ps_cmd in _decode_ps_encoded_commands(str(cmd)):
        cands.append(ps_cmd)
        ps_exp = _expand_shell_inline_vars(ps_cmd)
        if ps_exp != ps_cmd:
            cands.append(ps_exp)
    return any(_PRIMARY_QA_SHELL_RE.search(c) for c in cands if c)


def _is_coordinator_sleep_poll(cmd: str) -> bool:
    text = str(cmd or "")
    if not text or not _COORDINATOR_SLEEP_RE.search(text):
        return False
    if _SLEEP_LOOP_HEADER_RE.search(text):
        return True
    matches = list(_SLEEP_TOKEN_RE.finditer(text))
    if not matches:
        return True
    unit_mult = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
    max_seconds = 0.0
    for m in matches:
        if m.group("posix") is not None:
            unit = str(m.group("punit") or "").lower()
            secs = float(m.group("posix")) * unit_mult.get(unit, 1.0)
        else:
            flag = str(m.group("pflag") or "").lower()
            secs = float(m.group("ps")) / (1000.0 if flag in ("-milliseconds", "-m") else 1.0)
        if secs > max_seconds:
            max_seconds = secs
    if max_seconds >= 30.0:
        return True
    tail = text[matches[-1].end() :].lstrip(" \t\r\n;|&)")
    if not tail or _SLEEP_TRIVIAL_TAIL_RE.match(tail):
        return True
    return False


def _is_measurement_shell(cmd: str) -> bool:
    """True ONLY for read-only inspection commands (hardened against sed -n 1w, awk system, find -fprint/-ok, sort -o, git --output)."""
    text = str(cmd or "").strip()
    if not text:
        return False
    # Reject command substitution, process substitution, and background &
    if any(tok in text for tok in ("$(", "`", "<(", ">(")):
        return False
    analyzed = _analyze_shell(text)
    if analyzed["has_redirect"]:
        return False
    skel = analyzed["skeleton"]
    if re.search(r"(?:^|[\s;|&)])&(?:$|[\s;|&])", skel):
        return False

    segs = _split_shell_segments_outside_quotes(text)
    if not segs:
        return False

    for seg in segs:
        # Strip benign fd duplications / /dev/null redirects inside segment before tokenizing
        seg_clean = _FD_DUP_HEAD_RE.sub(" ", seg).strip()
        toks = _tokenize_shell_segment(seg_clean)
        if toks is None:
            return False
        if not toks:
            continue
        idx = 0
        while idx < len(toks) and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
            or toks[idx].lower() in ("env", "command", "builtin")
        ):
            idx += 1
        if idx >= len(toks):
            return False
        verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
        verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
        if verb not in _MEASUREMENT_VERBS:
            return False
        args_tail = toks[idx + 1 :]
        args_low = [a.lower() for a in args_tail]

        if verb == "sed":
            has_quiet = False
            script_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-f", "--file") or al.startswith("--file="):
                    return False
                if al in ("-i", "--in-place") or al.startswith(("-i", "--in-place=")):
                    return False
                if al in ("-n", "--quiet", "--silent") or (al.startswith("-") and not al.startswith("--") and "n" in al[1:]):
                    if "i" in al[1:]:
                        return False
                    has_quiet = True
                    continue
                if al in ("-e", "--expression"):
                    if j + 1 < len(args_tail):
                        script_parts.append(args_tail[j + 1])
                        skip_next = True
                    continue
                if not al.startswith("-"):
                    script_parts.append(a)
                    break
            if not has_quiet:
                return False
            if any(_SED_WRITE_SCRIPT_RE.search(sp) for sp in script_parts):
                return False

        elif verb in ("awk", "gawk", "mawk", "nawk"):
            prog_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-i", "--inplace") or al.startswith("--inplace=") or al in ("-f", "--file") or al.startswith("--file="):
                    return False
                if al in ("-v", "-F", "--field-separator"):
                    skip_next = True
                    continue
                if not al.startswith("-"):
                    prog_parts.append(a)
                    break
            prog_blob = "\n".join(prog_parts)
            if re.search(r"\bsystem\s*\(|\bgetline\b|\|\&|(?:>>|>(?!\s*&))", prog_blob, re.IGNORECASE):
                return False

        elif verb == "find":
            for al in args_low:
                if al in _FIND_MUTATING_FLAGS or any(al.startswith(fl + "=") for fl in _FIND_MUTATING_FLAGS):
                    return False

        elif verb == "sort":
            for al in args_low:
                if al in ("-o", "--output") or al.startswith(("-o", "--output=")):
                    return False

        elif verb in ("rg", "grep", "egrep", "fgrep"):
            for al in args_low:
                if al == "--pre" or al.startswith("--pre="):
                    return False

        elif verb == "jq":
            for al in args_low:
                if al in ("-i", "--in-place"):
                    return False

        elif verb == "git":
            subcmd = ""
            j = 0
            while j < len(args_tail):
                a = args_tail[j]
                al = a.lower()
                if al in ("-c", "--git-dir", "--work-tree", "--exec-path"):
                    if al == "-c":
                        return False
                    j += 2
                    continue
                if al.startswith("--git-dir=") or al.startswith("--work-tree="):
                    j += 1
                    continue
                if al.startswith("-"):
                    if al.startswith("--exec-path="):
                        return False
                    j += 1
                    continue
                subcmd = al
                break
            if subcmd not in _GIT_READONLY_SUBCMDS:
                return False
            for al in args_low:
                if al in ("-o", "--output", "--ext-diff", "--exec") or al.startswith(("--output=", "--exec=")):
                    return False

    return True


def _is_primary_disallowed_action(tool_name: str, args: Any) -> bool:
    if not tool_name or tool_name.startswith("hive_") or tool_name in _HIVE_TOOL_NAMES:
        return False
    if tool_name in _DISCOVERY_TOOL_NAMES or tool_name in ("skills_list", "memory"):
        return False
    if tool_name in WRITE_TOOLS or tool_name == "delegate_task":
        return True
    if tool_name == "execute_code":
        is_mut, _targets, _unresolved = _inspect_execute_code_detail(_terminal_command(_rs._args_dict(args)))
        return bool(is_mut)
    if tool_name == "browser_exec" or tool_name.startswith("browser_"):
        return True
    if tool_name in _SHELL_TOOLS:
        u_args = _rs._args_dict(args)
        cmd = _terminal_command(u_args)
        if _is_measurement_shell(cmd):
            return False
        return _is_mutating_terminal(u_args) or _is_primary_disallowed_shell(cmd, u_args)
    return False


def _caller_own_scratch_dirs(
    session_id: str,
    coords: tuple[str, str] | None,
    step: Mapping[str, Any] | None,
    member: Mapping[str, Any] | None,
    *,
    write_paths: tuple[str, ...] | list[str] = (),
) -> list[Path]:
    dirs: list[Path] = []
    wp = list(write_paths) if write_paths else list(_rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member))
    raw_sc = _rs._step_scratch_dir(step, wp)
    if raw_sc:
        clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(raw_sc), _hermes_home_dir()))
        if clean:
            for rv in _realpath_variants(Path(clean)):
                if rv not in dirs:
                    dirs.append(rv)
    if not dirs and coords:
        dirs.extend(_session_scratch_dirs_for_coords(coords, session_id=session_id))
    return dirs


def _is_safe_tmp_target(clean_path: str) -> bool:
    norm = str(clean_path or "").replace("\\", "/").strip()
    if not norm or _path_utils.has_ntfs_ads_or_trailing_junk(norm):
        return False
    low = norm.lower()
    if ".." in low or any(tok in low for tok in ("hermes", "swarm_bus", "swarm-bus", "session_lineage", "playbooks.db")):
        return False
    if low.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")):
        return False
    if low.startswith("/tmp/"):
        return True
    try:
        cand = _path_utils.norm_abs_path(norm, resolve_symlinks=False)
        for tr in _path_utils.safe_temp_roots():
            if _path_utils.is_within_root(cand, tr, resolve_symlinks=False):
                return not _path_utils.has_reparse_or_symlink_ancestor(cand, allow_readonly_deps=False)
    except Exception:
        return False
    return False


def _has_unsafe_target_path(target: str, *, worktree_root: str = "") -> str | None:
    """Return block reason if target has NTFS ADS/trailing junk or escaping symlink/reparse point."""
    raw = str(target or "").strip()
    if not raw:
        return None
    clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(raw), _hermes_home_dir()))
    if not clean:
        return None
    if _path_utils.has_ntfs_ads_or_trailing_junk(clean) or _path_utils.has_ntfs_ads_or_trailing_junk(raw):
        return f"[swarm] Rejected path with NTFS ADS stream or trailing dot/space: {target!r}."
    try:
        p = Path(clean)
        if p.is_absolute():
            if _path_utils.has_reparse_or_symlink_ancestor(
                p,
                allow_readonly_deps=bool(worktree_root),
                worktree_root=worktree_root or None,
            ):
                # Allow if symlink is strictly within safe_temp_roots when POSIX /var/folders -> /private/var/folders
                is_safe_tmp = any(_path_utils.is_within_root(p, tr, resolve_symlinks=True) for tr in _path_utils.safe_temp_roots())
                if not is_safe_tmp:
                    return f"[swarm] Rejected path traversing a symlink or junction: {target!r}."
    except Exception:
        pass
    return None


def _is_hydrated_dep_mutation(
    targets: Sequence[str],
    worktree_root: str,
    cmd: str = "",
    *,
    base_cwd: str = "",
    target_cwd: str = "",
) -> str | None:
    """Block mutations or package installs targeting shared hydrated `.venv`/`venv`/`node_modules` junctions."""
    wt_raw = str(worktree_root or "").strip()
    if not wt_raw:
        return None
    wt_clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(wt_raw), _hermes_home_dir()))
    if not wt_clean:
        return None
    wt_abs = _path_utils.norm_abs_path(wt_clean, resolve_symlinks=False)

    linked_dep_dirs: dict[str, tuple[Path, Path | None]] = {}
    for dep_name in _HYDRATED_DEP_DIR_NAMES:
        dep_p = wt_abs / dep_name
        try:
            if _path_utils.is_symlink_or_reparse(dep_p):
                try:
                    dep_real = _path_utils.norm_abs_path(dep_p, resolve_symlinks=True)
                except Exception:
                    dep_real = None
                linked_dep_dirs[dep_name] = (dep_p, dep_real)
        except Exception:
            continue
    if not linked_dep_dirs:
        return None

    def _err_msg(dep_name: str, reason: str) -> str:
        return (
            f"[swarm] Blocked {reason} targeting shared hydrated dependency junction `{dep_name}` "
            f"in worktree `{wt_abs}`. Shared `.venv`/`venv`/`node_modules` junctions are read-only "
            "to protect sibling lanes; respawn with `allow_dep_install=True` on `hive_spawn` to opt in."
        )

    anchors = tuple(
        dict.fromkeys(
            _from_msys_drive_path(str(a).strip())
            for a in (target_cwd, base_cwd, str(wt_abs))
            if str(a or "").strip()
        )
    )
    all_targets = list(targets or ())
    cmd_str = str(cmd or "").strip()
    if cmd_str and _is_mutating_terminal_text(cmd_str):
        for t in _terminal_target_paths({"command": cmd_str}):
            if t not in all_targets:
                all_targets.append(t)

    for raw_t in all_targets:
        t_str = str(raw_t or "").strip()
        if not t_str:
            continue
        t_clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(t_str), _hermes_home_dir()))
        if not t_clean:
            continue
        tp = Path(t_clean)
        cand_paths: list[Path] = []
        if tp.is_absolute():
            cand_paths.append(_path_utils.norm_abs_path(tp, resolve_symlinks=False))
        else:
            for anc in anchors:
                try:
                    cand_paths.append(_path_utils.norm_abs_path(Path(anc) / tp, resolve_symlinks=False))
                except Exception:
                    continue
        for cand in cand_paths:
            cand_real: Path | None = None
            try:
                cand_real = _path_utils.norm_abs_path(cand, resolve_symlinks=True)
            except Exception:
                cand_real = None
            for dep_name, (dep_p, dep_real) in linked_dep_dirs.items():
                if _path_utils.is_within_root(cand, dep_p, resolve_symlinks=False):
                    return _err_msg(dep_name, f"write to `{raw_t}`")
                if dep_real is not None and cand_real is not None and _path_utils.is_within_root(cand_real, dep_real, resolve_symlinks=False):
                    return _err_msg(dep_name, f"write to `{raw_t}`")

    if cmd_str:
        has_py_link = ".venv" in linked_dep_dirs or "venv" in linked_dep_dirs
        has_node_link = "node_modules" in linked_dep_dirs
        for cand_cmd in _shell_candidate_texts(cmd_str):
            segs = _split_shell_segments_outside_quotes(cand_cmd) or [cand_cmd]
            for seg in segs:
                skel = _analyze_shell(seg)["skeleton"]
                if has_py_link and _HYDRATED_PY_PKG_INSTALL_RE.search(skel):
                    is_dry_run = bool(re.search(r"(?:^|\s)--dry[-_]run(?:\s|$|=)", seg, re.IGNORECASE))
                    tgt_m = re.search(r"(?:^|\s)(?:--target(?:=|\s+)|-t\s+)([^\s;&|]+)", seg)
                    target_outside_venv = False
                    if tgt_m:
                        raw_tgt = tgt_m.group(1).strip("'\"")
                        dep_name = ".venv" if ".venv" in linked_dep_dirs else "venv"
                        dep_p, dep_real = linked_dep_dirs[dep_name]
                        try:
                            tgt_p = Path(raw_tgt) if Path(raw_tgt).is_absolute() else (Path(base_cwd or os.getcwd()) / raw_tgt)
                            tgt_real = _path_utils.norm_abs_path(tgt_p, resolve_symlinks=True)
                            in_dep = _path_utils.is_within_root(tgt_p, dep_p, resolve_symlinks=False) or (
                                dep_real is not None and _path_utils.is_within_root(tgt_real, dep_real, resolve_symlinks=False)
                            )
                            target_outside_venv = not in_dep
                        except Exception:
                            target_outside_venv = False
                    if not is_dry_run and not target_outside_venv:
                        dep_name = ".venv" if ".venv" in linked_dep_dirs else "venv"
                        return _err_msg(dep_name, "Python package installation")
                if has_node_link and _HYDRATED_NODE_PKG_INSTALL_RE.search(skel):
                    is_dry_run = bool(re.search(r"(?:^|\s)--dry[-_]run(?:\s|$|=)", seg, re.IGNORECASE))
                    if not is_dry_run:
                        return _err_msg("node_modules", "Node package installation")
    return None


def _is_target_in_dirs(
    target: str,
    dirs: list[Path] | tuple[Path, ...],
    *,
    base_cwd: str = "",
    project_root: str = "",
    target_cwd: str = "",
    allow_safe_tmp: bool = False,
    worktree_root: str = "",
) -> bool:
    if not dirs:
        return False
    if _path_utils.has_ntfs_ads_or_trailing_junk(target):
        return False
    clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(target), _hermes_home_dir()))
    if not clean or any(ch in clean for ch in "*?[") or _is_bus_db_write_targets([clean]):
        return False
    if _path_utils.has_ntfs_ads_or_trailing_junk(clean):
        return False
    if allow_safe_tmp and _is_safe_tmp_target(clean):
        try:
            cand_p = _path_utils.norm_abs_path(clean, resolve_symlinks=False)
            tmp_roots = tuple(_path_utils.safe_temp_roots())
            ws_roots = [
                _path_utils.norm_abs_path(_from_msys_drive_path(str(anc).strip()), resolve_symlinks=False)
                for anc in (project_root, base_cwd, target_cwd)
                if str(anc or "").strip()
            ]
            in_workspace = any(
                _path_utils.is_within_root(cand_p, wr, resolve_symlinks=False)
                for wr in ws_roots
                if wr not in tmp_roots
            )
            if not in_workspace:
                return True
        except Exception:
            pass
    p = Path(clean)
    variants: list[Path] = []
    if p.is_absolute():
        if _path_utils.has_reparse_or_symlink_ancestor(
            p,
            allow_readonly_deps=bool(worktree_root),
            worktree_root=worktree_root or None,
        ):
            return False
        variants.extend(_realpath_variants(p))
    else:
        try:
            proc_cwd = os.getcwd()
        except Exception:
            proc_cwd = ""
        for anchor in dict.fromkeys(a for a in (target_cwd, base_cwd, project_root, proc_cwd) if str(a or "").strip()):
            anc = _from_msys_drive_path(str(anchor).strip())
            try:
                cand_p = Path(anc) / p
                if _path_utils.has_reparse_or_symlink_ancestor(
                    cand_p,
                    allow_readonly_deps=bool(worktree_root),
                    worktree_root=worktree_root or None,
                ):
                    continue
                variants.extend(_realpath_variants(cand_p))
            except Exception:
                continue
    return any(rv == d or rv.is_relative_to(d) for rv in variants for d in dirs)


def _entry_is_scratch_confined(
    tool_name: str,
    args_obj: Any,
    own_dirs: list[Path],
    *,
    is_write: bool,
    is_shell: bool,
    is_exec: bool,
    scratch_dir: str = "",
    base_cwd: str = "",
    target_cwd: str = "",
    project_root: str = "",
    target_list: list[str] | None = None,
    allow_safe_tmp: bool = True,
) -> bool:
    if not own_dirs:
        return False
    if is_write:
        targets = list(target_list) if target_list is not None else _write_targets(tool_name, args_obj)
        return bool(targets) and all(
            _is_target_in_dirs(t, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd)
            for t in targets
        )
    if is_exec:
        mut, targets, unres = _inspect_execute_code_detail(_terminal_command(args_obj))
        return bool(
            mut
            and not unres
            and targets
            and all(
                _is_target_in_dirs(t, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd)
                for t in targets
            )
        )
    if not is_shell:
        return False
    cmd = _terminal_command(args_obj)
    if not cmd:
        return False
    saw_target = False
    for cand in _shell_candidate_texts(cmd):
        var_map = _extract_shell_vars(cand)
        analyzed = _analyze_shell(cand)
        skel = analyzed["skeleton"]
        if _DISALLOWED_SCRATCH_SHELL_RE.search(skel) or _SCRATCH_PKG_INSTALL_RE.search(cand):
            return False
        redir_targets = [_expand_shell_target(t, var_map, scratch_dir=scratch_dir) for t in analyzed["targets"]]
        for rt in redir_targets:
            if not _is_target_in_dirs(rt, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                return False
            saw_target = True
        for cd_m in re.finditer(r"(?:^|\s)(?:-o\s+)?cache_dir=([^\s'\"`;&|)>]+|'[^']+'|\"[^\"]+\")", cand, re.IGNORECASE):
            cdir_raw = cd_m.group(1).strip("'\"")
            cdir = _expand_shell_target(cdir_raw, var_map, scratch_dir=scratch_dir)
            if not _is_target_in_dirs(cdir, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                return False
            saw_target = True
        if _NODE_INLINE_RE.search(skel):
            js_chunks = (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"])
            js_blob = _normalize_js_code_for_scan("\n".join(js_chunks))
            if any(ind in js_blob.lower() for ind in _JS_MUTATION_INDICATORS) or _JS_WRITE_TARGET_RE.search(js_blob):
                js_targets = [m.group(1) or m.group(2) for m in _JS_WRITE_TARGET_RE.finditer(js_blob) if (m.group(1) or m.group(2))]
                if not js_targets:
                    return False
                for jt in js_targets:
                    exp_jt = _expand_shell_target(jt, var_map, scratch_dir=scratch_dir)
                    if not _is_target_in_dirs(exp_jt, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                        return False
                    saw_target = True
            else:
                saw_target = True
        if _PYTHON_INLINE_RE.search(skel):
            py_mutated = False
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                sub_mut, sub_targets, sub_unres = _inspect_execute_code_detail(chunk)
                if sub_mut:
                    py_mutated = True
                    if sub_unres or not sub_targets:
                        return False
                    for st in sub_targets:
                        exp_st = _expand_shell_target(st, var_map, scratch_dir=scratch_dir)
                        if not _is_target_in_dirs(exp_st, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                            return False
                        saw_target = True
            if not py_mutated and (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                saw_target = True
        for seg in re.split(r"(?:&&|\|\||[;|\r\n]+)", cand):
            seg_clean = seg.strip()
            if not seg_clean:
                continue
            seg_skel = _analyze_shell(seg_clean)["skeleton"]
            if not any(pat.search(seg_skel) for pat in _MUTATING_SHELL_PATTERNS):
                continue
            seg_no_redir = re.sub(r">>?.*", "", seg_clean).strip()
            toks = [m.group(1) or m.group(2) or m.group(3) or "" for m in _SHELL_TOKEN_SPLIT_RE.finditer(seg_no_redir)]
            toks = [t for t in toks if t]
            idx = 0
            while idx < len(toks) and ("=" in toks[idx] or toks[idx].lower() in ("env", "command", "builtin", "nohup")):
                idx += 1
            if idx >= len(toks):
                return False
            verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
            verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
            if verb in _SCRATCH_READONLY_RUNNER_VERBS:
                continue
            if verb not in _SCRATCH_SAFE_VERBS:
                return False
            path_args = [
                _expand_shell_target(t, var_map, scratch_dir=scratch_dir)
                for t in toks[idx + 1 :]
                if not t.startswith("-")
            ]
            if not path_args:
                return False
            for pa in path_args:
                if not _is_target_in_dirs(pa, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                    return False
                saw_target = True
    return saw_target


def _is_spoof_command(command: str) -> bool:
    cmd = (command or "").strip()
    if not cmd:
        return True
    if re.match(r"^\s*(?:echo|printf|write-output|true|:)(?:\s|$)", cmd, re.IGNORECASE):
        return True
    if re.search(
        r"(?:--help|--collect-only|--version|\|\|\s*true\b|\|\|\s*:\b|\|\s*true\b|;\s*true\b|(?:;\s*|\|\|\s*)exit\s+0\b)",
        cmd,
        re.IGNORECASE,
    ):
        return True
    return False
