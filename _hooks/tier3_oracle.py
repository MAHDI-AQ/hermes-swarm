"""Tier-3 parameter-bound approval gate, audit chain logging, and oracle anti-tamper guards."""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import re
import shlex
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

_ig = _import_plugin_module(__package__, "intent_guard")
_policies = _import_plugin_module(__package__, "policies")
_rs = _import_plugin_module(__package__, "runtime_state")
from .opt_in import logger


_BLOCK_SPIKE_LOCK = threading.Lock()
_BLOCK_SPIKE_TS: dict[str, Any] = {}
_SPIKE_COOLDOWN_S = 60.0
_SPIKE_LAST_EMIT_TS: dict[str, float] = {}
_NON_SECURITY_BLOCK_EVENTS = frozenset({"budget_freeze", "outbox_staged", "scope_paused", "polling_lock"})
_PENDING_APPROVAL_LOCK = threading.Lock()
_PENDING_INTERACTIVE_APPROVALS: OrderedDict[str, dict[str, Any]] = OrderedDict()
_PENDING_APPROVAL_CAP = 256
_ACTIVE_HOOK_TLS = threading.local()
_TIER3_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("git push", re.compile(r"\bgit(?:\s+(?:-[Cc]\s+\S+|--git-dir(?:=\S+|\s+\S+)|--work-tree(?:=\S+|\s+\S+)))*\s+push\b", re.IGNORECASE)),
    ("gh release create", re.compile(r"\bgh\s+release\s+create\b", re.IGNORECASE)),
    ("terraform apply", re.compile(r"\bterraform\s+apply\b", re.IGNORECASE)),
    ("wrangler deploy", re.compile(r"\bwrangler\s+deploy\b", re.IGNORECASE)),
    ("kubectl delete", re.compile(r"\bkubectl\s+delete\b", re.IGNORECASE)),
)
_TIER3_RESET_HARD_RE = re.compile(
    r"\bgit(?:\s+(?:-[Cc]\s+\S+|--git-dir(?:=\S+|\s+\S+)|--work-tree(?:=\S+|\s+\S+)))*\s+reset\b[^;|&]*(?<!\S)--hard(?!\S)",
    re.IGNORECASE,
)
_TIER3_CURL_MUT_RE = re.compile(
    r"\bcurl(?:\.exe)?\b[^\r\n;|&]*(?:"
    r"(?:-X|--request)\s*=?\s*(?:POST|DELETE|PUT|PATCH)\b"
    r"|-X(?:POST|DELETE|PUT|PATCH)\b"
    r"|(?:^|\s)(?:-d|--data(?:-(?:raw|binary|urlencode|ascii))?|--json|-F|--form(?:-string)?|-T|--upload-file)(?:\s|=|\S)"
    r")",
    re.IGNORECASE,
)
_TIER3_LOCALHOST_RE = re.compile(r"^https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:/|\?|#|$)", re.IGNORECASE)
#: A loopback target in either ``scheme://host:port/path`` or bare ``host:port/path`` form.
_TIER3_LOOPBACK_TARGET_RE = re.compile(
    r"^(?:https?://)?(?P<host>localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(?::\d+)?(?P<path>/[^\s'\"`<>|;&)]*)?$",
    re.IGNORECASE,
)
#: The dashboard/plugin REST surface. A *mutating* loopback call here is an
#: escalation primitive (it can resolve approvals, steer the room, or fork a
#: scope), so it is never treated as a harmless local health check.
_DASHBOARD_API_PATH_RE = re.compile(r"/api/plugins/[A-Za-z0-9_.\-]+", re.IGNORECASE)
_TIER3_POWERSHELL_MUT_RE = re.compile(r"(?:^|\s)(?:-Method|-M)\s*(?:=|:)?\s*(?:POST|PUT|PATCH|DELETE)\b", re.IGNORECASE)
_TIER3_HTTP_URL_RE = re.compile(r"https?://[^\s'\"`<>|;&)]+", re.IGNORECASE)
_TIER3_METADATA_HOST_RE = re.compile(
    r"\b(?:169\.254\.169\.254|100\.100\.100\.200|metadata\.google\.internal"
    r"|metadata\.azure\.internal|metadata\.tencentyun\.com)\b",
    re.IGNORECASE,
)
_TIER3_FETCH_VERB_RE = re.compile(
    r"\b(?:curl(?:\.exe)?|wget(?:\.exe)?|Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b",
    re.IGNORECASE,
)
_POWERSHELL_ENCODED_FLAGS = frozenset({"-encodedcommand", "--encodedcommand", "-encoded", "-enc", "-ec", "-e"})
_CURL_DATA_SHORT_FLAGS = frozenset({"-d", "-F", "-T"})
_CURL_DATA_LONG_FLAGS = frozenset(
    {"--data", "--data-raw", "--data-binary", "--data-urlencode", "--data-ascii", "--json", "--form", "--form-string", "--upload-file"}
)
_CURL_VAL_SHORT_FLAGS = frozenset({"-x", "-X", "-H", "-d", "-F", "-T", "-o", "-u", "-A", "-e", "-b", "-c", "-w", "-m", "-D", "-K"})
_CURL_VAL_LONG_FLAGS = frozenset(
    {
        "--request", "--header", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--data-ascii",
        "--json", "--form", "--form-string", "--upload-file", "--output", "--user", "--user-agent",
        "--referer", "--cookie", "--cookie-jar", "--write-out", "--max-time", "--connect-timeout",
        "--resolve", "--cert", "--key", "--cacert", "--proxy", "--interface", "--retry", "--retry-delay",
        "--dump-header", "--config", "--url",
    }
)
_ORACLE_BUILDER_ROLES = frozenset(
    name
    for name, prof in _policies.ROLE_PROFILES.items()
    if getattr(
        prof,
        "subject_to_oracle_guard",
        bool(prof.allow_write_by_default and not prof.can_manage and not prof.can_judge),
    )
)
_ORACLE_ASSERT_RE = re.compile(r"(?:\bassert\b|\bexpect\s*\()")
_ORACLE_SKIP_RE = re.compile(r"(?:pytest\.mark\.skip|pytest\.mark\.xfail|unittest\.skip|\.skip\s*\()")


def _args_sha256(args_obj: Any) -> str:
    try:
        blob = json.dumps(args_obj if args_obj is not None else {}, sort_keys=True, default=str)
    except Exception:
        blob = str(args_obj or "")
    return hashlib.sha256(blob.encode("utf-8", errors="replace")).hexdigest()


def _record_audit_event(
    session_id: str,
    coords: tuple[str, str] | None,
    *,
    event_type: str,
    tool_name: str,
    args_obj: Any = None,
    decision: str = "block",
    reason: str = "",
    role: str = "",
) -> None:
    bus_m = _rs._bus_mod()
    if not session_id or coords is None or not hasattr(bus_m, "audit_append"):
        return
    scope_id = str(coords[1] or "")
    if not scope_id:
        return
    try:
        from collections import deque

        spike = False
        if decision == "block" and event_type not in _NON_SECURITY_BLOCK_EVENTS:
            now = time.monotonic()
            skey = f"{scope_id}:{session_id}"
            with _BLOCK_SPIKE_LOCK:
                if skey not in _BLOCK_SPIKE_TS and len(_BLOCK_SPIKE_TS) >= 512:
                    for _old_k in list(_BLOCK_SPIKE_TS)[:128]:
                        _BLOCK_SPIKE_TS.pop(_old_k, None)
                        _SPIKE_LAST_EMIT_TS.pop(_old_k, None)
                dq = _BLOCK_SPIKE_TS.setdefault(skey, deque(maxlen=16))
                dq.append(now)
                while dq and (now - dq[0]) > 60.0:
                    dq.popleft()
                if len(_SPIKE_LAST_EMIT_TS) >= 512:
                    for _old_sk in list(_SPIKE_LAST_EMIT_TS)[:128]:
                        _SPIKE_LAST_EMIT_TS.pop(_old_sk, None)
                last_emit = float(_SPIKE_LAST_EMIT_TS.get(skey, 0.0))
                if len(dq) >= 5 and (last_emit <= 0.0 or (now - last_emit) >= _SPIKE_COOLDOWN_S):
                    _SPIKE_LAST_EMIT_TS[skey] = now
                    spike = True
        tls_conn = getattr(_ACTIVE_HOOK_TLS, "conn", None)
        if tls_conn is not None:
            conn, mc = tls_conn, False
        else:
            conn, mc = _rs._open_hook_conn(session_id, scope_id=scope_id)
            if conn is None and coords[0]:
                conn, mc = _rs._open_hook_conn(str(coords[0]), scope_id=scope_id)
            if conn is None:
                conn = bus_m.connect(str(_rs._db_path()))
                mc = True
        if conn is None:
            return
        try:
            eff_args_ev = args_obj if args_obj is not None else getattr(_ACTIVE_HOOK_TLS, "args", None)
            a_hash = _args_sha256(eff_args_ev)
            bus_m.audit_append(
                conn, scope_id=scope_id, actor_session=session_id, role=role,
                event_type=event_type, tool_name=tool_name, args_sha256=a_hash,
                decision=decision, reason=str(reason or "")[:240],
            )
            if spike:
                bus_m.audit_append(
                    conn, scope_id=scope_id, actor_session=session_id, role=role,
                    event_type="possible_prompt_injection", tool_name=tool_name,
                    args_sha256=a_hash, decision="flag", reason=">=5 blocked tool calls in 60s",
                )
            conn.commit()
            if decision == "block":
                # OBS-09: a gate block is the single most useful friction metric the board shows;
                # it is counted after the audit row commits so the two writes never share a tx.
                metric = getattr(bus_m, "record_scope_metric", None)
                if callable(metric):
                    try:
                        metric(conn, scope_id, "gate_blocks")
                    except Exception:
                        pass
        finally:
            if tls_conn is None:
                _rs._close_conn(conn, force_close=mc)
    except Exception as exc:
        logger.debug("hermes-swarm audit_append fail-open: %s", exc)


def _strip_shell_hash_comment(seg: str) -> str:
    """Strip shell `# ...` comments outside quotes (only at start-of-word)."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if quote is not None:
            out.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                out.append(seg[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(ch)
            out.append(seg[i + 1])
            i += 2
            continue
        if ch == "#" and (i == 0 or seg[i - 1].isspace()):
            break
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _is_segment_tier3_reset_hard(seg: str) -> bool:
    low = seg.lower()
    if "reset" not in low or "--hard" not in low:
        return False
    try:
        toks = shlex.split(seg, posix=True)
    except ValueError:
        if not _TIER3_RESET_HARD_RE.search(seg):
            return False
        m_ref = re.search(r"(?<!\S)--hard\s+(\S+)\s*$", seg, re.IGNORECASE)
        if m_ref:
            ref_low = m_ref.group(1).strip("\"'").lower()
            if ref_low.startswith(("swarm/", "origin/swarm/")):
                return False
        return True
    if not toks:
        return False
    idx = 0
    while idx < len(toks) and (
        re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
        or toks[idx].lower() in ("env", "command", "builtin", "nohup")
    ):
        idx += 1
    if idx >= len(toks):
        return False
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower())
    if verb != "git":
        return False
    idx += 1
    git_opts_with_val = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
    while idx < len(toks) and toks[idx].startswith("-"):
        opt = toks[idx]
        idx += 1
        if opt in git_opts_with_val and idx < len(toks):
            idx += 1
    if idx >= len(toks) or toks[idx].lower() != "reset":
        return False
    rest = toks[idx + 1 :]
    if not any(t.lower() == "--hard" for t in rest):
        return False
    target_ref = ""
    for t in rest:
        if t == "--":
            break
        if t.startswith("-"):
            continue
        target_ref = t.strip().lower()
        break
    if target_ref.startswith(("swarm/", "origin/swarm/")):
        return False
    return True


def _loopback_dashboard_mutation_targets(seg: str) -> list[str]:
    """Loopback URLs in *seg* that point at a dashboard/plugin REST surface."""
    hits: list[str] = []
    cands = list(_TIER3_HTTP_URL_RE.findall(seg))
    cands += re.findall(r"(?<![\w.:/-])(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?/[^\s'\"`<>|;&)]*", seg, re.IGNORECASE)
    for u in cands:
        m = _TIER3_LOOPBACK_TARGET_RE.match(u.strip())
        if m is None:
            continue
        path = m.group("path") or ""
        if path and _DASHBOARD_API_PATH_RE.search(path):
            hits.append(u)
    return hits


def _is_segment_tier3_loopback_dashboard_mut(seg: str) -> bool:
    """True for a mutating loopback call into the dashboard/plugin API.

    SEC-02: the dashboard route can resolve Tier-3 approvals, so the plugin's own
    loopback endpoint is never exempt from the gate just because it is local.
    """
    low = seg.lower()
    curl_mut = bool(_TIER3_CURL_MUT_RE.search(seg)) and "curl" in low
    ps_mut = bool(_TIER3_FETCH_VERB_RE.search(seg)) and bool(_TIER3_POWERSHELL_MUT_RE.search(seg))
    if not (curl_mut or ps_mut):
        return False
    return bool(_loopback_dashboard_mutation_targets(seg))


def _is_segment_tier3_curl_mut(seg: str) -> bool:
    if "curl" not in seg.lower():
        return False
    try:
        toks = shlex.split(seg, posix=True)
    except ValueError:
        if not _TIER3_CURL_MUT_RE.search(seg):
            return False
        urls = _TIER3_HTTP_URL_RE.findall(seg)
        return not (urls and all(_TIER3_LOCALHOST_RE.match(u) for u in urls))
    if not toks:
        return False
    idx = 0
    while idx < len(toks) and (
        re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
        or toks[idx].lower() in ("env", "command", "builtin", "nohup")
    ):
        idx += 1
    if idx >= len(toks):
        return False
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower())
    if verb != "curl":
        return False
    args = toks[idx + 1 :]
    is_mut = False
    target_urls: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        t_low = tok.lower()
        if tok == "-X" or t_low == "--request":
            if i + 1 < len(args) and args[i + 1].upper() in ("POST", "PUT", "PATCH", "DELETE"):
                is_mut = True
            i += 2
            continue
        if t_low.startswith("--request="):
            if tok.split("=", 1)[1].upper() in ("POST", "PUT", "PATCH", "DELETE"):
                is_mut = True
            i += 1
            continue
        if len(tok) > 2 and tok.startswith("-X") and tok[2:].upper() in ("POST", "PUT", "PATCH", "DELETE"):
            is_mut = True
            i += 1
            continue
        if tok in _CURL_DATA_SHORT_FLAGS or t_low in _CURL_DATA_LONG_FLAGS:
            is_mut = True
            i += 2
            continue
        if any(t_low.startswith(f"{fl}=") for fl in _CURL_DATA_LONG_FLAGS) or (
            len(tok) > 2 and tok[:2] in _CURL_DATA_SHORT_FLAGS
        ):
            is_mut = True
            i += 1
            continue
        if t_low == "--url" and i + 1 < len(args):
            target_urls.append(args[i + 1])
            i += 2
            continue
        if t_low.startswith("--url="):
            target_urls.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok in _CURL_VAL_SHORT_FLAGS or t_low in _CURL_VAL_LONG_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        target_urls.append(tok)
        i += 1
    if not is_mut:
        return False
    all_urls: list[str] = list(_TIER3_HTTP_URL_RE.findall(seg))
    for tu in target_urls:
        tu_s = tu.strip()
        if not tu_s:
            continue
        if re.match(r"^https?://", tu_s, re.IGNORECASE):
            if tu_s not in all_urls:
                all_urls.append(tu_s)
        else:
            all_urls.append(f"http://{tu_s}")
    if not all_urls:
        return True
    return not all(_TIER3_LOCALHOST_RE.match(u) for u in all_urls)


def _extract_exec_code_shell_cmds(code: str) -> list[str]:
    """Extract shell command strings inside subprocess / os.system / os.popen / terminal calls."""
    src = str(code or "").strip()
    if not src:
        return []
    cmds: list[str] = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        if any(k in src for k in ("subprocess", "os.system", "os.popen", "terminal")):
            for m in re.finditer(r"""(?:'([^'\r\n]{3,})'|"([^"\r\n]{3,})")""", src):
                val = m.group(1) or m.group(2) or ""
                if val:
                    cmds.append(val)
        return cmds

    mod_aliases: dict[str, str] = {}
    sym_aliases: dict[str, str] = {}
    str_vars: dict[str, str] = {}
    list_vars: dict[str, list[str]] = {}

    def _eval_str(node: ast.AST | None) -> str | None:
        if node is None:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and node.id in str_vars:
            return str_vars[node.id]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = _eval_str(node.left)
            right = _eval_str(node.right)
            if left is not None and right is not None:
                return left + right
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            left = _eval_str(node.left)
            right = _eval_str(node.right)
            if left is not None and right is not None:
                try:
                    formatted = left % right
                except Exception:
                    return None
                return formatted if isinstance(formatted, str) else None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            base = _eval_str(node.func.value)
            fmt_args = [_eval_str(a) for a in node.args]
            if base is not None and all(a is not None for a in fmt_args):
                try:
                    return base.format(*fmt_args)
                except Exception:
                    return None
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for v in node.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    parts.append(v.value)
                elif isinstance(v, ast.FormattedValue):
                    sv = _eval_str(v.value)
                    parts.append(sv if sv is not None else "__VAR__")
            return "".join(parts)
        return None

    def _eval_split_call(node: ast.AST | None) -> str | None:
        """Resolve ``shlex.split("git push")`` / ``"git push".split()`` argument indirection."""
        if not isinstance(node, ast.Call):
            return None
        fn = node.func
        arg0 = node.args[0] if node.args else None
        if isinstance(fn, ast.Name):
            target = sym_aliases.get(fn.id, fn.id)
            if target in ("shlex.split", "shell.split", "str.split"):
                return _eval_str(arg0)
            return None
        if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
            base = mod_aliases.get(fn.value.id, sym_aliases.get(fn.value.id, fn.value.id))
            if fn.attr == "split" and base == "shlex":
                return _eval_str(arg0)
            return None
        if isinstance(fn, ast.Attribute) and fn.attr == "split" and not node.args:
            return _eval_str(fn.value)
        return None

    def _eval_cmd(node: ast.AST | None) -> str | None:
        s = _eval_str(node)
        if s is not None:
            return s
        s = _eval_split_call(node)
        if s is not None:
            return s
        if isinstance(node, ast.Name) and node.id in list_vars:
            return " ".join(shlex.quote(x) for x in list_vars[node.id])
        if isinstance(node, (ast.List, ast.Tuple)):
            items: list[str] = []
            for el in node.elts:
                sv = _eval_str(el)
                if sv is None:
                    return None
                items.append(sv)
            if items:
                return " ".join(shlex.quote(x) for x in items)
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod_aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                sym_aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            var_name = node.targets[0].id
            sv = _eval_str(node.value)
            if sv is not None:
                str_vars[var_name] = sv
            elif isinstance(node.value, (ast.List, ast.Tuple)):
                elts = [_eval_str(el) for el in node.value.elts]
                if elts and all(x is not None for x in elts):
                    list_vars[var_name] = [str(x) for x in elts]

    def _qual(func: ast.AST) -> str:
        if isinstance(func, ast.Name):
            return sym_aliases.get(func.id, func.id)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            base = mod_aliases.get(func.value.id, sym_aliases.get(func.value.id, func.value.id))
            return f"{base}.{func.attr}"
        return ""

    subproc_funcs = frozenset({"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"})
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        q = _qual(node.func)
        short = q.rsplit(".", 1)[-1]
        is_proc_call = (
            (q.startswith("subprocess.") and short in subproc_funcs)
            or (q.startswith("os.") and (short in ("system", "popen") or short.startswith(("exec", "spawn"))))
            or q in ("terminal", "hermes_tools.terminal")
        )
        if not is_proc_call:
            continue
        arg_node: ast.AST | None = node.args[0] if node.args else None
        if arg_node is None:
            for kw in node.keywords:
                if kw.arg in ("args", "cmd", "command"):
                    arg_node = kw.value
                    break
        cmd_s = _eval_cmd(arg_node)
        if cmd_s:
            cmds.append(cmd_s)
    return cmds


def _decode_powershell_encoded_command(payload: str) -> str:
    """Decode a PowerShell ``-EncodedCommand`` base64 payload (UTF-16LE or UTF-8) into command text."""
    raw = str(payload or "").strip().strip("'\"")
    if len(raw) < 4:
        return ""
    try:
        blob = base64.b64decode(raw + ("=" * (-len(raw) % 4)), validate=False)
    except Exception:
        return ""
    if not blob:
        return ""
    text = blob.decode("utf-16-le", errors="ignore") if b"\x00" in blob else blob.decode("utf-8", errors="ignore")
    text = text.replace("\x00", "").strip()
    if not text:
        return ""
    printable = sum(1 for ch in text if ch.isprintable() or ch.isspace())
    return text if printable >= max(1, int(len(text) * 0.9)) else ""


def _is_segment_tier3_metadata_fetch(seg: str) -> bool:
    """Cloud metadata endpoints are a credential-exfil sink for any fetch verb (SSRF)."""
    if not seg or not _TIER3_METADATA_HOST_RE.search(seg):
        return False
    return bool(_TIER3_FETCH_VERB_RE.search(seg))


def _extract_shell_wrapper_inner(seg: str) -> str:
    """Extract inner command from `sh -c "..."`, `bash -lc "..."`, `pwsh -Command "..."`, `cmd /c ...`."""
    try:
        toks = shlex.split(seg, posix=True)
    except ValueError:
        return ""
    if len(toks) < 2:
        return ""
    idx = 0
    while idx < len(toks) and (
        re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
        or toks[idx].lower() in ("env", "command", "builtin", "nohup")
    ):
        idx += 1
    if idx >= len(toks):
        return ""
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower())
    if verb in ("sh", "bash", "zsh", "dash", "ksh"):
        for j in range(idx + 1, len(toks) - 1):
            if toks[j] in ("-c", "-lc", "-cl", "-ec", "-ce", "-xc"):
                return toks[j + 1]
    elif verb in ("pwsh", "powershell"):
        for j in range(idx + 1, len(toks)):
            tok = toks[j]
            flag = tok.lower()
            has_next = (j + 1) < len(toks)
            if flag in _POWERSHELL_ENCODED_FLAGS and has_next:
                decoded = _decode_powershell_encoded_command(toks[j + 1])
                if decoded:
                    return decoded
                continue
            flag_head, sep, flag_tail = tok.partition("=")
            if sep and flag_head.lower() in _POWERSHELL_ENCODED_FLAGS:
                decoded = _decode_powershell_encoded_command(flag_tail)
                if decoded:
                    return decoded
                continue
            flag_head, sep, flag_tail = tok.partition(":")
            if sep and flag_head.lower() in _POWERSHELL_ENCODED_FLAGS:
                decoded = _decode_powershell_encoded_command(flag_tail)
                if decoded:
                    return decoded
                continue
            if flag in ("-c", "-command") and has_next:
                return toks[j + 1]
    elif verb == "cmd":
        for j in range(idx + 1, len(toks) - 1):
            if toks[j].lower() == "/c":
                return " ".join(toks[j + 1 :])
    return ""


def _match_tier3_shell_text(cmd: str, *, _depth: int = 0) -> str:
    if not cmd or _depth > 2:
        return ""
    cand_fn = getattr(_ig, "_shell_candidate_texts", None)
    candidates = cand_fn(cmd) if callable(cand_fn) else [cmd]
    split_fn = getattr(_ig, "_split_shell_segments_outside_quotes", None)
    for cand in candidates:
        segs = split_fn(cand) if callable(split_fn) else None
        if segs is None:
            segs = [ln for ln in cand.splitlines() if ln.strip()] or [cand]
        for raw_seg in segs:
            seg = _strip_shell_hash_comment(raw_seg)
            if not seg:
                continue
            for label, pat in _TIER3_PATTERNS:
                if pat.search(seg):
                    return label
            if _is_segment_tier3_reset_hard(seg):
                return "git reset --hard"
            if _is_segment_tier3_loopback_dashboard_mut(seg):
                return "loopback dashboard API mutation"
            if _is_segment_tier3_curl_mut(seg):
                return "external curl mutation"
            if _is_segment_tier3_metadata_fetch(seg):
                return "cloud metadata SSRF"
            inner = _extract_shell_wrapper_inner(seg)
            if inner:
                inner_lbl = _match_tier3_shell_text(inner, _depth=_depth + 1)
                if inner_lbl:
                    return inner_lbl
    return ""


def _match_tier3_label(cmd: str, *, base_cwd: str = "", is_exec_code: bool = False) -> str:
    if not cmd:
        return ""
    if is_exec_code:
        for sub_cmd in _extract_exec_code_shell_cmds(cmd):
            lbl = _match_tier3_shell_text(sub_cmd)
            if lbl:
                return lbl
        return ""
    return _match_tier3_shell_text(cmd)


def _check_tier3_gate(
    conn: Any,
    session_id: str,
    coords: tuple[str, str] | None,
    scope_id: str,
    entry_checks: list[dict[str, Any]],
    *,
    role_profile: str = "",
) -> dict[str, Any] | None:
    bus_m = _rs._bus_mod()
    for e in entry_checks:
        is_exec = bool(e.get("is_exec") or e.get("name") == "execute_code")
        if not (e.get("is_shell") or is_exec):
            continue
        cmd = str(e.get("cmd") or "")
        if not cmd and is_exec and isinstance(e.get("args_dict"), Mapping):
            cmd = str(e["args_dict"].get("code") or "")
        label = _match_tier3_label(cmd, is_exec_code=is_exec)
        if not label:
            continue
        wn = e["name"]
        a_hash = _args_sha256(e["args_dict"])
        if hasattr(bus_m, "approval_has_valid"):
            try:
                if bus_m.approval_has_valid(conn, scope_id, tool_name=wn, args_sha256=a_hash, consume=True):
                    _record_audit_event(
                        session_id, coords, event_type="tier3_approved_exec",
                        tool_name=wn, args_obj=e["args_dict"], decision="allow",
                        reason=f"Consumed approval for {label}", role=role_profile,
                    )
                    continue
            except Exception:
                pass
        is_overnight = False
        if hasattr(bus_m, "campaign_for_scope"):
            try:
                camp = bus_m.campaign_for_scope(conn, scope_id)
                if isinstance(camp, Mapping) and str(camp.get("mode") or "").lower() == "overnight" and str(camp.get("state") or "").lower() in ("active", "running"):
                    is_overnight = True
            except Exception:
                is_overnight = False
        args_json_s = json.dumps(e["args_dict"], sort_keys=True, default=str)[:4000]
        if is_overnight:
            policy = str(_rs.get_runtime_config().get("tier3_overnight_policy", "queue") or "queue").lower()
            if policy == "queue" and hasattr(bus_m, "pending_action_enqueue"):
                try:
                    bus_m.pending_action_enqueue(
                        conn,
                        scope_id,
                        actor_session=session_id,
                        tool_name=wn,
                        args_json=args_json_s,
                        args_sha256=a_hash,
                        tier=3,
                        reason=f"Tier-3 {label}",
                    )
                    conn.commit()
                except Exception:
                    pass
                return _block_pre_tool_call(
                    session_id,
                    coords,
                    wn,
                    f"[swarm] Tier-3 action '{label}' queued in Morning Approval Queue (sha256={a_hash[:12]}).",
                    role=role_profile,
                )
            return _block_pre_tool_call(
                session_id,
                coords,
                wn,
                f"[swarm] Tier-3 action '{label}' blocked under overnight policy (sha256={a_hash[:12]}).",
                role=role_profile,
            )
        if session_id:
            canon_sid = _rs._tip_alias_get(session_id) or session_id
            rec = {
                "scope_id": scope_id,
                "tool_name": wn,
                "args_sha256": a_hash,
                "label": label,
                "args_json": args_json_s,
                "ts": time.monotonic(),
            }
            with _PENDING_APPROVAL_LOCK:
                for k_sid in dict.fromkeys((session_id, canon_sid)):
                    _PENDING_INTERACTIVE_APPROVALS[k_sid] = rec
                    _PENDING_INTERACTIVE_APPROVALS.move_to_end(k_sid)
                while len(_PENDING_INTERACTIVE_APPROVALS) > _PENDING_APPROVAL_CAP:
                    _PENDING_INTERACTIVE_APPROVALS.popitem(last=False)
        _record_audit_event(
            session_id,
            coords,
            event_type="tier3_approve",
            tool_name=wn,
            args_obj=e["args_dict"],
            decision="approve",
            reason=f"Tier-3 {label}",
            role=role_profile,
        )
        return {
            "action": "approve",
            "message": f"[swarm] Tier-3 irreversible/external action '{label}' requires parameter-bound approval.",
            "rule_key": f"swarm:tier3:{a_hash[:16]}",
        }
    return None


def _oracle_protected_paths(scope: Mapping[str, Any] | None) -> list[str]:
    paths: list[str] = ["oracles/"]
    if not isinstance(scope, Mapping):
        return paths
    for field in ("oracle_manifest_json", "vision_anchor_json"):
        raw = scope.get(field)
        manifest: Any = {}
        if isinstance(raw, str) and raw.strip():
            try:
                manifest = json.loads(raw)
            except Exception:
                manifest = {}
        elif isinstance(raw, Mapping):
            manifest = raw
        if isinstance(manifest, Mapping):
            for key in ("protected_paths", "oracle_paths", "paths", "acceptance_tests", "protected_tests"):
                vals = manifest.get(key)
                if isinstance(vals, (list, tuple)):
                    for v in vals:
                        sv = str(v or "").strip()
                        if sv and sv not in paths:
                            paths.append(sv)
                elif isinstance(vals, str) and vals.strip() and vals.strip() not in paths:
                    paths.append(vals.strip())
    return paths


def _has_approved_oracle_amendment(conn: Any, scope_id: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM reviews WHERE scope_id=? AND state='converged' "
            "AND LOWER(COALESCE(artifact_ref,'')) LIKE '%oracle_amendment%' LIMIT 1",
            (scope_id,),
        ).fetchone()
        if row is not None:
            return True
    except Exception:
        pass
    try:
        row2 = conn.execute(
            "SELECT 1 FROM pending_external_actions WHERE scope_id=? "
            "AND LOWER(COALESCE(tool_name,''))='oracle_amendment' "
            "AND status IN ('approved','consumed') LIMIT 1",
            (scope_id,),
        ).fetchone()
        if row2 is not None:
            return True
    except Exception:
        pass
    try:
        row3 = conn.execute(
            "SELECT 1 FROM messages m JOIN scopes s ON s.scope_id=m.scope_id "
            "WHERE m.scope_id=? AND m.kind='steer' AND m.sender_session=s.owner_session "
            "AND LOWER(COALESCE(m.body,'')) LIKE '%oracle_amendment%' LIMIT 1",
            (scope_id,),
        ).fetchone()
        if row3 is not None:
            return True
    except Exception:
        try:
            row3b = conn.execute(
                "SELECT 1 FROM messages m JOIN scopes s ON s.scope_id=m.scope_id "
                "WHERE m.scope_id=? AND m.kind='steer' AND m.sender=s.owner_session "
                "AND LOWER(COALESCE(m.body,'')) LIKE '%oracle_amendment%' LIMIT 1",
                (scope_id,),
            ).fetchone()
            if row3b is not None:
                return True
        except Exception:
            pass
    return False


def _oracle_tamper_reason(
    conn: Any,
    scope: Mapping[str, Any] | None,
    scope_id: str,
    wn: str,
    args_dict: Mapping[str, Any],
    targets: list[str],
    *,
    is_mut_shell: bool,
    base_cwd: str = "",
    project_root: str = "",
    target_cwd: str = "",
) -> str | None:
    if not _rs.get_runtime_config().get("oracle_anti_tamper", True):
        return None
    prot = _oracle_protected_paths(scope)
    matched_targets = [
        t for t in targets
        if any(_ig._matches_allowed_target(t, pat, base_cwd, project_root, target_cwd=target_cwd) for pat in prot)
        or "oracles/" in t.replace("\\", "/").lower()
    ]
    if not matched_targets:
        return None
    if _has_approved_oracle_amendment(conn, scope_id):
        return None
    if wn == "delete_file" or is_mut_shell:
        return (
            f"[swarm] Oracle custody guard: mutating/deleting oracle-protected path {matched_targets[0]!r} "
            "is blocked without an approved `oracle_amendment` review."
        )
    if wn in ("edit_file", "patch", "str_replace", "multi_edit", "apply_patch"):
        old_s = str(args_dict.get("target") or args_dict.get("old_string") or args_dict.get("old_str") or "")
        new_s = str(args_dict.get("replacement") or args_dict.get("new_string") or args_dict.get("new_str") or args_dict.get("patch") or args_dict.get("diff") or "")
        if wn in ("patch", "apply_patch") and not old_s and new_s:
            removed_asserts = sum(1 for ln in new_s.splitlines() if ln.startswith("-") and not ln.startswith("---") and _ORACLE_ASSERT_RE.search(ln))
            added_asserts = sum(1 for ln in new_s.splitlines() if ln.startswith("+") and not ln.startswith("+++") and _ORACLE_ASSERT_RE.search(ln))
            added_skips = sum(1 for ln in new_s.splitlines() if ln.startswith("+") and not ln.startswith("+++") and _ORACLE_SKIP_RE.search(ln))
            if added_asserts < removed_asserts or added_skips > 0:
                return (
                    f"[swarm] Oracle custody guard: weakening assertions or adding skip markers in {matched_targets[0]!r} "
                    "is blocked without an approved `oracle_amendment` review."
                )
        else:
            old_c = len(_ORACLE_ASSERT_RE.findall(old_s))
            new_c = len(_ORACLE_ASSERT_RE.findall(new_s))
            if new_c < old_c or (_ORACLE_SKIP_RE.search(new_s) and not _ORACLE_SKIP_RE.search(old_s)):
                return (
                    f"[swarm] Oracle custody guard: weakening assertions or adding skip markers in {matched_targets[0]!r} "
                    "is blocked without an approved `oracle_amendment` review."
                )
    if wn in ("write_file", "create_file"):
        new_c_txt = str(args_dict.get("content") or "")
        if _ORACLE_SKIP_RE.search(new_c_txt):
            return (
                f"[swarm] Oracle custody guard: adding skip markers in {matched_targets[0]!r} "
                "is blocked without an approved `oracle_amendment` review."
            )
        t0 = Path(_ig._from_msys_drive_path(matched_targets[0]))
        if not t0.is_absolute() and (target_cwd or base_cwd or project_root):
            t0 = Path(_ig._from_msys_drive_path(target_cwd or base_cwd or project_root)) / t0
        try:
            if t0.is_file():
                prev_txt = t0.read_text(encoding="utf-8", errors="replace")
                if len(_ORACLE_ASSERT_RE.findall(new_c_txt)) < len(_ORACLE_ASSERT_RE.findall(prev_txt)):
                    return (
                        f"[swarm] Oracle custody guard: deleting assertions in {matched_targets[0]!r} "
                        "is blocked without an approved `oracle_amendment` review."
                    )
        except Exception:
            pass
    return None


def _block_pre_tool_call(
    session_id: str,
    coords: tuple[str, str] | None,
    tool_name: str,
    message: str,
    *,
    role: str = "",
    event_type: str = "",
    args_obj: Any = None,
) -> dict[str, str]:
    """Reset any 'running' activity to 'thinking' before returning a pre_tool_call block."""
    if session_id:
        eff_coords = coords or _rs._resolve_swarm_coords(session_id)
        if eff_coords is None:
            try:
                _c, _mc = _rs._open_hook_conn(session_id)
                if _c is not None:
                    try:
                        _sc = _rs._resolve_scope_for_session(_c, session_id, prefer_owned=False)
                        if _sc:
                            eff_coords = (_sc, _sc)
                    finally:
                        _rs._close_conn(_c, force_close=_mc)
            except Exception:
                pass
        if eff_coords is not None:
            _rs._set_live_activity(
                session_id,
                kind="thinking",
                label="Thinking…",
                tool=tool_name,
                root_swarm_id=eff_coords[0],
                scope_id=eff_coords[1],
            )
            # AUD7-01 / AUD7-02: pull real eff_args from TLS when caller didn't pass args_obj,
            # and classify non-security policy/budget blocks into distinct event types.
            eff_args_audit = args_obj if args_obj is not None else getattr(_ACTIVE_HOOK_TLS, "args", None)
            eff_ev = str(event_type or "").strip()
            if not eff_ev:
                low_msg = str(message or "").lower()
                if "budget" in low_msg and ("cap" in low_msg or "hit max_" in low_msg or "exhausted" in low_msg or "frozen" in low_msg):
                    eff_ev = "budget_freeze"
                elif "staged_in_outbox" in low_msg or "staged to the outbox" in low_msg or "outbox confirmation" in low_msg:
                    eff_ev = "outbox_staged"
                elif "scope is paused" in low_msg or "scope paused" in low_msg or "suspended" in low_msg:
                    eff_ev = "scope_paused"
                elif "baton scope is running" in low_msg:
                    eff_ev = "polling_lock"
                else:
                    eff_ev = "gate_block"
            _record_audit_event(
                session_id,
                eff_coords,
                event_type=eff_ev,
                tool_name=tool_name,
                args_obj=eff_args_audit,
                decision="block",
                reason=message,
                role=role,
            )
    return {"action": "block", "message": message}


def _on_pre_approval_request(*, session_key: str = "", session_id: str = "", command: str = "", description: str = "", **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id):
            coords = _rs._resolve_swarm_coords(sid)
            if not coords:
                continue
            canon = _rs._tip_alias_get(sid) or sid
            _rs._set_live_activity(canon, kind="approval", label="Awaiting approval…", detail=_rs._flat(description or command, 120), tool="approval", root_swarm_id=coords[0], scope_id=coords[1])
    except Exception as exc:
        logger.debug("pre_approval_request live activity skipped: %s", exc)


def _interpret_approval_choice(choice: Any) -> str:
    if isinstance(choice, bool):
        return "approved" if choice else "rejected"
    raw = str(choice or "").strip().lower()
    if not raw:
        return ""
    if raw in ("approve", "approved", "yes", "y", "allow", "allowed", "once", "always", "session", "ok", "confirm", "confirmed", "true", "1"):
        return "approved"
    if raw in ("deny", "denied", "reject", "rejected", "no", "n", "cancel", "cancelled", "canceled", "block", "blocked", "false", "0"):
        return "rejected"
    if any(tok in raw for tok in ("approve", "allow", "once", "always", "session", "yes")):
        return "approved"
    if any(tok in raw for tok in ("deny", "reject", "cancel", "block", "no")):
        return "rejected"
    return ""


def _on_post_approval_response(*, session_key: str = "", session_id: str = "", choice: Any = None, **_: Any) -> None:
    try:
        dec_status = _interpret_approval_choice(choice)
        recorded_keys: set[tuple[str, str]] = set()
        for sid in _rs._sessions_for_key_or_id(session_key, session_id):
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            if coords or canon in _rs.LIVE_ACTIVITY or sid in _rs.LIVE_ACTIVITY:
                _rs._clear_live_activity(canon, sid, reason=f"approval:{choice or 'done'}")
            pending_rec: dict[str, Any] | None = None
            with _PENDING_APPROVAL_LOCK:
                for k_sid in dict.fromkeys((sid, canon)):
                    hit = _PENDING_INTERACTIVE_APPROVALS.pop(k_sid, None)
                    if hit is not None and pending_rec is None:
                        pending_rec = hit
            if pending_rec is not None and dec_status:
                sc_id = str(pending_rec.get("scope_id") or (coords[1] if coords else "") or "").strip()
                a_hash = str(pending_rec.get("args_sha256") or "").strip()
                dedup_key = (sc_id, a_hash)
                if sc_id and dedup_key not in recorded_keys:
                    recorded_keys.add(dedup_key)
                    bus_m = _rs._bus_mod()
                    rec_fn = getattr(bus_m, "pending_action_record_decision", None)
                    if callable(rec_fn):
                        try:
                            conn, mc = _rs._open_hook_conn(canon or sid, scope_id=sc_id)
                            if conn is not None:
                                try:
                                    rec_fn(
                                        conn,
                                        sc_id,
                                        actor_session=canon or sid,
                                        tool_name=str(pending_rec.get("tool_name") or ""),
                                        args_sha256=a_hash,
                                        status=dec_status,
                                        reason=f"Interactive Tier-3 {pending_rec.get('label') or 'action'} ({choice})",
                                        args_json=str(pending_rec.get("args_json") or ""),
                                    )
                                finally:
                                    _rs._close_conn(conn, force_close=mc)
                        except Exception as exc:
                            logger.debug("post_approval_response persist skipped: %s", exc)
    except Exception as exc:
        logger.debug("post_approval_response live activity clear skipped: %s", exc)
