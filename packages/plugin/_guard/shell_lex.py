"""Cross-OS shell lexer, quote/heredoc/pipe analyzer, and terminal mutation classifier."""

from __future__ import annotations

import base64
import os
import shlex
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._compat import import_plugin_module as _import_plugin_module

_rs = _import_plugin_module(__package__, "runtime_state")


def _py_ast() -> Any:
    from . import python_ast as _pa
    return _pa
from .paths import _NULL_REDIR_RE, _SCRATCH_VAR_NAMES, _from_msys_drive_path
from .js_scan import (
    _JS_DYN_MUT_RE, _JS_MUTATION_INDICATORS, _JS_WRITE_TARGET_RE, _normalize_js_code_for_scan,
)


_SHELL_TOOLS = _rs._SHELL_TOOLS

# Command-position anchors for cmd.exe built-ins and their PowerShell aliases. They are matched
# against the quote-blanked skeleton, so a verb that only occurs as an argument is never classified:
# `grep -rn move src`, `git log --grep copy` and `echo "rd /s /q x"` stay read-only, while
# `rd /s /q x`, `move a b`, `sc a -v 1`, `C:/Windows/System32/attrib.exe +r x` and `cmd /c del y`
# are classified mutating. Only the leading command word of a segment (after control operators and
# the common launcher wrappers) counts as a verb.
_CMD_SEG_START = r"(?:^|[;&|(){}\r\n])"
_CMD_WRAPPER_PREFIX = (
    r"(?:(?:sudo|doas|command|builtin|nohup|exec|env|time|nice|xargs|start|call|then|do|else)\b"
    r"(?:\s+[A-Za-z_][A-Za-z0-9_]*=\S*)*\s+"
    r"|(?:cmd(?:\.exe)?|powershell(?:\.exe)?|pwsh(?:\.exe)?|bash|sh|zsh|dash|fish)\s+(?:[-/][A-Za-z][\w-]*\s+)*"
    r")*"
)
_CMD_PATH_PREFIX = r"(?:[A-Za-z]:)?(?:[^\s;&|()<>]*[\\/])?"
_CMD_VERB_SUFFIX = r"(?:\.(?:exe|com|bat|cmd))?(?![\w.-])(?=\s|$|[;&|)])"
_WIN_CMD_MUTATING_VERB_RE = re.compile(
    _CMD_SEG_START
    + r"\s*"
    + _CMD_WRAPPER_PREFIX
    + _CMD_PATH_PREFIX
    + r"(?:rd|ren|rename|move|copy|md|mkdir|rmdir|del|erase|rm|mv|cp|ri|mi|ci|ni|mklink|xcopy|robocopy|icacls|takeown)"
    + _CMD_VERB_SUFFIX,
    re.IGNORECASE,
)
# `attrib` alone only lists attributes; only an attribute-change flag (+/-rsh...) mutates.
_WIN_ATTRIB_MUTATION_RE = re.compile(
    _CMD_SEG_START
    + r"\s*"
    + _CMD_WRAPPER_PREFIX
    + _CMD_PATH_PREFIX
    + r"attrib(?:\.exe)?(?![\w.-])[^\r\n;&|]*?[+-][A-Za-z]",
    re.IGNORECASE,
)
# `sc` is Set-Content in PowerShell and the service controller in cmd: read-only queries stay
# read-only, everything else (create/config/start/stop/delete) mutates system state.
_SC_READONLY_SUBCOMMANDS = (
    r"(?:query|qc|qdescription|qfix|enumdepend|getdisplayname|getkeyname|describe|sdshow|showsid|interrogate)"
)
_WIN_SC_MUTATION_RE = re.compile(
    _CMD_SEG_START
    + r"\s*"
    + _CMD_WRAPPER_PREFIX
    + _CMD_PATH_PREFIX
    + r"sc(?:\.exe)?(?![\w.-])\s+(?!"
    + _SC_READONLY_SUBCOMMANDS
    + r"(?![\w.-]))\S",
    re.IGNORECASE,
)
# Inline interpreter dispatch (`bash -c '…'`, `cmd /c "…"`, `powershell -Command "…"`): the payload
# is blanked out of the skeleton, so it is recursively classified on its own.
_INLINE_SHELL_DISPATCH_RE = re.compile(
    r"(?:^|[;&|()])\s*"
    r"(?:cmd(?:\.exe)?\s+/[ck]|(?:powershell|pwsh)(?:\.exe)?\s+(?:[-/][A-Za-z][\w-]*\s+)*-(?:c|command|e|ec|encodedcommand)\b"
    r"|(?:bash|sh|zsh|dash|fish)\s+(?:[-/][A-Za-z][\w-]*\s+)*-[ce]\b)",
    re.IGNORECASE,
)
# Verbs whose non-flag operands name the paths they act on (used to extract absolute and relative
# targets). The long-form PowerShell cmdlets are listed next to their aliases so `Remove-Item` and
# `ri` resolve the same operands; `_WIN_ONLY_PATH_VERBS` below only governs how `/x` is read.
_PATH_OPERAND_VERBS = frozenset(
    {
        "rm", "del", "erase", "rmdir", "rd", "mkdir", "md", "mv", "move", "cp", "copy", "ren",
        "rename", "touch", "truncate", "chmod", "chown", "attrib", "icacls", "takeown", "mklink",
        "xcopy", "robocopy", "tee", "ri", "mi", "ci", "ni", "sc",
        "remove-item", "set-content", "add-content", "clear-content", "out-file", "move-item",
        "copy-item", "new-item", "rename-item",
    }
)
# In-place text editors: the script/program token is not a path, so only the trailing operands count.
_SCRIPT_INPLACE_VERBS = frozenset({"sed", "perl", "awk", "gawk", "mawk", "nawk"})
# Verbs that only exist as cmd.exe/PowerShell built-ins: their `/x` tokens are flags, not POSIX paths.
_WIN_ONLY_PATH_VERBS = frozenset(
    {
        "del", "erase", "rmdir", "rd", "md", "move", "copy", "ren", "rename", "attrib", "icacls",
        "takeown", "mklink", "xcopy", "robocopy", "ri", "mi", "ci", "ni", "sc",
    }
)
_MUTATING_SHELL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\s;|&(])sed\s+-i(?:\b|\s|$)", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])(?:rm|del|erase|rmdir|mkdir|mv|cp|tee|touch|chmod|chown|truncate|dd)\b(?:\s|$)", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])git\s+(?:apply|checkout|reset|clean|restore|merge|rebase|cherry-pick|commit|rm|mv)\b", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])(?:perl|ruby|awk)\s+-i\b", re.IGNORECASE),
    re.compile(
        r"\b(?:Set-Content|Out-File|Remove-Item|Move-Item|Copy-Item|New-Item|Rename-Item|Add-Content|Clear-Content)\b",
        re.IGNORECASE,
    ),
    _WIN_CMD_MUTATING_VERB_RE,
    _WIN_ATTRIB_MUTATION_RE,
    _WIN_SC_MUTATION_RE,
)
_PS_ENCODED_CMD_RE = re.compile(
    r"(?:^|[\s;|&(/\\])(?:powershell|pwsh)(?:\.exe)?\s+(?:[^\r\n]*?\s)?-(?:ec|e|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)\s+(['\"]?)([A-Za-z0-9+/=]{8,})\1",
    re.IGNORECASE,
)
_PYTHON_INLINE_RE = re.compile(
    r"(?:^|[\s;|&(/\\])(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?\s+(?:-\S+\s+)*(?:-c|-(?=\s|$))",
    re.IGNORECASE,
)
_NODE_INLINE_RE = re.compile(
    r"(?:^|[\s;|&(])node(?:\.exe)?\s+(?:-\S+\s+)*(?:-e|--eval|-p|--print|-(?=\s|$))",
    re.IGNORECASE,
)
_HEREDOC_START_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]{0,63})\1")
_PYTHON_MUTATION_INDICATORS: tuple[str, ...] = (
    "write_text",
    "write_bytes",
    ".write(",
    ".unlink",
    ".rmtree",
    "os.remove",
    "os.rename",
    "os.replace",
    "os.open",
    "shutil.",
    "subprocess",
    "os.system",
    "truncate",
    "chmod",
    "mkdir",
    "makedirs",
    "rmdir",
)
_PY_WRITE_OPEN_RE = re.compile(
    r"\bopen\s*\([^)]*(?:,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]|mode\s*=\s*['\"][^'\"]*[wax+])",
    re.IGNORECASE,
)
_FD_DUP_HEAD_RE = re.compile(
    r"(?:[0-9*]+)?>>?(?:&\d+|\s*(?:/dev/null|\$null|nul)(?=$|[\s;|&)]))",
    re.IGNORECASE,
)
_SHELL_ASSIGN_RE = re.compile(
    r"(?:^|[;\n|&({]\s*)(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s;|&)>\r\n]+)"
)
_SHELL_VAR_REF_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_SHELL_CD_RE = re.compile(r"(?:^|[;\n|&({]\s*)cd\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;|&)\r\n]+))(?=\s*(?:&&|;|\n|$))")
_SHELL_TOKEN_SPLIT_RE = re.compile(r"""'([^']*)'|"([^"]*)"|(\S+)""")
_SHELL_VAR_ASSIGN_RE = re.compile(
    r"(?:^|[\s;|&(])(?:set\s+)?(?:(\$env:|\$)?([A-Za-z_][A-Za-z0-9_]{0,31}))\s*=\s*(['\"]?)([^'\"&\r\n;|]+?)\3(?=$|[\s;&|)])",
    re.IGNORECASE,
)
_SCRATCH_PKG_INSTALL_RE = re.compile(
    r"(?:^|\s)(?:pip\d*\s+install|uv\s+pip\s+install|npm\s+(?:install|i|ci|publish)|yarn\s+add|pnpm\s+add)\b",
    re.IGNORECASE,
)
_FIND_MUTATING_FLAGS = frozenset(
    {"-fprint", "-fprint0", "-fprintf", "-fls", "-ok", "-okdir", "-exec", "-execdir", "-delete"}
)
_SED_WRITE_SCRIPT_RE = re.compile(r"(?:^|[;\n])\s*(?:\d+|\$|/[^/\n]*/)?\s*[wW]\s+\S")
_MULTI_BSLASH_RE = re.compile(r"\\+")
_WIN_PATH_UNQUOTED_RE = re.compile(
    r"(?:[A-Za-z]:\\|\.\\|\.\.\\|\\\\|[^=\s]+=(?:[A-Za-z]:\\|\.\\|\.\.\\|\\\\))"
)
_PY_INTERP_VERB_RE = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|py)$", re.IGNORECASE)
_PY_VAL_FLAGS = frozenset({"-w", "-x", "--check-hash-based-pycs"})
_NODE_VAL_FLAGS = frozenset({"-r", "--require", "--import", "--loader", "--conditions", "-c", "--env-file", "--title"})
_UNSAFE_PRINTF_ESC_RE = re.compile(r"(?:%|\\(?:x[0-9a-fA-F]|u[0-9a-fA-F]|U[0-9a-fA-F]|[0-7]))")
_HERESTRING_RE = re.compile(r"<<<\s*('[^']*'|\"(?:\\.|[^\"\\])*\"|\S+)")
_INPUT_FILE_REDIR_RE = re.compile(r"(?<![<0-9])<\s*(?![<&])(?:'[^']*'|\"(?:\\.|[^\"\\])*\"|\S+)")


def _tokenize_shell_segment(seg: str, *, windows_paths: bool | None = None) -> list[str] | None:
    """Tokenize one shell segment cross-OS; returns None on unbalanced quotes (fail-closed)."""
    text = str(seg or "")
    n = len(text)
    if not text.strip():
        return []
    win_default = (os.name == "nt") if windows_paths is None else bool(windows_paths)
    toks: list[str] = []
    cur: list[str] = []
    has_tok = False
    quote: str | None = None
    tok_win_bs = win_default
    i = 0
    while i < n:
        ch = text[i]
        if quote is not None:
            if quote == "'":
                if ch == "'":
                    quote = None
                else:
                    cur.append(ch)
                i += 1
                continue
            if ch == "\\" and i + 1 < n and text[i + 1] in ('"', "\\"):
                cur.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
                i += 1
                continue
            cur.append(ch)
            i += 1
            continue

        if ch in (" ", "\t", "\r", "\n"):
            if has_tok:
                toks.append("".join(cur))
                cur = []
                has_tok = False
            tok_win_bs = win_default
            i += 1
            continue

        if not has_tok:
            has_tok = True
            if not win_default:
                tok_win_bs = bool(_WIN_PATH_UNQUOTED_RE.match(text, i))

        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue

        if ch == "\\":
            if tok_win_bs:
                cur.append(ch)
                i += 1
                continue
            if i + 1 >= n:
                return None
            cur.append(text[i + 1])
            i += 2
            continue

        cur.append(ch)
        i += 1

    if quote is not None:
        return None
    if has_tok:
        toks.append("".join(cur))
    return toks


def _terminal_command(args: Any) -> str:
    payload = _rs._args_dict(args)
    cmd = payload.get("command") or payload.get("cmd") or payload.get("code") or ""
    if isinstance(cmd, str):
        return cmd.strip()
    if isinstance(args, str):
        return args.strip()
    return ""


def _read_shell_word(s: str, pos: int) -> tuple[str, int]:
    n = len(s)
    if pos >= n:
        return "", pos
    ch = s[pos]
    if ch in ("'", '"'):
        q = ch
        i = pos + 1
        buf: list[str] = []
        while i < n:
            c = s[i]
            if q == '"' and c == "\\" and i + 1 < n and s[i + 1] in ('"', "\\"):
                buf.append(s[i + 1])
                i += 2
                continue
            if c == q:
                return "".join(buf), i + 1
            buf.append(c)
            i += 1
        return "".join(buf), n
    i = pos
    while i < n and s[i] not in (" ", "\t", "\r", "\n", ";", "|", "&", ">", ")"):
        i += 1
    return s[pos:i], i


def _analyze_shell(cmd: str) -> dict[str, Any]:
    s = str(cmd or "")
    n = len(s)
    skel: list[str] = []
    targets: list[str] = []
    quoted_literals: list[str] = []
    heredoc_bodies: list[str] = []
    pending_heredocs: list[str] = []
    has_redirect = False
    i = 0

    while i < n:
        ch = s[i]
        if ch == "\n" and pending_heredocs:
            skel.append(ch)
            i += 1
            while pending_heredocs and i < n:
                delim = pending_heredocs.pop(0)
                body_lines: list[str] = []
                while i < n:
                    nl = s.find("\n", i)
                    line = s[i:] if nl == -1 else s[i:nl]
                    i = n if nl == -1 else nl + 1
                    if line.strip() == delim:
                        break
                    body_lines.append(line)
                if body_lines:
                    heredoc_bodies.append("\n".join(body_lines))
            continue

        if ch in ("'", '"'):
            val, end = _read_shell_word(s, i)
            quoted_literals.append(val)
            skel.append(" ")
            i = end
            continue

        if s[i : i + 2] == "<<" and not s[i : i + 3] == "<<<":
            m_hd = _HEREDOC_START_RE.match(s, i)
            if m_hd:
                pending_heredocs.append(m_hd.group(2))
                skel.append(s[i : m_hd.end()])
                i = m_hd.end()
                continue

        if s[i : i + 2] in (">=", "<=", "->", "=>"):
            skel.append("  ")
            i += 2
            continue

        m_fd = _FD_DUP_HEAD_RE.match(s, i)
        if m_fd:
            skel.append(" ")
            i = m_fd.end()
            continue

        if ch == ">":
            j = i + 2 if s[i : i + 2] == ">>" else i + 1
            while j < n and s[j] in (" ", "\t"):
                j += 1
            raw_tok, end_tok = _read_shell_word(s, j)
            skel.append(s[i:end_tok])
            clean_tok = raw_tok.strip()
            if not _NULL_REDIR_RE.match(clean_tok):
                has_redirect = True
                if clean_tok:
                    targets.append(clean_tok)
            i = end_tok
            continue

        skel.append(ch)
        i += 1

    return {
        "skeleton": "".join(skel),
        "targets": list(dict.fromkeys(targets)),
        "quoted_literals": quoted_literals,
        "heredoc_bodies": heredoc_bodies,
        "has_redirect": has_redirect,
    }


def _scrub_shell_for_redirects(cmd: str) -> str:
    return _analyze_shell(cmd)["skeleton"]


def _decode_ps_encoded_commands(cmd: str) -> list[str]:
    out: list[str] = []
    if not cmd or ("powershell" not in cmd.lower() and "pwsh" not in cmd.lower()):
        return out
    import base64

    for m in _PS_ENCODED_CMD_RE.finditer(cmd):
        b64_tok = str(m.group(2) or "").strip()
        if not b64_tok:
            continue
        pad = (-len(b64_tok)) % 4
        if pad:
            b64_tok += "=" * pad
        try:
            raw_bytes = base64.b64decode(b64_tok, validate=False)
        except Exception:
            continue
        if not raw_bytes:
            continue
        decoded = ""
        if b"\x00" in raw_bytes or (len(raw_bytes) % 2 == 0):
            try:
                decoded = raw_bytes.decode("utf-16-le", errors="ignore").strip("\x00\r\n ")
            except Exception:
                decoded = ""
        if not decoded or any(ord(ch) < 9 for ch in decoded[:32]):
            try:
                decoded = raw_bytes.decode("utf-8", errors="ignore").strip("\x00\r\n ")
            except Exception:
                decoded = ""
        if decoded:
            out.append(decoded[:16384])
    return out


def _expand_shell_inline_vars(text: str) -> str:
    s = str(text or "")
    if not s or ("=" not in s and "%" not in s and "$" not in s):
        return s
    vars_map: dict[str, str] = {}
    for m in _SHELL_VAR_ASSIGN_RE.finditer(s):
        vname = str(m.group(2) or "").strip()
        vval = str(m.group(4) or "").strip()
        if vname and vname.upper() not in ("HERMES_HOME", "LOCALAPPDATA", "HOME", "USERPROFILE", "PATH"):
            vars_map[vname.upper()] = vval
    if not vars_map:
        return s
    for _ in range(3):
        prev = s
        s = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", lambda m: vars_map.get(m.group(1).upper(), m.group(0)), s)
        s = re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", lambda m: vars_map.get(m.group(1).upper(), m.group(0)), s)
        if s == prev:
            break
    return s


def _shell_candidate_texts(cmd: str) -> list[str]:
    if not cmd:
        return []
    cands = [cmd]
    exp = _expand_shell_inline_vars(cmd)
    if exp != cmd:
        cands.append(exp)
    for ps_cmd in _decode_ps_encoded_commands(cmd):
        cands.append(ps_cmd)
        ps_exp = _expand_shell_inline_vars(ps_cmd)
        if ps_exp != ps_cmd:
            cands.append(ps_exp)
    return [c for c in cands if c]


def _has_mutating_measurement_flag(cmd: str) -> bool:
    """Detect mutating flags/scripts inside normally read-only tools (sed 1w, awk system, find -fprint, sort -o, git --output)."""
    text = str(cmd or "").strip()
    if not text:
        return False
    for seg in (_split_shell_segments_outside_quotes(text) or ()):
        seg_clean = _FD_DUP_HEAD_RE.sub(" ", seg).strip()
        toks = _tokenize_shell_segment(seg_clean)
        if not toks:
            continue
        idx = 0
        while idx < len(toks) and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
            or toks[idx].lower() in ("env", "command", "builtin")
        ):
            idx += 1
        if idx >= len(toks):
            continue
        verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
        verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
        args_tail = toks[idx + 1 :]
        args_low = [a.lower() for a in args_tail]
        if verb == "sed":
            script_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-f", "--file", "-i", "--in-place") or al.startswith(("-i", "--in-place=", "--file=")):
                    return True
                if al.startswith("-") and not al.startswith("--") and "i" in al[1:]:
                    return True
                if al in ("-e", "--expression"):
                    if j + 1 < len(args_tail):
                        script_parts.append(args_tail[j + 1])
                        skip_next = True
                    continue
                if not al.startswith("-"):
                    script_parts.append(a)
                    break
            if any(_SED_WRITE_SCRIPT_RE.search(sp) for sp in script_parts):
                return True
        elif verb in ("awk", "gawk", "mawk", "nawk"):
            prog_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-i", "--inplace", "-f", "--file") or al.startswith(("--inplace=", "--file=")):
                    return True
                if al in ("-v", "-F", "--field-separator"):
                    skip_next = True
                    continue
                if not al.startswith("-"):
                    prog_parts.append(a)
                    break
            prog_blob = "\n".join(prog_parts)
            if re.search(r"\bsystem\s*\(|\bgetline\b|\|\&|(?:>>|>(?!\s*&))", prog_blob, re.IGNORECASE):
                return True
        elif verb == "find":
            if any(al in _FIND_MUTATING_FLAGS or any(al.startswith(fl + "=") for fl in _FIND_MUTATING_FLAGS) for al in args_low):
                return True
        elif verb == "sort":
            if any(al in ("-o", "--output") or al.startswith(("-o", "--output=")) for al in args_low):
                return True
        elif verb in ("rg", "grep", "egrep", "fgrep"):
            if any(al == "--pre" or al.startswith("--pre=") for al in args_low):
                return True
        elif verb == "jq":
            if any(al in ("-i", "--in-place") for al in args_low):
                return True
        elif verb == "git":
            if any(al in ("-o", "--output", "--ext-diff", "--exec") or al.startswith(("--output=", "--exec=")) for al in args_low):
                return True
    return False


def _has_expandable_dollar(seg: str) -> bool:
    quote: str | None = None
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if quote is not None:
            if quote == "'":
                if ch == "'":
                    quote = None
                i += 1
                continue
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = None
                i += 1
                continue
            if ch == "$":
                return True
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < n and os.name != "nt":
            i += 2
            continue
        if ch == "$":
            return True
        i += 1
    return False


def _strip_heredoc_bodies(cmd: str) -> str:
    s = str(cmd or "")
    if "<<" not in s:
        return s
    out: list[str] = []
    pending: list[str] = []
    quote: str | None = None
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if quote is not None:
            out.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\n" and pending:
            out.append(ch)
            i += 1
            while pending and i < n:
                delim = pending.pop(0)
                while i < n:
                    nl = s.find("\n", i)
                    line = s[i:] if nl == -1 else s[i:nl]
                    i = n if nl == -1 else nl + 1
                    if line.strip() == delim:
                        break
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if s[i : i + 2] == "<<" and s[i : i + 3] != "<<<":
            m_hd = _HEREDOC_START_RE.match(s, i)
            if m_hd:
                pending.append(m_hd.group(2))
                out.append(s[i : m_hd.end()])
                i = m_hd.end()
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_shell_ops_outside_quotes(cmd: str) -> list[tuple[str, str]] | None:
    segs: list[tuple[str, str]] = []
    cur: list[str] = []
    prev_op = ""
    quote: str | None = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote is not None:
            cur.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                cur.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n and os.name != "nt":
            cur.append(ch)
            cur.append(cmd[i + 1])
            i += 2
            continue
        if cmd[i : i + 2] in ("&&", "||"):
            seg_s = "".join(cur).strip()
            if seg_s:
                segs.append((prev_op, seg_s))
            cur = []
            prev_op = cmd[i : i + 2]
            i += 2
            continue
        if ch in ("|", ";", "\n"):
            seg_s = "".join(cur).strip()
            if seg_s:
                segs.append((prev_op, seg_s))
            cur = []
            prev_op = ch
            i += 1
            continue
        cur.append(ch)
        i += 1
    if quote is not None:
        return None
    tail = "".join(cur).strip()
    if tail:
        segs.append((prev_op, tail))
    return segs


def _stdin_interp_info(seg: str) -> tuple[str, bool, bool, str | None]:
    seg_clean = _FD_DUP_HEAD_RE.sub(" ", seg).strip()
    herestring_raw: str | None = None
    m_hs = _HERESTRING_RE.search(seg_clean)
    if m_hs:
        herestring_raw = m_hs.group(1)
        seg_clean = _HERESTRING_RE.sub(" ", seg_clean)
    has_hd = bool(_HEREDOC_START_RE.search(seg_clean))
    if has_hd:
        seg_clean = _HEREDOC_START_RE.sub(" ", seg_clean)
    has_in_redir = bool(_INPUT_FILE_REDIR_RE.search(seg_clean))
    if has_in_redir:
        seg_clean = _INPUT_FILE_REDIR_RE.sub(" ", seg_clean)

    toks = _tokenize_shell_segment(seg_clean)
    if toks is None:
        if re.search(r"\b(?:python(?:\d+(?:\.\d+)*)?|py|node)\b", seg, re.IGNORECASE):
            return "unknown", has_hd, has_in_redir, herestring_raw
        return "", has_hd, has_in_redir, herestring_raw
    idx = 0
    while idx < len(toks) and (
        re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
        or toks[idx].lower() in ("env", "command", "builtin", "nohup", "exec")
    ):
        idx += 1
    if idx >= len(toks):
        return "", has_hd, has_in_redir, herestring_raw
    verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
    args_tail = toks[idx + 1 :]

    if _PY_INTERP_VERB_RE.match(verb):
        skip_next = False
        for a in args_tail:
            if skip_next:
                skip_next = False
                continue
            al = a.lower()
            if al in ("-c", "-m", "-v", "--version", "-h", "--help") or al.startswith(("-c", "-m")):
                return "", has_hd, has_in_redir, herestring_raw
            if a == "-":
                return "python", has_hd, has_in_redir, herestring_raw
            if al in _PY_VAL_FLAGS:
                skip_next = True
                continue
            if a.startswith("-"):
                continue
            return "", has_hd, has_in_redir, herestring_raw
        return "python", has_hd, has_in_redir, herestring_raw

    if verb == "node":
        skip_next = False
        for a in args_tail:
            if skip_next:
                skip_next = False
                continue
            al = a.lower()
            if al in ("-e", "--eval", "-p", "--print", "-v", "--version", "-h", "--help") or al.startswith(("--eval=", "--print=")):
                return "", has_hd, has_in_redir, herestring_raw
            if a == "-":
                return "node", has_hd, has_in_redir, herestring_raw
            if al in _NODE_VAL_FLAGS:
                skip_next = True
                continue
            if a.startswith("-"):
                continue
            return "", has_hd, has_in_redir, herestring_raw
        return "node", has_hd, has_in_redir, herestring_raw

    return "", has_hd, has_in_redir, herestring_raw


def _extract_literal_pipe_producer(prev_seg: str) -> str | None:
    if not prev_seg or "$(" in prev_seg or "`" in prev_seg or _has_expandable_dollar(prev_seg):
        return None
    toks = _tokenize_shell_segment(prev_seg)
    if not toks:
        return None
    idx = 0
    while idx < len(toks) and (
        re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
        or toks[idx].lower() in ("env", "command", "builtin")
    ):
        idx += 1
    if idx >= len(toks):
        return None
    verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
    verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
    tail = toks[idx + 1 :]
    if verb == "echo":
        interp_escapes = False
        j = 0
        while j < len(tail) and tail[j] in ("-n", "-e", "-E", "-ne", "-en"):
            if "e" in tail[j]:
                interp_escapes = True
            j += 1
        body = " ".join(tail[j:])
        if not body.strip():
            return None
        if interp_escapes:
            if _UNSAFE_PRINTF_ESC_RE.search(body):
                return None
            body = body.replace("\\n", "\n").replace("\\t", "\t")
        return body
    if verb == "printf":
        if len(tail) != 1 or _UNSAFE_PRINTF_ESC_RE.search(tail[0]):
            return None
        body = tail[0].replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")
        return body if body.strip() else None
    return None


def _is_code_body_proven_readonly(kind: str, body: str) -> bool:
    src = str(body or "").strip()
    if not src:
        return False
    if kind == "python":
        if _PY_WRITE_OPEN_RE.search(src):
            return False
        low = src.lower()
        if any(ind in low for ind in _PYTHON_MUTATION_INDICATORS):
            return False
        sub_mut, _, sub_unres = _py_ast()._inspect_execute_code_detail(src)
        return not sub_mut and not sub_unres
    if kind == "node":
        norm_js = _normalize_js_code_for_scan(src)
        low = norm_js.lower()
        if any(ind in low for ind in _JS_MUTATION_INDICATORS):
            return False
        if _JS_WRITE_TARGET_RE.search(norm_js):
            return False
        if _JS_DYN_MUT_RE.search(norm_js):
            return False
        return True
    return False


def _is_piped_or_heredoc_interp_mutating(cmd: str, analyzed: Mapping[str, Any]) -> bool:
    """Treat piped-stdin, heredoc, herestring, or '<' into python/node as mutating unless proven read-only."""
    stripped = _strip_heredoc_bodies(cmd)
    ops_segs = _split_shell_ops_outside_quotes(stripped)
    if ops_segs is None:
        return bool(re.search(r"\b(?:python(?:\d+(?:\.\d+)*)?|py|node)\b", cmd, re.IGNORECASE))
    hd_bodies = list(analyzed.get("heredoc_bodies") or ())
    hd_idx = 0
    for pos, (prev_op, seg) in enumerate(ops_segs):
        kind, has_hd, has_in_redir, herestring_raw = _stdin_interp_info(seg)
        if not kind:
            if has_hd:
                hd_idx += 1
            continue
        if kind == "unknown" or has_in_redir:
            return True
        if has_hd:
            body = hd_bodies[hd_idx] if hd_idx < len(hd_bodies) else ""
            hd_idx += 1
            if not _is_code_body_proven_readonly(kind, body):
                return True
        if herestring_raw is not None:
            if "$(" in herestring_raw or "`" in herestring_raw or _has_expandable_dollar(herestring_raw):
                return True
            hs_toks = _tokenize_shell_segment(herestring_raw)
            if not hs_toks or not _is_code_body_proven_readonly(kind, " ".join(hs_toks)):
                return True
        if prev_op == "|":
            prev_seg = ops_segs[pos - 1][1] if pos > 0 else ""
            piped_body = _extract_literal_pipe_producer(prev_seg)
            if piped_body is None or not _is_code_body_proven_readonly(kind, piped_body):
                return True
    return False


def _is_mutating_terminal_text(cmd: str, *, _depth: int = 0) -> bool:
    if not cmd:
        return False
    analyzed = _analyze_shell(cmd)
    if analyzed["has_redirect"]:
        return True
    skel = analyzed["skeleton"]
    if _SCRATCH_PKG_INSTALL_RE.search(cmd) or _SCRATCH_PKG_INSTALL_RE.search(skel):
        return True
    if any(pat.search(skel) for pat in _MUTATING_SHELL_PATTERNS):
        return True
    inline_chunks = [*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]]
    if _depth < 3 and inline_chunks and _INLINE_SHELL_DISPATCH_RE.search(skel):
        # `bash -c '…'` / `cmd /c "…"` / `powershell -Command "…"` hide the payload in quotes.
        if any(_is_mutating_terminal_text(chunk, _depth=_depth + 1) for chunk in inline_chunks if str(chunk or "").strip()):
            return True
    if _has_mutating_measurement_flag(cmd):
        return True
    if _is_piped_or_heredoc_interp_mutating(cmd, analyzed):
        return True
    inline_blob = "\n".join([*inline_chunks, skel])
    if _PYTHON_INLINE_RE.search(skel):
        if _PY_WRITE_OPEN_RE.search(inline_blob):
            return True
        low = inline_blob.lower()
        if any(ind in low for ind in _PYTHON_MUTATION_INDICATORS):
            return True
        for chunk in inline_chunks:
            sub_mut, _ = _py_ast()._inspect_execute_code(chunk)
            if sub_mut:
                return True
    if _NODE_INLINE_RE.search(skel):
        norm_js = _normalize_js_code_for_scan(inline_blob)
        low = norm_js.lower()
        if any(ind in low for ind in _JS_MUTATION_INDICATORS) or _JS_WRITE_TARGET_RE.search(norm_js):
            return True
    return False


def _shell_has_compound_mutation(args: Any) -> bool:
    cmd = _terminal_command(args)
    if not cmd:
        return False
    for cand in _shell_candidate_texts(cmd):
        skel = _analyze_shell(cand)["skeleton"]
        if any(pat.search(skel) for pat in _MUTATING_SHELL_PATTERNS):
            return True
        if _PYTHON_INLINE_RE.search(skel) or _NODE_INLINE_RE.search(skel):
            return True
    return False


def _is_mutating_terminal(args: Any) -> bool:
    cmd = _terminal_command(args)
    if not cmd:
        return False
    return any(_is_mutating_terminal_text(c) for c in _shell_candidate_texts(cmd))


def _extract_shell_vars(cmd: str) -> dict[str, str]:
    vars_map: dict[str, str] = {}
    for m in _SHELL_ASSIGN_RE.finditer(str(cmd or "")):
        k = m.group(1)
        raw_v = m.group(2)
        if len(raw_v) >= 2 and raw_v[0] == raw_v[-1] and raw_v[0] in ("'", '"'):
            val = raw_v[1:-1]
            is_single = raw_v[0] == "'"
        else:
            val = raw_v
            is_single = False
        if not is_single and "$" in val:
            val = _SHELL_VAR_REF_RE.sub(
                lambda vm: vars_map.get(vm.group(1) or vm.group(2), vm.group(0)),
                val,
            )
        vars_map[k] = val
    return vars_map


def _expand_shell_target(tok: str, var_map: Mapping[str, str], *, scratch_dir: str = "") -> str:
    val = str(tok or "").strip()
    if not val:
        return val
    if "$" in val:
        sc = _from_msys_drive_path(str(scratch_dir or "").strip()).rstrip("/\\")

        def _sub(m: re.Match[str]) -> str:
            vname = m.group(1) or m.group(2) or ""
            if vname in var_map:
                return var_map[vname]
            if sc and vname in _SCRATCH_VAR_NAMES:
                return sc
            return m.group(0)

        val = _SHELL_VAR_REF_RE.sub(_sub, val)
    return _from_msys_drive_path(val)


def _extract_shell_cd(cmd: str, *, base_cwd: str = "", project_root: str = "", scratch_dir: str = "") -> str:
    raw_cmd = str(cmd or "")
    matches = list(_SHELL_CD_RE.finditer(raw_cmd))
    if not matches:
        return ""
    var_map = _extract_shell_vars(raw_cmd)
    anchor = _from_msys_drive_path(str(base_cwd or project_root or "").strip())
    cur: Path | None = Path(anchor).resolve(strict=False) if anchor else None
    saw_cd = False
    for m in matches:
        cand = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if not cand or cand == "-":
            continue
        cand = _expand_shell_target(cand, var_map, scratch_dir=scratch_dir)
        saw_cd = True
        p = Path(cand).expanduser() if cand.startswith("~") else Path(cand)
        if p.is_absolute():
            cur = p.resolve(strict=False)
        elif cur is not None:
            cur = (cur / p).resolve(strict=False)
        else:
            cur = p
    return str(cur) if (saw_cd and cur is not None) else ""


def _shell_operand_kinds(tokens: list[str], *, win_flags: bool) -> tuple[list[str], list[str]]:
    """Split candidate operand tokens into ``(absolute, relative)`` path lists."""
    abs_out: list[str] = []
    rel_out: list[str] = []
    for tok in tokens:
        if not tok or tok[:1] in ("-", "+", "%", "@"):
            continue
        # `/f`, `/q`, `/s`, `/mir`, `/grant` are cmd/robocopy/icacls flags, not `/abs` paths.
        if re.fullmatch(r"/[A-Za-z][\w-]*" if win_flags else r"/[A-Za-z]", tok) or tok in ("/", "\\"):
            continue
        if re.match(r"^[A-Za-z]:[\\/]", tok) or tok.startswith(("/", "\\\\", "~")):
            abs_out.append(tok)
        else:
            rel_out.append(tok)
    return abs_out, rel_out


def _shell_script_inplace_operands(verb: str, args: list[str]) -> tuple[list[str], list[str]]:
    """Operands of an in-place text editor (``sed -i``, ``perl -pi``, ``awk -i inplace``).

    The script/program token is not a path, so it is dropped: only the files the edit lands on are
    operands. Without an in-place flag the command is read-only (stdout only) and has no operands.
    """
    inplace = False
    saw_script_flag = False
    positionals: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        low = tok.lower()
        nxt = args[i + 1].lower() if i + 1 < len(args) else ""
        if verb in ("awk", "gawk", "mawk", "nawk") and low == "-i":
            if nxt != "inplace":
                return [], []
            inplace = True
            i += 2
            continue
        if low in ("-e", "--expression", "-f", "--file") or low.startswith(("--expression=", "--file=")):
            saw_script_flag = True
            i += 1 if "=" in low else 2
            continue
        if low in ("-i", "--in-place") or low.startswith("--in-place=") or (
            verb in ("sed", "perl") and low.startswith("-") and not low.startswith("--") and "i" in low[1:]
        ):
            inplace = True
            i += 1
            continue
        if low.startswith("-"):
            i += 1
            continue
        positionals.append(tok)
        i += 1
    if not inplace:
        return [], []
    if not saw_script_flag and positionals:
        positionals = positionals[1:]
    return _shell_operand_kinds(positionals, win_flags=False)


def _shell_mutating_operands(seg: str) -> tuple[list[str], list[str]]:
    """Path operands of a mutating shell verb in *seg*, split into absolute and relative.

    Both spellings matter: an absolute operand names a location outside the caller's lane on its
    own, while a relative operand names one only once it is resolved against the command's effective
    cwd (`rm -rf ../repo/src`). Known launcher wrappers (``sudo``, ``cmd /c``, ``powershell -Command``)
    are skipped so the verb is resolved, never a flag or an argument; long-form PowerShell cmdlets and
    in-place editors resolve their file operands the same way as the POSIX spelling of the intent.
    """
    toks = _tokenize_shell_segment(str(seg or ""))
    if not toks:
        return [], []
    idx = 0
    while idx < len(toks) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx]):
        idx += 1
    while idx < len(toks) and toks[idx].lower() in ("sudo", "doas", "command", "builtin", "nohup", "exec", "env", "time", "nice"):
        idx += 1
    if idx < len(toks):
        head = re.sub(r"\.(?:exe|com|bat|cmd)$", "", toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower())
        if head in ("cmd", "powershell", "pwsh", "bash", "sh", "zsh", "dash", "fish"):
            idx += 1
            while idx < len(toks) and toks[idx][:1] in ("-", "/"):
                idx += 1
    if idx >= len(toks):
        return [], []
    verb = re.sub(r"\.(?:exe|com|bat|cmd)$", "", toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower())
    args_tail = toks[idx + 1 :]
    if verb in _SCRIPT_INPLACE_VERBS:
        return _shell_script_inplace_operands(verb, args_tail)
    if verb not in _PATH_OPERAND_VERBS:
        return [], []
    return _shell_operand_kinds(args_tail, win_flags=verb in _WIN_ONLY_PATH_VERBS)


def _shell_mutating_abs_operands(seg: str) -> list[str]:
    """Absolute path operands of a mutating shell verb in *seg* (relative operands excluded)."""
    return _shell_mutating_operands(seg)[0]


def _shell_glob_static_prefix(raw: str) -> str:
    """Longest wildcard-free directory prefix of a glob operand (``../repo/*.py`` -> ``../repo``)."""
    tok = str(raw or "")
    m = re.search(r"[*?\[]", tok)
    if not m:
        return tok
    head = tok[: m.start()]
    cut = max(head.rfind("/"), head.rfind("\\"))
    return head[:cut] if cut > 0 else ""


def _resolve_shell_operand_under_cwd(tok: str, cwd: str) -> str:
    """Anchor a relative operand on *cwd*; absolute and home-rooted operands pass through."""
    val = str(tok or "").strip()
    base = _from_msys_drive_path(str(cwd or "").strip())
    if not val or not base:
        return val
    if re.match(r"^[A-Za-z]:[\\/]", val) or val.startswith(("/", "\\\\", "~")):
        return val
    return os.path.normpath(os.path.join(base, val))



def _terminal_target_paths(
    args: Any,
    *,
    scratch_dir: str = "",
    include_relative: bool = False,
    base_cwd: str = "",
    _depth: int = 0,
) -> list[str]:
    """Paths a terminal command writes or deletes.

    ``include_relative=True`` additionally resolves verb operands and redirections that are relative
    in the command text against the command's effective cwd (``cd`` targets included), which is what
    a worktree clamp needs: `rm -rf ../repo/src` only names a location outside the lane once it is
    anchored on the cwd the shell will run in. The default keeps the write-claim view (absolute
    operands, redirect targets, inline-interpreter literals) so claim bookkeeping is unchanged.

    Inline interpreter payloads (`bash -c '…'`, `cmd /c "…"`, `powershell -Command "…"`,
    `-EncodedCommand` after decoding) are classified recursively, so a wrapper body cannot hide the
    real verb or its operands.
    """
    cmd = _terminal_command(args)
    if not cmd:
        return []
    targets: list[str] = []
    for cand in _shell_candidate_texts(cmd):
        analyzed = _analyze_shell(cand)
        var_map = _extract_shell_vars(cand)
        eff_cwd = _extract_shell_cd(cand, base_cwd=base_cwd, scratch_dir=scratch_dir) or str(base_cwd or "")
        raw_targets = list(analyzed["targets"])
        raw_relative: list[str] = []
        for seg in _split_shell_segments_outside_quotes(cand) or ():
            abs_ops, rel_ops = _shell_mutating_operands(seg)
            raw_targets.extend(abs_ops)
            raw_relative.extend(rel_ops)
        resolved = [_expand_shell_target(t, var_map, scratch_dir=scratch_dir) for t in raw_targets]
        if include_relative:
            for rel_tok in raw_relative:
                exp_tok = _expand_shell_target(rel_tok, var_map, scratch_dir=scratch_dir)
                resolved.append(_resolve_shell_operand_under_cwd(exp_tok, eff_cwd) if eff_cwd else exp_tok)
        if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                sub_mut, sub_targets = _py_ast()._inspect_execute_code(chunk)
                if sub_mut and sub_targets:
                    resolved.extend(_expand_shell_target(t, var_map, scratch_dir=scratch_dir) for t in sub_targets)
        if _depth < 3 and _INLINE_SHELL_DISPATCH_RE.search(analyzed["skeleton"]):
            for body in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                if not str(body or "").strip():
                    continue
                resolved.extend(
                    _terminal_target_paths(
                        {"command": body},
                        scratch_dir=scratch_dir,
                        include_relative=include_relative,
                        base_cwd=eff_cwd or base_cwd,
                        _depth=_depth + 1,
                    )
                )
        targets.extend(resolved)
    return list(dict.fromkeys(t for t in targets if t))


def _split_shell_segments_outside_quotes(cmd: str) -> list[str] | None:
    """Split shell command on &&, ||, |, ;, newline outside quotes; return None on unbalanced quotes."""
    segs: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote is not None:
            cur.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                cur.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            cur.append(ch)
            cur.append(cmd[i + 1])
            i += 2
            continue
        if cmd[i : i + 2] in ("&&", "||"):
            segs.append("".join(cur).strip())
            cur = []
            i += 2
            continue
        if ch in ("|", ";", "\n"):
            segs.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if quote is not None:
        return None
    tail = "".join(cur).strip()
    if tail:
        segs.append(tail)
    return [s for s in segs if s]
