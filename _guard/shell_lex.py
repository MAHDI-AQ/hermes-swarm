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
    # `@echo off` batch syntax: `@rd /s /q x` is the same built-in with echo suppressed.
    r"|@\s*"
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
# Inline interpreter dispatch (`bash -c '…'`, `bash -lc '…'`, `bash --noprofile -c '…'`,
# `cmd /c "…"`, `powershell -NoProfile -Command "…"`): the payload is blanked out of the skeleton,
# so it is recursively classified on its own. Single-dash flags are matched as a *cluster* so
# `-lc`/`-ec`/`-xec` (any cluster that ends in c/e, i.e. carries a script) are unwrapped too, and
# long/GNU options (`--noprofile`, `--rcfile X`, `-o pipefail`) are skipped before the script flag.
_PS_PRE_OPTS = (
    r"(?:-(?:inputformat|outputformat|windowstyle|workingdirectory|executionpolicy|configurationname"
    r"|settingsfile|version)\s+\S+\s+"
    r"|[-/]{1,2}[A-Za-z][\w-]*(?:=\S*)?\s+)*"
)
_SH_PRE_OPTS = (
    r"(?:-(?:o|O|\+o)\s+\S+\s+|--(?:rcfile|init-file)\s+\S+\s+|--?[A-Za-z][\w-]*(?:=\S*)?\s+)*"
)
_SH_SCRIPT_FLAG = r"(?:-[A-Za-z]*c[A-Za-z]*(?:\.\S*)?|--command)"
_INLINE_SHELL_DISPATCH_RE = re.compile(
    r"(?:^|[;&|()])\s*"
    r"(?:cmd(?:\.exe)?\s+/[ck]"
    r"|(?:powershell|pwsh)(?:\.exe)?\s+" + _PS_PRE_OPTS + r"-(?:c|command)\b"
    r"|(?:bash|sh|zsh|dash|fish|ksh|mksh|ash)\s+" + _SH_PRE_OPTS + _SH_SCRIPT_FLAG + r"\b)",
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
        # Landing verbs whose destination is a plain operand. A lane that can only delete with
        # `rm` must not be able to drop a payload, link or copy outside its tree with `tar -C`,
        # `unzip -d`, `rsync`, `install` or `ln`; each resolves like the POSIX destroy spelling.
        "rsync", "install", "ln", "tar", "bsdtar", "gtar", "unzip", "cpio",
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
    re.compile(r"(?:^|[\s;|&(])sed\s+-i(?:\.\S*)?(?:\b|\s|$)", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])(?:rm|del|erase|rmdir|mkdir|mv|cp|tee|touch|chmod|chown|truncate)\b(?:\s|$)", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])git\s+(?:apply|checkout|reset|clean|restore|merge|rebase|cherry-pick|commit|rm|mv)\b", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])(?:perl|ruby|awk|gawk|mawk|nawk)\s+(?:-\S+\s+)*-[A-Za-z]*i[A-Za-z]*(?:\.\S*)?(?:\b|\s|$)", re.IGNORECASE),
    re.compile(
        r"\b(?:Set-Content|Out-File|Remove-Item|Move-Item|Copy-Item|New-Item|Rename-Item|Add-Content|Clear-Content)\b",
        re.IGNORECASE,
    ),
    _WIN_CMD_MUTATING_VERB_RE,
    _WIN_ATTRIB_MUTATION_RE,
    _WIN_SC_MUTATION_RE,
)
# PowerShell's `-EncodedCommand` parameter: the script arrives as base64 of UTF-16LE text, so the
# command line carries no argv a clamp can read. Every prefix PowerShell accepts for the parameter
# is listed, because `-e`/`-en`/`-enc` bind the same thing and must be decoded, never skipped.
_PS_ENCODED_FLAGS: frozenset[str] = frozenset(
    {
        "e", "ec", "en", "enc", "enco", "encod", "encode", "encoded", "encodedc", "encodedco",
        "encodedcom", "encodedcomma", "encodedcomman", "encodedcommand",
    }
)
_PS_ENCODED_FLAG_TOKEN_RE = re.compile(r"^[-/]{1,2}([A-Za-z][\w-]*)(?::(.*))?$")
_PS_ENCODED_CMD_RE = re.compile(
    r"(?:^|[\s;|&(/\\])(?:powershell|pwsh)(?:\.exe)?\s+(?:[^;&|\r\n]*?\s)?[-/]{1,2}(?:ec|e|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)(?:\s*:\s*|\s+)(['\"]?)([A-Za-z0-9+/=]{8,})\1",
    re.IGNORECASE | re.DOTALL,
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
_SHELL_CD_RE = re.compile(
    # `cd /d <dir>` (cmd.exe drive-qualified form) and bare `cd <dir>`; a following `&`
    # backgrounds the cd without ending the segment, so it counts as a terminator too.
    r"(?:^|[;\n|&(]\s*)cd\s+(?:/d\s+)?(?:\"([^\"]+)\"|'([^']+)'|([^\s;|&)\r\n]+))(?=\s*(?:&&|&|;|\n|$))",
    re.IGNORECASE,
)
# cmd.exe `for` loops: `for %i in (a b) do rd /s /q %i`, `for /r <dir> %f in (*) do del %f`,
# `for /d %d in (*) do move %d x`, and `@`-silenced forms. The loop variable is substituted
# before the body is classified, otherwise the body names no operand at all and a clamped
# caller cannot tell what it deletes.
_CMD_FOR_EXPAND_RE = re.compile(
    r"^\s*for\s+"
    r"(?:(?:/(?:d|l)\b|/r\b(?:\s+([^\s()]+))?|/f\s+(?:\"[^\"]*\"|'[^']*'|\S+))\s+)*"
    r"((?:%%)?%[A-Za-z])\s+in\s*\(([^)]*)\)\s+do\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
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
_AWK_QUOTED_STR_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'[^\']*\'')
_AWK_REGEX_LIT_RE = re.compile(r"(?:^|(?<=[~!(,;={&|\s]))/(?!\s)(?:\\.|[^/\\\r\n])+/(?=$|[\s,;){&|!=~])")
_AWK_NON_REDIRECT_OP_RE = re.compile(r">=|<=|!=|->|=>")
_AWK_MUTATION_RE = re.compile(r"\bsystem\s*\(|\bgetline\b|\|\&|(?:>>|>(?!\s*&))", re.IGNORECASE)


def _strip_awk_literals_and_ops(prog_blob: str) -> str:
    """Strip quoted strings, regex literals, and comparison/arrow ops from an awk program."""
    text = str(prog_blob or "")
    if not text:
        return ""
    scrubbed = _AWK_QUOTED_STR_RE.sub(" ", text)
    scrubbed = _AWK_REGEX_LIT_RE.sub(" ", scrubbed)
    scrubbed = _AWK_NON_REDIRECT_OP_RE.sub(" ", scrubbed)
    return scrubbed


def _awk_program_has_mutation(prog_blob: str) -> bool:
    """Shared awk mutation check: ignores quoted literals, regex literals, >=, <=, !=, ->, =>."""
    return bool(_AWK_MUTATION_RE.search(_strip_awk_literals_and_ops(prog_blob)))
_JS_STRING_LITERAL_RE = re.compile(r"""(['"`])((?:[^'"`\\\r\n]|\\.){1,512})\1""")
_JS_URL_PREFIXES = ("http://", "https://", "data:", "file://", "node:", "npm:")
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
# PowerShell parameter-value binding: `-Path:../repo/src`, `-Destination:C:/x`. The value is an
# operand; reading the whole token as a flag is what let `Remove-Item -Path:<rel>` escape.
_PS_PARAM_COLON_RE = re.compile(r"^-{1,2}([A-Za-z][\w-]*):(.+)$")
# Pipeline payload sources: a mutating verb that receives paths on stdin (`xargs`, the PowerShell
# cmdlets whose -Path accepts pipeline input, `ForEach-Object { … $_ … }`) is only a location once
# the producer's literal operands are read: `Get-ChildItem <dir> | Remove-Item`.
_PIPELINE_PLACEHOLDER_RE = re.compile(
    r"^\$(?:_|psitem|\{_\}|_\.[A-Za-z]+|psitem\.[A-Za-z]+)$", re.IGNORECASE
)
_READ_PRODUCER_VERBS = frozenset(
    {
        "echo", "printf", "ls", "dir", "cat", "type", "find", "gfind", "where", "which",
        "get-childitem", "gci", "get-item", "gi", "get-content", "gc",
    }
)
_PS_PIPELINE_PATH_CMDLETS = frozenset(
    {"remove-item", "move-item", "copy-item", "rename-item", "clear-content"}
)
_FOREACH_PIPELINE_VERBS = frozenset({"foreach-object", "foreach", "%"})
_XARGS_BINS = frozenset({"xargs", "parallel", "sem"})
_XARGS_VALUE_FLAGS = frozenset(
    {
        "-a", "--arg-file", "-d", "--delimiter", "-E", "--eof", "-I", "--replace", "-L",
        "--max-lines", "-n", "--max-args", "-P", "--max-procs", "-s", "--max-chars",
        "--process-slot-var", "-j", "--jobs", "--load", "-S", "--sshlogin", "--joblog",
        "--tmpdir", "--results", "--workdir", "--env", "--tag-string", "--timeout",
    }
)
_PS_START_PROCESS_VERBS = frozenset({"start-process", "saps"})
# `tar`/`unzip` are only mutating when they actually write: listing/verifying an archive (`tar -tf`,
# `unzip -l`) must stay read-only and target-free.
_TAR_WRITE_FLAGS = frozenset(
    {
        "-x", "--extract", "--get", "-c", "--create", "-u", "--update", "-r", "--append", "-A",
        "--catenate", "--concatenate", "--delete", "-C", "--directory", "--to-command",
    }
)
_UNZIP_READONLY_FLAGS = frozenset({"-l", "-t", "-v", "-z", "-p", "-Z"})
_WRAPPER_SKIP_BINS = frozenset(
    {
        "sudo", "doas", "pkexec", "command", "builtin", "nohup", "exec", "env", "time", "nice",
        "timeout", "stdbuf", "ionice", "setsid", "chrt",
    }
)
# Options of a launcher wrapper that consume the *next* word, so the wrapped command word is not
# mistaken for a flag value (`sudo -u root rm …`, `env -C dir`, `timeout -s KILL 5 …`).
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        {
            "-u", "--user", "-g", "--group", "-p", "--prompt", "-C", "--close-from", "-h", "--host",
            "-r", "--role", "-t", "--type", "-U", "--other-user", "-T", "--command-timeout", "-D",
            "--chdir", "-R", "--chroot",
        }
    ),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "ionice": frozenset({"-c", "-n"}),
    "chrt": frozenset({"-p"}),
    "pkexec": frozenset({"--user"}),
}
# Inline interpreter heads: the word after their own flags is the script body, not the verb.
_SHELL_HEAD_NAMES = frozenset(
    {"bash", "sh", "zsh", "dash", "fish", "ksh", "mksh", "ash", "cmd", "powershell", "pwsh"}
)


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
            if os.name != "nt" and ch == "\\" and i + 1 < n and text[i + 1] in ('"', "\\"):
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


_POSIX_INLINE_HEAD_RE = re.compile(
    r"(?:^|[\s;|&(])(?:bash|sh|zsh|dash|ksh|mksh|ash|fish)\s+(?:-[A-Za-z-]+\s+)*(?:-[A-Za-z]*c[A-Za-z]*|--command)\b",
    re.IGNORECASE,
)


def _read_shell_word(s: str, pos: int, *, posix_quotes: bool = False) -> tuple[str, int]:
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
            if (posix_quotes or os.name != "nt") and q == '"' and c == "\\" and i + 1 < n and s[i + 1] in ('"', "\\"):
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
    posix_quotes = bool(_POSIX_INLINE_HEAD_RE.search(s))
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
            val, end = _read_shell_word(s, i, posix_quotes=posix_quotes)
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


def _strip_shell_char_escapes(text: str) -> str:
    """Strip cmd.exe caret (``^``), PS backtick (`` ` ``)/line continuations, and empty quote pairs."""
    if not text or not any(ch in text for ch in ("^", "`", '"', "'")):
        return text
    out = re.sub(r"`\r?\n", "", text)
    out = re.sub(r"\^(?=[^\r\n])", "", out)
    out = re.sub(r"`(?=[A-Za-z0-9_.\-/:=+])", "", out)
    out = re.sub(r'""|\'\'', "", out)
    return out


def _decode_ps_encoded_commands(cmd: str) -> list[str]:
    out: list[str] = []
    if not cmd:
        return out
    norm = _strip_shell_char_escapes(cmd)
    if "powershell" not in norm.lower() and "pwsh" not in norm.lower():
        return out
    import base64

    seen_b64: set[str] = set()
    candidates = [cmd] if norm == cmd else [cmd, norm]
    for cand in candidates:
        for m in _PS_ENCODED_CMD_RE.finditer(cand):
            b64_tok = str(m.group(2) or "").strip()
            if not b64_tok or b64_tok in seen_b64:
                continue
            seen_b64.add(b64_tok)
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
            if decoded and decoded[:16384] not in out:
                out.append(decoded[:16384])
    return out


def _ps_b64_script(tok: str) -> str:
    """Decode one ``-EncodedCommand`` payload (base64 of UTF-16LE text); ``""`` when undecodable.

    PowerShell spends the whole script in a base64 blob, so the only way to judge it is to decode
    it. The blob is validated strictly (a junk string is *not* silently decoded into noise) and the
    result must be printable text; anything else returns ``""`` so the caller can fail closed.
    """
    raw = str(tok or "").strip().strip("'\"")
    if not raw:
        return ""
    compact = re.sub(r"\s+", "", raw)
    if not compact or len(compact) % 4 == 1:
        return ""
    try:
        data = base64.b64decode(compact + "=" * ((-len(compact)) % 4), validate=True)
    except Exception:
        return ""
    if not data:
        return ""
    for enc in ("utf-16-le", "utf-8"):
        try:
            text = data.decode(enc)
        except Exception:
            continue
        text = text.replace("\x00", "").strip()
        if not text or any(ord(ch) < 9 for ch in text):
            continue
        # UTF-16LE/UTF-8 mis-decoding of a non-base64 blob lands on wide code points; a real
        # PowerShell script is overwhelmingly ASCII, so a mostly-non-ASCII "script" is junk.
        narrow = sum(1 for ch in text if ord(ch) < 128)
        if narrow * 2 < len(text):
            continue
        return text
    return ""


def _ps_encoded_scripts(args: list[str]) -> tuple[bool, list[str]]:
    """``(saw -EncodedCommand, decoded scripts)`` for the tokens after a PowerShell head.

    An undecodable payload is reported as an empty string so the caller can refuse it: a script
    the guard cannot read must never be treated as a harmless command line.
    """
    saw = False
    scripts: list[str] = []
    i = 0
    n = len(args)
    while i < n:
        tok = str(args[i] or "")
        m = _PS_ENCODED_FLAG_TOKEN_RE.match(tok)
        if m is None or m.group(1).lower() not in _PS_ENCODED_FLAGS:
            i += 1
            continue
        saw = True
        val = str(m.group(2) or "").strip()
        if not val and i + 1 < n:
            val = str(args[i + 1]).strip()
            i += 1
        scripts.append(_ps_b64_script(val))
        i += 1
    return saw, scripts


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


def _has_mutating_measurement_flag(cmd: str, *, _depth: int = 0) -> bool:
    """Detect mutating flags/scripts inside normally read-only tools (sed 1w, awk system, find -fprint, sort -o, git --output, tar/unzip writes, in-place editors, xargs/ForEach/Start-Process payloads)."""
    text = str(cmd or "").strip()
    if not text:
        return False
    for seg in (_split_shell_segments_outside_quotes(text) or ()):
        seg_clean = _FD_DUP_HEAD_RE.sub(" ", seg).strip()
        toks = _tokenize_shell_segment(seg_clean)
        if not toks:
            continue
        idx, verb = _shell_head_verb(toks)
        if not verb:
            continue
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
            if _awk_program_has_mutation(prog_blob):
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
        elif verb in ("perl", "ruby"):
            # `perl -pi -e 's/a/b/' f` rewrites f in place; the cluster carries the `i` switch and
            # the module/lib flags (-m/-M/-I) are not in-place at all.
            for al in args_low:
                if not al.startswith("-") or al.startswith("--") or re.match(r"^-[mMI]\b", al):
                    continue
                if "i" in al[1:].split(".", 1)[0]:
                    return True
        elif verb in ("rsync", "install", "ln", "cpio"):
            # Landing verbs: the destination is a plain operand, so the copy/link always writes.
            return True
        elif verb in ("tar", "bsdtar", "gtar"):
            if any(
                al in _TAR_WRITE_FLAGS
                or al.startswith(("--directory=", "--to-command="))
                or bool(re.match(r"^-[A-Za-z]*[xcurAC]", al))
                for al in args_low
            ):
                return True
        elif verb == "unzip":
            if not any(al in _UNZIP_READONLY_FLAGS for al in args_low) or any(
                al.startswith("-d") for al in args_low
            ):
                return True
        elif verb == "dd":
            if any(al.startswith("of=") for al in args_low):
                return True
        elif verb in _XARGS_BINS:
            # `… | xargs rm -rf`: the words the argv prefix acts on arrive on stdin, but the verb
            # in the prefix is still the command that runs.
            inner = _shell_xargs_command(args_tail)
            if inner and _depth < 3 and _is_mutating_terminal_text(" ".join(inner), _depth=_depth + 1):
                return True
        elif verb in _FOREACH_PIPELINE_VERBS:
            inner = [t for t in args_tail if t not in ("{", "}", "(", ")")]
            if inner and _depth < 3 and _is_mutating_terminal_text(" ".join(inner), _depth=_depth + 1):
                return True
        elif verb in _PS_START_PROCESS_VERBS:
            payload = _shell_start_process_payload(args_tail)
            if payload and _depth < 3 and _is_mutating_terminal_text(payload, _depth=_depth + 1):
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
        if ch == "&":
            # A bare `&` backgrounds the preceding command and starts the next one:
            # `echo a & rm -rf <dir>`, `cd /d <dir> & rd /s /q <dir>`. `>&`/`<&`/`&>` are
            # redirections, not separators, so they keep their place in the token.
            if cmd[i + 1 : i + 2] == ">" or "".join(cur).rstrip().endswith((">", "<")):
                cur.append(ch)
                i += 1
                continue
            seg_s = "".join(cur).strip()
            if seg_s:
                segs.append((prev_op, seg_s))
            cur = []
            prev_op = ch
            i += 1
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


def _js_inline_targets(code: str) -> list[str]:
    """Quoted path literals in inline JavaScript (`node -e "fs.rmSync('<dir>')"`).

    The inline interpreter is classified from its mutation indicators, but the path it acts on is
    a string literal the shell lexer never sees; without extracting it a clamped lane cannot tell
    which directory the script rewrites. Only path-shaped literals (absolute, home-rooted, or
    containing a separator) are returned, so `console.log('ok')` stays target-free.
    """
    text = _normalize_js_code_for_scan(str(code or ""))
    out: list[str] = []
    for m in _JS_STRING_LITERAL_RE.finditer(text):
        val = str(m.group(2) or "").strip()
        if not val or any(val.lower().startswith(p) for p in _JS_URL_PREFIXES):
            continue
        if re.match(r"^[A-Za-z]:[\\/]", val) or val.startswith(("/", "\\\\", "~")):
            out.append(val)
        elif ("/" in val or "\\" in val) and not re.search(r"[<>|&;$`\"']", val):
            out.append(val)
    return out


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
    if inline_chunks and _INLINE_SHELL_DISPATCH_RE.search(skel):
        if _depth >= 3:
            return True
        # `bash -c '…'` / `cmd /c "…"` / `powershell -Command "…"` hide the payload in quotes.
        if any(_is_mutating_terminal_text(chunk, _depth=_depth + 1) for chunk in inline_chunks if str(chunk or "").strip()):
            return True
    if _has_mutating_measurement_flag(cmd, _depth=_depth):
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
        if _has_mutating_measurement_flag(cand):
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
        if not tok:
            continue
        # PowerShell binds a parameter to its value with a colon: `Remove-Item -Path:../repo/src`.
        # That token is an operand, never a flag, so the path after the colon is classified.
        m_colon = _PS_PARAM_COLON_RE.match(tok)
        if m_colon is not None:
            tok = m_colon.group(2).strip()
            if not tok:
                continue
        if tok[:1] in ("-", "+", "%", "@"):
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


def _shell_base_name(tok: str) -> str:
    """Lower-case command word of a token (path and ``.exe`` stripped)."""
    s = str(tok or "").strip()
    s = s.replace("\\", "/").rsplit("/", 1)[-1].lower()
    # `@rd /s /q x` is the batch spelling of `rd /s /q x` with echo suppressed.
    s = s.lstrip("@")
    return re.sub(r"\.(?:exe|com|bat|cmd)$", "", s)


def _cmd_for_expansions(seg: str) -> list[str]:
    """Command lines a cmd.exe ``for`` loop runs, with ``%i`` replaced by each item.

    ``for %i in (<dir>) do rd /s /q %i`` names no operand until the loop variable is
    substituted: the body's target is the item list, so every iteration is rebuilt and
    classified exactly like the literal spelling of the same intent.
    """
    m = _CMD_FOR_EXPAND_RE.match(str(seg or "").strip())
    if not m:
        return []
    root = str(m.group(1) or "").strip()
    var = m.group(2)
    items = [t for t in re.split(r"[\s,]+", m.group(3)) if t]
    body = m.group(4).strip()
    if not items or not body:
        return []
    if root and root not in (".", "\\", "/"):
        # `for /r <root> %f in (*) do del %f`: the loop variable is fully qualified under the
        # root, so a relative item is anchored there, not on the shell's cwd.
        base = root.rstrip("/\\")
        items = [
            it if re.match(r"^[A-Za-z]:[\\/]", it) or it.startswith(("/", "\\\\", "~")) else f"{base}/{it}"
            for it in items
        ]
    var_re = re.compile(re.escape(var), re.IGNORECASE)
    return [var_re.sub(lambda _m, item=item: item, body) for item in items]


def _shell_skip_wrapper(toks: list[str], idx: int, base: str) -> int:
    """Skip a launcher wrapper's own options; return the index of the wrapped command word."""
    flags = _WRAPPER_VALUE_FLAGS.get(base, frozenset())
    i = idx + 1
    while i < len(toks):
        t = toks[i]
        if t == "--":
            return i + 1
        if t[:1] in ("-", "/") and t not in ("-", "/"):
            if t in flags and i + 1 < len(toks):
                i += 2
                continue
            i += 1
            continue
        if base == "timeout" and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", t):
            i += 1
            continue
        if base == "env" and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            i += 1
            continue
        break
    return i


def _shell_head_verb(toks: list[str]) -> tuple[int, str]:
    """Resolve the effective command word of a token list, unwrapping launchers and shells.

    ``sudo -u root``, ``env -C dir``, ``timeout 30``, ``xargs``-style prefixes and the inline
    interpreter heads (``bash -lc``, ``cmd /c``, ``pwsh -Command``) are skipped so the verb that
    actually runs is classified, never the wrapper.
    """
    idx = 0
    n = len(toks)
    while idx < n and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx]):
        idx += 1
    while idx < n:
        base = _shell_base_name(toks[idx])
        if base in _WRAPPER_SKIP_BINS:
            nxt = _shell_skip_wrapper(toks, idx, base)
            idx = nxt if nxt > idx else idx + 1
            continue
        break
    if idx >= n:
        return n, ""
    head = _shell_base_name(toks[idx])
    if head in _SHELL_HEAD_NAMES:
        idx += 1
        while idx < n and (toks[idx][:1] in ("-", "/") or toks[idx] == "-"):
            # `bash -lc` carries its script in the cluster; the next word would be an argument.
            idx += 1
        if idx >= n:
            return n, ""
    return idx, _shell_base_name(toks[idx])


def _shell_producer_operands(prev_seg: str) -> tuple[list[str], list[str]]:
    """Literal paths the producer side of a pipeline emits (``Get-ChildItem <dir> | …``)."""
    toks = _tokenize_shell_segment(str(prev_seg or ""))
    if not toks:
        return [], []
    idx, verb = _shell_head_verb(toks)
    if not verb or verb not in _READ_PRODUCER_VERBS:
        return [], []
    tail = toks[idx + 1 :]
    if verb in ("find", "gfind"):
        lead: list[str] = []
        for t in tail:
            if t[:1] in ("-", "!", "("):
                break
            lead.append(t)
        tail = lead
    return _shell_operand_kinds(tail, win_flags=False)


def _shell_find_operands(args: list[str]) -> tuple[list[str], list[str]]:
    """``find`` matches become targets under -delete/-exec/-fprint/-ok, plus any path the -exec
    command itself writes (``find src -exec cp {} <outside>``)."""
    lead: list[str] = []
    i = 0
    while i < len(args):
        t = args[i]
        if t[:1] in ("-", "!", "("):
            break
        lead.append(t)
        i += 1
    rest = [a.lower() for a in args[i:]]
    mutating = any(
        r in _FIND_MUTATING_FLAGS or any(r.startswith(fl + "=") for fl in _FIND_MUTATING_FLAGS)
        for r in rest
    )
    if not mutating:
        return [], []
    abs_o, rel_o = _shell_operand_kinds(lead, win_flags=False)
    # `-exec`/`-execdir`/`-ok` run a command per match: its literal operands are written too.
    j = i
    while j < len(args):
        if args[j].lower() not in ("-exec", "-execdir", "-ok", "-okdir"):
            j += 1
            continue
        inner: list[str] = []
        k = j + 1
        while k < len(args) and args[k] not in (";", "\\;", "+", "\\+"):
            inner.append(args[k])
            k += 1
        if inner:
            iabs, irel = _shell_operand_tokens(inner, depth=1)
            abs_o.extend(t for t in iabs if "{}" not in t)
            rel_o.extend(t for t in irel if "{}" not in t)
        j = k + 1
    return abs_o, rel_o


def _shell_tar_operands(args: list[str]) -> tuple[list[str], list[str]]:
    """``tar`` extraction/creation targets (``-C dir``, bundled ``-xfC``), listing stays inert."""
    low = [a.lower() for a in args]
    writes = any(
        fl in _TAR_WRITE_FLAGS
        or fl.startswith(("--directory=", "--to-command="))
        or bool(re.match(r"^-[A-Za-z]*[xcurAC]", fl))
        for fl in low
    )
    if not writes:
        return [], []
    extra: list[str] = []
    for a in args:
        la = a.lower()
        if la.startswith("--directory="):
            extra.append(a.split("=", 1)[1])
        elif a.startswith("-C") and len(a) > 2:
            extra.append(a[2:])
    abs_o, rel_o = _shell_operand_kinds([*args, *extra], win_flags=False)
    return abs_o, rel_o


def _shell_attached_flag_values(args: list[str], shorts: tuple[str, ...], longs: tuple[str, ...]) -> list[str]:
    """Values bound to a flag without a space (`unzip -d<dir>`, `ln -t<dir>`, `--directory=<dir>`)."""
    out: list[str] = []
    for a in args:
        low = a.lower()
        for lf in longs:
            if low.startswith(lf + "="):
                out.append(a.split("=", 1)[1])
        if a.startswith("--"):
            continue
        for sf in shorts:
            if a.startswith(sf) and len(a) > len(sf):
                out.append(a[len(sf) :])
                break
    return out


def _shell_unzip_operands(args: list[str]) -> tuple[list[str], list[str]]:
    """``unzip`` targets: extraction writes, ``-l``/``-t``/``-v`` only read the archive."""
    low = [a.lower() for a in args]
    if any(fl in _UNZIP_READONLY_FLAGS for fl in low) and not any(fl.startswith("-d") for fl in low):
        return [], []
    extra = _shell_attached_flag_values(args, ("-d",), ())
    return _shell_operand_kinds([*args, *extra], win_flags=False)


def _shell_dd_operands(args: list[str]) -> tuple[list[str], list[str]]:
    """``dd`` writes only the value of ``of=``; ``if=``/``bs=`` are not operands."""
    abs_o: list[str] = []
    rel_o: list[str] = []
    for a in args:
        m = re.match(r"^of=(.+)$", a, re.IGNORECASE)
        if not m:
            continue
        ai, ri = _shell_operand_kinds([m.group(1)], win_flags=False)
        abs_o.extend(ai)
        rel_o.extend(ri)
    return abs_o, rel_o


def _shell_xargs_command(args: list[str]) -> list[str]:
    """The argv prefix after an ``xargs``/``parallel`` option block (the command that runs)."""
    i = 0
    while i < len(args):
        t = args[i]
        if t == "--":
            return args[i + 1 :]
        if t[:1] in ("-", "/"):
            if t.lower() in _XARGS_VALUE_FLAGS and i + 1 < len(args):
                i += 2
                continue
            i += 1
            continue
        break
    return args[i:]


def _shell_xargs_operands(
    verb: str, args: list[str], prev_seg: str, depth: int
) -> tuple[list[str], list[str]]:
    """``xargs``/``parallel`` argv prefix plus the words its stdin producer hands it."""
    inner = _shell_xargs_command(args)
    abs_o: list[str] = []
    rel_o: list[str] = []
    if depth < 3 and inner:
        abs_o, rel_o = _shell_operand_tokens(inner, prev_seg="", depth=depth + 1)
    if any("{}" in t for t in inner):
        abs_o = [t for t in abs_o if "{}" not in t]
        rel_o = [t for t in rel_o if "{}" not in t]
    if not (abs_o or rel_o):
        pabs, prel = _shell_producer_operands(prev_seg)
        abs_o = [*abs_o, *pabs]
        rel_o = [*rel_o, *prel]
    return abs_o, rel_o


def _shell_foreach_operands(
    args: list[str], prev_seg: str, depth: int
) -> tuple[list[str], list[str]]:
    """``… | ForEach-Object { Remove-Item $_ }``: the body runs once per piped item."""
    inner = [t for t in args if t not in ("{", "}", "(", ")")]
    if not inner:
        return _shell_producer_operands(prev_seg)
    has_placeholder = any(_PIPELINE_PLACEHOLDER_RE.match(t) for t in inner)
    abs_o: list[str] = []
    rel_o: list[str] = []
    if depth < 3:
        abs_o, rel_o = _shell_operand_tokens(inner, prev_seg="", depth=depth + 1)
    if has_placeholder or not (abs_o or rel_o):
        pabs, prel = _shell_producer_operands(prev_seg)
        abs_o = [t for t in abs_o if not _PIPELINE_PLACEHOLDER_RE.match(t)] + pabs
        rel_o = [t for t in rel_o if not _PIPELINE_PLACEHOLDER_RE.match(t)] + prel
    return abs_o, rel_o


def _shell_start_process_payload(args: list[str]) -> str:
    """Rebuild the command ``Start-Process <file> -ArgumentList '<args>'`` executes."""
    file_tok = ""
    arg_toks: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        low = a.lower()
        if low.startswith(("-argumentlist:", "-args:")):
            arg_toks.extend(x for x in a.split(":", 1)[1].split(",") if x)
            i += 1
            continue
        if low in ("-argumentlist", "-args"):
            i += 1
            while i < len(args) and not args[i].startswith("-"):
                arg_toks.extend(x for x in args[i].split(",") if x)
                i += 1
            continue
        if low in ("-filepath", "-pspath") and i + 1 < len(args):
            file_tok = args[i + 1]
            i += 2
            continue
        if a[:1] in ("-", "/"):
            i += 1
            continue
        if not file_tok:
            file_tok = a
        i += 1
    return " ".join(t for t in [file_tok, *arg_toks] if t).strip()


def _shell_start_process_operands(
    args: list[str], depth: int
) -> tuple[list[str], list[str]]:
    """``Start-Process <file> -ArgumentList '<args>'``: the exec is file + argument list."""
    if depth >= 3:
        return [], []
    payload = _shell_start_process_payload(args)
    if not payload:
        return [], []
    return _shell_mutating_operands(payload, _depth=depth + 1)


def _strip_redirect_tokens(tokens: list[str]) -> list[str]:
    """Drop redirection operators and their targets; those paths are tracked separately."""
    out: list[str] = []
    skip = False
    for t in tokens:
        if skip:
            skip = False
            continue
        if re.fullmatch(r"(?:\d*>>?|\d*<|&>>?|<>)", t):
            skip = True
            continue
        if re.fullmatch(r"(?:\d*>>?|\d*<|&>>?)\S+", t) or re.fullmatch(r"\d*>>?&\d+", t):
            continue
        out.append(t)
    return out


def _shell_icacls_operands(args: list[str]) -> tuple[list[str], list[str]]:
    """``icacls <path...> /grant <subject>:<perm>``: only the leading paths are operands.

    ``u:f`` / ``*S-1-5-32-545:f`` after ``/grant`` name a trustee and a permission, not a
    file. Reading them as paths turned a legitimate in-lane ``icacls src /grant u:f`` into a
    write to ``<cwd>/u:f`` outside the lane's allowed paths.
    """
    lead: list[str] = []
    for tok in args:
        if str(tok)[:1] in ("/", "-"):
            break
        lead.append(str(tok))
    return _shell_operand_kinds(lead, win_flags=True)


def _shell_operand_tokens(
    toks: list[str], *, prev_seg: str = "", depth: int = 0
) -> tuple[list[str], list[str]]:
    """Path operands of the effective mutating verb in a token list."""
    idx, verb = _shell_head_verb(toks)
    if not verb:
        return [], []
    args_tail = _strip_redirect_tokens(toks[idx + 1 :])
    if verb == "icacls":
        return _shell_icacls_operands(args_tail)
    if verb in _SCRIPT_INPLACE_VERBS:
        return _shell_script_inplace_operands(verb, args_tail)
    if verb in ("find", "gfind"):
        return _shell_find_operands(args_tail)
    if verb in ("tar", "bsdtar", "gtar"):
        return _shell_tar_operands(args_tail)
    if verb == "unzip":
        return _shell_unzip_operands(args_tail)
    if verb == "dd":
        return _shell_dd_operands(args_tail)
    if verb in _XARGS_BINS:
        return _shell_xargs_operands(verb, args_tail, prev_seg, depth)
    if verb in _FOREACH_PIPELINE_VERBS:
        return _shell_foreach_operands(args_tail, prev_seg, depth)
    if verb in _PS_START_PROCESS_VERBS:
        return _shell_start_process_operands(args_tail, depth)
    if verb not in _PATH_OPERAND_VERBS:
        return [], []
    abs_o, rel_o = _shell_operand_kinds(args_tail, win_flags=verb in _WIN_ONLY_PATH_VERBS)
    if verb in ("install", "ln"):
        extra = _shell_attached_flag_values(args_tail, ("-t",), ("--target-directory",))
        if extra:
            eabs, erel = _shell_operand_kinds(extra, win_flags=False)
            abs_o = [*abs_o, *eabs]
            rel_o = [*rel_o, *erel]
    if verb in _PS_PIPELINE_PATH_CMDLETS and not (abs_o or rel_o) and prev_seg:
        # `Get-ChildItem <dir> | Remove-Item`: the cmdlet's -Path comes from the pipeline.
        pabs, prel = _shell_producer_operands(prev_seg)
        abs_o = [*abs_o, *pabs]
        rel_o = [*rel_o, *prel]
    return abs_o, rel_o


def _shell_mutating_operands(
    seg: str, *, prev_seg: str = "", _depth: int = 0
) -> tuple[list[str], list[str]]:
    """Path operands of a mutating shell verb in *seg*, split into absolute and relative.

    Both spellings matter: an absolute operand names a location outside the caller's lane on its
    own, while a relative operand names one only once it is resolved against the command's effective
    cwd (`unlink ../repo/src`). Known launcher wrappers (``sudo``, ``cmd /c``, ``powershell -Command``)
    are skipped so the verb is resolved, never a flag or an argument; long-form PowerShell cmdlets and
    in-place editors resolve their file operands the same way as the POSIX spelling of the intent.

    Wrappers that hand the path in later are resolved too: an ``xargs`` argv prefix gets the words
    its stdin producer emits, a PowerShell pipeline cmdlet gets ``Get-ChildItem``'s operand, a
    ``ForEach-Object`` body substitutes ``$_`` with them, and ``Start-Process`` re-parses its file
    plus ``-ArgumentList``.
    """
    toks = _tokenize_shell_segment(str(seg or ""))
    if not toks:
        return [], []
    return _shell_operand_tokens(toks, prev_seg=prev_seg, depth=_depth)


# Verbs that legitimately name no path (they read stdin and only write stdout when operand-free).
_MUTATION_OPTIONAL_OPERAND_VERBS = frozenset({"tee"})


def _shell_inline_bodies(analyzed: Mapping[str, Any]) -> list[str]:
    """Quoted/heredoc payloads an inline shell dispatch (`bash -c`, `cmd /c`) executes."""
    if not _INLINE_SHELL_DISPATCH_RE.search(str(analyzed.get("skeleton") or "")):
        return []
    bodies = [*(analyzed.get("quoted_literals") or ()), *(analyzed.get("heredoc_bodies") or ())]
    return [str(b) for b in bodies if str(b or "").strip()]


def _shell_text_mutation_unresolved(text: str, *, _depth: int = 0) -> bool:
    """Unresolved-target test for one shell text (see ``_shell_path_mutation_unresolved``)."""
    for cand in _shell_candidate_texts(text):
        if not _is_mutating_terminal_text(cand, _depth=_depth):
            continue
        analyzed = _analyze_shell(cand)
        bodies = _shell_inline_bodies(analyzed)
        if bodies:
            if _depth >= 3:
                return True
            # `cmd /c "…"` / `bash -c "…"`: the payload is the command that runs.
            for body in bodies:
                if _shell_text_mutation_unresolved(body, _depth=_depth + 1):
                    return True
        handled = False
        prev_seg = ""
        for seg in _split_shell_segments_outside_quotes(cand) or ():
            expanded = _cmd_for_expansions(seg)
            prev = prev_seg
            prev_seg = seg
            if expanded:
                handled = True
                if _depth >= 3:
                    return True
                if any(
                    _shell_text_mutation_unresolved(body, _depth=_depth + 1) for body in expanded
                ):
                    return True
                continue
            toks = _tokenize_shell_segment(seg)
            if not toks:
                continue
            idx, verb = _shell_head_verb(toks)
            if not verb:
                continue
            if verb in _MUTATION_OPTIONAL_OPERAND_VERBS:
                handled = True
                continue
            args_tail = toks[idx + 1 :]
            abs_o, rel_o = _shell_operand_tokens(toks, prev_seg=prev, depth=0)
            if abs_o or rel_o:
                handled = True
                continue
            if verb in _SCRIPT_INPLACE_VERBS or verb in ("find", "gfind", "tar", "bsdtar", "gtar", "unzip", "dd"):
                # Conditional verbs only mutate under their write flags; when this segment is not
                # itself mutating it is a read (`tar -tf`, `sed s/a/b/ f`) with no target.
                handled = True
                if _has_mutating_measurement_flag(seg):
                    return True
                continue
            if verb in _XARGS_BINS and not _shell_xargs_command(args_tail):
                handled = True
                continue  # bare `xargs` is `xargs echo`
            if verb in _PATH_OPERAND_VERBS or verb in _XARGS_BINS or verb in _FOREACH_PIPELINE_VERBS or verb in _PS_START_PROCESS_VERBS:
                return True
        if not handled and _WIN_CMD_MUTATING_VERB_RE.search(analyzed["skeleton"]):
            # The command is classified as a mutation (`@rd /s /q …`, an unexpanded `for` body,
            # a spelling the token walk could not attribute) but no verb — and therefore no
            # operand — was resolved. A clamp cannot prove containment, so fail closed.
            return True
    return False


def _shell_path_mutation_unresolved(args: Any) -> bool:
    """True when a path-mutating command was recognised but no write/delete operand resolved.

    A worktree clamp can only prove containment from a target set. A mutating verb that yields no
    operand at all (`find … -delete` whose expression the extractor could not follow, `tar` with a
    generated `-C`, an `xargs` argv prefix with no literal producer, `Start-Process` whose argument
    list rebuilds nothing) therefore cannot be checked: the caller must fail closed instead of
    falling back to "the command's cwd is inside the lane". Read-only verbs and commands that are
    not mutating at all never report unresolved.

    Wrapper bodies are resolved too: a `cmd /c "…"` / `bash -c "…"` payload is the command that
    runs, and a cmd `for %i in (…) do …` loop is rebuilt with each item substituted. A mutation
    spelling this walk cannot attribute at all still reports unresolved rather than trusting cwd.
    """
    text = str(_terminal_command(args) or "")
    if not text:
        return False
    return _shell_text_mutation_unresolved(text)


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
    a worktree clamp needs: `unlink ../repo/src` only names a location outside the lane once it is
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
        for_targets: list[str] = []
        prev_seg = ""
        for seg in _split_shell_segments_outside_quotes(cand) or ():
            expanded = _cmd_for_expansions(seg)
            if expanded and _depth < 3:
                # `cmd /c "for %i in (<dir>) do rd /s /q %i"`: each iteration is the same
                # intent as the literal spelling with the item substituted.
                for body in expanded:
                    for_targets.extend(
                        _terminal_target_paths(
                            {"command": body},
                            scratch_dir=scratch_dir,
                            include_relative=include_relative,
                            base_cwd=eff_cwd or base_cwd,
                            _depth=_depth + 1,
                        )
                    )
                prev_seg = seg
                continue
            abs_ops, rel_ops = _shell_mutating_operands(seg, prev_seg=prev_seg)
            raw_targets.extend(abs_ops)
            raw_relative.extend(rel_ops)
            prev_seg = seg
        if _NODE_INLINE_RE.search(analyzed["skeleton"]):
            # `node -e "fs.rmSync('<path>')"`: the path is a JS string literal, so it resolves
            # against the same cwd as a shell operand would.
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                for lit in _js_inline_targets(chunk):
                    exp_lit = _expand_shell_target(lit, var_map, scratch_dir=scratch_dir)
                    if re.match(r"^[A-Za-z]:[\\/]", exp_lit) or exp_lit.startswith(("/", "\\\\", "~")):
                        raw_targets.append(exp_lit)
                    else:
                        raw_relative.append(exp_lit)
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
        targets.extend(for_targets)
    return list(dict.fromkeys(t for t in targets if t))


# ── Opaque shell execution (fail-closed lane policy) ─────────────────────────
# A worktree-isolated lane and a path-clamped caller are judged by the argv the guard can
# parse. Shell constructs that hand code to a later evaluation stage — grouping, subshells,
# control keywords, `eval`/`source`/`.`, stdin interpreters, PowerShell scriptblocks and
# inline `-c`/`-e` code — have no argv to resolve, so the whole command is refused instead
# of being silently classified as inert. Keep this list deliberately small and structural:
# ordinary `&&`/`;` sequences of simple commands stay allowed.
_OPAQUE_EXEC_VERBS = frozenset({"eval", "source", "exec", "iex", "invoke-expression"})
_OPAQUE_CONTROL_KEYWORDS = frozenset(
    {
        "if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done",
        "case", "esac", "select", "function", "coproc",
    }
)
_OPAQUE_SHELL_HEADS = frozenset(
    {"sh", "bash", "zsh", "dash", "fish", "ksh", "mksh", "ash", "powershell", "pwsh", "cmd"}
)
# PowerShell engines whose encoded (`-EncodedCommand`/`-e`/`-enc`) payloads are decoded and read.
_OPAQUE_PS_HEADS = frozenset({"powershell", "pwsh"})
_OPAQUE_INLINE_FLAGS: dict[str, tuple[str, ...]] = {
    "node": ("-e", "--eval", "-p", "--print"),
    "nodejs": ("-e", "--eval", "-p", "--print"),
    "perl": ("-e", "-E"),
    "ruby": ("-e",),
    "php": ("-r",),
    "lua": ("-e",),
    "luajit": ("-e",),
    "bun": ("-e", "--eval"),
}
_OPAQUE_FUNC_DEF_RE = re.compile(r"^\s*(?:function\s+)?[A-Za-z_][A-Za-z0-9_-]*\s*\(\s*\)")
_OPAQUE_PY_HEAD_RE = re.compile(r"^py(?:thon\d*(?:\.\d+)*)?$")


def _shell_mask_quoted(text: str) -> str:
    """Blank quoted spans and backslash escapes while preserving string positions."""
    out = list(str(text or ""))
    quote: str | None = None
    i = 0
    n = len(out)
    while i < n:
        ch = out[i]
        if quote is not None:
            out[i] = " "
            if quote == '"' and ch == "\\" and i + 1 < n:
                out[i + 1] = " "
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out[i] = " "
            i += 1
            continue
        if os.name != "nt" and ch == "\\" and i + 1 < n:
            out[i] = " "
            out[i + 1] = " "
            i += 2
            continue
        i += 1
    return "".join(out)


def _opaque_backtick(text: str) -> bool:
    """True when ``text`` contains a command substitution outside single quotes."""
    quote: str | None = None
    i = 0
    n = len(text)
    is_win = os.name == "nt"
    while i < n:
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if not is_win and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = None
            elif ch == "`":
                # PowerShell backtick escapes (`n, `r, `t, `", ``, `0, `a, `b, `f, `v) are not command substitutions.
                nxt = text[i + 1 : i + 2]
                if is_win and nxt in ('n', 'r', 't', '"', "'", '`', '0', 'a', 'b', 'f', 'v', '\\'):
                    i += 2
                    continue
                return True
            i += 1
            continue
        if not is_win and ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            quote = "'"
        elif ch == '"':
            quote = '"'
        elif ch == "`":
            nxt = text[i + 1 : i + 2]
            if is_win and nxt in ('n', 'r', 't', '"', "'", '`', '0', 'a', 'b', 'f', 'v', '\\'):
                i += 2
                continue
            return True
        i += 1
    return False


def _opaque_subshell(text: str) -> bool:
    """True when a ``(`` starts shell syntax at a command position (not ``$(``/``<(``/array)."""
    mask = _shell_mask_quoted(text)
    for i, ch in enumerate(mask):
        if ch != "(":
            continue
        prev = mask[i - 1] if i else " "
        if prev in "$<>":
            continue  # command substitution / process substitution
        if prev == "(" and i >= 2 and mask[i - 2] == "$":
            continue  # $(( arithmetic
        if prev == "(" or prev.isalnum() or prev in "_-./\\]}=@?*+":
            # function body, array assignment, extglob pattern or a word character
            continue
        if prev in " \t\r\n;&|!({":
            return True
    return False


def _opaque_shell_reads_stdin(toks: list[str], idx: int) -> bool:
    """True when a shell head would execute stdin instead of a named script."""
    args = [str(t) for t in toks[idx + 1 :]]
    if any(a.startswith("<<<") for a in args):
        return True  # here-string: the shell executes its text from stdin
    if any(a in ("--version", "-V", "--help", "-h") for a in args[:1]):
        return False
    for a in args:
        if a.startswith("<<"):
            continue  # heredoc operator; the body was stripped for structural scanning
        if a in ("-c", "--command") or (a.startswith("-") and not a.startswith("--") and "c" in a[1:]):
            return False  # inline -c payload: the existing dispatch classifier reads it
        if a and not a.startswith("-"):
            return False  # a script file is named
    # `sh -`, `bash -s`, `sh -e`, or a bare shell with a heredoc: the program arrives on stdin.
    return True


def _opaque_shell_head_index(toks: list[str], start: int) -> tuple[int, str]:
    """Index/basename of a shell that would execute *toks* (through launchers), else ``(-1, "")``."""
    idx = start
    n = len(toks)
    while idx < n:
        tok = str(toks[idx])
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            idx += 1
            continue
        base = _shell_base_name(tok)
        if base in _OPAQUE_SHELL_HEADS:
            return idx, base
        if base in _WRAPPER_SKIP_BINS:
            nxt = _shell_skip_wrapper(toks, idx, base)
            idx = nxt if nxt > idx else idx + 1
            continue
        break
    return -1, ""


def _opaque_wrapped_verb(toks: list[str], start: int) -> str:
    """First non-wrapper command word (including ``exec``, which ``_shell_head_verb`` skips)."""
    idx = start
    n = len(toks)
    while idx < n:
        base = _shell_base_name(toks[idx])
        if base in _OPAQUE_EXEC_VERBS:
            return base
        if base in _WRAPPER_SKIP_BINS:
            nxt = _shell_skip_wrapper(toks, idx, base)
            idx = nxt if nxt > idx else idx + 1
            continue
        break
    return ""


def _opaque_inline_code(base: str, args: list[str], *, _depth: int = 0) -> str:
    """Label a ``-c``/``-e``/``-EncodedCommand`` inline program for a known interpreter, or ``""``."""
    if _OPAQUE_PY_HEAD_RE.match(base):
        for a in args:
            if a == "-c" or (a.startswith("-") and not a.startswith("--") and "c" in a[1:]):
                return f"inline '{base} -c' code"
        return ""
    if base == "deno" and args and args[0] == "eval":
        return "inline 'deno eval' code"
    if base in _OPAQUE_SHELL_HEADS:
        # `bash -c`, `sh -c`, `powershell -Command`, `cmd /c`: the payload is a
        # program, not an operand. Recursively classify it so wrapping an opaque
        # form in a shell does not launder it, while a simple read-only payload
        # (`bash -c 'git status'`) still passes.
        if base in _OPAQUE_PS_HEADS:
            # `powershell -EncodedCommand <base64>`: the script itself is the payload, so decode it
            # (UTF-16LE) and classify the decoded program. A blob the guard cannot decode is refused
            # outright — an unreadable program can never be verified against the clamp.
            saw_encoded, scripts = _ps_encoded_scripts(args)
            if saw_encoded:
                label = "inline 'powershell -EncodedCommand' payload"
                if _depth >= 3:
                    return f"{label}: nesting too deep to classify"
                for script in scripts:
                    if not script:
                        return f"{label}: undecodable base64"
                    inner = _opaque_shell_reason(script, _depth=_depth + 1)
                    if inner:
                        return f"{label}: {inner}"
                return ""
        payload = ""
        for idx, a in enumerate(args):
            is_c = (
                a in ("-c", "-Command", "-command", "/c", "/C")
                or (a.startswith("-") and not a.startswith("--") and "c" in a[1:])
                or a in ("--command",)
            )
            if is_c and idx + 1 < len(args):
                payload = str(args[idx + 1] or "").strip()
                break
        if payload:
            inner = _opaque_shell_reason(payload, _depth=_depth + 1)
            if inner:
                return f"inline '{base} -c' payload: {inner}"
        return ""
    flags = _OPAQUE_INLINE_FLAGS.get(base)
    if not flags:
        return ""
    short = tuple(f for f in flags if not f.startswith("--"))
    for a in args:
        if a in flags:
            return f"inline '{base} {a}' code"
        if short and a.startswith("-") and not a.startswith("--") and a != "-":
            cluster = a[1:]
            if any(ch in cluster for ch in (f[-1] for f in short)):
                return f"inline '{base} {a}' code"
    return ""


def _split_shell_commands_with_seps(cmd: str) -> list[tuple[str, str]] | None:
    """Split on ``&& || | |& ; &`` and newlines outside quotes, keeping the separator."""
    text = str(cmd or "")
    segs: list[tuple[str, str]] = []
    cur: list[str] = []
    quote: str | None = None
    sep = ""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            cur.append(ch)
            if os.name != "nt" and quote == '"' and ch == "\\" and i + 1 < n:
                cur.append(text[i + 1])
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
        if os.name != "nt" and ch == "\\" and i + 1 < n:
            cur.append(ch)
            cur.append(text[i + 1])
            i += 2
            continue
        if text[i : i + 2] in ("&&", "||", "|&"):
            segs.append((sep, "".join(cur).strip()))
            cur = []
            sep = text[i : i + 2]
            i += 2
            continue
        if ch in (";", "|", "\n"):
            segs.append((sep, "".join(cur).strip()))
            cur = []
            sep = ch
            i += 1
            continue
        if ch == "&":
            if text[i + 1 : i + 2] == ">" or "".join(cur).rstrip().endswith((">", "<")):
                cur.append(ch)
                i += 1
                continue
            segs.append((sep, "".join(cur).strip()))
            cur = []
            sep = "&"
            i += 1
            continue
        cur.append(ch)
        i += 1
    if quote is not None:
        return None
    tail = "".join(cur).strip()
    if tail:
        segs.append((sep, tail))
    return [s for s in segs if s[1]]


def _opaque_segment_reason(
    seg: str, sep_before: str, *, has_heredoc: bool = False, _depth: int = 0
) -> str:
    raw = str(seg or "").strip()
    if not raw:
        return ""
    if _OPAQUE_FUNC_DEF_RE.match(raw):
        return "shell function definition"
    if raw[0] in ("(", ")", "{", "}"):
        return f"shell grouping/subshell '{raw[0]}'"
    if raw[0] == "!" and (len(raw) == 1 or raw[1].isspace() or raw[1] == "("):
        return "negated command '!'"
    toks = _tokenize_shell_segment(raw)
    if toks is None:
        return "unbalanced quoting"
    i = 0
    while i < len(toks) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[i]):
        i += 1
    if i >= len(toks):
        return ""
    first = _shell_base_name(toks[i])
    if first in _OPAQUE_CONTROL_KEYWORDS:
        return f"'{first}' control form"
    shell_idx, shell_base = _opaque_shell_head_index(toks, i)
    head_idx, head = _shell_head_verb(toks)
    wrapped = _opaque_wrapped_verb(toks, i)
    for cand in (first, head, wrapped):
        if cand and cand in _OPAQUE_EXEC_VERBS:
            return f"'{cand}' executes unparsed code"
    if first == "." or head == ".":
        return "'.' executes a file"
    inline_base = shell_base if shell_idx >= 0 else head
    inline_args = (
        [str(t) for t in toks[shell_idx + 1 :]]
        if shell_idx >= 0
        else [str(t) for t in toks[head_idx + 1 :]]
    )
    if inline_base:
        code = _opaque_inline_code(inline_base, inline_args, _depth=_depth)
        if code:
            return code
    if shell_idx >= 0 and _opaque_shell_reads_stdin(toks, shell_idx):
        if sep_before in ("|", "|&"):
            return f"pipe into '{shell_base}' executes stdin"
        if has_heredoc:
            return f"'{shell_base}' executes a stdin script"
    return ""


def _opaque_shell_reason(cmd: str, *, _depth: int = 0) -> str:
    """Reason a clamped caller's command executes unparsed code, or ``""`` when fully parsed.

    This is intentionally a *policy* classifier, not a mutation classifier: a simple,
    fully parsed command (including read-only git and an in-worktree commit) returns ``""``
    no matter what it does. Only the opaque execution forms listed above are labelled.

    A PowerShell ``-EncodedCommand`` blob is decoded and its script classified by this same
    policy, so an encoded ``iex``/``& { … }``/subshell cannot be laundered through base64;
    a blob that does not decode is labelled outright (fail closed).
    """
    text = str(cmd or "")
    if not text.strip():
        return ""
    stripped = _strip_heredoc_bodies(text)
    if _opaque_backtick(stripped):
        return "backtick command substitution"
    if _opaque_subshell(stripped):
        return "subshell '( … )'"
    segs = _split_shell_commands_with_seps(stripped)
    if segs is None:
        return "unbalanced quoting"
    heredoc_bodies = _analyze_shell(text).get("heredoc_bodies") or []
    has_heredoc = bool(heredoc_bodies) or "<<<" in stripped
    for sep, seg in segs:
        reason = _opaque_segment_reason(seg, sep, has_heredoc=has_heredoc, _depth=_depth)
        if reason:
            return reason
    return ""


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
            if os.name != "nt" and quote == '"' and ch == "\\" and i + 1 < n:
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
        if os.name != "nt" and ch == "\\" and i + 1 < n:
            cur.append(ch)
            cur.append(cmd[i + 1])
            i += 2
            continue
        if cmd[i : i + 2] in ("&&", "||"):
            segs.append("".join(cur).strip())
            cur = []
            i += 2
            continue
        if ch == "&":
            # Bare `&` is a command separator (`echo a & rm -rf <dir>`); `>&`/`<&`/`&>` are
            # redirections and stay inside the token.
            if cmd[i + 1 : i + 2] == ">" or "".join(cur).rstrip().endswith((">", "<")):
                cur.append(ch)
                i += 1
                continue
            segs.append("".join(cur).strip())
            cur = []
            i += 1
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
