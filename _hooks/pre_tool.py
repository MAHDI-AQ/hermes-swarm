"""Tool-call envelope repair, role-as-tool interception, and pre_tool_call enforcement gates."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

class _LazyModuleProxy:
    """Resolve a heavy plugin module on first attribute use (FRIC-01).

    ``pre_tool`` is imported into every chat, armed or not; importing ``intent_guard`` eagerly
    pulls in the whole ``_guard`` lexer/AST package for a cold non-swarm session that will never
    call a guard. The proxy keeps the old ``pre_tool._ig.<name>`` surface (tests and hooks
    monkeypatch it) while loading the real module only when a name is actually touched.
    """

    __slots__ = ("_loader", "_module", "_overrides", "_lock")

    def __init__(self, loader: Callable[[], Any]) -> None:
        object.__setattr__(self, "_loader", loader)
        object.__setattr__(self, "_module", None)
        object.__setattr__(self, "_overrides", {})
        object.__setattr__(self, "_lock", threading.Lock())

    def _load(self) -> Any:
        mod = object.__getattribute__(self, "_module")
        if mod is not None:
            return mod
        with object.__getattribute__(self, "_lock"):
            mod = object.__getattribute__(self, "_module")
            if mod is None:
                loader = object.__getattribute__(self, "_loader")
                try:
                    mod = loader()
                except Exception:
                    mod = None
                object.__setattr__(self, "_module", mod)
        return mod

    def __getattr__(self, name: str) -> Any:
        overrides = object.__getattribute__(self, "_overrides")
        if name in overrides:
            return overrides[name]
        mod = self._load()
        return getattr(mod, name) if mod is not None else None

    def __setattr__(self, name: str, value: Any) -> None:
        object.__getattribute__(self, "_overrides")[name] = value

    def __delattr__(self, name: str) -> None:
        object.__getattribute__(self, "_overrides").pop(name, None)

    def loaded(self) -> bool:
        """True once the real module was imported (used by tests/diagnostics)."""
        return object.__getattribute__(self, "_module") is not None


_ig: Any = _LazyModuleProxy(lambda: _import_plugin_module(__package__, "intent_guard"))
_policies = _import_plugin_module(__package__, "policies")
_rs = _import_plugin_module(__package__, "runtime_state")
from .opt_in import (
    _SPAWN_ARG_KEYS, _find_role_as_tool_name, _iter_wrapped_tool_calls, _match_swarm_role_name,
    _parse_json_mapping, _parse_or_repair_json_calls, _unwrap_tool_call,
)
from .tier3_oracle import (
    _ACTIVE_HOOK_TLS, _block_pre_tool_call, _check_tier3_gate, _match_tier3_label, _oracle_tamper_reason,
)
from .telemetry_budget import (
    _args_hash, _check_budget_and_record_span, _consec_err_get, _failure_streak_get,
    classify_tool_activity,
)

#: Extra tool metadata (``{tool_name: {"readOnlyHint": bool}}``) registered by the host or
#: tests, so an MCP tool's own annotations can lift the unknown-tool default.
_TOOL_METADATA: dict[str, Any] = {}
_SHADOW_GIT_MOD: Any = None


def _brain_focus_module(name: str) -> Any:
    """Lazy, fail-safe loader for the Wave 28.5 ``_brain`` focus engines."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, f"_brain.{name}")
    return None


def _middleware_module() -> Any:
    """Lazy, fail-safe loader for the Wave 28.18B ``_hooks.middleware`` surface."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, "_hooks.middleware")
    return None


def register_tool_metadata(names_meta: Mapping[str, Any] | None) -> None:
    """Register per-tool metadata (e.g. MCP ``readOnlyHint``) for the unknown-tool gate."""
    if not isinstance(names_meta, Mapping):
        return
    for raw_name, meta in names_meta.items():
        name = str(raw_name or "").strip()
        if name:
            _TOOL_METADATA[name] = meta


def reset_tool_metadata_for_tests() -> None:
    _TOOL_METADATA.clear()


def _load_shadow_git() -> Any:
    """Load the dependency-free ``_runner/shadow_git`` module without importing ``_runner``.

    ``shadow_git`` imports nothing from the plugin, so loading it straight from its file
    keeps the pre-tool hot path from pulling in the whole runner package.
    """
    global _SHADOW_GIT_MOD
    if _SHADOW_GIT_MOD is not None:
        return _SHADOW_GIT_MOD
    mod: Any = sys.modules.get("hermes_swarm_shadow_git")
    if mod is None:
        with contextlib.suppress(Exception):
            import importlib.util

            path = Path(__file__).resolve().parent.parent / "_runner" / "shadow_git.py"
            spec = importlib.util.spec_from_file_location("hermes_swarm_shadow_git", str(path))
            if spec is not None and spec.loader is not None:
                loaded = importlib.util.module_from_spec(spec)
                sys.modules["hermes_swarm_shadow_git"] = loaded
                spec.loader.exec_module(loaded)
                mod = loaded
    if mod is None:
        with contextlib.suppress(Exception):
            from .._runner import shadow_git as _sg  # type: ignore[import-not-found]

            mod = _sg
    _SHADOW_GIT_MOD = mod
    return mod


def _shadow_bus_roots() -> tuple[str, ...]:
    """Candidate ``<swarm-bus>`` roots a shadow repository may live under."""
    roots: list[str] = []
    env_root = str(os.environ.get("HERMES_SWARM_SHADOW_BUS_ROOT") or "").strip()
    if env_root:
        roots.append(env_root)
    db_env = str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip()
    if db_env:
        roots.append(os.path.dirname(os.path.abspath(db_env)))
    with contextlib.suppress(Exception):
        db_fn = getattr(_rs._bus_mod(), "db_path", None)
        if callable(db_fn):
            db_path = str(db_fn() or "").strip()
            if db_path:
                roots.append(os.path.dirname(os.path.abspath(db_path)))
    return tuple(dict.fromkeys(r for r in roots if r))


def _shadow_git_probe(root: str) -> dict[str, Any] | None:
    """Probe a non-git project root through its registered shadow repo (Wave 2.3)."""
    mod = _load_shadow_git()
    if mod is None:
        return None
    with contextlib.suppress(Exception):
        probe = mod.probe(root, bus_roots=_shadow_bus_roots())
        if isinstance(probe, Mapping) and probe.get("ok"):
            out = dict(probe)
            out.pop("git_dir", None)
            return out
    return None


_WAKE_ACTIONS = frozenset({"wake", "steer", "wait"})
_SCOPE_ACTIONS = frozenset({"open", "plan", "status", "retire", "cancel", "close", "reopen", "suspend", "resume"})
_MEMORY_ACTIONS = frozenset({"put", "query", "verify", "retract"})
_ARTIFACT_ACTIONS = frozenset({"publish", "list", "fetch", "slice", "annotate"})
_TASK_ACTIONS = frozenset({"dag", "claim", "split", "lease", "checkpoint"})
_REVIEW_ACTIONS = frozenset({"open", "critique", "vote", "resolve", "status"})
_HIVE_NAME_HINT_RE = re.compile(r"\b(hive_(?:scope|spawn|post|inbox|submit|memory|artifact|task|review|wake|escalate|claim))\b")


def _is_swarm_or_opted_in(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    if _rs._is_opted_in_ram(sid):
        return True
    return _rs._resolve_swarm_coords(sid) is not None


_PRIMARY_SCOPE_UNRESOLVED_BLOCK_MSG = (
    "[swarm] Primary (orchestrator): this session is armed but its swarm scope could not be resolved "
    "(a rotated compaction or restart can detach the scope binding). Mutating tools stay fail-closed so "
    "the swarm cannot be bypassed. Re-attach with `hive_scope(action='status')`, or leave the swarm with "
    "`hive_scope(action='close')` / `/swarm off` to restore your normal tools."
)


# ── Git isolation guard (GIT-02) ─────────────────────────────────────────────
# Global git options sit between `git` and the subcommand, and git also reads its
# repository location from the environment (GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE/
# GIT_OBJECT_DIRECTORY/GIT_COMMON_DIR) and from shell wrappers (`bash -lc`, `sh -c`,
# `env`, `sudo`, `xargs`, `timeout`). Resolve the *effective* repository from argv AND
# environment before any policy decision: a worktree-isolated caller may only mutate its
# own worktree, and a path-clamped caller may only mutate paths it is allowed to write.
_GIT_BIN_RE = re.compile(r"(?:^|[/\\])git(?:\.exe)?$", re.IGNORECASE)
_GIT_VALUE_OPTS = frozenset(
    {
        "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
        "--super-prefix", "--attr-source", "--list-cmds", "--shallow-file", "--path-format",
    }
)
_GIT_REPO_ENV_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")
_GIT_REPO_ENV_SET = frozenset(_GIT_REPO_ENV_VARS)
_GIT_VAR_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_GIT_UNRESOLVED_RE = re.compile(r"\$|\{\}")
_GIT_EXPORT_BINS = frozenset({"export", "declare", "typeset", "local", "readonly"})
_GIT_SHELL_BINS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish", "pwsh", "powershell", "cmd"})
_GIT_WRAPPER_BINS = frozenset(
    {
        "env", "sudo", "doas", "pkexec", "xargs", "nice", "timeout", "nohup", "time", "stdbuf",
        "ionice", "exec", "command", "builtin", "setsid", "busybox", "chrt",
    }
)
_GIT_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "sudo": frozenset(
        {
            "-u", "--user", "-g", "--group", "-p", "--prompt", "-C", "--close-from", "-h", "--host",
            "-r", "--role", "-t", "--type", "-U", "--other-user", "-T", "--command-timeout", "-D",
            "--chdir", "-R", "--chroot",
        }
    ),
    "doas": frozenset({"-u", "-C"}),
    "pkexec": frozenset({"--user"}),
    "xargs": frozenset(
        {
            "-a", "--arg-file", "-d", "--delimiter", "-E", "--eof", "-I", "-L",
            "--max-lines", "-n", "--max-args", "-P", "--max-procs", "-s", "--max-chars",
            "--process-slot-var",
        }
    ),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "ionice": frozenset({"-c", "-n"}),
    "chrt": frozenset({"-p"}),
}
_GIT_WRITE_SUBS = frozenset(
    {
        "add", "commit", "checkout", "restore", "switch", "reset", "clean", "rm", "mv", "merge",
        "rebase", "cherry-pick", "revert", "apply", "am", "stash", "pull", "push", "worktree",
        "submodule", "branch", "tag", "remote", "config", "update-ref", "symbolic-ref", "pack-refs",
        "gc", "prune", "notes", "replace", "filter-branch", "filter-repo",
    }
)
_GIT_UNVERIFIABLE_SUBS = frozenset(
    {
        "merge", "rebase", "cherry-pick", "revert", "reset", "clean", "stash", "pull", "worktree",
        "submodule", "gc", "prune", "filter-branch", "filter-repo", "update-ref", "symbolic-ref",
        "pack-refs", "notes", "replace",
    }
)
_GIT_PROTECTED_REFS = frozenset({"main", "master"})
# Wrappers that run git with an argv this guard only sees a *prefix* of. `xargs` appends the
# words it reads from stdin, `parallel`/`sem` append each `:::`/stdin item, `find -exec`
# appends every matched `{}` path, and a shell with no `-c` and no script file executes text
# another command produced. The parsed prefix is not the executed command line, so the
# invocation is treated as unverifiable instead of being silently dropped: a pipeline like
# `printf 'commit -am x' | xargs git -C <root>` would otherwise move project_root's HEAD with
# no latch armed.
_GIT_STDIN_ARGV_BINS = frozenset({"xargs"})
_GIT_JOIN_ARGV_BINS = frozenset({"parallel", "sem"})
_GIT_FIND_BINS = frozenset({"find", "gfind"})
# Command words that execute the shell text they are handed (`eval "git ..."`, `awk
# 'BEGIN{system("git ...")}'`) or a script read from stdin (`source`, `.`). Their git call is
# invisible to the argv parser, so an embedded mutating git command is fail-closed.
_GIT_OPAQUE_EXEC_BINS = frozenset({"eval", "source", ".", "awk", "gawk", "mawk", "nawk"})
_GIT_TEXT_RE = re.compile(r"\bgit(?:\.exe)?\b", re.IGNORECASE)
_GIT_EMBEDDED_CMD_RE = re.compile(r"git(?:\.exe)?\b[^\n\r|;&\"'`]*", re.IGNORECASE)
# Shell-variable indirection (`G='git -C <root> commit -am x'; $G`, `eval "$G"`,
# `bash -c "$G"`). A command word or wrapper body that is only a variable reference is not
# a token the argv parser can follow, so the assignment is resolved first and, when a value
# cannot be fully resolved, the invocation is kept unverifiable (fail closed).
_GIT_CMD_VAR_RE = re.compile(
    r"^(?:\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*)|env:([A-Za-z_][A-Za-z0-9_]*))"
    r"|%([A-Za-z_][A-Za-z0-9_]*)%)$",
    re.IGNORECASE,
)
_GIT_UNRESOLVED_VAR_RE = re.compile(r"\$(?:\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_]*)")
_GIT_ENVIRON_REF_RE = re.compile(
    r"""ENVIRON\s*\[\s*(['"])([A-Za-z_][A-Za-z0-9_]*)\1\s*\]""", re.IGNORECASE
)
_GIT_WIN_VAR_REF_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")
_GIT_EMBEDDED_WRITE_RE = re.compile(
    r"\bgit(?:\.exe)?\b[^\n|;&]{0,160}?\b(?:add|commit|checkout|switch|restore|reset|clean|rm|mv"
    r"|merge|rebase|cherry-pick|revert|apply|am|stash|pull|push|worktree|submodule|branch|tag"
    r"|remote|config|update-ref|symbolic-ref|pack-refs|gc|prune|notes|replace|filter-branch"
    r"|filter-repo)\b",
    re.IGNORECASE,
)
_GIT_SHORT_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "commit": frozenset({"m", "F", "C", "c", "t", "S", "u"}),
    "tag": frozenset({"m", "F", "u"}),
    "branch": frozenset({"m", "c", "C", "u", "t"}),
    "checkout": frozenset({"b", "B"}),
    "switch": frozenset({"c", "C"}),
    "restore": frozenset({"s"}),
    "stash": frozenset({"m"}),
    "notes": frozenset({"m", "F"}),
    "log": frozenset({"n"}),
    "merge": frozenset({"m", "F", "s"}),
}
# Subcommands whose arguments this guard models. A subcommand outside this set may be a
# user-configured alias (`~/.gitconfig`), whose body the guard cannot read: such calls stay
# allowed but arm the project_root snapshot, so a committing alias is still latched.
_GIT_KNOWN_SUBS = _GIT_WRITE_SUBS | frozenset(
    {
        "status", "log", "diff", "show", "rev-parse", "cat-file", "ls-files", "ls-tree", "describe",
        "blame", "shortlog", "help", "version", "name-rev", "merge-base", "for-each-ref", "reflog",
        "whatchanged", "grep", "count-objects", "fsck", "var", "check-ignore", "check-attr",
        "verify-commit", "verify-tag", "show-ref", "cherry", "range-diff", "show-branch",
        "rev-list", "diff-tree", "diff-index", "diff-files", "hash-object", "archive", "bundle",
        "format-patch", "request-pull", "show-index", "unpack-file", "check-ref-format",
        "column", "credential", "difftool", "mergetool", "pager", "rerere", "send-email",
        "sh-i18n", "sh-setup", "stripspace", "svn", "web--browse", "citool", "gui",
    }
)

# Post-tool integrity net: watch the project root while a lane or a path-clamped caller runs a
# mutating tool. The static guard cannot see every route (a repo alias, `python -c`, a script the
# lane wrote), so the plugin also asserts that project_root's HEAD and working tree are unchanged
# outside the caller's claimed paths.
_GIT_INTEGRITY_LOCK = threading.Lock()
_GIT_INTEGRITY_WATCH: dict[str, dict[str, Any]] = {}
_GIT_INTEGRITY_ESCAPES: dict[str, dict[str, Any]] = {}
_GIT_INTEGRITY_WATCH_TTL_S = 300.0
_GIT_INTEGRITY_ESCAPE_TTL_S = 900.0
_GIT_INTEGRITY_WATCH_CAP = 128
_GIT_INTEGRITY_ESCAPES_CAP = 256
_GIT_ENV_SCRUB_RE = re.compile(
    r"^GIT_(?:DIR|WORK_TREE|INDEX_FILE|OBJECT_DIRECTORY|COMMON_DIR|CEILING_DIRECTORIES"
    r"|ALTERNATE_OBJECT_DIRECTORIES|NAMESPACE|PREFIX|SUPER_PREFIX|CONFIG|EXEC_PATH)$",
    re.IGNORECASE,
)
_PROJECT_ROOT_ESCAPE_REASON = "project_root_escape"


def _git_basename(tok: str) -> str:
    s = str(tok or "").strip().strip("'\"")
    s = s.replace("\\", "/").rsplit("/", 1)[-1]
    low = s.lower()
    return low[:-4] if low.endswith(".exe") else low


def _git_expand_token(raw: str, var_map: Mapping[str, str]) -> str:
    val = str(raw or "")
    if not val or "$" not in val:
        return val

    def _sub(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2) or ""
        got = var_map.get(name)
        return str(got) if got is not None else m.group(0)

    return _GIT_VAR_REF_RE.sub(_sub, val)


def _git_env_assignment(tok: str) -> tuple[str, str] | None:
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", str(tok or ""), re.DOTALL)
    return (m.group(1), m.group(2)) if m else None


def _git_ps_env_assignment(tok: str) -> tuple[str, str] | None:
    m = re.match(r"^\$env:([A-Za-z_][A-Za-z0-9_]*)=(.*)$", str(tok or ""), re.DOTALL | re.IGNORECASE)
    return (m.group(1), m.group(2)) if m else None


def _git_segments(cmd: str) -> list[tuple[str, list[str]]] | None:
    """Split a shell command into ``(raw_segment, tokens)`` pairs (None when quoting is unbalanced)."""
    segs = _ig._split_shell_segments_outside_quotes(cmd)
    if segs is None:
        return None
    out: list[tuple[str, list[str]]] = []
    for seg in segs:
        toks = _ig._tokenize_shell_segment(seg)
        if toks:
            out.append((seg, toks))
    return out


def _git_alias_entry(val: str) -> dict[str, Any] | None:
    """Parse ``-c alias.<name>=<body>`` into an entry the resolver can follow.

    A ``!`` body is *shell*, not a git subcommand: its whole text is kept so the nested
    git calls (or the opaque shell work) can be classified instead of taking its first word.
    """
    s = str(val or "").strip()
    if not s.lower().startswith("alias."):
        return None
    name, _eq, body = s[6:].partition("=")
    name = name.strip().lower()
    body = body.strip()
    if not name or not body:
        return None
    if body.startswith("!"):
        shell = body[1:].strip()
        return {"name": name, "kind": "shell", "body": shell} if shell else None
    toks = [str(t) for t in (_ig._tokenize_shell_segment(body) or []) if str(t)]
    return {"name": name, "kind": "git", "tokens": toks} if toks else None


# A `!` alias body is a shell script the argv parser cannot follow. Only the command words
# that are *provably* non-mutating and non-dispatching may appear in one: the git calls
# themselves, a directory move, an environment export, and a short list of text/status
# builtins whose only effect is stdout. Every other command word — `eval`, `exec`, a
# subshell, `source`/`.`, a wrapper this guard does not model, or anything unknown — is
# opaque, so it is treated as a write. Fail closed: an alias body must not become a hole.
_ALIAS_BENIGN_BINS = frozenset(
    {
        "echo", "printf", "true", "false", ":", "pwd", "test", "[", "]",
        "ls", "cat", "head", "tail", "wc", "grep", "rg", "stat", "sort", "uniq",
        "cut", "tr", "basename", "dirname", "readlink", "realpath", "which", "whereis",
        "date", "whoami", "id", "uname", "sleep", "exit", "set", "unset", "shift",
        "wait", "jobs", "type", "hash", "return", "break", "continue",
    }
)
# Text that runs code the tokenizer never sees — command substitution, a subshell, or
# process substitution — is opaque even behind a benign command word (see
# ``_alias_segment_is_opaque``).


def _alias_segment_is_opaque(seg: str) -> bool:
    """True when a ``!`` alias body segment can run code the static classifier cannot read."""
    raw = str(seg or "")
    if "<(" in raw or ">(" in raw or "$(" in raw or "`" in raw:
        return True
    head = raw.lstrip()
    return head.startswith(("(", "{", "$"))


def _alias_body_unresolved_write(body: str) -> bool:
    """True when a ``!`` alias body writes, or runs anything its own git calls cannot explain.

    ``!git status && touch <root>/x`` hides a filesystem write next to a harmless git command;
    only the git segments are resolvable, so any other segment is unresolved. A shell body may
    also hide *all* of its work behind an opaque command word — ``!eval "git commit -am x"``,
    ``!(git commit -am x)``, ``!source esc.sh`` — where no segment looks mutating on its own
    but the body can reach any path the caller can. Those fail closed too: the only bodies
    this returns False for are the ones built from resolved git calls plus provably inert
    commands (see ``_ALIAS_BENIGN_BINS``).
    """
    text = str(body or "").strip()
    if not text:
        return False
    segs = _ig._split_shell_segments_outside_quotes(text)
    if segs is None:
        return True
    for seg in segs:
        toks = _ig._tokenize_shell_segment(seg) or []
        if not toks:
            continue
        i = 0
        while i < len(toks):
            tok = toks[i]
            if _git_env_assignment(tok) or _git_ps_env_assignment(tok):
                i += 1
                continue
            base_tok = _git_basename(tok)
            if base_tok in _GIT_WRAPPER_BINS:
                nxt, _chdir = _git_wrapper_advance(toks, i, base_tok, {})
                i = nxt if nxt > i else i + 1
                continue
            break
        if i >= len(toks):
            continue
        base = _git_basename(toks[i])
        seg_redirect = bool(_ig._analyze_shell(seg)["has_redirect"])
        if base == "git":
            # the nested invocation list resolves each git call (and its files) on its own
            if seg_redirect:
                return True
            continue
        if base in ("cd", "pushd", "popd", "chdir") or base in _GIT_EXPORT_BINS:
            if seg_redirect:
                return True
            continue
        if base in _ALIAS_BENIGN_BINS:
            # Inert stdout/status command: still opaque if it hides executable text.
            if seg_redirect or _alias_segment_is_opaque(seg) or _ig._is_mutating_terminal_text(seg):
                return True
            continue
        # `eval` / `exec` / `source` / `.` / a subshell / an unmodelled wrapper / any unknown
        # command word: the body can do anything, including a commit into project_root.
        return True
    return False


def _git_note_alias(aliases: dict[str, dict[str, Any]], val: str) -> None:
    """Record ``-c alias.<name>=<cmd>`` so a mutating alias cannot hide its subcommand."""
    entry = _git_alias_entry(val)
    if entry:
        aliases[str(entry["name"])] = entry


def _git_resolve_alias(
    name: str, aliases: Mapping[str, Mapping[str, Any]], depth: int = 0
) -> tuple[str, list[str], str]:
    """Follow ``alias.<name>`` indirection: ``(subcommand, prepended args, shell body)``."""
    entry = aliases.get(str(name or "").strip().lower())
    if not entry or depth > 4:
        return name, [], ""
    if str(entry.get("kind") or "") == "shell":
        return "", [], str(entry.get("body") or "")
    toks = [str(t) for t in (entry.get("tokens") or []) if str(t)]
    if not toks:
        return name, [], ""
    sub = _git_basename(toks[0])
    tail = toks[1:]
    if sub in aliases:
        nested_sub, nested_args, nested_shell = _git_resolve_alias(sub, aliases, depth + 1)
        if nested_shell:
            return "", [], nested_shell
        return nested_sub, [*nested_args, *tail], ""
    return sub, tail, ""


def _git_normalize_args(sub: str, args: list[str]) -> list[str]:
    """Expand clustered short options so every flag check sees each flag.

    getopt lets a caller cluster single-letter flags, so `git commit -am x` is exactly
    `git commit -a -m x`. A check looking for the literal token `-a` misses the cluster,
    which made an all-files commit look like an index-only commit. The first option that takes
    a value swallows the rest of its cluster, exactly like getopt.
    """
    value_flags = _GIT_SHORT_VALUE_FLAGS.get(str(sub or "").strip().lower(), frozenset())
    out: list[str] = []
    for raw in args:
        a = str(raw)
        if len(a) < 3 or not a.startswith("-") or a.startswith("--"):
            out.append(a)
            continue
        body = a[1:]
        for pos, ch in enumerate(body):
            out.append(f"-{ch}")
            if ch in value_flags:
                rest = body[pos + 1 :]
                if rest:
                    out.append(rest)
                break
    return out


def _git_args_request_all(args: list[str]) -> bool:
    """True when a commit argv asks for the whole working tree (`-a`, `-am`, `--all`)."""
    for raw in args:
        a = str(raw)
        if a == "--all":
            return True
        if a.startswith("-") and not a.startswith("--") and "a" in a[1:]:
            return True
    return False


def _git_parse_args(args: list[str], *, allow_empty_sub: bool = False) -> dict[str, Any] | None:
    """Parse ``git [global opts] <subcommand> [args]`` from the tokens after the git binary."""
    dash_c: list[str] = []
    work_tree = ""
    git_dir = ""
    sub = ""
    sub_args: list[str] = []
    aliases: dict[str, dict[str, Any]] = {}
    i = 0
    while i < len(args):
        a = args[i]
        if not sub:
            if a == "--":
                if i + 1 < len(args):
                    sub = args[i + 1]
                    i += 2
                    continue
                break
            if a in _GIT_VALUE_OPTS:
                val = args[i + 1] if i + 1 < len(args) else ""
                if a == "-C":
                    dash_c.append(val)
                elif a == "--work-tree":
                    work_tree = val
                elif a == "--git-dir":
                    git_dir = val
                elif a == "-c":
                    _git_note_alias(aliases, val)
                i += 2
                continue
            if a.startswith("--work-tree="):
                work_tree = a.split("=", 1)[1]
                i += 1
                continue
            if a.startswith("--git-dir="):
                git_dir = a.split("=", 1)[1]
                i += 1
                continue
            if a.startswith("-c") and not a.startswith("--") and len(a) > 2:
                _git_note_alias(aliases, a[2:])
                i += 1
                continue
            if a.startswith("-"):
                i += 1
                continue
            sub = a
            i += 1
            continue
        sub_args.append(a)
        i += 1
    if not sub:
        if not allow_empty_sub:
            return None
        # A prefix whose subcommand (and remaining words) arrive from stdin/`:::`/`find`:
        # keep the global options so `-C`/`--git-dir`/`GIT_DIR` still resolve the repository.
        return {
            "sub": "",
            "raw_sub": "",
            "args": [],
            "raw_args": [],
            "dash_c": dash_c,
            "work_tree": work_tree,
            "git_dir": git_dir,
            "shell_alias": "",
        }
    low = sub.lower()
    resolved, alias_args, alias_shell = low, [], ""
    if low in aliases:
        resolved, alias_args, alias_shell = _git_resolve_alias(low, aliases)
    all_args = [*alias_args, *sub_args]
    return {
        "sub": resolved,
        "raw_sub": sub,
        "args": _git_normalize_args(resolved, all_args) if resolved else all_args,
        "raw_args": all_args,
        "dash_c": dash_c,
        "work_tree": work_tree,
        "git_dir": git_dir,
        "shell_alias": alias_shell,
    }


def _git_wrapper_advance(
    tokens: list[str], idx: int, bin_name: str, var_map: Mapping[str, str]
) -> tuple[int, str]:
    """Skip a wrapper binary and its options; return (next token index, ``env -C`` dir)."""
    flags = _GIT_WRAPPER_VALUE_FLAGS.get(bin_name, frozenset())
    i = idx + 1
    chdir = ""
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            i += 1
            break
        if bin_name == "env" and (tok in ("-C", "--chdir") or tok.startswith("--chdir=")):
            if tok.startswith("--chdir="):
                chdir = tok.split("=", 1)[1]
                i += 1
            else:
                chdir = tokens[i + 1] if i + 1 < len(tokens) else ""
                i += 2
            continue
        if tok.startswith("-") and tok != "-":
            if tok in flags and i + 1 < len(tokens):
                i += 2
                continue
            if bin_name == "xargs" and (
                (tok.startswith("-I") and len(tok) > 2)
                or tok in ("-i", "--replace")
                or tok.startswith("--replace=")
            ):
                i += 1
                continue
            i += 1
            continue
        if bin_name == "timeout" and re.match(r"^[0-9]", tok):
            i += 1
            continue
        break
    return i, _git_expand_token(chdir, var_map)


def _git_shell_script(tokens: list[str], idx: int, bin_name: str) -> str | None:
    """Return the ``-c`` script of a shell wrapper, or None when the target is a file."""
    n = len(tokens)
    i = idx + 1
    c_flag = False
    while i < n:
        tok = tokens[i]
        is_flag = tok.startswith("-") and tok != "-"
        if bin_name == "cmd":
            low = tok.lower().lstrip("/-")
            if low in ("c", "k"):
                return " ".join(tokens[i + 1 :]) if i + 1 < n else None
            if is_flag or tok.startswith("/"):
                i += 1
                continue
            return None
        if bin_name in ("pwsh", "powershell"):
            low = tok.lower().lstrip("/-")
            if low in ("command", "c"):
                return " ".join(tokens[i + 1 :]) if i + 1 < n else None
            if low in ("encodedcommand", "e", "ec"):
                return None
            if is_flag:
                i += 1
                continue
            return None
        if is_flag:
            low = tok.lstrip("-").lower()
            if low in ("o", "+o"):
                i += 2  # `bash -o pipefail -c ...`
                continue
            if low == "c" or re.fullmatch(r"[a-z]*c[a-z]*", low or ""):
                c_flag = True
            i += 1
            continue
        if c_flag:
            return tok
        return None
    return None


def _git_shell_reads_stdin(tokens: list[str], idx: int) -> bool:
    """True when a shell takes its script from stdin (``sh``, ``sh -s``, ``sh -``), not ``-c`` / a file."""
    i = idx + 1
    while i < len(tokens):
        tok = str(tokens[i])
        if tok == "-":
            return True  # `sh -` / `bash -`: read the program from stdin
        if tok.startswith("-") and tok != "-":
            low = tok.lstrip("-").lower()
            if low in ("c", "command") or re.fullmatch(r"[a-z]*c[a-z]*", low or ""):
                return False
            if low in ("o", "+o"):
                i += 2  # `bash -o pipefail -s`
                continue
            i += 1
            continue
        return False
    return True


def _git_join_tokens(tokens: list[str]) -> str:
    """Rebuild a shell command line from tokens so it can be parsed again."""
    parts: list[str] = []
    for raw in tokens:
        s = str(raw)
        if not s:
            continue
        if re.fullmatch(r"[A-Za-z0-9_@%+=:,./\\-]+", s):
            parts.append(s)
        else:
            parts.append("'" + s.replace("'", "'\\''") + "'")
    return " ".join(parts)


def _git_maybe_hidden(cmd: str) -> bool:
    """Cheap gate: the command may name git literally or hide it behind a shell variable."""
    text = str(cmd or "")
    if not text.strip():
        return False
    low = text.lower()
    return "git" in low or "$" in text or "environ" in low


def _git_lookup_var(var_map: Mapping[str, str], name: str) -> str | None:
    raw = str(name or "")
    for key in (raw, raw.upper(), raw.lower()):
        if key in var_map:
            return str(var_map[key])
    return None


def _git_expand_embedded_text(text: str, var_map: Mapping[str, str]) -> str:
    """Resolve shell/awk/Win variable references in executed text so a hidden git call appears."""
    s = str(text or "")
    if not s:
        return s

    def _env_sub(m: re.Match[str]) -> str:
        got = _git_lookup_var(var_map, m.group(2))
        return got if got is not None else m.group(0)

    for _ in range(3):
        prev = s
        s = _GIT_ENVIRON_REF_RE.sub(_env_sub, s)
        s = _GIT_WIN_VAR_REF_RE.sub(
            lambda m: _git_lookup_var(var_map, m.group(1)) or m.group(0), s
        )
        s = _git_expand_token(s, var_map)
        if s == prev:
            break
    return s


def _git_shell_var_map(text: str) -> dict[str, str]:
    """Collect ``NAME=value`` assignments with the shell tokenizer so quoting/escaping is honoured."""
    out: dict[str, str] = {}
    for _raw, toks in (_git_segments(text) or []):
        head = _git_basename(toks[0]) if toks else ""
        i = 1 if head in _GIT_EXPORT_BINS or head == "set" else 0
        while i < len(toks):
            tok = str(toks[i])
            nv = _git_env_assignment(tok)
            pv = _git_ps_env_assignment(tok)
            if nv is None and pv is None:
                break
            name, val = nv if nv is not None else pv
            out[name] = _git_expand_embedded_text(val, out) if ("$" in val or "%" in val) else val
            i += 1
    return out


def _git_awk_assigned_vars(tokens: list[str], idx: int) -> dict[str, str]:
    """Values ``awk -v NAME=value`` puts into the program environment."""
    out: dict[str, str] = {}
    i = idx + 1
    while i < len(tokens):
        tok = str(tokens[i])
        low = tok.lower()
        if tok == "--":
            break
        if low.startswith("--assign="):
            nv = _git_env_assignment(tok.split("=", 1)[1])
            if nv:
                out[nv[0]] = nv[1]
            i += 1
            continue
        if low in ("-v", "--assign"):
            if i + 1 < len(tokens):
                nv = _git_env_assignment(str(tokens[i + 1]))
                if nv:
                    out[nv[0]] = nv[1]
            i += 2
            continue
        if low.startswith("-v") and len(tok) > 2:
            nv = _git_env_assignment(tok[2:])
            if nv:
                out[nv[0]] = nv[1]
            i += 1
            continue
        if low in ("-f", "--file", "-e", "--source") or low.startswith(("--file=", "--source=")):
            i += 1 if "=" in low else 2
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        break
    return out


def _git_opaque_marker(env: Mapping[str, str], anchor: str, via: str) -> dict[str, Any]:
    """An invocation whose executed argv cannot be resolved statically (fail closed)."""
    return {
        "sub": "", "raw_sub": "", "args": [], "dash_c": [], "work_tree": "", "git_dir": "",
        "shell_alias": "", "env": dict(env), "anchor": str(anchor or ""), "argv_supplied": via,
    }


def _git_xargs_replacement(tokens: list[str], idx: int) -> str | None:
    """Replacement string of ``xargs -I STR`` / ``-i[STR]`` / ``--replace[=STR]``, else None."""
    i = idx + 1
    while i < len(tokens):
        tok = str(tokens[i])
        if tok == "--":
            return None
        low = tok.lower()
        if tok.startswith("-I"):
            return tok[2:] if len(tok) > 2 else (str(tokens[i + 1]) if i + 1 < len(tokens) else "")
        if low in ("-i", "--replace"):
            return "{}"
        if low.startswith("--replace="):
            return tok.split("=", 1)[1]
        if low.startswith("-i") and len(tok) > 2:
            return tok[2:]
        if tok.startswith("-") and tok != "-":
            i += 2 if (tok in _GIT_WRAPPER_VALUE_FLAGS.get("xargs", frozenset()) and i + 1 < len(tokens)) else 1
            continue
        return None
    return None


def _git_embedded_commands(text: str) -> list[str]:
    """Git command text found inside a quoted/embedded string (`eval "git ..."`, awk programs)."""
    found: list[str] = []
    for match in _GIT_EMBEDDED_CMD_RE.finditer(str(text or "")):
        cmd = match.group(0).strip()
        if cmd:
            found.append(cmd)
    return found


def _git_opaque_invocations(
    text: str,
    anchor: str,
    env: Mapping[str, str],
    depth: int,
    via: str,
) -> list[dict[str, Any]]:
    """Resolve (or fail closed on) a git command hidden in executed text.

    The text is handed to a shell/`eval`/`awk`, so its git call is not part of the parsed
    argv. Each embedded git command is parsed on its own so `-C`/env redirection is honoured;
    when the text names a mutating git command the guard cannot resolve, a bare prefix marker
    keeps it unverifiable instead of letting it pass.
    """
    out: list[dict[str, Any]] = []
    for cmd in _git_embedded_commands(text):
        for inv in _iter_git_invocations(cmd, anchor, _depth=depth + 1, _base_env=env):
            inv.setdefault("argv_supplied", via)
            out.append(inv)
    if not out and _GIT_EMBEDDED_WRITE_RE.search(str(text or "")):
        out.append(
            {
                "sub": "", "raw_sub": "", "args": [], "dash_c": [], "work_tree": "",
                "git_dir": "", "shell_alias": "", "env": dict(env), "anchor": anchor,
                "argv_supplied": via,
            }
        )
    return out


def _git_find_exec_commands(tokens: list[str], idx: int) -> list[tuple[str, bool]]:
    """Inner command lines of ``find ... -exec/-execdir/-ok ... ;|+`` and whether they use ``{}``.

    ``find`` runs the command once per match and substitutes every ``{}``, so a template with
    a placeholder is only a prefix of the executed argv.
    """
    cmds: list[tuple[str, bool]] = []
    i = idx + 1
    while i < len(tokens):
        tok = str(tokens[i]).lower()
        if tok in ("-exec", "-execdir", "-ok", "-okdir"):
            inner: list[str] = []
            j = i + 1
            while j < len(tokens):
                nxt = str(tokens[j])
                if nxt in (";", "\\;", "+", "\\+"):
                    break
                inner.append(nxt)
                j += 1
            if inner:
                cmds.append((_git_join_tokens(inner), any("{}" in t for t in inner)))
            i = j + 1
            continue
        i += 1
    return cmds


def _git_join_wrapper_commands(tokens: list[str], idx: int) -> list[str]:
    """Command lines ``parallel``/``sem`` will run (template plus ``:::` words)."""
    tail = [str(t) for t in tokens[idx + 1 :]]
    value_flags = frozenset(
        {
            "-a", "--arg-file", "-d", "--delimiter", "-I", "--replace", "-j", "--jobs", "-L",
            "--load", "-n", "--max-args", "-P", "--max-procs", "-S", "--sshlogin", "--joblog",
            "--tmpdir", "--results", "--workdir", "--env", "--tag-string", "--timeout",
        }
    )
    i = 0
    while i < len(tail):
        t = tail[i]
        if t == "--":
            i += 1
            break
        if t.startswith("-") and t != "-":
            i += 2 if (t in value_flags and i + 1 < len(tail)) else 1
            continue
        break
    template = tail[i:]
    if ":::" in template:
        template = template[: template.index(":::")]
    cmds: list[str] = []
    if template:
        cmds.append(_git_join_tokens(template))
        # `parallel 'git -C /r commit -am x' ::: a` passes the whole command as one word.
        cmds.extend(t for t in template if _GIT_TEXT_RE.search(t))
    return cmds


def _git_substitution_bodies(text: str) -> list[str]:
    """Bodies of ``$(…)`` and backtick command substitutions, including quoted/nested ones.

    A command substitution runs its body in a subshell with the caller's cwd and environment,
    so a git call there moves a repository the segment tokenizer never sees:

    * ``G=`git -C <root> commit -am x`; $G`` — backticks are not word characters, but the
      tokenizer keeps them inside the assignment value, so the invocation is invisible;
    * ``echo `git -C <root> commit -am x``` and ``X="$(git -C <root> commit -am x)"`` —
      the substitution sits inside or after a normal command word;
    * nested forms (``X="$(echo `git …`)"``) resolve because each body is parsed again.

    Single quotes suppress substitution (the shell would not run the text), so a body inside
    ``'…'`` is not returned; double-quoted bodies are, exactly like the shell does.
    """
    s = str(text or "")
    n = len(s)
    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < n:
        ch = s[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            quote = "'"
            i += 1
            continue
        if ch == '"':
            quote = None if quote == '"' else '"'
            i += 1
            continue
        if ch == "`":
            j = i + 1
            buf: list[str] = []
            while j < n:
                # Inside backticks a backslash only escapes `` ` ``, `\`, `$` and newline; a
                # Windows path's separators (`C:\Users\…`) must survive verbatim.
                if s[j] == "\\" and j + 1 < n and s[j + 1] in ("`", "\\", "$", "\n"):
                    buf.append(s[j + 1])
                    j += 2
                    continue
                if s[j] == "`":
                    break
                buf.append(s[j])
                j += 1
            if j < n:
                body = "".join(buf).strip()
                if body:
                    out.append(body)
                i = j + 1
                continue
            i += 1
            continue
        if s[i : i + 2] == "$(":
            depth = 1
            j = i + 2
            buf = []
            while j < n:
                c = s[j]
                if c == "\\" and j + 1 < n:
                    buf.append(c)
                    buf.append(s[j + 1])
                    j += 2
                    continue
                if s[j : j + 2] == "$(":
                    depth += 1
                    buf.append("$(")
                    j += 2
                    continue
                if c == "(":
                    depth += 1
                    buf.append(c)
                    j += 1
                    continue
                if c == ")":
                    depth -= 1
                    if depth == 0:
                        break
                    buf.append(c)
                    j += 1
                    continue
                buf.append(c)
                j += 1
            if depth == 0:
                body = "".join(buf).strip()
                if body:
                    out.append(body)
                i = j + 1
                continue
            i += 2
            continue
        i += 1
    return out


def _iter_git_invocations(
    cmd: str, base_cwd: str = "", *, _depth: int = 0, _base_env: Mapping[str, str] | None = None
) -> list[dict[str, Any]]:
    """Yield every git invocation in *cmd*, descending shell/env/sudo/xargs wrappers.

    Each entry is the parsed invocation plus ``env`` (GIT_DIR/GIT_WORK_TREE/GIT_* seen as
    assignments or ``export``-ed earlier in the same command) and ``anchor`` (the cwd the
    invocation actually runs in after ``cd``/``env -C``). ``{"unparseable": True}`` is
    returned instead when quoting cannot be balanced.
    """
    out: list[dict[str, Any]] = []
    text = str(cmd or "")
    if _depth > 3 or not text.strip():
        return out
    segs = _git_segments(text)
    if segs is None:
        return [{"unparseable": True}]
    var_map = dict(_ig._extract_shell_vars(text))
    var_map.update(_git_shell_var_map(text))
    # Every classifier here works on the source text. A variable assignment whose value is a
    # git invocation (`G='git -C <root> commit -am x'; $G`) leaves the actual command time in
    # that value, so the text is expanded before the hidden-command checks below.
    expanded_text = _git_expand_embedded_text(text, var_map)
    # The tool shell inherits the host environment: an ambient GIT_DIR/GIT_WORK_TREE redirects
    # git exactly like an inline assignment does, so it is part of the baseline.
    if _base_env is None:
        sticky_env: dict[str, str] = {
            k: str(os.environ.get(k) or "") for k in _GIT_REPO_ENV_VARS if str(os.environ.get(k) or "").strip()
        }
    else:
        sticky_env = {str(k).upper(): str(v) for k, v in _base_env.items() if str(v or "").strip()}
    anchor = str(base_cwd or "")
    # A shell reading its script from stdin executes text produced elsewhere in this command
    # (`awk '...system("git ...")...' | sh`, `printf 'git commit ...' | bash`): the git call is
    # then nowhere in the argv the guard parses.
    stdin_shell_write = bool(_GIT_EMBEDDED_WRITE_RE.search(expanded_text))
    # Command substitution bodies run in a subshell with this cwd and environment: a git call
    # there (`G=`git -C <root> commit -am x`; $G`, `echo `…``, `X="$(…)"`) is a real invocation
    # the segment tokenizer never sees, so it is parsed and classified on its own.
    if _depth < 3:
        for body in _git_substitution_bodies(text):
            out.extend(_iter_git_invocations(body, anchor, _depth=_depth + 1, _base_env=sticky_env))
    for raw, toks in segs:
        first = _git_basename(toks[0])
        if first in ("cd", "pushd", "popd", "chdir"):
            moved = _ig._extract_shell_cd(raw, base_cwd=anchor)
            if moved:
                anchor = moved
            continue
        if first in _GIT_EXPORT_BINS:
            for tok in toks[1:]:
                nv = _git_env_assignment(tok)
                if nv is not None and nv[0].upper() in _GIT_REPO_ENV_SET:
                    sticky_env[nv[0].upper()] = _git_expand_token(nv[1], var_map)
            continue
        env = dict(sticky_env)
        seg_anchor = anchor
        i = 0
        while i < len(toks):
            tok = toks[i]
            nv = _git_env_assignment(tok)
            if nv is not None:
                if nv[0].upper() in _GIT_REPO_ENV_SET:
                    env[nv[0].upper()] = _git_expand_token(nv[1], var_map)
                i += 1
                continue
            pnv = _git_ps_env_assignment(tok)
            if pnv is not None:
                if pnv[0].upper() in _GIT_REPO_ENV_SET:
                    sticky_env[pnv[0].upper()] = _git_expand_token(pnv[1], var_map)
                    env[pnv[0].upper()] = sticky_env[pnv[0].upper()]
                i += 1
                continue
            # Shell-variable indirection at the command word: `G='git ...'; $G`, `"$G"`,
            # `${G}`. Resolve the assignment and parse the value as the command line it becomes;
            # an unassigned command word is an argv the parser cannot see, so it stays opaque.
            m_cmd_var = _GIT_CMD_VAR_RE.match(str(tok))
            if m_cmd_var is not None:
                vname = next((str(g) for g in m_cmd_var.groups() if g), "")
                resolved = _git_lookup_var(var_map, vname)
                if resolved is not None and resolved.strip() and resolved.strip() != str(tok):
                    repl_toks = list(_ig._tokenize_shell_segment(resolved) or [resolved])
                    toks = [*toks[:i], *repl_toks, *toks[i + 1:]]
                    continue
                out.append(_git_opaque_marker(env, seg_anchor, "variable command word"))
                break
            if "$" in str(tok):
                expanded_tok = _git_expand_token(str(tok), var_map)
                if expanded_tok != str(tok) and expanded_tok.strip():
                    repl_toks = list(_ig._tokenize_shell_segment(expanded_tok) or [expanded_tok])
                    toks = [*toks[:i], *repl_toks, *toks[i + 1:]]
                    continue
                if (
                    str(tok).startswith(("$", "%"))
                    and "/" not in str(tok) and "\\" not in str(tok)
                ):
                    out.append(_git_opaque_marker(env, seg_anchor, "variable command word"))
                    break
            base = _git_basename(tok)
            if base in _GIT_SHELL_BINS:
                script = _git_shell_script(toks, i, base)
                if script:
                    # `bash -lc "$G"` / `sh -c "$G"`: the script token can itself be a variable
                    # assigned to a git invocation, so resolve it before classifying.
                    script_exp = _git_expand_embedded_text(script, var_map)
                    out.extend(
                        _iter_git_invocations(script_exp, seg_anchor, _depth=_depth + 1, _base_env=env)
                    )
                elif stdin_shell_write and _git_shell_reads_stdin(toks, i):
                    # The shell runs whatever the pipeline produced; a mutating git command in
                    # that text makes the whole segment unverifiable (fail closed).
                    out.extend(
                        _git_opaque_invocations(expanded_text, seg_anchor, env, _depth, f"{base} -c <stdin>")
                    )
                elif _GIT_UNRESOLVED_VAR_RE.search(_git_expand_embedded_text(raw, var_map)):
                    # `bash "$G"`: the script file (or its argv) is only known at run time.
                    out.append(_git_opaque_marker(env, seg_anchor, f"{base} variable"))
                break
            if base in _GIT_FIND_BINS:
                for chunk, placeholder in _git_find_exec_commands(toks, i):
                    for found in _iter_git_invocations(
                        chunk, seg_anchor, _depth=_depth + 1, _base_env=env
                    ):
                        if placeholder:
                            found.setdefault("argv_supplied", "find -exec")
                        out.append(found)
                break
            if base in _GIT_JOIN_ARGV_BINS:
                for chunk in _git_join_wrapper_commands(toks, i):
                    for found in _iter_git_invocations(
                        chunk, seg_anchor, _depth=_depth + 1, _base_env=env
                    ):
                        found.setdefault("argv_supplied", base)
                        out.append(found)
                break
            if base in _GIT_OPAQUE_EXEC_BINS:
                # `eval "$G"`, `awk 'BEGIN{system("git ... " ENVIRON["SUB"])}'`, `source esc.sh`:
                # the text is executed, so its variables (shell/awk/Win) are resolved first; a
                # body that still hides a git command behind an unresolved value stays opaque.
                scan_map = dict(var_map)
                if base in ("awk", "gawk", "mawk", "nawk"):
                    scan_map.update(_git_awk_assigned_vars(toks, i))
                scan_text = _git_expand_embedded_text(raw, scan_map)
                if _GIT_EMBEDDED_WRITE_RE.search(scan_text):
                    out.extend(_git_opaque_invocations(scan_text, seg_anchor, env, _depth, f"{base} text"))
                elif _GIT_TEXT_RE.search(scan_text):
                    for embedded in _git_embedded_commands(scan_text):
                        out.extend(
                            _iter_git_invocations(embedded, seg_anchor, _depth=_depth + 1, _base_env=env)
                        )
                elif _GIT_UNRESOLVED_VAR_RE.search(scan_text):
                    out.append(_git_opaque_marker(env, seg_anchor, f"{base} variable text"))
                break
            if base in _GIT_WRAPPER_BINS:
                nxt, chdir = _git_wrapper_advance(toks, i, base, var_map)
                if chdir:
                    moved = _git_resolve_path(
                        Path(_ig._from_msys_drive_path(seg_anchor)).resolve(strict=False) if seg_anchor else None,
                        chdir,
                    )
                    if moved is not None:
                        seg_anchor = str(moved)
                if base in _GIT_STDIN_ARGV_BINS:
                    repl = _git_xargs_replacement(toks, i)
                    tail = [str(t) for t in toks[nxt:]] if nxt < len(toks) else []
                    if repl and any(repl in t for t in tail):
                        # `xargs -I % sh -c 'git -C <root> %'`: the input line replaces every
                        # `%`, so the executed git argv is not the template the parser saw.
                        for found in _iter_git_invocations(
                            _git_join_tokens(tail), seg_anchor, _depth=_depth + 1, _base_env=env
                        ):
                            found.setdefault("argv_supplied", f"{base} -I")
                            out.append(found)
                        break
                if base in _GIT_STDIN_ARGV_BINS and nxt < len(toks) and (
                    _git_basename(toks[nxt]) == "git"
                    or _GIT_BIN_RE.match(str(toks[nxt]).replace("\\", "/"))
                ):
                    # `xargs` appends the words it read from stdin after this argv: the
                    # subcommand and pathspecs the guard parsed are only a prefix of what runs.
                    parsed_in = _git_parse_args(toks[nxt + 1 :], allow_empty_sub=True) or {
                        "sub": "", "raw_sub": "", "args": [], "dash_c": [], "work_tree": "",
                        "git_dir": "", "shell_alias": "",
                    }
                    parsed_in["env"] = dict(env)
                    parsed_in["anchor"] = seg_anchor
                    parsed_in["argv_supplied"] = base
                    out.append(parsed_in)
                    break
                i = nxt if nxt > i else i + 1
                continue
            if base == "git" or _GIT_BIN_RE.match(str(tok).replace("\\", "/")):
                parsed = _git_parse_args(toks[i + 1 :])
                if parsed:
                    parsed["env"] = dict(env)
                    parsed["anchor"] = seg_anchor
                    out.append(parsed)
                    body = str(parsed.get("shell_alias") or "")
                    if body:
                        # A `!` alias body runs through the shell with the parent git's cwd and
                        # environment: resolve that body's own git calls instead of trusting its
                        # first word. No resolvable git call => the body is opaque shell work.
                        nested = _iter_git_invocations(
                            body, _git_alias_anchor(parsed, seg_anchor), _depth=_depth + 1, _base_env=env,
                        )
                        out.extend(nested)
                break
            break
    return out


def _git_sub_is_mutating(sub: str, args: list[str]) -> bool:
    sub = str(sub or "").strip().lower()
    args = _git_normalize_args(sub, [str(a) for a in args])
    if sub and _GIT_UNRESOLVED_RE.search(sub):
        # A subcommand only known at run time (`git "$CMD" -am x` parses as sub=`$CMD`) cannot
        # be ruled out: fail closed and treat it as a possible mutation.
        return True
    if sub not in _GIT_WRITE_SUBS:
        return False
    if sub == "branch":
        return any(
            a in ("-d", "-D", "-m", "-M", "-c", "-C", "-f", "--force", "-u", "--unset-upstream", "--edit-description")
            or a.startswith("--set-upstream")
            for a in args
        )
    if sub == "tag":
        if any(a in ("-l", "--list", "-v", "--verify", "-n") for a in args) and not any(
            not a.startswith("-") for a in args
        ):
            return False
        return any(a in ("-d", "--delete", "-f", "--force", "-a", "-m", "-s") for a in args) or any(
            not a.startswith("-") for a in args
        )
    if sub == "stash":
        return not args or args[0] not in ("list", "show")
    if sub == "remote":
        return any(a in ("add", "remove", "rm", "rename", "set-url", "prune", "update", "set-head") for a in args)
    if sub == "worktree":
        return bool(args) and args[0] not in ("list",)
    if sub == "submodule":
        return bool(args) and args[0] not in ("status", "summary")
    if sub == "config":
        return not any(a in ("-l", "--list", "--get", "--get-all", "--get-regexp", "--get-urlmatch") for a in args)
    return True


def _git_command_is_mutating(cmd: str) -> bool:
    """True when *cmd* contains any mutating git invocation (env vars and wrappers included)."""
    if not _git_maybe_hidden(cmd):
        return False
    for inv in _iter_git_invocations(cmd):
        if inv.get("unparseable"):
            return True
        if inv.get("argv_supplied"):
            # The executed argv is completed at run time (stdin/`:::`/`find -exec`/embedded
            # text), so a mutating subcommand can appear after the parsed prefix.
            return True
        body = str(inv.get("shell_alias") or "")
        if body and _alias_body_unresolved_write(body):
            # A `!` alias body may hold a write (or opaque exec) the argv parser cannot see;
            # classify the whole invocation so the isolation guard is reached.
            return True
        if _git_sub_is_mutating(str(inv.get("sub") or ""), list(inv.get("args") or [])):
            return True
    return False


def _git_has_unverified_sub(cmd: str) -> bool:
    """True when *cmd* calls a git subcommand (or shell alias body) this guard does not model.

    A ``-c alias.x=!...`` body has no subcommand at all: the argv parser sees ``sub == ""``,
    so it can neither resolve nor rule out a write hidden behind ``eval``/a subshell/an
    unknown command word. Such a body is unverified: it stays allowed for a caller the
    isolation guard does not block outright, but the project_root snapshot must be armed.
    """
    if not _git_maybe_hidden(cmd):
        return False
    for inv in _iter_git_invocations(cmd):
        if inv.get("argv_supplied"):
            # Part of the command line arrives at run time (stdin, `:::`, `find -exec`,
            # embedded text), so the invocation stays unverified even when the parsed prefix
            # looks read-only: the project_root snapshot must be armed.
            return True
        sub = str(inv.get("sub") or "").strip().lower()
        body = str(inv.get("shell_alias") or "").strip()
        if not sub and body and _alias_body_unresolved_write(body):
            return True
        if sub and sub not in _GIT_KNOWN_SUBS:
            return True
    return False


_GIT_COMMIT_VALUE_LONG = frozenset(
    {
        "--message", "--file", "--reuse-message", "--reedit-message", "--author", "--date",
        "--cleanup", "--template", "--fixup", "--squash", "--trailer",
    }
)


def _git_pathspecs(sub: str, args: list[str]) -> list[str]:
    args = _git_normalize_args(sub, [str(a) for a in args])
    if "--" in args:
        return [a for a in args[args.index("--") + 1 :] if a]
    if sub == "commit":
        # `git commit -m msg -- <paths>` and `git commit -m msg <paths>` both land only the
        # listed paths; flags (and their values) are not pathspecs.
        specs: list[str] = []
        skip_next = False
        for a in args:
            if skip_next:
                skip_next = False
                continue
            if a.startswith("--"):
                if a in _GIT_COMMIT_VALUE_LONG:
                    skip_next = True
                continue
            if a.startswith("-") and a != "-":
                if any(ch in a[1:] for ch in ("m", "F", "C", "c", "t", "S", "u")):
                    skip_next = True
                continue
            specs.append(a)
        return specs
    if sub in ("add", "rm", "mv", "restore", "clean"):
        return [a for a in args if a and not a.startswith("-")]
    return []


# ── Script / exec dispatch (GIT-02) ──────────────────────────────────────────
# `sh esc.sh`, `./esc.sh`, `python build.py`, `node b.js`, `make`, `npm test`, `pytest -q`
# run code this guard never reads, so their effects are unverifiable from the command alone.
# They are not "mutating shell" in the byte sense; instead a lane or a path-clamped caller
# gets a project_root snapshot around them, and the post-tool net latches any root change
# that the call's own claims do not cover.
_SCRIPT_INTERP_BINS = frozenset(
    {
        "node", "nodejs", "ruby", "perl", "php", "lua", "luajit", "rscript", "julia", "java",
        "dotnet", "deno", "bun", "tsx", "ts-node", "elixir", "escript", "swift", "groovy", "py",
    }
)
_SCRIPT_PYTHON_RE = re.compile(r"^python\d*(?:\.\d+)*$")
_SCRIPT_RUNNER_BINS = frozenset(
    {
        "make", "gmake", "bmake", "npm", "npx", "pnpm", "yarn", "pytest", "py.test", "tox", "nox",
        "poetry", "pdm", "hatch", "uv", "cargo", "go", "mvn", "mvnw", "gradle", "gradlew", "ant",
        "just", "rake", "task", "invoke", "bundle", "tsc", "eslint", "webpack", "vite", "gulp",
        "grunt", "rollup", "esbuild", "cmake", "ctest", "meson", "ninja", "bazel", "bazelisk",
        "flutter", "dart", "composer", "mix", "stack", "cabal", "lein", "sbt", "xcodebuild",
        "msbuild", "mypy", "ruff", "black", "pylint", "flake8",
    }
)
_SCRIPT_BENIGN_FLAGS = frozenset({"-h", "--help", "-v", "--version", "-version", "--collect-only", "--co"})
_SCRIPT_FILE_EXTS = (
    ".sh", ".bash", ".zsh", ".ksh", ".dash", ".ps1", ".bat", ".cmd",
    ".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".lua", ".r", ".jl",
)


def _script_token_is_file(tok: str) -> bool:
    raw = str(tok or "").strip().strip("'\"")
    if not raw:
        return False
    low = raw.replace("\\", "/").lower()
    return low.endswith(_SCRIPT_FILE_EXTS) or low.startswith(("./", "../", "/", "~/")) or bool(
        re.match(r"^[a-z]:/", low)
    )


def _script_inline_code(tokens: list[str], idx: int) -> str | None:
    """Return inline ``-c``/``-e``/``-Command`` code for an interpreter, else None."""
    i = idx + 1
    while i < len(tokens):
        raw = str(tokens[i])
        low = raw.lower().lstrip("-/")
        if low in ("c", "command", "k", "eval", "e", "p", "print"):
            return str(tokens[i + 1]) if i + 1 < len(tokens) else ""
        if low in ("encodedcommand", "enc"):
            return ""
        if not raw.startswith(("-", "/")):
            return None
        i += 1
    return None


def _script_dispatch_scan(cmd: str, *, paths: list[str] | None = None, _depth: int = 0) -> str:
    """Label the opaque-code dispatch in *cmd* (or ""), collecting dispatched script paths."""
    text = str(cmd or "")
    if _depth > 3 or not text.strip():
        return ""
    segs = _git_segments(text)
    if segs is None:
        return "unparseable"
    for _raw, toks in segs:
        i = 0
        while i < len(toks):
            tok = toks[i]
            if _git_env_assignment(tok) or _git_ps_env_assignment(tok):
                i += 1
                continue
            base = _git_basename(tok)
            if base in ("cd", "pushd", "popd", "chdir") or base in _GIT_EXPORT_BINS:
                break
            if base in _GIT_WRAPPER_BINS:
                i, _chdir = _git_wrapper_advance(toks, i, base, {})
                continue
            if base == "git":
                break  # the git guard resolves git on its own
            tail = [str(t) for t in toks[i + 1 :]]
            if tail and all(t.lower() in _SCRIPT_BENIGN_FLAGS for t in tail):
                break  # `pytest --collect-only`, `make --version`: nothing to run
            if base in _GIT_SHELL_BINS:
                script = _git_shell_script(toks, i, base)
                if script is not None:
                    nested = _script_dispatch_scan(script, paths=paths, _depth=_depth + 1)
                    if nested:
                        return nested
                    if _ig._is_mutating_terminal_text(script) or _git_command_is_mutating(script):
                        return "inline"
                    break
                file_arg = next((t for t in tail if not t.startswith("-")), "")
                if paths is not None and file_arg:
                    paths.append(file_arg)
                return "shell-script"
            if base in _SCRIPT_INTERP_BINS or _SCRIPT_PYTHON_RE.match(base):
                code = _script_inline_code(toks, i)
                if code is not None:
                    nested = _script_dispatch_scan(code, paths=paths, _depth=_depth + 1)
                    if nested:
                        return nested
                    if _ig._is_mutating_terminal_text(code) or _git_command_is_mutating(code):
                        return "inline"
                    break
                file_arg = next((t for t in tail if not t.startswith("-")), "")
                if file_arg:
                    if tail and tail[0] in ("-m", "--module"):
                        return "interpreter-script"  # a module name is not a path to contain
                    if paths is not None:
                        paths.append(file_arg)
                    return "interpreter-script"
                break  # bare/flag-only interpreter: no program to execute
            if base in _SCRIPT_RUNNER_BINS:
                return "runner"
            if _script_token_is_file(tok):
                if paths is not None:
                    paths.append(tok)
                return "script-file"
            break
    return ""


def _script_dispatch_kind(cmd: str) -> str:
    """True-ish label when *cmd* dispatches opaque code a static guard cannot read."""
    return _script_dispatch_scan(cmd)


def _script_dispatch_paths(cmd: str) -> list[str]:
    """Script files a dispatch command names (relative stays relative; cwd resolves later)."""
    found: list[str] = []
    try:
        _script_dispatch_scan(cmd, paths=found)
    except Exception:
        return []
    return list(dict.fromkeys(p for p in found if p))


def _git_resolve_path(cur: Path | None, raw: str) -> Path | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        p = Path(_ig._from_msys_drive_path(txt))
        if p.is_absolute():
            return p.resolve(strict=False)
        return (cur / p).resolve(strict=False) if cur is not None else None
    except Exception:
        return None


def _git_repo_root_from_git_dir(gd: Path) -> Path:
    parts = gd.parts
    if gd.name == ".git":
        return gd.parent
    if len(parts) >= 3 and parts[-2] == "worktrees" and parts[-3] == ".git":
        return Path(*parts[:-3])
    return gd


def _git_root_containing_git(path_obj: Path) -> Path | None:
    """Return the work tree owning the nearest ``.git`` component of *path_obj*."""
    cand = path_obj if path_obj.is_dir() else path_obj.parent
    parts = cand.parts
    lowered = [str(x).lower() for x in parts]
    if ".git" not in lowered:
        return None
    idx = len(lowered) - 1 - lowered[::-1].index(".git")
    rest = lowered[idx + 1 :]
    if rest and rest[0] == "worktrees":
        return None  # a lane's own admin dir is not the project's repository
    return Path(*parts[:idx]) if idx > 0 else None


def _git_effective_repo(parsed: Mapping[str, Any], base_cwd: str) -> dict[str, Any]:
    """Resolve the repository a git invocation actually targets from argv AND git env vars."""
    cur: Path | None = None
    if str(base_cwd or "").strip():
        with contextlib.suppress(Exception):
            cur = Path(_ig._from_msys_drive_path(str(base_cwd))).resolve(strict=False)
    for d in parsed.get("dash_c") or []:
        moved = _git_resolve_path(cur, str(d))
        if moved is not None:
            cur = moved
    env = {str(k).upper(): str(v) for k, v in (parsed.get("env") or {}).items()}
    git_dir_raw = str(parsed.get("git_dir") or env.get("GIT_DIR") or "").strip()
    work_tree_raw = str(parsed.get("work_tree") or env.get("GIT_WORK_TREE") or "").strip()
    explicit_git_dir = ""
    if git_dir_raw:
        gd = _git_resolve_path(cur, git_dir_raw)
        if gd is not None:
            explicit_git_dir = str(gd)
    work_tree = ""
    if work_tree_raw:
        wt = _git_resolve_path(cur, work_tree_raw)
        if wt is not None:
            work_tree = str(wt)
    aux_roots: list[str] = []
    for var in ("GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
        raw = str(env.get(var) or "").strip()
        if not raw:
            continue
        p = _git_resolve_path(cur, raw)
        root = _git_root_containing_git(p) if p is not None else None
        if root is not None:
            aux_roots.append(str(root))
    if work_tree:
        eff = work_tree
    elif explicit_git_dir:
        eff = str(_git_repo_root_from_git_dir(Path(explicit_git_dir)))
    elif aux_roots:
        eff = aux_roots[0]
    else:
        eff = str(cur) if cur is not None else str(base_cwd or "")
    unknown = any(_GIT_UNRESOLVED_RE.search(str(d or "")) for d in (parsed.get("dash_c") or [])) or bool(
        _GIT_UNRESOLVED_RE.search(f"{git_dir_raw} {work_tree_raw}".strip())
    )
    sources: list[str] = []
    if explicit_git_dir:
        sources.append("GIT_DIR" if not str(parsed.get("git_dir") or "").strip() else "--git-dir")
    if work_tree:
        sources.append("GIT_WORK_TREE" if not str(parsed.get("work_tree") or "").strip() else "--work-tree")
    if aux_roots:
        sources.append("GIT_*")
    if parsed.get("dash_c"):
        sources.append("-C")
    return {
        "worktree": eff,
        "git_dir": explicit_git_dir,
        "aux_roots": aux_roots,
        "unknown": unknown,
        "sources": sources or ["cwd"],
    }


def _git_alias_anchor(parsed: Mapping[str, Any], fallback: str) -> str:
    """Directory a ``-c alias.x=!<body>`` shell body runs in: the invocation's work tree."""
    with contextlib.suppress(Exception):
        eff = str(_git_effective_repo(parsed, str(fallback or "")).get("worktree") or "")
        if eff:
            return eff
    return str(fallback or "")


def _path_in_any(target: str, roots: tuple[str, ...]) -> bool:
    if not target or not roots:
        return False
    variants = _ig._realpath_variants(Path(_ig._from_msys_drive_path(target)))
    for root in roots:
        for rv in _ig._realpath_variants(Path(_ig._from_msys_drive_path(root))):
            for tv in variants:
                if tv == rv or tv.is_relative_to(rv):
                    return True
    return False


def _git_changed_paths(repo: str, *, unstaged: bool) -> tuple[bool, list[str]]:
    args = ["diff", "--name-only", "-z"] + ([] if unstaged else ["--cached"])
    cmd = ["git", "-c", "core.longpaths=true", "-C", repo, *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
            env=_hook_git_env(),
        )
    except Exception:
        return False, []
    if proc.returncode != 0:
        return False, []
    rels = [p for p in str(proc.stdout or "").split("\x00") if p.strip()]
    return True, [str(Path(repo) / r) for r in rels]


def _git_isolation_violation(
    cmd: str,
    *,
    base_cwd: str = "",
    target_cwd: str = "",
    project_root: str = "",
    worktree_root: str = "",
    allowed_patterns: tuple[str, ...] = (),
    restricted: bool = False,
) -> tuple[str, list[str]]:
    """Return ``(block_reason, claim_targets)`` for a git command that escapes its lane.

    ``claim_targets`` are absolute paths the command will touch so the claims gate can run on
    them (git commands otherwise produce no write targets at all).
    """
    if not _git_maybe_hidden(cmd):
        return "", []
    anchor_base = str(base_cwd or target_cwd or "")
    invocations = _iter_git_invocations(cmd, anchor_base)
    if any(inv.get("unparseable") for inv in invocations):
        return ("[swarm] Could not parse the git command safely (unbalanced quotes); rewrite it.", [])
    if not invocations:
        return "", []
    proj_vars = (project_root,) if str(project_root or "").strip() else ()
    wt_vars = (worktree_root,) if str(worktree_root or "").strip() else ()
    claim_targets: list[str] = []
    for inv in invocations:
        sub = str(inv.get("sub") or "")
        alias_body = str(inv.get("shell_alias") or "").strip()
        if alias_body and _alias_body_unresolved_write(alias_body):
            # A body may smuggle a direct write, an eval/subshell, or any command the argv
            # parser cannot resolve next to a harmless git call; only the git half is visible.
            # It cannot be checked against any path set, so it is refused for every caller —
            # not just a worktree or path-clamped one.
            where = f" against {project_root!r}" if str(project_root or "").strip() else ""
            return (
                f"[swarm] `git -c alias.<name>=!{alias_body[:80]}` runs a write or opaque command "
                f"(eval/subshell/unknown) that cannot be resolved{where}. Run each command directly, "
                "with literal paths, so it can be checked.",
                claim_targets,
            )
        argv_via = str(inv.get("argv_supplied") or "").strip()
        if argv_via or (sub and _GIT_UNRESOLVED_RE.search(sub)):
            # The executed argv is not the parsed argv: `xargs` appends stdin words,
            # `parallel`/`sem` append `:::` items, `find -exec` appends matched `{}` paths, a
            # stdin shell or `eval`/`awk` runs text built elsewhere, and `git $CMD` resolves
            # its subcommand at run time. A mutating subcommand (and its pathspecs) can appear
            # *after* the prefix the guard saw, so no path set can verify this call.
            repo_v = _git_effective_repo(inv, str(inv.get("anchor") or anchor_base))
            eff_v = str(repo_v.get("worktree") or "")
            eff_v_in_proj = _path_in_any(eff_v, proj_vars)
            eff_v_in_wt = _path_in_any(eff_v, wt_vars) if wt_vars else False
            if str(argv_via).startswith("variable") and (wt_vars or restricted):
                # `$G` as the command word (or as an `eval` / `sh -c` body) is not a token the
                # parser can follow: the variable can hold a `git -C <root> …` at run time, so
                # there is no argv — and no repository — that can be checked statically.
                return (
                    f"[swarm] `{sub or argv_via}` is a variable command word, so the command that "
                    f"would run cannot be checked against your writable paths {list(allowed_patterns)} "
                    f"in the project root {project_root!r}. Write the git command literally, with "
                    "literal paths, so it can be verified.",
                    claim_targets,
                )
            if str(argv_via).endswith((" text", " variable")) and (wt_vars or restricted):
                # `eval`/`awk` executes text the parser cannot see end-to-end, and no `-C` /
                # GIT_DIR could be recovered from it: the target repository is unknown too.
                return (
                    f"[swarm] `{argv_via}` runs a git command built at run time, so neither the "
                    f"command nor its repository can be checked against your writable paths "
                    f"{list(allowed_patterns)} in the project root {project_root!r}. Write the "
                    "git command literally, with literal paths, so it can be verified.",
                    claim_targets,
                )
            if (repo_v.get("unknown") or (eff_v_in_proj and not eff_v_in_wt)) and (wt_vars or restricted):
                detail = (
                    f"`{argv_via}` completes the git command line at run time (stdin, a generated "
                    "list, `find -exec`, or embedded shell text)"
                    if argv_via
                    else f"`git {sub}` resolves its subcommand at run time"
                )
                return (
                    f"[swarm] {detail}, so what it would run cannot be checked against your writable "
                    f"paths {list(allowed_patterns)} in the project root {project_root!r}. Write the "
                    "git command literally, with literal paths, so it can be verified.",
                    claim_targets,
                )
            continue
        if not _git_sub_is_mutating(sub, list(inv.get("args") or [])):
            continue
        repo = _git_effective_repo(inv, str(inv.get("anchor") or anchor_base))
        eff = str(repo.get("worktree") or "")
        eff_in_proj = _path_in_any(eff, proj_vars)
        eff_in_wt = _path_in_any(eff, wt_vars) if wt_vars else False
        via = "/".join(repo.get("sources") or [])
        specs = _git_pathspecs(sub, list(inv.get("args") or []))
        abs_specs = [
            str(_git_resolve_path(Path(eff) if eff else None, s) or (Path(eff) / s if eff else s))
            for s in specs
        ]
        claim_targets.extend(abs_specs)

        if repo.get("unknown") and (wt_vars or restricted):
            return (
                f"[swarm] `git {sub}` resolves its repository through a value that cannot be checked "
                f"statically ({via or 'unresolved path'}). Use a literal absolute path inside your "
                "assigned worktree, or run git from the worktree root.",
                claim_targets,
            )
        if wt_vars and eff_in_proj and not eff_in_wt:
            extra = (
                " Git's own environment variables (GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE / "
                "GIT_OBJECT_DIRECTORY / GIT_COMMON_DIR) and shell wrappers are resolved too."
                if not str(inv.get("dash_c") or [])
                else ""
            )
            return (
                f"[swarm] Git command `git {sub}` targets the project root {project_root!r} "
                f"(resolved via {via or 'cwd'}) from outside your assigned worktree {worktree_root!r}. "
                f"Run git inside the worktree (`git -C {worktree_root} ...`); your branch reaches the "
                "project only through hive_submit / hive_scope(action='integrate'|'close')." + extra,
                claim_targets,
            )
        if wt_vars and sub == "worktree":
            return (
                f"[swarm] `git worktree` lifecycle is owned by the plugin; lane commands must not create "
                f"or remove worktrees (assigned worktree: {worktree_root!r}).",
                claim_targets,
            )
        if wt_vars and sub == "submodule" and not eff_in_wt:
            return (
                f"[swarm] `git submodule` must run inside your assigned worktree {worktree_root!r}.",
                claim_targets,
            )
        if wt_vars and sub == "branch":
            args_l = list(inv.get("args") or [])
            deleting = any(a in ("-d", "-D", "-m", "-M", "-f", "--force") for a in args_l)
            named = [a for a in args_l if not a.startswith("-")]
            if deleting and any(n in _GIT_PROTECTED_REFS for n in named):
                return (
                    f"[swarm] Deleting/forcing protected branch {named!r} is not allowed from a lane worktree.",
                    claim_targets,
                )
        if not restricted or not eff_in_proj:
            continue
        if eff_in_wt:
            continue
        offenders: list[str] = []
        if sub == "commit":
            all_mode = _git_args_request_all(list(inv.get("args") or []))
            staged_ok, staged = _git_changed_paths(eff, unstaged=False)
            changed = list(staged)
            if all_mode:
                # `-a` / `--all` (also clustered as `-am`) lands every modified tracked file,
                # not just the index: judge the unstaged diff too.
                un_ok, unstaged = _git_changed_paths(eff, unstaged=True)
                if not un_ok:
                    staged_ok = False
                changed.extend(unstaged)
            if specs:
                # `git commit -- <pathspec>` lands only the listed paths and ignores the rest of
                # the index, so judging the whole index would false-positive on unrelated staging.
                if not all_mode:
                    spec_ok, spec_unstaged = _git_changed_paths(eff, unstaged=True)
                    if spec_ok:
                        changed.extend(spec_unstaged)
                changed = [
                    p
                    for p in dict.fromkeys(changed)
                    if any(_ig._matches_allowed_target(p, s, project_root=project_root) for s in abs_specs)
                ]
            if not staged_ok:
                return (
                    f"[swarm] Could not verify what `git commit` would land in {project_root!r} under your "
                    f"writable paths {list(allowed_patterns)}; commit from your worktree instead.",
                    claim_targets,
                )
            claim_targets.extend(changed)
            offenders = [
                p
                for p in changed
                if not any(_ig._matches_allowed_target(p, pat, project_root=project_root) for pat in allowed_patterns)
            ]
            if not changed and not allowed_patterns:
                offenders = ["(repository)"]
        elif abs_specs:
            offenders = [
                p
                for p in abs_specs
                if not any(_ig._matches_allowed_target(p, pat, project_root=project_root) for pat in allowed_patterns)
            ]
        elif sub in _GIT_UNVERIFIABLE_SUBS or sub in ("checkout", "switch", "add", "rm", "mv", "apply", "am", "push"):
            return (
                f"[swarm] `git {sub}` in the project root {project_root!r} cannot be verified against your "
                f"writable paths {list(allowed_patterns)}. Add an explicit pathspec inside your claimed paths, "
                "or work in a worktree lane.",
                claim_targets,
            )
        if offenders:
            shown = ", ".join(offenders[:4])
            return (
                f"[swarm] `git {sub}` would modify {shown} outside your writable paths {list(allowed_patterns)} "
                f"in the project root {project_root!r}.",
                claim_targets,
            )
    return "", claim_targets


# ── Post-tool project_root integrity net ─────────────────────────────────────


def _hook_git_env() -> dict[str, str]:
    """Environment for the plugin's own git probes: ambient repo-redirecting GIT_* removed."""
    env = {str(k): str(v) for k, v in os.environ.items() if not _GIT_ENV_SCRUB_RE.match(str(k))}
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return env


def _project_root_probe(root: str) -> dict[str, Any]:
    """Return ``{ok, head, digest, paths}`` for *root*; HEAD plus a tracked/untracked working-tree digest."""
    base = str(_ig._from_msys_drive_path(str(root or ""))).strip()
    empty: dict[str, Any] = {"ok": False, "head": "", "digest": "", "paths": {}, "error": "no project root"}
    if not base or not os.path.isdir(base):
        return empty
    cmd: list[str] = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    kw: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 8.0,
        "check": False,
        "env": _hook_git_env(),
    }
    try:
        head_res = subprocess.run([*cmd, "-C", base, "rev-parse", "HEAD"], **kw)
        if head_res.returncode != 0 or not str(head_res.stdout or "").strip():
            # Wave 2.3: a non-git project root has no HEAD of its own. If the scope opened a
            # separated shadow repository, probe through it so diff previews, tree-sha
            # evidence and undo exist without a `.git` directory in the user's folder.
            shadow = _shadow_git_probe(base)
            if shadow is not None:
                return shadow
            return {**empty, "error": "rev-parse HEAD failed"}
        st_res = subprocess.run([*cmd, "-C", base, "status", "--porcelain=v1", "-z"], **kw)
        if st_res.returncode != 0:
            return {**empty, "error": "git status failed"}
    except Exception as exc:
        return {**empty, "error": str(exc)[:120]}
    entries: dict[str, str] = {}
    toks = [t for t in str(st_res.stdout or "").split("\x00") if t]
    idx = 0
    while idx < len(toks):
        tok = toks[idx]
        idx += 1
        if len(tok) < 4:
            continue
        xy = tok[:2]
        rel = tok[3:]
        if "R" in xy or "C" in xy:
            if idx < len(toks):
                idx += 1
        rel = rel.replace("\\", "/")
        try:
            st = (Path(base) / rel).stat()
            entries[rel] = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            entries[rel] = "missing"
    payload = json.dumps({"head": str(head_res.stdout).strip(), "status": sorted(entries.items())}, sort_keys=True)
    return {
        "ok": True,
        "head": str(head_res.stdout).strip(),
        "digest": hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()[:16],
        "paths": entries,
    }


def _watch_project_root(
    session_id: str,
    tool_call_id: str,
    *,
    project_root: str,
    worktree_root: str,
    claims: list[str],
) -> None:
    """Snapshot project_root before a mutating call from a worktree-isolated caller."""
    sid = str(session_id or "").strip()
    root = str(project_root or "").strip()
    if not sid or not root:
        return
    key = f"{sid}\x00{str(tool_call_id or '')}"
    now = time.monotonic()
    probe = _project_root_probe(root)
    if not probe.get("ok"):
        with _GIT_INTEGRITY_LOCK:
            _GIT_INTEGRITY_WATCH.pop(key, None)
        return
    with _GIT_INTEGRITY_LOCK:
        prev = _GIT_INTEGRITY_WATCH.get(key) or {}
        merged = list(dict.fromkeys([*(prev.get("claims") or []), *claims]))
        _GIT_INTEGRITY_WATCH[key] = {
            "session_id": sid,
            "project_root": root,
            "worktree_root": str(worktree_root or ""),
            "before": probe if not prev else prev.get("before") or probe,
            "claims": merged,
            "ts": now,
            "tool_call_id": str(tool_call_id or ""),
        }
        if len(_GIT_INTEGRITY_WATCH) > _GIT_INTEGRITY_WATCH_CAP:
            for k in [k for k, v in _GIT_INTEGRITY_WATCH.items() if now - float(v.get("ts") or 0.0) > _GIT_INTEGRITY_WATCH_TTL_S]:
                _GIT_INTEGRITY_WATCH.pop(k, None)
            while len(_GIT_INTEGRITY_WATCH) > _GIT_INTEGRITY_WATCH_CAP:
                _GIT_INTEGRITY_WATCH.pop(next(iter(_GIT_INTEGRITY_WATCH)))


def _take_project_root_watch(session_id: str, tool_call_id: str) -> dict[str, Any] | None:
    """Consume the pre-call snapshot for (session, tool_call), dropping stale ones."""
    sid = str(session_id or "").strip()
    if not sid:
        return None
    now = time.monotonic()
    with _GIT_INTEGRITY_LOCK:
        for k in [k for k, v in _GIT_INTEGRITY_WATCH.items() if now - float(v.get("ts") or 0.0) > _GIT_INTEGRITY_WATCH_TTL_S]:
            _GIT_INTEGRITY_WATCH.pop(k, None)
        entry = _GIT_INTEGRITY_WATCH.pop(f"{sid}\x00{str(tool_call_id or '')}", None)
    return entry


def _note_project_root_escape(session_id: str, detail: Mapping[str, Any]) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    rec = dict(detail)
    # The lane id is the ack target the owner/coordinator must name to clear exactly this latch.
    rec.setdefault("lane", sid)
    with _GIT_INTEGRITY_LOCK:
        if sid not in _GIT_INTEGRITY_ESCAPES and len(_GIT_INTEGRITY_ESCAPES) >= _GIT_INTEGRITY_ESCAPES_CAP:
            now_m = time.monotonic()
            for _old_k in [
                k for k, v in _GIT_INTEGRITY_ESCAPES.items()
                if now_m - float(v.get("ts") or 0.0) > _GIT_INTEGRITY_ESCAPE_TTL_S
            ]:
                _GIT_INTEGRITY_ESCAPES.pop(_old_k, None)
            while len(_GIT_INTEGRITY_ESCAPES) >= _GIT_INTEGRITY_ESCAPES_CAP:
                _oldest = min(
                    _GIT_INTEGRITY_ESCAPES.items(),
                    key=lambda kv: float(kv[1].get("ts") or 0.0),
                )[0]
                _GIT_INTEGRITY_ESCAPES.pop(_oldest, None)
        _GIT_INTEGRITY_ESCAPES[sid] = {"ts": time.monotonic(), "detail": rec}


def _project_root_escape_for(session_id: str) -> dict[str, Any] | None:
    sid = str(session_id or "").strip()
    if not sid:
        return None
    now = time.monotonic()
    with _GIT_INTEGRITY_LOCK:
        entry = _GIT_INTEGRITY_ESCAPES.get(sid)
        if entry is not None and now - float(entry.get("ts") or 0.0) > _GIT_INTEGRITY_ESCAPE_TTL_S:
            _GIT_INTEGRITY_ESCAPES.pop(sid, None)
            entry = None
    return entry


def project_root_escape_latches() -> dict[str, dict[str, Any]]:
    """Snapshot the live ``project_root_escape`` latches: ``{session_id: detail}``.

    Expired entries are pruned first so a caller never acknowledges a dead latch. Read-only:
    the caller decides which lanes are in scope and then clears them by name.
    """
    now = time.monotonic()
    with _GIT_INTEGRITY_LOCK:
        for k in [
            k for k, v in _GIT_INTEGRITY_ESCAPES.items()
            if now - float(v.get("ts") or 0.0) > _GIT_INTEGRITY_ESCAPE_TTL_S
        ]:
            _GIT_INTEGRITY_ESCAPES.pop(k, None)
        return {k: dict(v.get("detail") or {}) for k, v in _GIT_INTEGRITY_ESCAPES.items()}


def acknowledge_root_escape(session_ids: Iterable[str]) -> list[str]:
    """Clear the latch for exactly these session ids; return the ids actually cleared.

    This is the only clear path other than TTL expiry. Hive tool calls — including
    read-only ones such as ``hive_inbox`` — never clear a latch on their own, otherwise a
    lane could launder an escape by making one cheap swarm call and mutate again.
    """
    out: list[str] = []
    with _GIT_INTEGRITY_LOCK:
        for raw in session_ids or ():
            sid = str(raw or "").strip()
            if sid and _GIT_INTEGRITY_ESCAPES.pop(sid, None) is not None:
                out.append(sid)
    return out


def _project_root_escape_message(detail: Mapping[str, Any]) -> str:
    root = str(detail.get("project_root") or "")
    paths = [str(p) for p in (detail.get("paths") or [])][:4]
    changed = f" ({', '.join(paths)})" if paths else ""
    head = ""
    if detail.get("head_changed"):
        head = f" HEAD {str(detail.get('head_before') or '?')[:12]} -> {str(detail.get('head_after') or '?')[:12]}."
    lane = str(detail.get("lane") or "").strip()
    ack_cmd = (
        f"hive_scope(action='ack_root_changes', targets=['{lane}'])"
        if lane
        else "hive_scope(action='ack_root_changes', targets=['<your lane>'])"
    )
    return (
        f"[swarm] {_PROJECT_ROOT_ESCAPE_REASON}: the project root {root!r} changed outside your claimed "
        f"paths after your last tool call{changed}.{head} Mutating tools are blocked until this lane is "
        "acknowledged — escalate with hive_post(to='@coordinator', message=..., decision=True) and let the "
        "integration path land your work; a lane never writes the project root directly. Your swarm owner "
        f"or @coordinator clears exactly this latch with: {ack_cmd}. Read-only hive_* calls (hive_inbox) "
        "do not clear it."
    )


# ── Wave 1.1: chroot-style path virtualization for structured file tools ─────
# A worktree-isolated lane lives in `worktree_path`, but the packet, the examples and its own
# earlier turns keep naming the absolute `project_root` spelling of a file. Refusing that costs a
# wasted turn; *reading* it is worse, because project_root still holds the pre-edit file, so the
# lane reports a defect that no longer exists. Structured file tools are therefore chroot-mapped:
#
#     project_root/<rel>  ->  worktree_path/<rel>      (reads AND writes)
#     project_root/<rel>  ->  <lane scratch>/<rel>     (a read-only judge's write)
#
# The mapped target then goes through the same symlink / reparse-point / NTFS-stream and
# allowed_paths checks the caller would face for that spelling, so virtualization never widens a
# clamp. Shell strings are never rewritten: they keep the explicit refusal, which names the exact
# worktree spelling to retry with.
_VIRTUAL_READ_TOOLS = frozenset(
    {
        "read_file", "view_file", "read_many_files", "list_dir", "list_directory", "dir", "tree",
        "find_files", "glob", "glob_files", "search_files", "grep",
    }
)
_VIRTUAL_WRITE_TOOLS = frozenset(
    {
        "write_file", "patch", "edit_file", "multi_edit", "apply_patch", "create_file", "str_replace",
    }
)
_VIRTUAL_STRUCTURED_TOOLS = _VIRTUAL_READ_TOOLS | _VIRTUAL_WRITE_TOOLS
_VIRTUAL_PATH_KEYS = (
    "path", "file_path", "target", "target_file", "notebook_path", "directory", "dir", "folder",
    "root", "search_path", "base_path", "file", "filename",
)
# Whole-file writers carry the new bytes in the call, so the routed artifact can be hashed (and
# stored) *before* the tool runs. `patch`/`edit_file` ship only a fragment: their post-image does
# not exist yet, so no CAS row is invented for them here.
_VIRTUAL_CONTENT_TOOLS = frozenset({"write_file", "create_file"})
_V4A_PATH_LINE_RE = re.compile(
    r"^(\s*\*{3}\s+(?:Update File|Add File|Delete File|Move to)\s*:\s*)(.+?)(\s*)$",
    re.IGNORECASE,
)


def _virtual_clean(raw: str) -> str:
    """Normalize one tool path operand (MSYS drive form, ``~``, env vars, verbatim prefix)."""
    txt = _ig._normalize_uri_or_path_str(str(raw or ""))
    if not txt:
        return ""
    try:
        return _ig._expand_home_and_env(txt, _ig._hermes_home_dir())
    except Exception:
        return txt


def _virtual_rel_inside(target: str, root: str) -> str | None:
    """``rel`` (posix) when *target* resolves inside *root*; ``""`` for *root*; else ``None``."""
    t_clean, r_clean = _virtual_clean(target), _virtual_clean(root)
    if not t_clean or not r_clean:
        return None
    with contextlib.suppress(Exception):
        if not Path(t_clean).is_absolute():
            return None
    roots = _ig._realpath_variants(Path(r_clean))
    for tv in _ig._realpath_variants(Path(t_clean)):
        for rv in roots:
            try:
                if tv == rv:
                    return ""
                if tv.is_relative_to(rv):
                    return tv.relative_to(rv).as_posix()
            except Exception:
                continue
    return None


def _virtual_join(root: str, rel: str) -> str:
    base = _virtual_clean(root).replace("\\", "/").rstrip("/")
    return f"{base}/{rel}" if rel else base


def _virtual_operands(tool: str, args: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Every path-like operand of a structured file call, as ``(key, raw_value)``."""
    out: list[tuple[str, str]] = []
    for key in _VIRTUAL_PATH_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            out.append((key, val.strip()))
    edits = args.get("edits")
    if isinstance(edits, list):
        for idx, item in enumerate(edits):
            if isinstance(item, Mapping):
                fp = item.get("file_path")
                if isinstance(fp, str) and fp.strip():
                    out.append((f"edits[{idx}].file_path", fp.strip()))
    return out


def _virtual_allowed(
    target: str,
    patterns: Iterable[str],
    *,
    lane_root: str,
    project_root: str,
    base_cwd: str = "",
) -> bool:
    """True when *target* satisfies one of *patterns* translated into the lane's sandbox."""
    for pat in patterns:
        sp = str(pat or "").strip()
        if not sp:
            continue
        rel = _virtual_rel_inside(sp, project_root) if project_root else None
        candidates = [_virtual_join(lane_root, rel)] if rel is not None else []
        candidates.append(sp)
        for cand in candidates:
            try:
                if _ig._matches_allowed_target(target, cand, base_cwd, lane_root):
                    return True
            except Exception:
                continue
    return False


def _virtual_patch_headers(
    text: str,
    project_root: str,
    lane_root: str,
    mapper: Callable[[str], tuple[str, str]] | None = None,
) -> tuple[str, dict[str, str], str]:
    """Rewrite absolute project_root paths in V4A ``*** Update File:`` headers into the lane.

    *mapper* is the same ``(dest, refusal)`` callback the path operands go through, so a header
    path is subject to identical containment and writable-path checks. Returns
    ``(new_text, mapped, refusal)``.
    """
    out: list[str] = []
    mapped: dict[str, str] = {}
    for line in str(text or "").splitlines(keepends=True):
        body = line.rstrip("\r\n")
        m = _V4A_PATH_LINE_RE.match(body)
        if m:
            cand = m.group(2).strip().strip("'\"")
            if cand:
                if mapper is not None:
                    dest, refusal = mapper(cand)
                    if refusal:
                        return str(text or ""), {}, refusal
                else:
                    rel = _virtual_rel_inside(cand, project_root)
                    dest = _virtual_join(lane_root, rel) if rel is not None else ""
                if dest:
                    mapped[cand] = dest
                    line = f"{m.group(1)}{dest}{m.group(3)}" + line[len(body):]
        out.append(line)
    return "".join(out), mapped, ""


def _virtual_relative_operand(raw: str, base_cwd: str, project_root: str) -> str | None:
    """Resolve a *relative* operand against the session cwd into a project-root spelling.

    A read-only judge runs with the host session cwd (usually the project root), so a bare
    ``src/foo.py`` names a project-root file. Returning that absolute spelling lets the caller map
    it into the judge's inspection worktree instead of silently reading the stale tree. ``None``
    means "leave this operand alone" (absolute, outside the project root, or escaping via ``..``).
    """
    txt = _virtual_clean(raw)
    if not txt or os.path.isabs(txt):
        return None
    base = _virtual_clean(base_cwd)
    if not base or not os.path.isdir(base):
        return None
    if _virtual_rel_inside(base, project_root) is None:
        return None
    joined = os.path.normpath(os.path.join(base, txt)).replace("\\", "/")
    if _virtual_rel_inside(joined, project_root) is None:
        return None
    return joined


def _mut_or_policy_targets(
    tool_name: str,
    args: Any,
    *,
    is_write: bool,
    is_exec: bool,
    is_shell: bool,
    scratch_dir: str = "",
) -> list[str]:
    """Write targets for one call, with a policy fallback for MCP/plugin file writers (TOOL-03).

    The host extractor knows the structured editors' keys (``path``/``file_path``/``target``); an
    MCP server may spell the same target ``local_path`` or ``output_path``. Without the fallback a
    legitimate MCP write is refused as an "unverifiable target" instead of being claim-checked.
    """
    targets = list(
        _ig._mut_target_paths(
            tool_name, args, is_write_tool=is_write, is_exec_code=is_exec, scratch_dir=scratch_dir
        )
    )
    if is_write and not targets and not is_shell:
        with contextlib.suppress(Exception):
            targets = list(_policies.workspace_write_targets(tool_name, args))
    return targets


def _virtualize_structured_entry(
    entry: dict[str, Any],
    *,
    project_root: str,
    worktree_root: str,
    scratch_dirs: Iterable[Any] = (),
    allowed_patterns: Iterable[str] = (),
    redirect_scratch: bool = False,
    base_cwd: str = "",
    map_relative: bool = False,
) -> str:
    """Map one structured file call's project_root paths into the caller's sandbox.

    Returns ``""`` when the entry is usable (mapped in place, see ``entry["virtualized"]``) or a
    refusal reason naming the exact in-lane spelling. Never widens a clamp: the mapped target is
    re-checked for symlink/reparse-point/NTFS-stream escapes and, for writes, against the caller's
    writable paths.
    """
    tool = str(entry.get("name") or "")
    args = entry.get("args_dict")
    if not isinstance(args, Mapping):
        return ""
    structured = tool in _VIRTUAL_STRUCTURED_TOOLS
    # TOOL-03: a third-party (MCP/plugin) file writer is mapped into the lane exactly like a
    # host editor when it names a workspace target — otherwise `mcp__fs__write_file(path=...)`
    # writes into the shared project root while the lane's worktree silently misses the change.
    if not structured and not (entry.get("is_write") and _policies.is_workspace_write_entry(entry)):
        return ""
    scratch_list = [str(s) for s in (scratch_dirs or ()) if str(s or "").strip()]
    lane_root = (scratch_list[0] if (redirect_scratch and scratch_list) else str(worktree_root or "")).strip()
    if not lane_root or not str(project_root or "").strip():
        return ""
    is_write = bool(entry.get("is_write")) or tool in _VIRTUAL_WRITE_TOOLS
    where = "scratch directory" if redirect_scratch else "worktree"

    def _map_one(raw: str) -> tuple[str, str]:
        """Map one project-root spelling to its in-lane twin; ``("", reason)`` refuses."""
        probe = raw
        if map_relative and not is_write:
            resolved = _virtual_relative_operand(raw, base_cwd, project_root)
            if resolved:
                probe = resolved
        rel = _virtual_rel_inside(probe, project_root)
        if rel is None:
            return "", ""  # relative, already in the lane, or outside project_root
        dest = _virtual_join(lane_root, rel)
        unsafe = _ig._has_unsafe_target_path(dest, worktree_root=str(worktree_root or lane_root))
        if unsafe:
            return "", (
                f"{unsafe} The project-root path {raw!r} maps to {dest!r} inside your {where}; "
                "use a literal in-lane path with no symlink, junction or NTFS stream."
            )
        if is_write and not redirect_scratch and allowed_patterns:
            if not _virtual_allowed(
                dest, allowed_patterns, lane_root=lane_root, project_root=project_root, base_cwd=base_cwd
            ):
                return "", (
                    f"[swarm] Path {raw!r} is outside your writable paths {list(allowed_patterns)}. "
                    f"Your {where} spelling of that file is {dest!r}; use that path (the project root "
                    "stays read-only and only reaches it through hive_submit)."
                )
        return dest, ""

    mapped: dict[str, str] = {}
    for _key, raw in _virtual_operands(tool, args):
        dest, refusal = _map_one(raw)
        if refusal:
            return refusal
        if dest:
            mapped[raw] = dest
    header_text: dict[str, str] = {}
    for pkey in ("patch", "diff"):
        raw_patch = args.get(pkey)
        if isinstance(raw_patch, str) and raw_patch.strip():
            new_text, hdr_mapped, refusal = _virtual_patch_headers(raw_patch, project_root, lane_root, _map_one)
            if refusal:
                return refusal
            if hdr_mapped:
                header_text[pkey] = new_text
                mapped.update(hdr_mapped)
    if not mapped:
        return ""

    new_args = dict(args)
    for key, raw in _virtual_operands(tool, args):
        dest = mapped.get(raw)
        if dest and not key.startswith("edits["):
            new_args[key] = dest
    edits = args.get("edits")
    if isinstance(edits, list):
        new_edits: list[Any] = []
        for item in edits:
            if isinstance(item, Mapping) and isinstance(item.get("file_path"), str):
                dest = mapped.get(item["file_path"].strip())
                if dest:
                    item = {**dict(item), "file_path": dest}
            new_edits.append(item)
        new_args["edits"] = new_edits
    for pkey, rewritten in header_text.items():
        new_args[pkey] = rewritten
    entry["args_dict"] = new_args
    entry["virtualized"] = dict(mapped)
    if redirect_scratch and is_write:
        entry["scratch_routed"] = True
    return ""


def _rebuild_virtual_args(tool_name: str, eff_args: Any, rewrites: Mapping[int, Mapping[str, Any]]) -> dict[str, Any] | None:
    """Rebuild the top-level tool args with the mapped args for each rewritten call.

    ``rewrites`` maps a call index (-1 when the tool is not a ``tool_call`` envelope) to the
    mapped argument dict. ``None`` means the envelope could not be rebuilt faithfully; the caller
    must refuse rather than let the original (unmapped) path execute.
    """
    if not rewrites:
        return None
    if tool_name != "tool_call":
        first = rewrites.get(-1)
        if first is None:
            return None
        return dict(first)
    base = dict(eff_args) if isinstance(eff_args, Mapping) else {}
    calls = base.get("calls")
    as_json = isinstance(calls, str)
    if as_json:
        with contextlib.suppress(Exception):
            calls = json.loads(calls)
    if isinstance(calls, Mapping):
        calls = [calls]
    if not isinstance(calls, list) or not calls:
        return None
    rebuilt: list[Any] = []
    for idx, call in enumerate(calls):
        if not isinstance(call, Mapping):
            rebuilt.append(call)
            continue
        new_args = rewrites.get(idx)
        if new_args is None:
            rebuilt.append(call)
            continue
        item = dict(call)
        replaced = False
        for inner_key in ("arguments", "args", "params"):
            if inner_key in item:
                item[inner_key] = json.dumps(dict(new_args)) if isinstance(item[inner_key], str) else dict(new_args)
                replaced = True
                break
        fn_obj = item.get("function")
        if not replaced and isinstance(fn_obj, Mapping) and fn_obj.get("arguments") is not None:
            fn_new = dict(fn_obj)
            fn_new["arguments"] = json.dumps(dict(new_args)) if isinstance(fn_obj.get("arguments"), str) else dict(new_args)
            item["function"] = fn_new
            replaced = True
        if not replaced:
            for key, val in dict(new_args).items():
                item[key] = val
        rebuilt.append(item)
    if not any(idx in rewrites for idx in range(len(calls))):
        return None
    base["calls"] = json.dumps(rebuilt) if as_json else rebuilt
    return base


def _conn_db_file(conn: Any) -> str:
    """The on-disk file backing *conn* (used to place CAS blobs beside their swarm bus)."""
    with contextlib.suppress(Exception):
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main" and str(filename or "").strip():
                return str(filename)
    return ""


def _mint_judge_report_scratch(
    conn: Any,
    *,
    scope_id: str,
    step: Mapping[str, Any] | None,
    role: str,
    owner_session: str = "",
) -> list[Path]:
    """Create (and return) the confined scratch dir a read-only judge's report can be routed to.

    A lane's scratch normally arrives in its work packet, or from the caller's own session
    scratch tree. A non-git lane has no worktree, and a scope opened without packets (or a host
    whose session scratch is not resolvable, as in SwarmBench's stand-in) has neither — so the
    judge's report had nowhere to go and the write was refused as a plain role error. The plugin
    owns the per-owner/per-scope scratch tree, so it mints exactly that directory: never a
    caller-supplied path, and still confined to the swarm bus by ``scratch_root_for_owner``.
    """
    scope_key = str(scope_id or "").strip()
    if not scope_key:
        return []
    bus_m = _rs._bus_mod()
    fn = getattr(bus_m, "scratch_root_for_owner", None)
    if not callable(fn):
        return []
    lane = str((step or {}).get("name") or role or "judge").strip()
    db_file = _conn_db_file(conn) or None
    for base in (str(owner_session or "").strip(), ""):
        try:
            raw = fn(base, scope_key, lane, base_db_path=db_file)
        except Exception:
            continue
        cand = str(raw or "").strip()
        if not cand:
            continue
        path = Path(_ig._from_msys_drive_path(cand))
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        dirs = list(_ig._realpath_variants(path))
        if dirs:
            return dirs
    return []


def _register_routed_verifier_artifact(
    conn: Any,
    *,
    scope_id: str,
    session_id: str,
    step: Mapping[str, Any] | None,
    tool_name: str,
    args: Mapping[str, Any],
    mapped: Mapping[str, str],
    lane_root: str = "",
    owner_session: str = "",
) -> dict[str, Any] | None:
    """Publish a read-only judge's scratch-routed write as a room-scoped CAS artifact.

    Only a whole-file write carries the new bytes, so only it can be hashed and stored *before*
    the tool runs. ``patch``/``edit_file`` ship a fragment whose post-image does not exist yet:
    inventing a CAS row for it would advertise bytes that were never produced, so that case is
    left to the artifact published by ``hive_artifact``/``hive_submit`` after the write. Failures
    never block the call — the routing itself is the durable behaviour.
    """
    if not mapped or not conn or not scope_id or not session_id:
        return None
    if tool_name not in _VIRTUAL_CONTENT_TOOLS:
        return None
    content = args.get("content")
    if not isinstance(content, str):
        return None
    dest = next(iter(mapped.values()), "")
    if not dest:
        return None
    # Name the artifact by its repo-relative spelling (what the cockpit and the verdict cite),
    # never by the absolute project-root path the judge happened to type.
    rel = ""
    if lane_root:
        rel = _virtual_rel_inside(dest, lane_root) or ""
    if not rel:
        rel = Path(dest).name
    bus_m = _rs._bus_mod()
    store_fn = getattr(bus_m, "blob_store_bytes", None)
    add_fn = getattr(bus_m, "artifact_add", None)
    if not callable(store_fn) or not callable(add_fn):
        return None
    step_id = int((step or {}).get("step_id") or 0)
    attempt = max(1, int((step or {}).get("attempt") or 1))
    try:
        data = content.encode("utf-8")
        info = store_fn(
            data,
            scope_id,
            ext=(Path(dest).suffix or ".txt"),
            kind="report",
            name=Path(dest).name,
            db_path=_conn_db_file(conn) or None,
            owner_session=str(owner_session or ""),
        )
        res = add_fn(
            conn,
            scope_id,
            session_id,
            f"{rel}" if rel else Path(dest).name,
            "file",
            body="",
            meta={
                "routed_from_project_root": rel,
                "scratch_path": dest,
                "routed_by": "verifier_scratch_route",
            },
            step_id=step_id,
            attempt=attempt,
            mime_type=str(info.get("mime") or ""),
            byte_size=int(info.get("bytes") or len(data)),
            sha256=str(info.get("sha256") or ""),
            uri=str(info.get("uri") or ""),
        )
        return res if isinstance(res, dict) else None
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm verifier scratch artifact skipped: %s", exc)
        return None


@contextlib.contextmanager
def _pre_tool_conn_scope(session_id: str):
    """Pool at most one SQLite connection across an entire ``pre_tool_call`` invocation."""
    prev_slot = getattr(_ACTIVE_HOOK_TLS, "pool_slot", None)
    prev_conn = getattr(_ACTIVE_HOOK_TLS, "conn", None)
    slot: dict[str, Any] = {"session_id": str(session_id or ""), "conn": None, "must_close": False}
    _ACTIVE_HOOK_TLS.pool_slot = slot
    try:
        yield slot
    finally:
        _ACTIVE_HOOK_TLS.pool_slot = prev_slot
        _ACTIVE_HOOK_TLS.conn = prev_conn
        pooled = slot.get("conn")
        if pooled is not None:
            with contextlib.suppress(Exception):
                _rs._close_conn(pooled, force_close=bool(slot.get("must_close")))


def _release_gate_conn(conn: Any, must_close: bool) -> None:
    """Release a connection from ``_open_gate_conn`` unless owned by the active invocation pool."""
    if conn is None:
        return
    slot = getattr(_ACTIVE_HOOK_TLS, "pool_slot", None)
    if isinstance(slot, dict) and slot.get("conn") is conn:
        return
    _rs._close_conn(conn, force_close=must_close)


def _open_gate_conn(session_id: str) -> tuple[Any, bool]:
    """Open (or borrow from the active ``pre_tool_call`` pool) the hook DB for *session_id*."""
    sid = str(session_id or "")
    slot = getattr(_ACTIVE_HOOK_TLS, "pool_slot", None)
    if isinstance(slot, dict) and slot.get("session_id") == sid:
        if slot.get("conn") is not None:
            return slot["conn"], False
        conn, must_close = _rs._open_hook_conn(session_id)
        if conn is None:
            alias = str(_rs._tip_alias_get(session_id) or "").strip()
            if alias and alias != session_id:
                conn, must_close = _rs._open_hook_conn(alias)
        if conn is not None:
            slot["conn"] = conn
            slot["must_close"] = must_close
            _ACTIVE_HOOK_TLS.conn = conn
        return conn, False
    conn, must_close = _rs._open_hook_conn(session_id)
    if conn is None:
        alias = str(_rs._tip_alias_get(session_id) or "").strip()
        if alias and alias != session_id:
            conn, must_close = _rs._open_hook_conn(alias)
    return conn, must_close


def _session_armed_for_gate(session_id: str) -> bool:
    """True when the user armed this session (explicit mark or a sticky armed prompt)."""
    sid = str(session_id or "").strip()
    if not sid or _rs._is_opted_out_ram(sid) or _rs._is_turn_status_only(sid):
        return False
    if _rs._is_user_armed(sid):
        return True
    with _rs._OPT_IN_LOCK:
        return bool(_rs._STICKY_PROMPT_MODE.get(sid))


def _armed_scope_unbound(session_id: str) -> bool:
    """Fail-closed predicate: an armed session with no scope binding at all.

    A closed/cancelled/suspended scope still resolves through the any-state route, so the normal
    post-close Primary unlock is preserved; only a genuinely unbound armed session blocks.
    """
    if not _session_armed_for_gate(session_id):
        return False
    conn, must_close = _open_gate_conn(session_id)
    if conn is None:
        return True
    try:
        if _rs._resolve_scope_for_session(conn, session_id):
            return False
        if _rs._resolve_scope_for_session_any_state(conn, session_id):
            return False
        return True
    except Exception:
        return True
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _infer_hive_tool_from_args(arg_map: Mapping[str, Any], *, allow_generic: bool = False) -> str:
    if not isinstance(arg_map, Mapping) or not arg_map:
        return ""
    act = str(arg_map.get("action") or "").strip().lower()
    if act:
        if act in _MEMORY_ACTIONS and (
            allow_generic
            or any(k in arg_map for k in ("key", "value", "namespace", "kind", "confidence", "fact_id", "min_confidence", "since_id", "verdict", "reason", "supersedes_id", "evidence_ref", "project_key"))
        ):
            return "hive_memory"
        if act in _ARTIFACT_ACTIONS:
            if act in ("publish", "fetch", "slice", "annotate") and (
                allow_generic or any(k in arg_map for k in ("artifact_id", "parts", "path", "kind", "body", "severity", "anchor", "start_line", "end_line", "version", "tags", "tag"))
            ):
                return "hive_artifact"
            if act == "list":
                if any(k in arg_map for k in ("filter", "role_profile", "role", "task", "step_id", "task_id", "status")):
                    return "hive_task"
                if allow_generic or any(k in arg_map for k in ("artifact_id", "kind", "author", "tag", "tags", "mime", "parts", "limit")):
                    return "hive_artifact"
        if act in _TASK_ACTIONS:
            if act == "claim" and "items" in arg_map and not any(k in arg_map for k in ("task", "step_id", "task_id", "role", "role_profile", "paths")):
                return "hive_task"
            if allow_generic or any(k in arg_map for k in ("task", "step_id", "task_id", "parent_step_id", "parent_id", "subtasks", "paths", "to_session", "to_agent", "to", "ttl_s", "op", "summary", "done", "files", "artifacts", "role", "role_profile", "filter")):
                return "hive_task"
        if act in _REVIEW_ACTIONS:
            if any(k in arg_map for k in ("review_id", "artifact_ref", "rubric", "reviewers", "quorum_mode", "quorum", "min_votes", "blind", "max_rounds", "decision", "severity", "crs")):
                return "hive_review"
            if act in ("critique", "vote") and (allow_generic or any(k in arg_map for k in ("verdict", "summary", "body", "severity", "comments", "comment"))):
                return "hive_review"
            if act == "resolve" and any(k in arg_map for k in ("message_id", "question", "answer")):
                return "hive_post"
            if act == "resolve" and allow_generic:
                return "hive_review"
        if act in _SCOPE_ACTIONS and not ("question" in arg_map and "goal" not in arg_map and "target" not in arg_map):
            if allow_generic or any(k in arg_map for k in ("scope_id", "target", "goal", "summary", "force", "domain", "constraints", "parent_scope_id", "parent_step_id", "reason")):
                return "hive_scope"
        if act in _WAKE_ACTIONS:
            return "hive_post"
    if any(k in arg_map for k in ("role", "role_profile", "brief", "objective")):
        return "hive_spawn"
    if "outcome" in arg_map or ("summary" in arg_map and any(k in arg_map for k in ("files", "evidence", "target", "status", "verdict", "files_changed", "evidence_refs", "attachments"))):
        return "hive_submit"
    if "step_id" in arg_map and any(k in arg_map for k in ("verdict", "evidence_refs", "files_changed", "status")):
        return "hive_submit"
    if "review_id" in arg_map or "artifact_ref" in arg_map or ("rubric" in arg_map and "reviewers" in arg_map):
        return "hive_review"
    if "artifact_id" in arg_map or ("start_line" in arg_map and "end_line" in arg_map):
        return "hive_artifact"
    if "subtasks" in arg_map:
        return "hive_task"
    if "fact_id" in arg_map or ("namespace" in arg_map and "key" in arg_map):
        return "hive_memory"
    if "question" in arg_map and "tried" in arg_map:
        return "hive_post"
    if any(k in arg_map for k in ("since_seq", "pinned_only")):
        return "hive_inbox"
    if "channel" in arg_map and "message" not in arg_map and "body" not in arg_map:
        return "hive_inbox"
    if "items" in arg_map and (allow_generic or "scope_id" in arg_map or "ttl_seconds" in arg_map or "action" in arg_map):
        return "hive_task"
    if any(k in arg_map for k in ("tier", "goal", "steps")):
        return "hive_scope"
    if ("message" in arg_map or "body" in arg_map) and (
        allow_generic or any(k in arg_map for k in ("to", "decision", "resolves", "grant_paths", "scope_id", "kind", "urgency", "attachments", "reply_to", "thread_id", "pin"))
    ):
        return "hive_post"
    if "race_group" in arg_map and ("name" in arg_map or "brief" in arg_map):
        return "hive_spawn"
    return ""


def _is_empty_tool_call_payload(args: Any, *, _depth: int = 0) -> bool:
    if _depth > 4 or args is None:
        return True
    if isinstance(args, str) and args.strip() in ("", "{}"):
        return True
    payload = _rs._args_dict(args)
    if not payload:
        return True
    if "calls" in payload:
        calls = payload.get("calls")
        if isinstance(calls, str):
            parsed_calls, _, _ = _parse_or_repair_json_calls(calls)
            if parsed_calls is not None:
                calls = parsed_calls
        if calls is None or calls == [] or calls == "":
            return True
        if isinstance(calls, (list, tuple)):
            return not any(not _is_empty_tool_call_payload(item, _depth=_depth + 1) for item in calls)
        if isinstance(calls, Mapping):
            return _is_empty_tool_call_payload(calls, _depth=_depth + 1)
    fn_obj = payload.get("function")
    flat_name_raw = (
        payload.get("name") or payload.get("tool") or payload.get("tool_name")
        or (fn_obj.get("name") if isinstance(fn_obj, Mapping) else fn_obj)
    )
    flat_name_str = str(flat_name_raw or "").strip()
    has_name = bool(flat_name_str) and flat_name_str.lower() != "tool_call"
    raw_a = (
        payload.get("arguments") if "arguments" in payload else (
            payload.get("args") if "args" in payload else (
                payload.get("params") if "params" in payload else (
                    fn_obj.get("arguments") if isinstance(fn_obj, Mapping) and "arguments" in fn_obj else None
                )
            )
        )
    )
    parsed_a = _parse_json_mapping(raw_a)
    if parsed_a is not None:
        has_args = not _is_empty_tool_call_payload(parsed_a, _depth=_depth + 1) if "calls" in parsed_a else bool(parsed_a)
    else:
        has_args = False
    has_extra = any(k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params", "calls") for k in payload.keys())
    return not (has_name or has_args or has_extra)


def _malformed_calls_string_error(args: Any) -> str:
    """Return a targeted diagnostic when ``tool_call.calls`` is a non-empty invalid JSON string."""
    payload = _rs._args_dict(args)
    if not payload:
        return ""
    raw_calls = payload.get("calls")
    if raw_calls is None:
        for arg_k in ("arguments", "args", "params"):
            nested = _parse_json_mapping(payload.get(arg_k))
            if isinstance(nested, Mapping) and isinstance(nested.get("calls"), str):
                raw_calls = nested.get("calls")
                break
    if not isinstance(raw_calls, str):
        return ""
    stripped = raw_calls.strip()
    if not stripped:
        return ""
    parsed, _, err_msg = _parse_or_repair_json_calls(stripped)
    if parsed is not None:
        if isinstance(parsed, (list, tuple, Mapping)):
            return ""
        return (
            f"[swarm] Invalid `tool_call.calls` JSON string (parsed as {type(parsed).__name__}, expected array): "
            "`calls` must be a raw JSON array of call objects, not a quoted JSON string or primitive. "
            "Pass `calls` as a raw JSON array (e.g. `{\"calls\": [{\"name\": \"hive_scope\", \"arguments\": {...}}]}`) "
            "or invoke the target tool directly by name with concise arguments."
        )
    if not err_msg:
        return ""
    return (
        f"[swarm] Malformed `tool_call.calls` JSON string ({err_msg}): "
        "`calls` was passed as an invalid JSON string instead of a raw JSON array. "
        "Pass `calls` as a raw JSON array of call objects (not a quoted string) — "
        "e.g. `{\"calls\": [{\"name\": \"hive_scope\", \"arguments\": {...}}]}` — "
        "or invoke the target tool directly by name with concise arguments."
    )


def _maybe_repair_tool_call_envelope(args: Any, *, session_id: str = "") -> dict[str, Any] | None:
    if not isinstance(args, Mapping):
        return None
    payload = dict(args)
    if _is_empty_tool_call_payload(payload):
        return None
    in_swarm = (
        _is_swarm_or_opted_in(session_id)
        or _rs._is_discovery_locked(session_id)
    )
    changed = False
    raw_calls = payload.get("calls")
    calls_list: list[Any] = []
    if raw_calls is None:
        flat_name_raw = (
            payload.get("name") or payload.get("tool") or payload.get("tool_name")
            or (payload.get("function", {}).get("name") if isinstance(payload.get("function"), Mapping) else payload.get("function"))
        )
        flat_name = str(flat_name_raw or "").strip()
        flat_args_raw = (
            payload.get("arguments") if "arguments" in payload else (
                payload.get("args") if "args" in payload else (
                    payload.get("params") if "params" in payload else (
                        payload.get("function", {}).get("arguments") if isinstance(payload.get("function"), Mapping) else None
                    )
                )
            )
        )
        has_flat_envelope = any(k in payload for k in ("name", "tool", "tool_name", "function", "arguments", "args", "params"))
        if has_flat_envelope:
            nested_map = _parse_json_mapping(flat_args_raw)
            if not flat_name and isinstance(nested_map, Mapping) and "calls" in nested_map:
                nested_calls = nested_map.get("calls")
                if isinstance(nested_calls, str):
                    parsed_nc, _, _ = _parse_or_repair_json_calls(nested_calls)
                else:
                    parsed_nc = nested_calls
                if isinstance(parsed_nc, Mapping):
                    calls_list = [dict(parsed_nc)]
                    changed = True
                elif isinstance(parsed_nc, (list, tuple)):
                    if not parsed_nc:
                        return None
                    calls_list = list(parsed_nc)
                    changed = True
            if not calls_list:
                entry: dict[str, Any] = {}
                if flat_name:
                    entry["name"] = flat_name
                if flat_args_raw is not None:
                    entry["arguments"] = flat_args_raw
                else:
                    extra = {k: v for k, v in payload.items() if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params", "calls")}
                    if extra:
                        entry["arguments"] = extra
                calls_list = [entry]
                changed = True
        else:
            if not in_swarm:
                return None
            inferred_top = _infer_hive_tool_from_args(payload, allow_generic=True)
            if not inferred_top:
                return None
            calls_list = [{"name": inferred_top, "arguments": dict(payload)}]
            changed = True
    else:
        if isinstance(raw_calls, str):
            parsed_calls, _, _ = _parse_or_repair_json_calls(raw_calls)
            if isinstance(parsed_calls, Mapping):
                calls_list = [dict(parsed_calls)]
            elif isinstance(parsed_calls, list):
                calls_list = list(parsed_calls)
            else:
                return None
            changed = True
        elif isinstance(raw_calls, Mapping):
            calls_list = [dict(raw_calls)]
            changed = True
        elif isinstance(raw_calls, (list, tuple)):
            calls_list = list(raw_calls)
        else:
            return None

    if not calls_list:
        return None
    normalized: list[dict[str, Any]] = []
    targets_hive = False
    has_dict_entry = any(isinstance(x, Mapping) or (isinstance(x, str) and _parse_json_mapping(x) is not None) for x in calls_list[:64])
    if not has_dict_entry:
        return None
    str_name_hints: list[str] = []

    for raw_item in calls_list:
        if isinstance(raw_item, str):
            parsed_item = _parse_json_mapping(raw_item)
            if parsed_item is None:
                changed = True
                m_hint = _HIVE_NAME_HINT_RE.search(raw_item[:200])
                if m_hint:
                    str_name_hints.append(m_hint.group(1))
                if normalized and len(str_name_hints) >= 1:
                    break
                continue
            item = parsed_item
            changed = True
        elif isinstance(raw_item, Mapping):
            item = dict(raw_item)
        else:
            changed = True
            continue

        fn_obj = item.get("function")
        if isinstance(fn_obj, Mapping):
            item.pop("function", None)
            if not str(item.get("name") or "").strip() and fn_obj.get("name"):
                item["name"] = str(fn_obj.get("name") or "").strip()
            if item.get("arguments") is None and "arguments" in fn_obj:
                item["arguments"] = fn_obj.get("arguments")
            changed = True

        name = str(item.get("name") or "").strip()
        if not name:
            for alias_k in ("tool", "tool_name", "function"):
                alias_val = item.pop(alias_k, None)
                if isinstance(alias_val, str) and alias_val.strip():
                    name = alias_val.strip()
                    changed = True
                    break

        raw_arg = item.get("arguments")
        if raw_arg is None:
            for arg_alias in ("args", "params"):
                if arg_alias in item:
                    raw_arg = item.pop(arg_alias)
                    changed = True
                    break

        arg_map = _parse_json_mapping(raw_arg)
        extra_fields = {k: v for k, v in item.items() if k not in ("name", "tool", "tool_name", "function", "arguments", "args", "params")}
        if extra_fields and (arg_map is None or arg_map == {}) and (
            name in _rs._HIVE_TOOL_NAMES or (in_swarm and (bool(name) or _infer_hive_tool_from_args(extra_fields, allow_generic=True)))
        ):
            arg_map = extra_fields
            raw_arg = extra_fields
            changed = True

        if not name and arg_map is not None and (
            in_swarm
            or str(arg_map.get("action") or "").strip().lower() == "reopen"
        ):
            inferred = _infer_hive_tool_from_args(arg_map, allow_generic=True)
            if inferred:
                name = inferred
                if name == "hive_task" and "items" in arg_map and not any(k in arg_map for k in ("task", "step_id", "task_id")):
                    arg_map = dict(arg_map)
                    if str(arg_map.get("action") or "").strip().lower() in ("", "claim"):
                        arg_map["action"] = "lease"
                    if "paths" not in arg_map:
                        arg_map["paths"] = arg_map["items"]
                elif name == "hive_post" and "question" in arg_map and "tried" in arg_map:
                    arg_map = dict(arg_map)
                    arg_map.setdefault("decision", True)
                    if not arg_map.get("message") and not arg_map.get("body"):
                        arg_map["message"] = str(arg_map.get("question") or "")
                changed = True

        if name.startswith("hive_") or name in _rs._HIVE_TOOL_NAMES:
            targets_hive = True

        out_entry: dict[str, Any] = {}
        if name:
            out_entry["name"] = name
        if arg_map is not None:
            out_entry["arguments"] = arg_map
        elif raw_arg is not None:
            out_entry["arguments"] = raw_arg
        else:
            out_entry["arguments"] = {}
        normalized.append(out_entry)

    if str_name_hints:
        for out_entry in normalized:
            if not out_entry.get("name"):
                out_entry["name"] = str_name_hints[0]
                targets_hive = True
                changed = True
                break

    if not normalized or not changed or not (in_swarm or targets_hive):
        return None
    return {"calls": normalized}


def _spawn_shaped_args(arg_map: Mapping[str, Any]) -> bool:
    if not isinstance(arg_map, Mapping) or not arg_map:
        return False
    return any(k in arg_map for k in _SPAWN_ARG_KEYS)


def _repair_role_as_spawn_calls(
    wrapped_calls: list[tuple[str, dict[str, Any]]],
    *,
    active_swarm: bool = False,
) -> list[dict[str, Any]] | None:
    out: list[dict[str, Any]] = []
    changed = False
    for wn, wa in wrapped_calls:
        raw_role, canon_role = _match_swarm_role_name(wn, active_swarm=active_swarm)
        if raw_role and _spawn_shaped_args(wa):
            spawn_args = dict(wa)
            spawn_args.setdefault("name", str(raw_role).lstrip("@"))
            spawn_args.setdefault("role", canon_role)
            if "brief" not in spawn_args:
                for bk in ("goal", "task", "objective", "prompt", "instructions"):
                    val = spawn_args.get(bk)
                    if isinstance(val, str) and val.strip():
                        spawn_args["brief"] = val.strip()
                        break
            out.append({"name": "hive_spawn", "arguments": spawn_args})
            changed = True
        else:
            out.append({"name": wn, "arguments": dict(wa)})
    return out if changed else None


# ── Shared-repo claim fence (ABA / lost update) ──────────────────────────────
# The conflict check next to it only asks "is somebody holding this path now?".
# A worker whose lease expired during a long build, whose peer then edited and
# released the same path, would see no live conflict and clobber the peer.  The
# fence asks the affirmative question ("do I still own it?") and, when the answer
# is no, uses the append-only claim history to tell a safe re-acquire apart from a
# stale write.  Worktree-isolated and read-only lanes are never fenced here.

def _claim_attempt_start(step: Mapping[str, Any] | None, member: Mapping[str, Any] | None) -> float:
    """Wall-clock start of the caller's current attempt/wake (0.0 when unknown)."""
    for row in (member, step):
        if not row:
            continue
        with contextlib.suppress(Exception):
            ts = float(row.get("started_ts") or 0.0)
            if ts > 0.0:
                return ts
    return 0.0


def _shared_repo_claim_targets(
    items: Iterable[str],
    project_root: str,
    scratch_dirs: Iterable[Any] = (),
) -> list[str]:
    """Absolute in-repo write targets that participate in shared-repo fencing.

    Items outside the project root (temp files, other checkouts) and items inside
    the caller's own scratch are left alone: they cannot race a peer's lane.
    """
    root_raw = str(project_root or "").strip()
    if not root_raw:
        return []
    root_vars = _ig._realpath_variants(Path(_ig._from_msys_drive_path(root_raw)))
    scratch_vars: list[Path] = []
    for d in scratch_dirs or ():
        raw_d = str(d or "").strip()
        if not raw_d:
            continue
        with contextlib.suppress(Exception):
            scratch_vars.extend(_ig._realpath_variants(Path(_ig._from_msys_drive_path(raw_d))))
    out: list[str] = []
    for item in items or ():
        raw = str(item or "").strip()
        if not raw:
            continue
        cand = _ig._from_msys_drive_path(raw)
        if not (os.path.isabs(cand) or re.match(r"^[A-Za-z]:[\\/]", cand)):
            cand = os.path.join(_ig._from_msys_drive_path(root_raw), cand.replace("/", os.sep))
        with contextlib.suppress(OSError):
            cand = os.path.normpath(cand)
        variants = _ig._realpath_variants(Path(cand))
        in_root = any(v == r or v.is_relative_to(r) for v in variants for r in root_vars)
        in_scratch = any(v == s or v.is_relative_to(s) for v in variants for s in scratch_vars)
        if in_root and not in_scratch:
            out.append(cand)
    return list(dict.fromkeys(out))


def _claim_display_item(item: str, project_root: str = "") -> str:
    raw = str(item or "")
    root = str(project_root or "").strip()
    if raw and root:
        with contextlib.suppress(Exception):
            rel = os.path.relpath(raw, root)
            if rel and rel != "." and not rel.startswith("..") and not os.path.isabs(rel):
                return rel.replace("\\", "/")
    return raw.replace("\\", "/")


def _claim_fence_block_message(failure: Mapping[str, Any], *, project_root: str = "") -> str:
    item = _claim_display_item(str(failure.get("item") or ""), project_root)
    code = str(failure.get("error_code") or "claim_not_held")
    holder = str(failure.get("holder_label") or failure.get("holder") or "")
    action = str(failure.get("action") or "")
    reclaim = f"hive_task(action='lease', op='renew', paths=[{item!r}])"
    if code == "stale_lease_gen":
        return (
            f"[swarm] Outdated file claim on {item!r}: your claim was superseded "
            f"(version {int(failure.get('caller_lease_gen') or 0)} -> {int(failure.get('observed_lease_gen') or 0)}, "
            f"{action or 'claim'} by {holder or 'another teammate'}). "
            "Your write would overwrite newer changes. Re-read the current file, re-claim it with "
            f"`{reclaim}`, and retry the edit against the current tree."
        )
    if code == "claim_conflict":
        left = int(failure.get("expires_in") or 0)
        suffix = f" ({left}s left)" if left else ""
        return (
            f"[swarm] Claim conflict on {item!r}: held by {holder or 'another teammate'}{suffix}. "
            "Coordinate via hive_post or wait for release before editing."
        )
    return (
        f"[swarm] You do not hold a claim on {item!r}: {int(failure.get('newer_records') or 0)} newer claim "
        f"update(s) (latest {action or 'claim'} by {holder or 'another teammate'}) landed after your "
        "attempt started. Re-read the file, claim it with "
        f"`{reclaim}`, then retry the edit."
    )


def _enforce_shared_repo_claim_fence(
    conn: Any,
    *,
    scope_id: str,
    canon_sid: str,
    session_id: str,
    coords: tuple[str, str] | None,
    tool_name: str,
    items: Iterable[str],
    step: Mapping[str, Any] | None,
    member: Mapping[str, Any] | None,
    project_root: str,
    scratch_dirs: Iterable[Any] = (),
    mode: str = "refuse",
) -> dict[str, Any] | None:
    """Heartbeat the caller's live leases, then refuse a shared-repo write it no longer owns.

    Returns a block envelope on a typed refusal, else ``None``.  Never raises: a
    ``pre_tool_call`` hook that raised would fail the whole call.
    """
    if not (scope_id and canon_sid):
        return None
    bus_m = _rs._bus_mod()
    hb_fn = getattr(bus_m, "claim_heartbeat", None)
    fence_fn = getattr(bus_m, "claim_fence_check", None)
    if not callable(hb_fn) and not callable(fence_fn):
        return None
    ttl = int(getattr(bus_m, "DEFAULT_CLAIM_TTL", 1800) or 1800)
    if callable(hb_fn):
        with contextlib.suppress(Exception):
            hb_fn(conn, scope_id, canon_sid, ttl=ttl)
    if str(mode or "") != "refuse" or not callable(fence_fn):
        return None
    targets = _shared_repo_claim_targets(items, project_root, scratch_dirs)
    if not targets:
        return None
    verdict = fence_fn(
        conn,
        scope_id,
        canon_sid,
        targets,
        attempt_ts=_claim_attempt_start(step, member),
        project_root=project_root,
        ttl=ttl,
    )
    if not isinstance(verdict, Mapping) or verdict.get("ok", True):
        return None
    failures = verdict.get("failures") or []
    first = failures[0] if failures and isinstance(failures[0], Mapping) else {}
    return _block_pre_tool_call(
        session_id,
        coords,
        tool_name,
        _claim_fence_block_message(first, project_root=project_root),
        role=str((member or {}).get("role_profile") or ""),
    )


def _tool_metadata_for(tool_name: str, call_metadata: Any = None) -> Any:
    """Resolve a tool's declared metadata: this call's mapping first, then the registry."""
    name = str(tool_name or "").strip()
    if isinstance(call_metadata, Mapping):
        for key in (name, name.lower()):
            if key in call_metadata:
                return call_metadata[key]
        if any(k in call_metadata for k in ("readOnlyHint", "read_only_hint", "annotations", "metadata")):
            return call_metadata
    return _TOOL_METADATA.get(name)


def _host_adapter_module() -> Any:
    """TOOL-10: the host adapter seam, loaded lazily (hooks must stay cheap)."""
    with contextlib.suppress(Exception):
        mod = _import_plugin_module(__package__, "_runner.host_adapter")
        if mod is not None:
            return mod
    try:
        from .._runner import host_adapter as _ha  # type: ignore[import-not-found]

        return _ha
    except Exception:
        try:  # bare (path-loaded) import mode
            import host_adapter as _ha  # type: ignore[no-redef]

            return _ha
        except Exception:
            return None


def _host_advertised_tool_names() -> set[str]:
    """Names the live host currently exposes (its tool registry), when importable.

    The static ``HOST_BUILTIN_TOOL_NAMES`` set is a floor, not a ceiling: a host release
    that adds ``notes_v2`` must not start failing closed on a tool it itself advertises.
    ``ToolRegistry`` is the seam over that registry (TOOL-10) — the hook never imports
    ``tools.registry`` itself.
    """
    mod = _host_adapter_module()
    if mod is None:
        return set()
    with contextlib.suppress(Exception):
        return set(mod.host_adapter().tool_registry.advertised_tool_names() or ())
    return set()


def _classify_entry_posture(entry: dict[str, Any], *, call_metadata: Any = None, known: Any = None) -> Any:
    """Attach the unknown-tool posture to one entry and return it."""
    name = str(entry.get("name") or "")
    known_names: set[str] = set(known or ())
    known_names.update(str(n) for n in getattr(_rs, "PUBLIC_HIVE_TOOL_NAMES", ()))
    known_names.update(str(n) for n in getattr(_rs, "_HIVE_TOOL_NAMES", ()))
    known_names.update(_host_advertised_tool_names())
    posture = _policies.classify_tool_posture(
        name,
        metadata=_tool_metadata_for(name, call_metadata),
        known_names=known_names,
    )
    entry["posture"] = posture
    if posture.mutating:
        entry["unknown_mutating"] = True
    return posture


def _unknown_tool_block_message(entry: Mapping[str, Any], role_profile: str, *, why: str) -> str:
    """Denial text that names the rule and the tool, not just the role."""
    posture = entry.get("posture")
    rule = getattr(posture, "rule", "swarm:unknown-tool:mutating")
    reason = getattr(posture, "reason", "")
    name = str(entry.get("name") or "tool")
    return (
        f"[swarm] `{name}` is not a built-in or hive_* tool and does not declare read-only access, "
        f"so it is treated as mutating. {why}"
        + (f" ({reason})" if reason else "")
        + " Mark it read-only in tool metadata, or run it from a writable role."
    )


def _unknown_tool_approval_gate(
    conn: Any,
    session_id: str,
    coords: tuple[str, str] | None,
    scope_id: str,
    entries: list[dict[str, Any]],
    *,
    role_profile: str = "",
) -> dict[str, Any] | None:
    """Require a parameter-bound Tier-3 approval for an unknown mutating tool.

    An unknown tool on a mutating-capable lane is not blocked outright (the lane may
    legitimately need that MCP server) but it is never *silently* run: the call needs a
    sha256-bound approval, exactly like ``git push``. ``approval_has_valid`` consumes
    the approval on the retry, so a stale approval cannot authorize a different payload.
    """
    if not entries or not scope_id:
        return None
    bus_m = _rs._bus_mod()
    approve_fn = getattr(bus_m, "approval_has_valid", None)
    for entry in entries:
        name = str(entry.get("name") or "")
        args_obj = entry.get("args_dict") if isinstance(entry.get("args_dict"), Mapping) else {}
        blob = json.dumps(args_obj, sort_keys=True, default=str)
        a_hash = hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()
        if callable(approve_fn):
            try:
                if approve_fn(conn, scope_id, tool_name=name, args_sha256=a_hash, consume=True):
                    continue
            except Exception:
                pass
        posture = entry.get("posture")
        reason = getattr(posture, "reason", "") or "unknown tool"
        return {
            "action": "approve",
            "message": (
                f"[swarm] Unrecognized tool `{name}` ({reason}) is treated as mutating "
                f"and needs a one-time approval for this exact payload "
                f"(sha256={a_hash[:12]}). Approve once to run it, or mark the tool "
                "read-only in tool metadata for read-only roles."
            ),
            "rule_key": f"swarm:unknown-tool:{a_hash[:16]}",
        }
    return None


def _workspace_missing_message(root: str) -> str:
    return (
        f"[swarm] Project root {root!r} is gone (moved or deleted mid-run): this scope is "
        "paused_workspace_missing, so no mutation can be verified or landed. Restore the folder "
        "and run `/swarm resume`, or `hive_scope(action='close')` to retire the scope quietly."
    )


def _note_workspace_pause(conn: Any, scope_id: str, root: str, *, missing: bool) -> None:
    """Record/clear ``paused_workspace_missing`` on the scope's watchdog state (best effort)."""
    bus_m = _rs._bus_mod()
    st_get = getattr(bus_m, "scope_watchdog_state_get", None)
    st_set = getattr(bus_m, "scope_watchdog_state_set", None)
    if not (callable(st_get) and callable(st_set)) or not scope_id:
        return
    with contextlib.suppress(Exception):
        st = dict(st_get(conn, scope_id) or {})
        if missing:
            if not st.get("workspace_missing"):
                st["workspace_missing"] = {"root": str(root or ""), "ts": time.time()}
                st_set(conn, scope_id, st)
        elif st.pop("workspace_missing", None) is not None:
            st_set(conn, scope_id, st)


def _resume_provider_pause_for_owner(conn: Any, scope_id: str, root_swarm_id: str) -> None:
    """A Primary tool call proves the provider is answering again: lift ``paused_provider``.

    The outage path parks lanes and mutes the watchdog until someone resumes. The owner's
    own model having produced a tool call *is* that resume signal, so the pause is cleared
    and the parked lanes are re-woken instead of waiting for a manual command.
    """
    bus_m = _rs._bus_mod()
    st_get = getattr(bus_m, "scope_watchdog_state_get", None)
    if not callable(st_get):
        return
    with contextlib.suppress(Exception):
        st = st_get(conn, scope_id) or {}
        if not isinstance(st, Mapping) or not st.get("provider_pause"):
            return
        from .._runner import child_turn as _child_turn  # local import: hooks must stay cheap

        _child_turn.resume_after_provider_outage(conn, root_swarm_id or scope_id, scope_id)


_SEAT_BUDGET_LOCK = threading.Lock()
_SEAT_DOMAIN_CALLS: dict[tuple[str, int, int, str], int] = {}
_SEAT_MAKER_REMINDED: set[tuple[str, int, int, str]] = set()
_SEAT_BUDGET_CAP = 4096
_SEAT_PROBE_EXEMPT_READ_TOOLS = frozenset({
    "read_file", "search_files", "ls", "grep", "glob", "find_files",
    "view_file", "list_dir", "vision_analyze",
})

_SPEC_TEST_ROLES = frozenset({"spec_test_author", "spec-tester", "spec_tester"})
_SEAT_BUDGET_EXEMPT_TOOLS = frozenset({"hive_submit", "hive_post", "hive_escalate"})
_READONLY_BLOCKED_WRITE_TOOLS = frozenset(
    {
        *getattr(_rs, "WRITE_TOOLS", ()),
        "write_file",
        "patch",
        "edit_file",
        "multi_edit",
        "apply_patch",
        "create_file",
        "delete_file",
        "notebook_edit",
        "str_replace",
        "move_file",
        "copy_file",
        "replace_in_file",
        "insert_text",
        "append_file",
    }
)
_TIER1_GATE_NAMES = frozenset({"1", "T1", "TIER1", "A", "B"})
_TIER1_FLAT_TOPOLOGIES = frozenset({"sequential", "pipeline", "builder-verifier", "single"})
_DIRECT_SSH_RE = re.compile(r"^\s*(?:ssh|scp|sftp|rsync)(?:\.exe)?\b", re.IGNORECASE)

_VERIFIER_PROBE_BUDGET_MSG = (
    "Verification probe budget reached; submit your spec-grounded verdict via hive_submit now."
)
_JUDGE_REPORT_EXTS = frozenset(
    {
        ".md", ".markdown", ".txt", ".rst", ".json", ".html", ".htm", ".csv",
        ".log", ".xml", ".yaml", ".yml", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".pdf",
    }
)
_JUDGE_PROBE_EXTS = frozenset({".js", ".mjs", ".cjs", ".ts", ".mts", ".py", ".sh"})
_JUDGE_PROBE_DIRS = frozenset({"verification", "verify", "reports", "report", "probes", "probe", "scratch", "qa"})
_REPO_MANIFEST_BASENAMES = frozenset(
    {
        "package.json", "package-lock.json", "tsconfig.json", "jsconfig.json",
        "composer.json", "docker-compose.yml", "docker-compose.yaml",
        "pyproject.toml", "cargo.toml", "go.mod",
    }
)


def _is_direct_ssh_call(wrapped_calls: list[tuple[str, Any]]) -> bool:
    """True when every wrapped call is a direct remote SSH/SCP/SFTP/RSYNC shell command."""
    if not wrapped_calls:
        return False
    for wn, wa in wrapped_calls:
        if str(wn or "").strip().lower() not in _rs._SHELL_TOOLS:
            return False
        cmd = str((_rs._args_dict(wa) if isinstance(wa, Mapping) else {}).get("command") or "").strip()
        if not cmd or not _DIRECT_SSH_RE.match(cmd):
            return False
    return True


def reset_seat_budgets_for_tests() -> None:
    """Clear in-RAM per-seat domain call budgets and reminder flags (tests only)."""
    with _SEAT_BUDGET_LOCK:
        _SEAT_DOMAIN_CALLS.clear()
        _SEAT_MAKER_REMINDED.clear()


def _sync_baton_module() -> Any:
    """Lazy, fail-safe loader for ``_runner.sync_baton``."""
    with contextlib.suppress(Exception):
        return _import_plugin_module(__package__, "_runner.sync_baton")
    return None


def _seat_cfg_int(key: str, default: int) -> int:
    with contextlib.suppress(Exception):
        rc = _rs.get_runtime_config()
        if isinstance(rc, Mapping) and key in rc and rc.get(key) is not None:
            return max(0, int(rc.get(key)))
    return max(0, int(default))


def _bundle_tests_green(bundle: Any) -> bool:
    """True when a PrecomputedVerifyBundle reports green builder tests (and obligation green/absent)."""
    if bundle is None:
        return False
    if isinstance(bundle, Mapping):
        inner = bundle.get("precomputed_verify_bundle")
        if isinstance(inner, Mapping):
            bundle = inner
        rc_raw = bundle.get("builder_test_rc")
        if rc_raw is None:
            return False
        try:
            if int(rc_raw) != 0:
                return False
        except (TypeError, ValueError):
            return False
        obl_rc = bundle.get("obligation_rc")
        if obl_rc is not None:
            try:
                if int(obl_rc) != 0:
                    return False
            except (TypeError, ValueError):
                return False
        return True
    rc_raw = getattr(bundle, "builder_test_rc", None)
    if rc_raw is None:
        return False
    try:
        if int(rc_raw) != 0:
            return False
    except (TypeError, ValueError):
        return False
    obl_rc = getattr(bundle, "obligation_rc", None)
    if obl_rc is not None:
        try:
            if int(obl_rc) != 0:
                return False
        except (TypeError, ValueError):
            return False
    return True


def _resolve_seat_gate_context(session_id: str, coords: tuple[str, str] | None) -> dict[str, Any]:
    """Resolve seat role, readonly-judge status, explicit packet cap, bundle status, and Tier-1 flag."""
    role_profile = str(_rs._get_session_role_profile(session_id) or "").strip().lower().lstrip("@")
    lane_key = ""
    is_owner = False
    is_spec_author = role_profile in _SPEC_TEST_ROLES
    bundle: Any = None
    explicit_max_calls: int | None = None
    is_tier1 = True
    project_root = ""
    scratch_dir = ""
    own_scratch_dirs: list[Path] = []
    allowed_paths: list[str] = []
    pkt_read_only: bool | None = None
    obligation_probe_path = ""
    pkt_cwd = ""
    step_id_ctx = 0
    attempt_ctx = 1
    scope_id = str(coords[1] or coords[0] or "") if coords else ""
    conn, must_close = _open_gate_conn(session_id)
    if conn is not None:
        try:
            if not scope_id:
                scope_id = str(_rs._resolve_scope_for_session(conn, session_id, prefer_owned=False) or "")
            if scope_id:
                scope = _rs._scope_get(conn, scope_id)
                member = _rs._roster_row(conn, scope_id, session_id)
                canon_sid = str((member or {}).get("child_session") or "") or str(_rs._tip_alias_get(session_id) or session_id)
                step = _rs._step_for_session(conn, scope_id, canon_sid) or _rs._step_for_session(conn, scope_id, session_id)
                if step:
                    with contextlib.suppress(TypeError, ValueError):
                        step_id_ctx = int(step.get("step_id") or 0)
                    with contextlib.suppress(TypeError, ValueError):
                        attempt_ctx = max(1, int(step.get("attempt") or 1))
                if not role_profile:
                    role_profile = str(
                        (step or {}).get("role_profile")
                        or (member or {}).get("role_profile")
                        or ""
                    ).strip().lower().lstrip("@")
                lane_key = str(
                    (step or {}).get("lane_key")
                    or (step or {}).get("name")
                    or (member or {}).get("role_name")
                    or ""
                ).strip().lower().lstrip("@")
                is_owner = bool(
                    scope
                    and str(scope.get("owner_session") or "") in (session_id, canon_sid)
                    and not member
                    and not step
                )
                pkt = _rs._step_work_packet(step) if step else {}
                if isinstance(pkt, Mapping):
                    if pkt.get("spec_test_author") or str(pkt.get("role") or "").strip().lower() in _SPEC_TEST_ROLES:
                        is_spec_author = True
                    if "precomputed_verify_bundle" in pkt:
                        bundle = pkt.get("precomputed_verify_bundle")
                    if "max_tool_calls" in pkt and pkt.get("max_tool_calls") is not None:
                        with contextlib.suppress(TypeError, ValueError):
                            explicit_max_calls = max(0, int(pkt.get("max_tool_calls")))
                    if isinstance(pkt.get("read_only"), bool):
                        pkt_read_only = bool(pkt.get("read_only"))
                    obligation_probe_path = str(pkt.get("obligation_probe_path") or "").strip()
                    pkt_cwd = str(pkt.get("cwd") or "").strip()
                    project_root = str(pkt.get("project_root") or "").strip()
                    raw_ap = pkt.get("allowed_paths")
                    if isinstance(raw_ap, (list, tuple)):
                        allowed_paths.extend(str(p).strip() for p in raw_ap if str(p or "").strip())
                    elif isinstance(raw_ap, str) and raw_ap.strip():
                        allowed_paths.append(raw_ap.strip())
                if member and member.get("allowed_paths_json"):
                    with contextlib.suppress(Exception):
                        m_ap = json.loads(str(member.get("allowed_paths_json") or "[]"))
                        if isinstance(m_ap, list):
                            for p in m_ap:
                                ps = str(p or "").strip()
                                if ps and ps not in allowed_paths:
                                    allowed_paths.append(ps)
                if scope:
                    tier = str(scope.get("tier") or "B").strip().upper()
                    lp: dict[str, Any] = {}
                    with contextlib.suppress(Exception):
                        raw_lp = json.loads(str(scope.get("loop_spec_json") or "{}"))
                        if isinstance(raw_lp, Mapping):
                            lp = dict(raw_lp)
                    if not project_root:
                        project_root = str(lp.get("project_root") or lp.get("cwd") or "").strip()
                    has_coord = bool(lp.get("needs_coordinator"))
                    if not has_coord:
                        with contextlib.suppress(Exception):
                            crow = conn.execute(
                                "SELECT 1 FROM roster WHERE scope_id = ? "
                                "AND lower(COALESCE(role_profile, '')) IN ('coordinator', 'lead') "
                                "AND lower(COALESCE(state, '')) != 'retired' LIMIT 1",
                                (scope_id,),
                            ).fetchone()
                            has_coord = crow is not None
                    adm = lp.get("admission")
                    adm_tier = str(adm.get("tier") or "").strip().lower() if isinstance(adm, Mapping) else ""
                    if adm_tier in ("tier_1", "tier1", "t1", "1"):
                        is_tier1 = not has_coord
                    elif adm_tier in ("tier_2", "tier2", "t2", "2", "tier_3", "tier3", "t3", "3"):
                        is_tier1 = False
                    else:
                        topo = str(lp.get("topology") or "").strip().lower()
                        is_tier1 = (not has_coord) and (tier in _TIER1_GATE_NAMES or topo in _TIER1_FLAT_TOPOLOGIES)
                with contextlib.suppress(Exception):
                    scratch_dir = str(_rs._step_scratch_dir(step, tuple(allowed_paths)) or "").strip()
                # Scratch dirs are only inspected for readonly judges (spec_test_author / verifier
                # report routing); skip the extra DB lookup for makers and coordinators.
                if (
                    not is_owner
                    and (
                        _policies.is_judge_role(role_profile)
                        or is_spec_author
                        or lane_key in _SPEC_TEST_ROLES
                        or "spec_test" in lane_key
                    )
                ):
                    with contextlib.suppress(Exception):
                        own_scratch_dirs = list(
                            _ig._caller_own_scratch_dirs(
                                canon_sid, coords, step, member, write_paths=tuple(allowed_paths)
                            )
                            or ()
                        )
        except Exception:
            pass
        finally:
            _release_gate_conn(conn, must_close)
    if lane_key in _SPEC_TEST_ROLES or "spec_test" in lane_key:
        is_spec_author = True
    is_verifier = _policies.is_judge_role(role_profile) and not is_owner
    is_readonly_judge = (is_verifier or is_spec_author) and not is_owner
    _allow_scratch = True
    with contextlib.suppress(Exception):
        _rp_obj = _policies.resolve_role_profile(role_profile, strict=False) if role_profile else None
        if _rp_obj is not None and getattr(_rp_obj, "allow_scratch_write", True) is False:
            _allow_scratch = False
    is_coordinator = (
        not is_owner
        and (
            _policies.is_manager_role(role_profile)
            or "coordinator" in role_profile
            or "orchestrator" in role_profile
        )
    )
    is_maker = (
        not is_owner
        and not is_coordinator
        and not is_readonly_judge
        and _policies.is_maker_role(role_profile)
    )
    return {
        "scope_id": scope_id,
        "step_id": step_id_ctx,
        "attempt": attempt_ctx,
        "role_profile": role_profile,
        "lane_key": lane_key,
        "is_owner": is_owner,
        "is_verifier": is_verifier,
        "is_spec_test_author": is_spec_author,
        "is_readonly_judge": is_readonly_judge,
        "allow_scratch_write": _allow_scratch,
        "is_coordinator": is_coordinator,
        "is_maker": is_maker,
        "is_tier1": is_tier1,
        "bundle": bundle,
        "explicit_max_tool_calls": explicit_max_calls,
        "project_root": project_root,
        "scratch_dir": scratch_dir,
        "own_scratch_dirs": own_scratch_dirs,
        "allowed_paths": allowed_paths,
        "pkt_read_only": pkt_read_only,
        "obligation_probe_path": obligation_probe_path,
        "pkt_cwd": pkt_cwd,
    }


def _extract_write_operands(tool_name: str, raw_args: Any) -> list[str]:
    """Return every path operand referenced by a structured write/patch call."""
    args_d = _rs._args_dict(raw_args) if isinstance(raw_args, Mapping) else {}
    out = [raw for _, raw in _virtual_operands(tool_name, args_d)]
    for pkey in ("patch", "diff"):
        raw_patch = args_d.get(pkey)
        if isinstance(raw_patch, str) and raw_patch.strip():
            for line in raw_patch.splitlines():
                m = _V4A_PATH_LINE_RE.match(line)
                if m:
                    hdr = m.group(2).strip()
                    if hdr:
                        out.append(hdr)
    return list(dict.fromkeys(out))


def _seat_scratch_dirs(ctx_info: Mapping[str, Any]) -> list[Path]:
    dirs: list[Path] = []
    sd = str(ctx_info.get("scratch_dir") or "").strip()
    if sd:
        with contextlib.suppress(Exception):
            dirs.extend(_ig._realpath_variants(Path(_ig._from_msys_drive_path(sd))))
    for d in ctx_info.get("own_scratch_dirs") or ():
        with contextlib.suppress(Exception):
            dirs.extend(_ig._realpath_variants(Path(d)))
    seen: set[str] = set()
    uniq: list[Path] = []
    for d in dirs:
        k = str(d)
        if k not in seen:
            seen.add(k)
            uniq.append(d)
    return uniq


def _spec_test_author_write_allowed(tool_name: str, raw_args: Any, ctx_info: Mapping[str, Any]) -> bool:
    """V1: allow @spec_test_author writes strictly inside its scratch allowed_paths; block all repo writes."""
    if not ctx_info.get("is_spec_test_author") or ctx_info.get("pkt_read_only") is True:
        return False
    allowed_paths = tuple(str(p).strip() for p in (ctx_info.get("allowed_paths") or ()) if str(p or "").strip())
    scratch_dirs = _seat_scratch_dirs(ctx_info)
    if not allowed_paths or not scratch_dirs:
        return False
    operands = _extract_write_operands(tool_name, raw_args)
    if not operands:
        return False
    args_d = _rs._args_dict(raw_args) if isinstance(raw_args, Mapping) else {}
    scratch_dir = str(ctx_info.get("scratch_dir") or "").strip() or str(scratch_dirs[0])
    project_root = str(ctx_info.get("project_root") or "").strip()
    probe_path = str(ctx_info.get("obligation_probe_path") or "").strip()
    base_cwd = _ig._session_or_process_cwd(args_d) or ""
    if not base_cwd:
        pkt_cwd = str(ctx_info.get("pkt_cwd") or "").strip()
        if pkt_cwd and _ig._is_target_in_dirs(pkt_cwd, scratch_dirs, project_root=project_root, worktree_root=scratch_dir):
            base_cwd = pkt_cwd
    for raw in operands:
        clean = _virtual_clean(raw)
        if not clean or _ig._has_unsafe_target_path(clean, worktree_root=scratch_dir):
            return False
        p = Path(clean)
        if not p.is_absolute():
            if not base_cwd:
                return False
            resolved = str(Path(base_cwd) / clean)
        else:
            resolved = clean
        if not _ig._is_target_in_dirs(
            resolved, scratch_dirs, base_cwd=base_cwd, project_root=project_root, worktree_root=scratch_dir
        ):
            return False
        matched_probe = False
        if probe_path:
            with contextlib.suppress(Exception):
                t_vars = set(_ig._realpath_variants(Path(resolved)))
                p_vars = set(_ig._realpath_variants(Path(_virtual_clean(probe_path))))
                matched_probe = bool(t_vars & p_vars)
        if not matched_probe and not _virtual_allowed(
            resolved, allowed_paths, lane_root=scratch_dir, project_root=project_root, base_cwd=base_cwd
        ):
            return False
    return True


def _judge_report_write_eligible(tool_name: str, raw_args: Any, ctx_info: Mapping[str, Any]) -> bool:
    """V2/EL-02: allow read-only judge report & probe writes strictly routed to ``scratch_dir``.

    Covers all non-spec_test_author judge roles (respecting ``warden.allow_scratch_write=False``),
    supports probe scripts (``.js/.mjs/.ts/.py/.sh``) and relative report/probe paths, while
    still blocking repo manifests, path escapes, and patch/edit/delete tools.
    """
    if not (ctx_info.get("is_verifier") or ctx_info.get("is_readonly_judge")) or ctx_info.get("is_spec_test_author"):
        return False
    if ctx_info.get("allow_scratch_write") is False:
        return False
    if tool_name not in _VIRTUAL_CONTENT_TOOLS:
        return False
    args_d = _rs._args_dict(raw_args) if isinstance(raw_args, Mapping) else {}
    if args_d.get("patch") or args_d.get("diff"):
        return False
    operands = [raw for _, raw in _virtual_operands(tool_name, args_d)]
    if not operands:
        return False
    project_root = str(ctx_info.get("project_root") or "").strip()
    scratch_dirs = _seat_scratch_dirs(ctx_info)
    for raw in operands:
        clean = _virtual_clean(raw)
        if not clean or _ig._has_unsafe_target_path(clean):
            return False
        p = Path(clean)
        ext = p.suffix.lower()
        is_report_ext = ext in _JUDGE_REPORT_EXTS
        is_probe_ext = ext in _JUDGE_PROBE_EXTS
        if not (is_report_ext or is_probe_ext):
            return False
        if p.name.lower() in _REPO_MANIFEST_BASENAMES:
            return False
        if not p.is_absolute():
            # Relative report/probe path (e.g. "REPORT.md", "verification/verify.js") -> eligible for scratch routing.
            # Reject Windows drive-relative ("C:evil.js") and NTFS ADS colon paths ("a:b.js").
            if p.drive or ":" in clean:
                return False
            parts = [part for part in p.parts if part not in ("", ".")]
            if any(part == ".." for part in parts):
                return False
            # Probe script extensions (js/py/ts/sh) must target a verification/scratch subfolder — never repo source (e.g. src/app.py).
            if is_probe_ext and not (len(parts) >= 2 and parts[0].lower() in _JUDGE_PROBE_DIRS):
                return False
            continue
        in_scratch = bool(scratch_dirs) and _ig._is_target_in_dirs(
            clean, scratch_dirs, project_root=project_root
        )
        if in_scratch:
            continue
        rel_in_proj = _virtual_rel_inside(clean, project_root) if project_root else None
        if rel_in_proj is None:
            return False
        if is_probe_ext:
            rel_parts = [part for part in Path(rel_in_proj).parts if part not in ("", ".")]
            if not (len(rel_parts) >= 2 and rel_parts[0].lower() in _JUDGE_PROBE_DIRS):
                return False
    return True


def _seat_budget_key(
    session_id: str,
    coords: tuple[str, str] | None,
    *,
    step_id: int = 0,
    attempt: int = 1,
) -> tuple[str, int, int, str]:
    """Contract 4: per-step/attempt seat budget key so retries never inherit exhausted counts."""
    scope_id = str(coords[1] or coords[0] or "") if coords else ""
    canon_sid = str(_rs._tip_alias_get(session_id) or session_id)
    return (scope_id, int(step_id or 0), max(1, int(attempt or 1)), canon_sid)


def _is_probe_cap_exempt_call(
    wrapped_calls: list[tuple[str, Any]],
    ctx_info: Mapping[str, Any],
) -> bool:
    """Exempt read-only inspection and own-scratch writes from probe caps even when cap > 0."""
    if not wrapped_calls:
        return True
    scratch_dirs = [str(d) for d in (ctx_info.get("own_scratch_dirs") or ()) if str(d or "").strip()]
    sd = str(ctx_info.get("scratch_dir") or "").strip()
    if sd and sd not in scratch_dirs:
        scratch_dirs.append(sd)
    proj_root = str(ctx_info.get("project_root") or "").strip()
    for raw_wn, raw_wa in wrapped_calls:
        cn = str(raw_wn or "").strip().lower()
        if not cn or cn in _SEAT_BUDGET_EXEMPT_TOOLS or cn.startswith("hive_"):
            continue
        if cn in _SEAT_PROBE_EXEMPT_READ_TOOLS:
            continue
        if cn in _READONLY_BLOCKED_WRITE_TOOLS and scratch_dirs:
            targets = _extract_write_operands(cn, raw_wa)
            if targets and all(
                _ig._is_target_in_dirs(str(t), scratch_dirs, project_root=proj_root)
                for t in targets
            ):
                continue
        return False
    return True


def get_seat_domain_calls(scope_id: str, session_id: str) -> int:
    """Return Python-tracked domain tool call count for *(scope_id, session_id)*."""
    if not session_id:
        return 0
    canon_sid = str(_rs._tip_alias_get(session_id) or session_id)
    sid = str(scope_id or "")
    sids = {canon_sid, session_id}
    with _SEAT_BUDGET_LOCK:
        total = 0
        for k, v in _SEAT_DOMAIN_CALLS.items():
            if len(k) == 4 and k[0] == sid and k[3] in sids:
                total += int(v or 0)
            elif len(k) == 2 and k[0] == sid and k[1] in sids:
                total += int(v or 0)
        return total


def _enrich_storage_block_message(
    msg: str,
    session_id: str,
    coords: tuple[str, str] | None,
) -> str:
    """Append the caller's exact assigned workspace root & scratch dir to a storage block message.

    Preserves the block security invariant untouched while eliminating wasted Turn-1
    ``$ROOT`` / ``plugin-data`` discovery loops for bash workers in ``swarm-spaces``.
    """
    if not msg or not session_id or not coords:
        return msg
    conn = None
    must_close = False
    root_hint = ""
    scratch_hint = ""
    try:
        conn, must_close = _open_gate_conn(session_id)
        if conn is None:
            return msg
        scope_id = str(coords[1] or "").strip()
        if not scope_id:
            return msg
        scope = _rs._scope_get(conn, scope_id) or {}
        member = _rs._roster_row(conn, scope_id, session_id) or {}
        canon_sid = str(member.get("child_session") or session_id).strip()
        step = _rs._step_for_session(conn, scope_id, canon_sid) or {}
        pkt_raw = step.get("work_packet_json")
        pkt = json.loads(pkt_raw) if isinstance(pkt_raw, str) and pkt_raw.strip().startswith("{") else (pkt_raw if isinstance(pkt_raw, dict) else {})
        ls_raw = scope.get("loop_spec_json")
        ls = json.loads(ls_raw) if isinstance(ls_raw, str) and ls_raw.strip().startswith("{") else (ls_raw if isinstance(ls_raw, dict) else {})
        root_hint = str(
            member.get("worktree_path")
            or pkt.get("worktree_path")
            or pkt.get("workspace_root")
            or pkt.get("project_root")
            or ls.get("project_root")
            or scope.get("project_root")
            or ""
        ).strip()
        allowed = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member) or ()
        scratch_hint = str(_rs._step_scratch_dir(step, allowed) or pkt.get("scratch_dir") or "").strip()
    except Exception:
        return msg
    finally:
        if conn is not None and must_close:
            with contextlib.suppress(Exception):
                _rs._close_conn(conn)
    hints: list[str] = []
    if root_hint:
        hints.append(f"Assigned workspace root: {root_hint} (SWARM_WORKSPACE_ROOT).")
    if scratch_hint:
        hints.append(f"Assigned scratch dir: {scratch_hint}.")
    if not hints:
        return msg
    return f"{msg} {' '.join(hints)} Do not probe empty $ROOT or parent plugin-data/swarm-bus directories."


def _check_seat_budgets_and_readonly(
    session_id: str,
    coords: tuple[str, str] | None,
    wrapped_calls: list[tuple[str, Any]],
    *,
    is_new_call: bool,
) -> dict[str, str] | None:
    """Enforce read-only verifier/spec_test_author write block, probe caps, and Tier-1 maker churn guard."""
    if not session_id or not wrapped_calls:
        return None
    call_names = [str(wn or "").strip().lower() for wn, _ in wrapped_calls if str(wn or "").strip()]
    if not call_names:
        return None
    # Exempt hive_submit / hive_post / hive_escalate (and never gate pure hive_* exit calls).
    if all(cn in _SEAT_BUDGET_EXEMPT_TOOLS for cn in call_names):
        return None
    is_domain_call = any(not cn.startswith("hive_") for cn in call_names)
    ctx_info = _resolve_seat_gate_context(session_id, coords)
    is_readonly_judge = bool(ctx_info.get("is_readonly_judge"))
    is_maker = bool(ctx_info.get("is_maker"))
    if not is_readonly_judge and not is_maker:
        return None

    # 1. Verifier / judge / spec_test_author READ-ONLY write block (strict: blocks write_file/patch/etc.
    #    on repo source files, while allowing @spec_test_author scratch allowed_paths writes [V1] and
    #    judge report writes eligible for :4318-4444 scratch redirection [V2]).
    if is_readonly_judge:
        for raw_wn, raw_wa in wrapped_calls:
            cn = str(raw_wn or "").strip().lower()
            if cn not in _READONLY_BLOCKED_WRITE_TOOLS:
                continue
            if _spec_test_author_write_allowed(cn, raw_wa, ctx_info):
                continue
            if _judge_report_write_eligible(cn, raw_wa, ctx_info):
                continue
            role_lbl = "test-author (read-only on repo)" if ctx_info.get("is_spec_test_author") else (ctx_info.get("role_profile") or "verifier")
            _ro_scratch = str(ctx_info.get("scratch_dir") or "") or (
                str(ctx_info["own_scratch_dirs"][0]) if ctx_info.get("own_scratch_dirs") else ""
            )
            _ro_alt = (
                f"Write probes/reports under `{_ro_scratch}` or publish via `hive_artifact(action='publish', ...)`"
                if _ro_scratch
                else "Publish via `hive_artifact(action='publish', ...)`"
            )
            return _block_pre_tool_call(
                session_id,
                coords,
                cn,
                f"[swarm] Read-only role '{role_lbl}' cannot call `{cn}`. "
                f"{_ro_alt}, or request write access via `hive_post(to='@coordinator', message='Request write path ...', decision=True)`. "
                "Review read-only against the diff/precomputed checks and submit your verdict via `hive_submit`.",
                role=str(ctx_info.get("role_profile") or "verifier"),
            )

    if not is_domain_call:
        return None

    key = _seat_budget_key(
        session_id,
        coords,
        step_id=int(ctx_info.get("step_id") or 0),
        attempt=int(ctx_info.get("attempt") or 1),
    )
    with _SEAT_BUDGET_LOCK:
        cur = int(_SEAT_DOMAIN_CALLS.get(key, 0))

    # 2. Verifier & spec_test_author HARD max_tool_calls probe cap (default 0 = unlimited;
    #    read-only inspection and own-scratch writes are always exempt even when cap > 0).
    probe_exempt = _is_probe_cap_exempt_call(wrapped_calls, ctx_info)
    if is_readonly_judge and not probe_exempt:
        explicit_cap = ctx_info.get("explicit_max_tool_calls")
        cap_key = "max_tool_calls"
        if explicit_cap is not None:
            cap = int(explicit_cap)
        elif ctx_info.get("is_verifier"):
            if _bundle_tests_green(ctx_info.get("bundle")):
                cap_key = "verifier_green_max_tool_calls"
                cap = _seat_cfg_int(cap_key, 0)
            else:
                cap_key = "verifier_red_max_tool_calls"
                cap = _seat_cfg_int(cap_key, 0)
        else:
            cap_key = "verifier_red_max_tool_calls"
            cap = _seat_cfg_int(cap_key, 0)
        if cap > 0 and cur >= cap:
            return _block_pre_tool_call(
                session_id,
                coords,
                call_names[0],
                f"[swarm] {_VERIFIER_PROBE_BUDGET_MSG} "
                f"({cap_key}: {cur}/{cap}; Primary override: "
                f"hive_scope(action='config', op='set', key='{cap_key}', value=0))",
                role=str(ctx_info.get("role_profile") or "verifier"),
            )

    # 3. Tier-1 @maker anti-churn guard (default 0 = unlimited).
    # Direct-SSH and read-only/scratch inspection calls are never capped.
    if is_maker and bool(ctx_info.get("is_tier1")) and not _is_direct_ssh_call(wrapped_calls) and not probe_exempt:
        soft_cap = _seat_cfg_int("maker_soft_tool_call_reminder", 0)
        hard_cap = _seat_cfg_int("maker_hard_max_tool_calls", 0)
        if hard_cap > 0 and cur >= hard_cap:
            return _block_pre_tool_call(
                session_id,
                coords,
                call_names[0],
                f"[swarm] Tier-1 maker domain tool call budget reached "
                f"(maker_hard_max_tool_calls: {cur}/{hard_cap}); "
                "submit your result via `hive_submit` now (or post a blocker via `hive_post`). "
                "Primary override: hive_scope(action='config', op='set', key='maker_hard_max_tool_calls', value=0).",
                role=str(ctx_info.get("role_profile") or "coder"),
            )
        new_count = cur + (1 if is_new_call else 0)
        if soft_cap > 0 and new_count >= soft_cap:
            should_remind = False
            with _SEAT_BUDGET_LOCK:
                if key not in _SEAT_MAKER_REMINDED:
                    if len(_SEAT_MAKER_REMINDED) >= _SEAT_BUDGET_CAP:
                        for _old_key in list(_SEAT_MAKER_REMINDED)[:256]:
                            _SEAT_MAKER_REMINDED.discard(_old_key)
                    _SEAT_MAKER_REMINDED.add(key)
                    should_remind = True
            if should_remind:
                with contextlib.suppress(Exception):
                    _rs._role_hint_put(
                        session_id,
                        f"[swarm] Wrap reminder (maker_soft_tool_call_reminder: {new_count}/{soft_cap}): "
                        f"domain tool calls used on this Tier-1 task"
                        f"{f' (hard submit gate at {hard_cap})' if hard_cap > 0 else ''}. "
                        "Finish your minimal diff, verify once, and submit via `hive_submit`.",
                    )

    if is_new_call and not (is_maker and _is_direct_ssh_call(wrapped_calls)) and not probe_exempt:
        with _SEAT_BUDGET_LOCK:
            if len(_SEAT_DOMAIN_CALLS) > _SEAT_BUDGET_CAP:
                _SEAT_DOMAIN_CALLS.pop(next(iter(_SEAT_DOMAIN_CALLS)), None)
            _SEAT_DOMAIN_CALLS[key] = cur + 1
    return None


def _is_primary_poll_call(wrapped_calls: list[tuple[str, Any]]) -> bool:
    for wn, wa in wrapped_calls:
        name = str(wn or "").strip().lower()
        args_d = _rs._args_dict(wa) if isinstance(wa, Mapping) else {}
        act = str(args_d.get("action") or "").strip().lower()
        # HSW-05: sovereign control actions are never polling calls.
        if name == "hive_scope" and act in (
            "budget", "limits", "set_limits", "unfreeze", "config", "plugin_config",
            "inspect", "step_control", "member_control", "cancel", "suspend", "resume", "close",
        ):
            continue
        if name == "hive_scope" and act in ("", "status", "list"):
            return True
        if name in ("hive_inbox", "hive_post"):
            return True
        if name == "hive_task" and act == "list":
            return True
    return False


def _scope_awaiting_human(conn: Any, scope: Mapping[str, Any] | None) -> bool:
    if not isinstance(scope, Mapping):
        return False
    root = str(scope.get("root_swarm_id") or scope.get("scope_id") or "")
    if not root:
        return False
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT 1 FROM messages m JOIN scopes s ON s.scope_id = m.scope_id "
            "WHERE s.root_swarm_id = ? AND m.kind = 'need_decision' AND m.resolved_ts IS NULL "
            "  AND lower(COALESCE(m.audience, '')) = 'human' "
            "  AND COALESCE(s.state, 'open') NOT IN ('closed', 'cancelled', 'retired') "
            "LIMIT 1",
            (root,),
        ).fetchone()
        if row is not None:
            return True
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT 1 FROM pending_external_actions a JOIN scopes s ON s.scope_id = a.scope_id "
            "WHERE s.root_swarm_id = ? AND a.status = 'pending' "
            "  AND COALESCE(s.state, 'open') NOT IN ('closed', 'cancelled', 'retired') "
            "LIMIT 1",
            (root,),
        ).fetchone()
        if row is not None:
            return True
    return False


def _check_primary_polling_lock(
    session_id: str,
    coords: tuple[str, str] | None,
    wrapped_calls: list[tuple[str, Any]],
) -> dict[str, str] | None:
    """Block Primary from polling while a wait=True baton scope is actively running and not awaiting_human."""
    if not session_id or not coords or not _is_primary_poll_call(wrapped_calls):
        return None
    scope_id = str(coords[1] or coords[0] or "").strip()
    if not scope_id:
        return None
    sb = _sync_baton_module()
    active_fn = getattr(sb, "sync_wait_active", None) if sb is not None else None
    if not callable(active_fn):
        return None
    with contextlib.suppress(Exception):
        if not bool(active_fn(scope_id)):
            return None
    if not _is_primary_owner_and_not_awaiting_human(session_id, scope_id):
        return None
    poll_tool = str(wrapped_calls[0][0] or "hive_scope")
    return _block_pre_tool_call(
        session_id,
        coords,
        poll_tool,
        f"A swarm run is already waiting for completion; call hive_scope(action='resume', scope_id='{scope_id}', wait=True) instead of polling.",
        event_type="polling_lock",
    )


def _is_primary_owner_and_not_awaiting_human(session_id: str, scope_id: str) -> bool:
    conn, must_close = _open_gate_conn(session_id)
    if conn is None:
        return False
    try:
        scope = _rs._scope_get(conn, scope_id)
        if not scope:
            return False
        member = _rs._roster_row(conn, scope_id, session_id)
        canon_sid = str((member or {}).get("child_session") or "") or str(_rs._tip_alias_get(session_id) or session_id)
        step = _rs._step_for_session(conn, scope_id, canon_sid) or _rs._step_for_session(conn, scope_id, session_id)
        is_owner = bool(
            str(scope.get("owner_session") or "") in (session_id, canon_sid)
            and not member
            and not step
        )
        if not is_owner:
            return False
        if _scope_awaiting_human(conn, scope):
            return False
        return True
    except Exception:
        return False
    finally:
        _release_gate_conn(conn, must_close)


def _on_pre_tool_call(
    *,
    tool_name: str = "",
    args: Any = None,
    session_id: str = "",
    tool_call_id: Any = "",
    tool_metadata: Any = None,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """Repair malformed tool_call envelopes, enforce circuit breaker, budget, Primary guard, write policy, and claims."""
    with _pre_tool_conn_scope(session_id):
        return _on_pre_tool_call_inner(
            tool_name=tool_name,
            args=args,
            session_id=session_id,
            tool_call_id=tool_call_id,
            tool_metadata=tool_metadata,
            **kwargs,
        )


def _on_pre_tool_call_inner(
    *,
    tool_name: str = "",
    args: Any = None,
    session_id: str = "",
    tool_call_id: Any = "",
    tool_metadata: Any = None,
    **_: Any,
) -> dict[str, Any] | None:
    """Repair malformed tool_call envelopes, enforce circuit breaker, budget, Primary guard, write policy, and claims."""
    prev_tls_args = getattr(_ACTIVE_HOOK_TLS, "args", None)
    try:
        repaired: dict[str, Any] | None = None
        if tool_name == "tool_call" and isinstance(args, Mapping):
            repaired = _maybe_repair_tool_call_envelope(args, session_id=session_id)
        pending_modify = repaired
        eff_args = repaired if repaired is not None else args
        _ACTIVE_HOOK_TLS.args = eff_args
        tcid = str(tool_call_id or "").strip()
        u_name, u_args = _unwrap_tool_call(tool_name, eff_args)
        if tool_name == "tool_call" and tcid and u_name:
            _rs._remember_tool_call_inner(session_id, tcid, u_name)

        eff_tool = u_name or tool_name
        wrapped_calls = _iter_wrapped_tool_calls(tool_name, eff_args)

        def _allow_or_modify() -> dict[str, Any] | None:
            return {"action": "modify", "args": pending_modify} if pending_modify is not None else None

        coords = _rs._resolve_swarm_coords(session_id) if session_id else None
        is_swarm = coords is not None
        mw_mod = _middleware_module()
        if mw_mod is not None:
            with contextlib.suppress(Exception):
                mw_mod.audit_host_trace(session_id, tool_name, _.get("middleware_trace"))
            if is_swarm:
                # Wave 28.18B fallback: when tool_request middleware did not already neutralize
                # a mutating IaC terminal call, stage it to the Outbox and return a non-error
                # confirmation instead of executing the external mutation.
                conf_msg = ""
                with contextlib.suppress(Exception):
                    conf_msg, _entries = mw_mod.maybe_stage_terminal_calls(session_id, wrapped_calls)
                if conf_msg:
                    return _block_pre_tool_call(session_id, coords, eff_tool, conf_msg, event_type="outbox_staged", args_obj=eff_args)
        if is_swarm or _rs._is_opted_in_ram(session_id):
            _rs._record_session_key_binding(session_id)
            if is_swarm and session_id:
                _rs._mark_recent_swarm_session(session_id)
            if session_id and any(wn in _rs._HIVE_TOOL_NAMES for wn, _ in wrapped_calls):
                _rs._clear_non_swarm_seen(session_id)

        if is_swarm and session_id and tool_name:
            # LCK-01 / HSW-02: evaluate terminal/suspended/owner state FIRST so Primary is NEVER
            # locked out after suspend/cancel/close or under budget_freeze_action='pause_workers'.
            _scope_inactive = False
            _is_scope_owner = False
            if coords:
                _c_st, _mc_st = _open_gate_conn(session_id)
                if _c_st is not None:
                    try:
                        _sc_st = _rs._scope_get(_c_st, coords[1])
                        if _sc_st:
                            _owner_s = str(_sc_st.get("owner_session") or "").strip()
                            _canon_s = _rs._tip_alias_get(session_id) or session_id
                            _mem_s = _rs._roster_row(_c_st, coords[1], session_id)
                            if _owner_s in (session_id, _canon_s) and not _mem_s:
                                _is_scope_owner = True
                            _st_val = str(_sc_st.get("state") or "open").strip().lower()
                            if (
                                _st_val in ("closed", "closing", "cancelled", "canceled", "retired", "suspended")
                                or _sc_st.get("closed_ts")
                                or _rs.is_scope_suspended(_sc_st)
                            ):
                                _scope_inactive = True
                    finally:
                        _release_gate_conn(_c_st, _mc_st)
            if _scope_inactive:
                with contextlib.suppress(Exception):
                    from . import db_conn as _dbc_pt  # type: ignore[import-not-found]
                    _dbc_pt.clear_scope_budget_freeze_ram(coords[1])
                # EL-02 (#530): unlock early ONLY for the scope owner (Primary); workers/judges
                # skip only the budget freeze and continue through all downstream sandbox/judge guards.
                if _is_scope_owner:
                    return _allow_or_modify()

            with _rs._SPAN_TIMING_LOCK:
                _rs._TOOL_START_TS[(session_id, tcid)] = time.monotonic()
                if len(_rs._TOOL_START_TS) > _rs._TERMINAL_CAP:
                    _rs._TOOL_START_TS.popitem(last=False)

            _freeze_action = str(
                (_rs.get_runtime_config() or {}).get("budget_freeze_action") or "pause_workers"
            ).strip().lower()
            _settlement_tools = frozenset({
                "hive_post", "hive_escalate", "hive_scope", "hive_submit",
                "hive_inbox", "hive_task", "hive_memory", "hive_artifact",
            })
            _skip_budget_block = (
                _scope_inactive
                or _freeze_action == "warn"
                or (_freeze_action == "pause_workers" and _is_scope_owner)
                or all(wn in _settlement_tools for wn, _ in wrapped_calls)
            )
            if not _skip_budget_block:
                freeze_msg = _check_budget_and_record_span(session_id, coords, hook_point="tool_execution")
                if freeze_msg:
                    return _block_pre_tool_call(
                        session_id, coords, eff_tool, freeze_msg,
                        event_type="budget_freeze", args_obj=eff_args,
                    )
            for wn, wa in wrapped_calls:
                if wn == "browser_exec" or wn.startswith("browser_"):
                    _rs._record_scope_browser_urls(coords[1], eff_args, wa)
            ak, label, detail, legacy_kind = classify_tool_activity(
                tool_name, eff_args, role_profile=_rs._get_session_role_profile(session_id),
            )
            _rs.touch_live_activity(
                session_id, activity_kind=ak, kind=legacy_kind, label=label, detail=detail,
                tool=eff_tool, root_swarm_id=coords[0], scope_id=coords[1], keep_since_ts=False, min_interval_s=0.0,
            )
            was_new_call = _rs._mark_tool_call_counted(session_id, tcid) if tcid else True
            if was_new_call:
                _rs._telemetry_bump_tool_call(session_id, tool_kind=ak)

            # v0.31 Cut 3: Verifier/spec_test_author read-only write block, hard probe caps, and Tier-1 maker guard.
            seat_block = _check_seat_budgets_and_readonly(
                session_id, coords, wrapped_calls, is_new_call=was_new_call
            )
            if seat_block is not None:
                return seat_block

        # 1. In-RAM Loop-Entropy Circuit Breaker (Wave 28.5: identical-tuple spin only)
        if is_swarm and session_id:
            with contextlib.suppress(Exception):
                _rec_mod = _brain_focus_module("recitation")
                if _rec_mod is not None and coords:
                    _rec_mod.bind_scope(session_id, coords[1])
                    if tcid:
                        _rec_mod.record_tool_call(session_id, tcid)
        if (
            is_swarm and session_id and tool_name
            and tool_name not in ("hive_post", "hive_escalate")
            and all(wn not in ("hive_post", "hive_escalate") for wn, _ in wrapped_calls)
        ):
            canon_hint = _rs._tip_alias_get(session_id) or session_id
            ah = _args_hash(eff_args)
            breaker_candidates: list[tuple[str, str, Any]] = [(tool_name, ah, eff_args)]
            for wn, wa in wrapped_calls:
                if wn and wn != tool_name:
                    breaker_candidates.append((wn, _args_hash(wa), wa))
            spin_mod = _brain_focus_module("spin_detector")
            threshold = 4
            if spin_mod is not None:
                with contextlib.suppress(Exception):
                    threshold = int(spin_mod.get_repeat_error_threshold())
            _role_low = str(_rs._get_session_role_profile(session_id) or "").strip().lower()
            _is_coord_break = (
                _policies.is_manager_role(_role_low)
                or "coordinator" in _role_low
                or "orchestrator" in _role_low
                or locals().get("_is_scope_owner", False)
            )
            # ``repeat_error_threshold=0`` = unlimited/off: no spin intervention at all.
            # @coordinator gets the advisory anti-hero nudge, never a blocking breaker.
            if threshold > 0 and not _is_coord_break:
                for b_tool, b_ah, b_args in breaker_candidates:
                    streak = max(_failure_streak_get(canon_hint, b_tool, b_ah), _failure_streak_get(session_id, b_tool, b_ah))
                    c_cnt, c_snip = _consec_err_get(canon_hint, b_tool)
                    s_cnt, s_snip = _consec_err_get(session_id, b_tool) if canon_hint != session_id else (0, "")
                    err_streak = max(c_cnt, s_cnt)
                    err_snip = c_snip if c_cnt >= s_cnt else s_snip
                    # Current attempt counts as the repeating command: 3 prior identical failures + this
                    # call == the 4th repeat (default threshold), matching the old circuit breaker's timing.
                    # The failure signature must also repeat: same command with a different error is
                    # still investigating, not spinning.
                    if (
                        streak >= 1
                        and (streak + 1) >= threshold
                        and err_streak >= 1
                        and (err_streak + 1) >= threshold
                    ):
                        if spin_mod is not None:
                            with contextlib.suppress(Exception):
                                _cmd = spin_mod.normalize_tool_args(b_tool, b_args)
                                _msg = spin_mod.build_pivot_prompt(b_tool, _cmd, err_snip, streak + 1)
                                return _block_pre_tool_call(session_id, coords, b_tool, _msg)
                        return _block_pre_tool_call(
                            session_id, coords, b_tool,
                            f"[swarm] `{b_tool}` failed {streak + 1} consecutive times with identical arguments. "
                            "SPIN DETECTED — record the ruled-out hypothesis in your reasoning or via hive_post, "
                            "pivot strategy, or escalate via `hive_post(kind='need_decision', to='@coordinator', decision=True, message=...)` "
                            "(or `hive_submit(outcome='blocked', summary=...)`).",
                        )
                    # Legacy semantic normalized-error breaker. Wave 28.5 guarantees it NEVER counts
                    # distinct ssh/scp/docker/compiler/benchmark commands: those are advancing work.
                    exempt = False
                    if spin_mod is not None:
                        with contextlib.suppress(Exception):
                            exempt = bool(spin_mod.is_freedom_command(b_tool, b_args))
                    if exempt:
                        continue
                    if err_streak >= max(threshold - 1, 1):
                        hint = f" ({err_snip})" if err_snip else ""
                        return _block_pre_tool_call(
                            session_id, coords, b_tool,
                            f"[swarm] `{b_tool}` repeated the same normalized error {err_streak} consecutive times{hint}. "
                            "SPIN DETECTED — record the ruled-out hypothesis in your reasoning or via hive_post "
                            "and pivot strategy; do not repeat this command. If blocked, call "
                            "`hive_post(kind='need_decision', to='@coordinator', decision=True, message=...)` "
                            "(or `hive_submit(outcome='blocked', summary=...)`).",
                        )
                # A Worker spin intervention recorded by post_tool blocks only the NEXT identical tuple.
                if spin_mod is not None:
                    for b_tool, _b_ah, b_args in breaker_candidates:
                        with contextlib.suppress(Exception):
                            pending_msg = spin_mod.pre_tool_block(session_id, b_tool, b_args)
                            if pending_msg:
                                return _block_pre_tool_call(session_id, coords, b_tool, pending_msg)

        # 1b. B1-SEC: Role-as-Tool Interceptor — rewrite in-place and ALWAYS continue through all downstream gates!
        if (
            not _rs._is_opted_out_ram(session_id)
            and not _rs._is_turn_status_only(session_id)
            and (_rs._get_activation_mode() != "slash_only" or _rs._is_slash_or_skill_opted_in(session_id) or is_swarm)
        ):
            bad_role_raw, canon_role = _find_role_as_tool_name(
                tool_name, eff_args, active_swarm=(is_swarm or _rs._is_opted_in_ram(session_id)),
            )
            if bad_role_raw:
                repaired_spawn = (
                    _repair_role_as_spawn_calls(wrapped_calls, active_swarm=(is_swarm or _rs._is_opted_in_ram(session_id)))
                    if tool_name == "tool_call"
                    else None
                )
                if repaired_spawn is not None:
                    base = dict(eff_args) if isinstance(eff_args, Mapping) else {}
                    base["calls"] = repaired_spawn
                    for flat_k in ("name", "tool", "tool_name", "function", "arguments", "args", "params"):
                        base.pop(flat_k, None)
                    pending_modify = base
                    eff_args = base
                    wrapped_calls = _iter_wrapped_tool_calls("tool_call", eff_args)
                    u_name, u_args = _unwrap_tool_call("tool_call", eff_args)
                    eff_tool = u_name or "tool_call"
                else:
                    return _block_pre_tool_call(
                        session_id, coords, eff_tool,
                        f"[swarm] '{bad_role_raw}' is a teammate role, not a Hermes tool name. "
                        f"Spawn teammates with hive_spawn(name='{bad_role_raw}', role='{canon_role}', brief='...').",
                    )

        # 2. Layer-3 Opt-In Gate across ALL wrapped calls (hive_scope(open) / hive_spawn)
        for w_name, w_args in wrapped_calls:
            if w_name in ("hive_scope", "hive_spawn"):
                act = str(w_args.get("action") or "").strip().lower()
                if (w_name == "hive_scope" and act == "open") or w_name == "hive_spawn":
                    if w_name == "hive_scope" and act == "open":
                        _rs._maybe_refresh_config(force=True)
                    allowed, reason = _rs.is_swarm_opt_in_allowed(session_id, w_args)
                    if not allowed:
                        return _block_pre_tool_call(session_id, coords, w_name, reason)

        # 2a. v0.31 Cut 3: Primary polling lock while a wait=True baton scope is actively running
        if is_swarm and session_id and coords:
            poll_block = _check_primary_polling_lock(session_id, coords, wrapped_calls)
            if poll_block is not None:
                return poll_block

        # 2b. Unconditional DB tamper + swarm-bus isolation + global memory + installed runtime + skill_manage protection
        saw_dev_skill_prot = False
        _needs_cold_fn = getattr(_ig, "_needs_cold_guard_scan", None)
        _run_gate_2b = is_swarm or not callable(_needs_cold_fn) or any(_needs_cold_fn(wn, wa) for wn, wa in wrapped_calls)
        if _run_gate_2b:
            for w_name, w_args in wrapped_calls:
                if w_name.startswith("hive_") or w_name == "tool_call":
                    continue
                # TOOL-03: a mutating MCP/plugin call that names a file target is a write for
                # every guard below (bus-tamper, storage isolation, memory pollution, installed
                # plugin/skill protection) — not only the host's structured editors.
                w_write = _policies.is_workspace_write_entry({"name": w_name, "args": w_args})
                w_shell = w_name in _rs._SHELL_TOOLS
                w_exec = w_name == "execute_code"
                w_cmd = _ig._terminal_command(w_args) if w_shell else ""
                w_targets = _ig._write_targets(w_name, w_args) if w_write else []
                if (w_shell and _ig._is_bus_tamper(w_cmd, is_exec_code=w_exec)) or (w_write and _ig._is_bus_db_write_targets(w_targets)):
                    return _block_pre_tool_call(
                        session_id, coords, w_name,
                        "[swarm] Direct mutation of swarm_bus.db or internal bus write APIs is "
                        "blocked for all sessions (including Primary). Use `hive_scope`, `hive_spawn`, "
                        "`hive_post`, or `hive_submit` instead.",
                    )
                storage_err = _ig._swarm_storage_access_block_reason(
                    w_name, w_args, w_args, is_write_tool=w_write, is_shell=w_shell, is_exec_code=w_exec, session_id=session_id,
                )
                if storage_err:
                    return _block_pre_tool_call(
                        session_id,
                        coords,
                        w_name,
                        _enrich_storage_block_message(storage_err, session_id, coords),
                    )
                if _ig._is_memory_tool_swarm_pollution(
                    w_name, w_args, is_write_tool=w_write, is_shell=w_shell, is_exec_code=w_exec, write_targets=w_targets, shell_cmd=w_cmd,
                ):
                    return _block_pre_tool_call(session_id, coords, w_name, _rs._MEMORY_SWARM_BLOCK_MSG)
                if _ig._is_skill_manage_protected(w_name, w_args):
                    return _block_pre_tool_call(
                        session_id, coords, w_name,
                        "[swarm] Modifying bundled `swarm` or `swarm-cooperation` skills via `skill_manage` "
                        "is blocked across all sessions. Plugin updates belong in source control.",
                    )
                if (
                    (w_write and (_ig._is_installed_plugin_targets(w_targets) or _ig._is_installed_swarm_skill_targets(w_targets)))
                    or (w_shell and (_ig._is_installed_plugin_shell_tamper(w_cmd, w_args, is_exec_code=w_exec) or _ig._is_installed_swarm_skill_shell_tamper(w_cmd, w_args, is_exec_code=w_exec)))
                ):
                    return _block_pre_tool_call(
                        session_id, coords, w_name,
                        "[swarm] Live-editing installed `plugins/hermes-swarm`, `desktop-plugins/hermes-swarm`, "
                        "or `$HERMES_HOME/skills/swarm*` files is blocked across all sessions.",
                    )
                if (w_write and _ig._is_swarm_skill_write_targets(w_targets)) or (w_shell and _ig._is_swarm_skill_shell_tamper(w_cmd, w_args, is_exec_code=w_exec)):
                    saw_dev_skill_prot = True

        if saw_dev_skill_prot and _rs._has_open_or_recent_swarm_ro(session_id):
            return _block_pre_tool_call(
                session_id, coords, eff_tool,
                "[swarm] Modifying bundled `swarm` or `swarm-cooperation` skills is blocked while a swarm scope is active or recently closed.",
            )

        if tool_name == "tool_call" and (is_swarm or _rs._is_opted_in_ram(session_id)):
            malformed_calls_err = _malformed_calls_string_error(eff_args)
            if malformed_calls_err:
                return _block_pre_tool_call(session_id, coords, eff_tool, malformed_calls_err)
            if _is_empty_tool_call_payload(eff_args):
                return _block_pre_tool_call(
                    session_id, coords, eff_tool,
                    "[swarm] Empty or incomplete `tool_call` arguments (likely truncated). "
                    "Invoke the target tool directly by name or provide valid JSON like "
                    "`{'calls': [{'name': 'hive_post', 'arguments': {'to': 'coordinator', 'message': '...'}}]}`.",
                )

        if all(wn.startswith("hive_") for wn, _ in wrapped_calls):
            # hive_* must stay callable while a lane is latched (escalation, inbox, status), but a
            # swarm call never clears the latch by itself: a read-only hive_inbox would otherwise
            # launder an escape and let the next mutation snapshot the escaped root.
            # Only hive_scope(action='ack_root_changes') clears it, for the owner/@coordinator.
            return _allow_or_modify()

        if tool_name == "tool_call" and eff_tool == "tool_call" and len(wrapped_calls) == 1:
            return _allow_or_modify()

        if not session_id:
            return _allow_or_modify()

        if not is_swarm:
            if (
                not _rs._is_user_armed(session_id)
                or _rs._is_opted_out_ram(session_id)
                or _rs._is_turn_status_only(session_id)
            ):
                return _allow_or_modify()
            if any(_ig._is_primary_disallowed_action(wn, wa) for wn, wa in wrapped_calls):
                if _rs._is_discovery_locked(session_id):
                    return _block_pre_tool_call(session_id, coords, eff_tool, _rs._SWARM_DISCOVERY_BLOCK_MSG)
                # MF-03: fail closed only when an armed session has no scope binding at all;
                # a closed/cancelled/suspended scope resolves via any-state and keeps its unlock.
                if _armed_scope_unbound(session_id):
                    return _block_pre_tool_call(session_id, coords, eff_tool, _PRIMARY_SCOPE_UNRESOLVED_BLOCK_MSG)
                return _allow_or_modify()
            return _allow_or_modify()

        entry_checks: list[dict[str, Any]] = []
        for call_idx, (wn, wa) in enumerate(wrapped_calls):
            if not wn or wn.startswith("hive_") or wn == "tool_call":
                continue
            w_args_d = _rs._args_dict(wa) if (wn != tool_name or isinstance(wa, Mapping)) else _rs._args_dict(eff_args)
            w_shell = wn in _rs._SHELL_TOOLS
            w_exec = wn == "execute_code"
            w_shell_args = w_args_d if (wn != tool_name and w_args_d) else eff_args
            w_cmd = _ig._terminal_command(w_shell_args) if w_shell else ""
            w_mut_shell = _ig._is_mutating_execute_code(w_shell_args) if w_exec else (w_shell and _ig._is_mutating_terminal(w_shell_args))
            # `git -C/--git-dir/GIT_DIR/...` moves the subcommand out of the plain `git <sub>`
            # regex; resolve it here so the guard below is reachable and the integrity net arms.
            w_git_mut = bool(w_shell and not w_exec and _git_command_is_mutating(str(w_cmd or "")))
            # A script/interpreter/task-runner dispatch runs code the guard never reads; a lane
            # or path-clamped caller gets a project_root snapshot so its effects are still seen.
            w_script = bool(w_shell and not w_exec and _script_dispatch_kind(str(w_cmd or "")))
            # A git subcommand the guard does not model may be a user-configured alias whose body
            # is invisible here; it stays allowed, but the project_root snapshot is armed.
            w_git_unknown = bool(w_shell and not w_exec and _git_has_unverified_sub(str(w_cmd or "")))
            # Opaque shell execution is not "mutating" by its own bytes, but a clamped caller
            # cannot be allowed to reach it through the cheap allow below; label it here so the
            # role-policy block runs for lanes and path-clamped callers.
            w_opaque = _ig._opaque_shell_reason(str(w_cmd or "")) if (w_shell and not w_exec) else ""
            entry_checks.append(
                {
                    "name": wn, "args": wa, "args_dict": w_args_d, "shell_args": w_shell_args, "cmd": w_cmd,
                    "call_index": call_idx if tool_name == "tool_call" else -1,
                    "is_delegate": wn == "delegate_task",
                    "is_write": _policies.is_workspace_write_entry({"name": wn, "args": w_args_d or wa}),
                    "is_shell": w_shell, "is_exec": w_exec, "is_mut_shell": w_mut_shell, "git_mut": w_git_mut,
                    "script_dispatch": w_script, "git_unknown": w_git_unknown, "opaque_shell": w_opaque,
                    "is_browser": wn == "browser_exec" or wn.startswith("browser_"),
                    "is_primary_qa_shell": w_shell and _ig._is_primary_disallowed_shell(w_cmd, w_shell_args),
                }
            )

        any_delegate = any(e["is_delegate"] for e in entry_checks)
        any_write = any(e["is_write"] for e in entry_checks)
        any_mut_shell = any(e["is_mut_shell"] for e in entry_checks)
        any_browser = any(e["is_browser"] for e in entry_checks)
        any_primary_qa_shell = any(e["is_primary_qa_shell"] for e in entry_checks)
        any_exec = any(e["is_exec"] for e in entry_checks)
        # Wave 2.3: any tool the plugin does not model is classified before the gates run.
        # Unknown tools default to mutating, so an unannotated MCP server cannot slip past a
        # vision-only Primary or a read-only judge just because its name is new.
        unknown_mutating: list[dict[str, Any]] = []
        known_tool_names = _host_advertised_tool_names()
        for e in entry_checks:
            if not e.get("name") or str(e["name"]).startswith("hive_") or e.get("name") == "tool_call":
                continue
            posture = _classify_entry_posture(e, call_metadata=tool_metadata, known=known_tool_names)
            if bool(getattr(posture, "mutating", False)) and not e.get("is_delegate"):
                unknown_mutating.append(e)
        # `git -C <root> commit` is a mutation the plain `git <sub>` regex never sees; keep the
        # envelope-moving paths below reachable so the git isolation guard can judge it.
        any_git_mut = any(e["git_mut"] for e in entry_checks)
        any_script = any(e["script_dispatch"] for e in entry_checks)
        any_git_unknown = any(e["git_unknown"] for e in entry_checks)
        any_opaque = any(e["opaque_shell"] for e in entry_checks)
        any_tier3 = any(e["is_shell"] and bool(_match_tier3_label(e["cmd"], is_exec_code=e["is_exec"])) for e in entry_checks)
        saw_primary_disallowed = any(_ig._is_primary_disallowed_action(wn, wa) for wn, wa in wrapped_calls)
        # Wave 1.1: a structured read resolves its paths through the lane mapping below, so it must
        # not short-circuit here — otherwise a lane keeps reading the project-root spelling of a
        # file it already edited in its worktree (a stale read that looks like a live defect).
        any_virtual_read = any(
            e["name"] in _VIRTUAL_READ_TOOLS and not e["is_shell"] and not e["is_exec"] for e in entry_checks
        )

        if entry_checks and all(_ig._is_active_vault_read(e["name"], e["args_dict"], coords, session_id=session_id) for e in entry_checks):
            return _allow_or_modify()

        if not (
            saw_primary_disallowed or any_delegate or any_write or any_mut_shell or any_browser
            or any_primary_qa_shell or any_exec or any_tier3 or any_git_mut or any_script or any_git_unknown
            or any_opaque or any_virtual_read or unknown_mutating
        ):
            return _allow_or_modify()

        # GIT-02 defence in depth: the post-tool integrity net saw project_root change outside
        # this caller's claims. Refuse further mutations until the lane escalates.
        if coords and any(
            e["is_write"] or e["is_mut_shell"] or e["is_exec"] or e["git_mut"]
            or e["script_dispatch"] or e["git_unknown"]
            for e in entry_checks
        ):
            escape = _project_root_escape_for(session_id)
            if escape is not None:
                return _block_pre_tool_call(
                    session_id, coords, eff_tool,
                    _project_root_escape_message(escape.get("detail") or {}),
                )

        conn, must_close = _open_gate_conn(session_id)
        if conn is None:
            if _session_armed_for_gate(session_id):
                return _block_pre_tool_call(session_id, coords, eff_tool, _PRIMARY_SCOPE_UNRESOLVED_BLOCK_MSG)
            return _allow_or_modify()
        prev_tls_conn = getattr(_ACTIVE_HOOK_TLS, "conn", None)
        _ACTIVE_HOOK_TLS.conn = conn
        try:
            scope_id = _rs._resolve_scope_for_session(conn, session_id, prefer_owned=any_delegate)
            if not scope_id:
                # Fail closed only when the armed session has no binding at all; a closed/cancelled
                # scope still resolves through the any-state route and keeps its normal unlock.
                if (
                    _session_armed_for_gate(session_id)
                    and not _rs._resolve_scope_for_session_any_state(conn, session_id)
                ):
                    return _block_pre_tool_call(session_id, coords, eff_tool, _PRIMARY_SCOPE_UNRESOLVED_BLOCK_MSG)
                return _allow_or_modify()
            scope = _rs._scope_get(conn, scope_id)
            root_id = str((scope or {}).get("root_swarm_id") or scope_id)
            _rs._session_coords_set(session_id, root_id, scope_id)
            if scope and (str(scope.get("state") or "open") in ("closing", "closed", "cancelled", "suspended") or scope.get("closed_ts") or _rs.is_scope_suspended(scope)):
                return _allow_or_modify()

            member = _rs._roster_row(conn, scope_id, session_id)
            canon_sid = str((member or {}).get("child_session") or "")
            if not canon_sid:
                alias = str(_rs._tip_alias_get(session_id) or "").strip()
                if alias and alias != session_id:
                    canon_sid = alias
            if not canon_sid:
                # Durable compaction route: adopt the owner id only when lineage says this session is
                # that same root owner (never grant owner status to a member or supervising session).
                route_owner = str(
                    (_rs._lineage_route_for_session(conn, session_id) or {}).get("root_owner_session") or ""
                ).strip()
                scope_owner = str((scope or {}).get("owner_session") or "").strip()
                if route_owner and route_owner == scope_owner:
                    canon_sid = route_owner
            if not canon_sid:
                canon_sid = session_id
            _rs._session_coords_set(canon_sid, root_id, scope_id)
            step = _rs._step_for_session(conn, scope_id, canon_sid)
            role_profile = str((member or {}).get("role_profile") or (step or {}).get("role_profile") or "").strip().lower()
            if role_profile:
                _rs._record_session_role_profile(canon_sid, role_profile)
                if session_id != canon_sid:
                    _rs._record_session_role_profile(session_id, role_profile)
            is_owner = bool(scope and str(scope.get("owner_session") or "") in (session_id, canon_sid) and not member and not step)

            # 3. delegate_task -> atomic tree budget ceiling + member ban + Vision-Only Primary ban
            if any_delegate:
                budget = _rs._bus_mod().budget_check(conn, root_id, scope_id)
                if isinstance(budget, Mapping) and (not budget.get("ok", True) or budget.get("allowed") is False):
                    live = budget.get("tree_live", budget.get("live", "?"))
                    cap = budget.get("tree_cap", budget.get("max_members", budget.get("cap", "?")))
                    return _block_pre_tool_call(
                        session_id, coords, "delegate_task",
                        f"[swarm] Team member limit reached ({live}/{cap} active members). "
                        "Retire finished teammates with `hive_scope(action='retire', target='@name')` "
                        "or wait for active work to finish before spawning another teammate.",
                    )
                if member is not None:
                    m_canon_role = _policies.resolve_role_profile(role_profile).name if role_profile else ""
                    if _policies.is_coordinator_role(m_canon_role):
                        deleg_msg = f"[swarm] Role '{role_profile or 'coordinator'}' should spawn teammates with `hive_spawn` rather than calling `delegate_task` inside an active swarm."
                    else:
                        deleg_msg = "[swarm] Swarm teammates cannot call `delegate_task`; coordinate with peers or request extra lanes from `@coordinator` via `hive_post(to='@coordinator', message=...)`."
                    return _block_pre_tool_call(session_id, coords, "delegate_task", deleg_msg)
                if is_owner and _rs._is_explicit_swarm_scope(conn, scope):
                    return _block_pre_tool_call(session_id, coords, "delegate_task", _rs._PRIMARY_SPAWN_COORD_BLOCK_MSG)
                if not (any_write or any_mut_shell or any_exec or any_browser or any_primary_qa_shell):
                    return _allow_or_modify()

            # 3b. Tier-3 gate
            tier3_res = _check_tier3_gate(conn, session_id, coords, scope_id, entry_checks, role_profile=role_profile)
            if tier3_res is not None:
                return tier3_res

            # 3c. Active explicit root swarm: Vision-Only Primary
            if is_owner:
                # A tool call from the owner's own turn proves the provider answered: lift any
                # paused_provider pause and re-wake the lanes it parked (Wave 2.3).
                _resume_provider_pause_for_owner(conn, scope_id, root_id)
                if _rs._is_explicit_swarm_scope(conn, scope) and (
                    saw_primary_disallowed or any_write or any_exec or any_mut_shell or any_browser
                    or any_primary_qa_shell or unknown_mutating
                ):
                    if unknown_mutating:
                        return _block_pre_tool_call(
                            session_id, coords, eff_tool,
                            _unknown_tool_block_message(
                                unknown_mutating[0],
                                role_profile or "primary",
                                why=(
                                    "Primary (orchestrator) does not run unrecognized tools directly: "
                                    "route it to @coordinator via `hive_spawn` / `hive_post`."
                                ),
                            ),
                        )
                    has_coord = (
                        conn.execute(
                            "SELECT 1 FROM roster WHERE scope_id=? AND state!='retired' AND LOWER(role_profile) IN ('coordinator','lead') LIMIT 1",
                            (scope_id,),
                        ).fetchone() is not None
                    )
                    return _block_pre_tool_call(
                        session_id, coords, eff_tool,
                        _rs._PRIMARY_VISION_BLOCK_MSG if has_coord else _rs._PRIMARY_SPAWN_COORD_BLOCK_MSG,
                    )
                return _allow_or_modify()

            # 4. Table-driven policies.resolve_effective_capabilities / resolve_effective_write_policy
            git_claim_targets: list[str] = []
            if role_profile:
                profile = _policies.resolve_role_profile(role_profile)
                canon_role = profile.name
                step_pkt = _rs._step_work_packet(step)
                allowed_paths = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
                read_only_flag = _rs._step_or_roster_read_only(step, member)
                project_root = _ig._project_root_for_step(scope, step)
                if not project_root:
                    # Scope-level project root lives in loop_spec (hive_scope open), which the
                    # packet extractor does not read; resolve it so git isolation still applies.
                    with contextlib.suppress(Exception):
                        _lp = json.loads(str((scope or {}).get("loop_spec_json") or "{}"))
                        if isinstance(_lp, Mapping):
                            project_root = str(_lp.get("project_root") or _lp.get("cwd") or "").strip()
                wt_raw = str((member or {}).get("worktree_path") or "").strip()
                # Wave 2.1 (VER-01): a read-only judge's inspection worktree comes from its step
                # packet when the roster row is not written yet (spawn in flight) — the packet is
                # the authoritative binding, and it points at the candidate commit, not project_root.
                judge_inspection = bool(step_pkt.get("judge_worktree"))
                if not wt_raw and judge_inspection:
                    wt_raw = str(step_pkt.get("worktree_path") or "").strip()
                res_caps_fn = getattr(_policies, "resolve_effective_capabilities", None)
                if callable(res_caps_fn):
                    eff = res_caps_fn(
                        profile,
                        allowed_paths=allowed_paths or None,
                        read_only=read_only_flag,
                        worktree_path=wt_raw,
                        project_roots=(project_root,) if project_root else None,
                    )
                else:
                    eff = _policies.resolve_effective_write_policy(profile, allowed_paths=allowed_paths or None, read_only=read_only_flag)
                scratch_dir = _rs._step_scratch_dir(step, eff.write_paths)
                own_scratch_dirs = _ig._caller_own_scratch_dirs(canon_sid, coords, step, member, write_paths=eff.write_paths)
                # A read-only judge (verifier/critic/security) writes its QA report or screenshot
                # into the project root by habit. Instead of a role error, route that write into
                # the judge's own scratch and publish it as a room-scoped CAS artifact. A non-git
                # lane has no worktree, and a packet with no ``scratch_dir`` (or a stand-in host
                # with no session scratch) leaves no scratch at all, so the plugin mints the
                # per-owner/per-scope directory it owns rather than refusing the report: the
                # target is still inside the swarm bus, never the caller's project root.
                _allow_prof_scratch = getattr(profile, "allow_scratch_write", True) is not False
                judge_report_write = bool(
                    not eff.can_write and getattr(profile, "can_judge", False) and _allow_prof_scratch
                )
                wants_report = any(
                    e["name"] in _VIRTUAL_WRITE_TOOLS and not e["is_shell"] and not e["is_exec"]
                    for e in entry_checks
                )
                if judge_report_write and wants_report and not (scratch_dir or own_scratch_dirs):
                    minted = _mint_judge_report_scratch(
                        conn,
                        scope_id=scope_id,
                        step=step,
                        role=canon_role,
                        owner_session=str((scope or {}).get("owner_session") or ""),
                    )
                    if minted:
                        own_scratch_dirs = minted
                judge_scratch_route = bool(judge_report_write and (scratch_dir or own_scratch_dirs))
                allow_scratch_only = (
                    not _policies.is_manager_role(canon_role)
                    and _allow_prof_scratch
                    and bool(
                        getattr(
                            profile,
                            "can_write_scratch",
                            bool(
                                getattr(profile, "allow_scratch_write", False)
                                or profile.allow_write_by_default
                                or profile.can_judge
                            ),
                        )
                    )
                )
                restricted_paths = tuple(eff.write_paths) not in ((), ("**",), ("*",), ("./**",))
                is_clamped = bool(getattr(eff, "clamped", False) or (_policies.is_coordinator_role(canon_role) and not eff.read_only and restricted_paths))
                git_clamped = bool(restricted_paths or read_only_flag)

                virtual_rewrites: dict[int, dict[str, Any]] = {}
                # Wave 2.3 (f): a project root that moved or vanished mid-run cannot be
                # verified or landed, so mutations pause (paused_workspace_missing) instead of
                # failing deep inside a git call with an opaque error.
                will_mutate = any(
                    e["is_write"] or e["is_mut_shell"] or e["is_exec"] or e["git_mut"] or bool(e.get("unknown_mutating"))
                    for e in entry_checks
                )
                if project_root and will_mutate:
                    if not os.path.isdir(project_root):
                        _note_workspace_pause(conn, scope_id, project_root, missing=True)
                        return _block_pre_tool_call(
                            session_id, coords, eff_tool, _workspace_missing_message(project_root)
                        )
                    _note_workspace_pause(conn, scope_id, project_root, missing=False)
                # Wave 2.3 (b): an unmodelled tool never reaches a read-only judge, even when the
                # judge's own role would otherwise allow it to write its report into scratch.
                if unknown_mutating and bool(getattr(eff, "read_only", False)):
                    return _block_pre_tool_call(
                        session_id, coords, eff_tool,
                        _unknown_tool_block_message(
                            unknown_mutating[0],
                            role_profile,
                            why=f"Role '{canon_role}' is read-only, so it cannot run it.",
                        ),
                    )
                # Wave 2.1 (VER-01): a judge inspecting the candidate tree must never execute the
                # suite against the stale project root. Running code is refused when its effective
                # cwd is outside the inspection worktree, with the exact in-tree spelling.
                if judge_inspection and wt_raw and bool(getattr(eff, "read_only", False)):
                    for e in entry_checks:
                        if not e["is_shell"] or e["is_exec"]:
                            continue
                        if not (e.get("script_dispatch") or e.get("is_mut_shell")):
                            continue
                        cwd_try = _ig._session_or_process_cwd(e["args_dict"]) or _ig._session_or_process_cwd(eff_args)
                        cd_try = _ig._extract_shell_cd(
                            str(e["cmd"] or ""),
                            base_cwd=cwd_try,
                            project_root=project_root,
                            scratch_dir=scratch_dir,
                        ) or cwd_try
                        if not cd_try:
                            continue
                        in_tree = any(
                            cv == d or cv.is_relative_to(d)
                            for cv in _ig._realpath_variants(Path(_ig._from_msys_drive_path(cd_try)))
                            for d in _ig._realpath_variants(Path(_ig._from_msys_drive_path(wt_raw)))
                        )
                        if in_tree:
                            continue
                        return _block_pre_tool_call(
                            session_id, coords, e["name"],
                            f"[swarm] Judge inspection tree is {wt_raw!r}: `{str(e['cmd'] or '')[:90]}` would run "
                            "code against the stale project root, not the candidate commit. Run it inside your "
                            f"inspection worktree (`terminal(cwd={wt_raw!r})`), which holds "
                            "the tree under review.",
                        )
                _member_allowed_toolsets: list[str] | None = None
                _raw_ts_json = str((member or {}).get("toolsets_json") or "").strip()
                if _raw_ts_json and _raw_ts_json != "[]":
                    with contextlib.suppress(Exception):
                        _parsed_ts = json.loads(_raw_ts_json)
                        if isinstance(_parsed_ts, list) and _parsed_ts:
                            _member_allowed_toolsets = [str(t) for t in _parsed_ts if str(t or "").strip()]
                _check_ts_fn = getattr(_policies, "check_toolset_access", None)
                for e in entry_checks:
                    wn = e["name"]
                    if e.get("is_browser") and callable(_check_ts_fn):
                        _ts_ok, _ts_reason = _check_ts_fn(
                            wn,
                            profile,
                            allowed_toolsets=_member_allowed_toolsets,
                            is_owner=is_owner,
                        )
                        if not _ts_ok:
                            return _block_pre_tool_call(
                                session_id, coords, wn, f"[swarm] {_ts_reason}"
                            )
                    if (wn in _VIRTUAL_STRUCTURED_TOOLS or e["is_write"]) and not e["is_shell"] and not e["is_exec"]:
                        # Wave 1.1 chroot mapping: project_root/<rel> -> lane/<rel> for reads and
                        # writes, with the mapped target re-checked for symlink/ADS escapes and the
                        # caller's writable paths. Shell strings are deliberately never rewritten.
                        _v_base = _ig._session_or_process_cwd(e["args_dict"]) or _ig._session_or_process_cwd(eff_args)
                        _v_reason = _virtualize_structured_entry(
                            e,
                            project_root=project_root,
                            worktree_root=wt_raw,
                            scratch_dirs=own_scratch_dirs or ((Path(scratch_dir),) if scratch_dir else ()),
                            allowed_patterns=tuple(eff.write_paths),
                            redirect_scratch=bool(judge_scratch_route and _allow_prof_scratch and (wn in _VIRTUAL_WRITE_TOOLS or e["is_write"])),
                            base_cwd=_v_base,
                            map_relative=bool(judge_inspection and not eff.can_write),
                        )
                        if _v_reason:
                            return _block_pre_tool_call(session_id, coords, wn, _v_reason)
                        _v_mapped = e.pop("virtualized", None)
                        if _v_mapped:
                            if mw_mod is not None:
                                with contextlib.suppress(Exception):
                                    mw_mod.record_middleware_trace(
                                        session_id,
                                        wn,
                                        [
                                            {
                                                "source": getattr(mw_mod, "MIDDLEWARE_SOURCE", "hermes-swarm"),
                                                "name": "path_virtualization",
                                                "reason": f"{k} -> {v}" if isinstance(_v_mapped, Mapping) else str(_v_mapped),
                                            }
                                            for k, v in (_v_mapped.items() if isinstance(_v_mapped, Mapping) else [("path", _v_mapped)])
                                        ],
                                        changed=True,
                                    )
                            if bool(e.get("scratch_routed")):
                                _register_routed_verifier_artifact(
                                    conn,
                                    scope_id=scope_id,
                                    session_id=canon_sid,
                                    step=step,
                                    tool_name=wn,
                                    args=e["args_dict"],
                                    mapped=_v_mapped,
                                    lane_root=str((own_scratch_dirs or ())[0]) if own_scratch_dirs else scratch_dir,
                                    owner_session=str((scope or {}).get("owner_session") or ""),
                                )
                            virtual_rewrites[int(e.get("call_index", -1))] = dict(e["args_dict"])
                    if e["is_shell"] and (wt_raw or is_clamped):
                        # Final opaque-execution policy: a clamped caller is judged by the argv
                        # the guard can parse. Grouping/subshells, control forms, eval/source/
                        # exec, stdin interpreters and inline -c/-e code have no argv to check,
                        # so refuse them outright instead of chasing per-dialect spellings.
                        opaque = e.get("opaque_shell") or _ig._opaque_shell_reason(str(e["cmd"] or ""))
                        if opaque:
                            _opaque_script_dir = (
                                (str(own_scratch_dirs[0]) if own_scratch_dirs else "")
                                or scratch_dir
                                or wt_raw
                                or "<scratch_dir>"
                            )
                            _opaque_script_path = f"{_opaque_script_dir.rstrip('/\\\\')}/script.py"
                            return _block_pre_tool_call(
                                session_id, coords, wn,
                                f"[swarm] Opaque shell execution is refused for a worktree/path-clamped "
                                f"caller: {opaque}. Shell grouping, control forms, eval/source/exec, "
                                "stdin interpreters and inline -c/-e code cannot be verified against the "
                                f"clamp. Instead, save a script with `write_file` to `{_opaque_script_path}` "
                                f"and run `python {_opaque_script_path}`, or run a simple parsed command "
                                f"like `git -C {wt_raw or '<worktree>'} commit -am msg` or "
                                f"`git -C {project_root or '<root>'} status`.",
                            )
                    if e["is_shell"]:
                        # GIT-02: resolve `-C/--git-dir/--work-tree`, the git environment
                        # (GIT_DIR/GIT_WORK_TREE/GIT_*) and shell wrappers before classification so a
                        # lane cannot materialise or commit into the project root.
                        git_base_cwd = _ig._session_or_process_cwd(e["args_dict"]) or _ig._session_or_process_cwd(eff_args)
                        git_cd = _ig._extract_shell_cd(e["cmd"], base_cwd=git_base_cwd, project_root=project_root, scratch_dir=scratch_dir) or git_base_cwd
                        git_reason, git_targets = _git_isolation_violation(
                            str(e["cmd"] or ""),
                            base_cwd=git_base_cwd,
                            target_cwd=git_cd if git_cd != git_base_cwd else "",
                            project_root=project_root,
                            worktree_root=wt_raw,
                            allowed_patterns=tuple(eff.write_paths),
                            restricted=git_clamped,
                        )
                        if git_reason:
                            return _block_pre_tool_call(session_id, coords, wn, git_reason)
                        if git_targets:
                            git_claim_targets.extend(git_targets)
                            e["git_targets"] = list(git_targets)
                    if _policies.is_manager_role(role_profile) and e["is_shell"] and _ig._is_coordinator_sleep_poll(e["cmd"]):
                        return _block_pre_tool_call(
                            session_id, coords, wn,
                            "[swarm] Avoid sleep-polling loops in the terminal. End your turn cleanly — "
                            "your session pauses automatically and wakes when a teammate posts or submits.",
                        )
                    if not (
                        e["is_write"] or e["is_mut_shell"] or e["is_exec"] or e["git_mut"]
                        or e["script_dispatch"] or e["git_unknown"]
                    ):
                        continue
                    base_cwd = _ig._session_or_process_cwd(e["args_dict"]) or _ig._session_or_process_cwd(eff_args)
                    eff_cwd = _ig._extract_shell_cd(e["cmd"], base_cwd=base_cwd, project_root=project_root, scratch_dir=scratch_dir) or base_cwd
                    cd_target = eff_cwd if eff_cwd != base_cwd else ""
                    targets = _mut_or_policy_targets(
                        wn, e["shell_args"] if e["is_shell"] else e["args_dict"],
                        is_write=e["is_write"], is_exec=e["is_exec"], is_shell=e["is_shell"],
                        scratch_dir=scratch_dir,
                    )
                    if e["git_mut"] and e.get("git_targets"):
                        # `git -C <dir>/GIT_DIR ... add|checkout <pathspec>` has no shell write
                        # target; the resolver already produced the real pathspecs.
                        targets = list(dict.fromkeys([*targets, *e["git_targets"]]))
                    if e["script_dispatch"] and wt_raw:
                        # A lane may dispatch a script that lives in its own worktree or scratch,
                        # but not one from the project root (or anywhere outside the lane). The
                        # script itself is not a write claim: claim paths govern edits, not the
                        # runner a lane invokes from inside its own tree.
                        script_paths = _script_dispatch_paths(str(e["cmd"] or ""))
                        if script_paths:
                            allowed_script_dirs = [
                                *_ig._realpath_variants(Path(_ig._from_msys_drive_path(wt_raw))),
                                *own_scratch_dirs,
                            ]
                            for sp in script_paths:
                                if not _ig._is_target_in_dirs(
                                    sp, allowed_script_dirs, base_cwd=base_cwd,
                                    project_root=project_root, target_cwd=cd_target, worktree_root=wt_raw,
                                ):
                                    return _block_pre_tool_call(
                                        session_id, coords, wn,
                                        f"[swarm] Worker is worktree-isolated: script {sp!r} to dispatch is "
                                        f"outside assigned worktree {wt_raw!r} and own scratch.",
                                    )
                    if project_root and (wt_raw or git_clamped) and (
                        e["is_write"] or e["is_mut_shell"] or e["is_exec"] or e["git_mut"]
                        or e["script_dispatch"] or e["git_unknown"]
                    ):
                        # Snapshot project_root HEAD + working tree for the post-tool assertion.
                        # Worktree-less but path-clamped callers (a docs-only coordinator) are
                        # watched too: their escape has no lane branch to audit afterwards.
                        _watch_project_root(
                            session_id, tcid,
                            project_root=project_root, worktree_root=wt_raw,
                            claims=[*targets, *git_claim_targets],
                        )
                    for tgt in targets:
                        unsafe_msg = _ig._has_unsafe_target_path(tgt, worktree_root=wt_raw)
                        if unsafe_msg:
                            mapped_path = ""
                            proj_for_map = project_root
                            if not proj_for_map:
                                with contextlib.suppress(Exception):
                                    _lp_map = json.loads(str((scope or {}).get("loop_spec_json") or "{}"))
                                    if isinstance(_lp_map, Mapping):
                                        proj_for_map = str(_lp_map.get("project_root") or _lp_map.get("cwd") or "").strip()
                            if proj_for_map and wt_raw:
                                with contextlib.suppress(Exception):
                                    rel_t = os.path.relpath(str(tgt), proj_for_map)
                                    if rel_t and not rel_t.startswith("..") and not os.path.isabs(rel_t):
                                        mapped_path = os.path.join(wt_raw, rel_t)
                            mapped_hint = (
                                f" Retry with path {mapped_path!r} — the same relative file inside your "
                                "worktree; the project root stays read-only."
                                if mapped_path
                                else ""
                            )
                            return _block_pre_tool_call(session_id, coords, wn, f"{unsafe_msg}{mapped_hint}")
                    if allow_scratch_only and _ig._entry_is_scratch_confined(
                        wn, e["shell_args"] if e["is_shell"] else e["args_dict"], own_scratch_dirs,
                        is_write=e["is_write"], is_shell=e["is_shell"], is_exec=e["is_exec"],
                        scratch_dir=scratch_dir, base_cwd=base_cwd, target_cwd=cd_target, project_root=project_root, target_list=targets,
                        allow_safe_tmp=not bool(wt_raw),
                    ):
                        continue
                    if wt_raw and (e["is_write"] or e["is_mut_shell"] or e["is_exec"] or e["script_dispatch"]):
                        wt_dirs = _ig._realpath_variants(Path(_ig._from_msys_drive_path(wt_raw)))
                        allowed_wt_dirs = [*wt_dirs, *own_scratch_dirs]
                        # OS-07: a shell operand that is relative in the command text escapes the
                        # lane just as effectively as the absolute spelling (`rm -rf ../repo/src`,
                        # `Remove-Item -Recurse ../repo/src`); it is only a location once anchored on
                        # the effective cwd. Resolve every operand against that cwd and through
                        # inline wrappers/long-form cmdlets, then apply the same containment rule.
                        wt_targets = targets
                        if e["is_shell"]:
                            wt_targets = list(
                                dict.fromkeys(
                                    [
                                        *targets,
                                        *_ig._terminal_target_paths(
                                            e["shell_args"],
                                            scratch_dir=scratch_dir,
                                            include_relative=True,
                                            base_cwd=eff_cwd or base_cwd,
                                        ),
                                    ]
                                )
                            )
                        if not wt_targets:
                            # Fail closed: a recognised path mutation whose operand set is empty
                            # (`find … -delete` under an unparsed expression, a generated
                            # `tar -C`, an xargs prefix with no literal producer) cannot be
                            # proven inside the lane. "The cwd is in the lane" is not evidence
                            # about what the command writes; only a resolved target is.
                            if _ig._shell_path_mutation_unresolved(e["shell_args"] if e["is_shell"] else e["args_dict"]):
                                return _block_pre_tool_call(
                                    session_id, coords, wn,
                                    f"[swarm] Worker is worktree-isolated ({wt_raw!r}); `{wn}` runs a "
                                    "path-mutating command whose target path could not be resolved, so the "
                                    "write cannot be checked. Name each path literally (no generated argv, "
                                    "pipeline-supplied list or opaque wrapper) and run it inside the lane.",
                                )
                            cwd_to_check = eff_cwd or base_cwd
                            cwd_in_wt = bool(
                                e["is_shell"] and not e["is_exec"] and cwd_to_check
                                and any(cv == d or cv.is_relative_to(d) for cv in _ig._realpath_variants(Path(_ig._from_msys_drive_path(cwd_to_check))) for d in allowed_wt_dirs)
                            )
                            if not cwd_in_wt:
                                return _block_pre_tool_call(session_id, coords, wn, f"[swarm] Worker is worktree-isolated ({wt_raw!r}); could not verify target path for `{wn}`.")
                        for target in wt_targets:
                            probe = str(target or "")
                            if e["is_shell"]:
                                # `rm -rf *` / `src/*.py` only pin their static prefix; an empty
                                # prefix is the effective cwd itself.
                                static_prefix = _ig._shell_glob_static_prefix(probe)
                                if static_prefix != probe:
                                    probe = static_prefix or (eff_cwd or base_cwd)
                                    if not probe:
                                        continue
                            if not _ig._is_target_in_dirs(probe, allowed_wt_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=cd_target, worktree_root=wt_raw):
                                mapped_path = ""
                                proj_for_map = project_root
                                if not proj_for_map:
                                    with contextlib.suppress(Exception):
                                        _lp_map = json.loads(str((scope or {}).get("loop_spec_json") or "{}"))
                                        if isinstance(_lp_map, Mapping):
                                            proj_for_map = str(_lp_map.get("project_root") or _lp_map.get("cwd") or "").strip()
                                if proj_for_map and wt_raw:
                                    with contextlib.suppress(Exception):
                                        rel_t = os.path.relpath(str(target), proj_for_map)
                                        if rel_t and not rel_t.startswith("..") and not os.path.isabs(rel_t):
                                            mapped_path = os.path.join(wt_raw, rel_t)
                                mapped_hint = (
                                    f" Retry with path {mapped_path!r} — the same relative file inside your "
                                    "worktree; the project root stays read-only."
                                    if mapped_path
                                    else ""
                                )
                                return _block_pre_tool_call(session_id, coords, wn, f"[swarm] Worker is worktree-isolated: path {target!r} is outside assigned worktree {wt_raw!r} and own scratch.{mapped_hint}")
                    if wt_raw and not bool(step_pkt.get("allow_dep_install")):
                        dep_mut_fn = getattr(_ig, "_is_hydrated_dep_mutation", None)
                        if callable(dep_mut_fn):
                            dep_err = dep_mut_fn(
                                targets,
                                wt_raw,
                                e["cmd"],
                                base_cwd=base_cwd,
                                target_cwd=cd_target,
                            )
                            if dep_err:
                                return _block_pre_tool_call(session_id, coords, wn, dep_err)
                    is_oracle_guarded = bool(
                        getattr(
                            profile,
                            "subject_to_oracle_guard",
                            bool(profile.allow_write_by_default and not profile.can_manage and not profile.can_judge),
                        )
                    )
                    if is_oracle_guarded and targets:
                        oracle_err = _oracle_tamper_reason(
                            conn, scope, scope_id, wn, e["args_dict"], targets,
                            is_mut_shell=e["is_mut_shell"], base_cwd=base_cwd, project_root=(wt_raw or project_root), target_cwd=cd_target,
                        )
                        if oracle_err:
                            return _block_pre_tool_call(session_id, coords, wn, oracle_err)
                    if e["is_write"] and not eff.can_write:
                        if not e.get("scratch_routed"):
                            _wr_scratch = (str(own_scratch_dirs[0]) if own_scratch_dirs else "") or scratch_dir
                            _wr_alt = (
                                f"write under `{_wr_scratch}` or publish via `hive_artifact(action='publish', ...)`"
                                if _wr_scratch
                                else "publish via `hive_artifact(action='publish', ...)`"
                            )
                            return _block_pre_tool_call(
                                session_id, coords, wn,
                                f"[swarm] Role '{role_profile}' cannot run `{wn}` under its current read-only / path policy. "
                                f"Instead, {_wr_alt}, share findings via `hive_post` or `hive_submit`, "
                                "or request writable paths via `hive_post(to='@coordinator', message='Request write path ...', decision=True)`.",
                            )
                    if e["is_mut_shell"] and not eff.can_mutating_shell:
                        if role_profile in ("coordinator", "lead") or _policies.is_coordinator_role(canon_role):
                            mut_msg = f"[swarm] Role '{role_profile}' stays out of implementation/mutating commands. Use read-only commands, or delegate mutating build/test commands to a specialist via `hive_spawn` / `hive_post`."
                        else:
                            _ms_scratch = (str(own_scratch_dirs[0]) if own_scratch_dirs else "") or scratch_dir
                            _ms_alt = (
                                f"write probes under `{_ms_scratch}` or publish via `hive_artifact(action='publish', ...)`"
                                if _ms_scratch
                                else "publish via `hive_artifact(action='publish', ...)`"
                            )
                            mut_msg = (
                                f"[swarm] Role '{role_profile}' cannot run mutating shell commands here. "
                                f"Use read-only commands, {_ms_alt}, or ask `@coordinator` via "
                                "`hive_post(to='@coordinator', message='Request write path ...', decision=True)`."
                            )
                        return _block_pre_tool_call(session_id, coords, wn, mut_msg)
                    if (
                        e["script_dispatch"]
                        and not eff.can_mutating_shell
                        and not bool(getattr(profile, "can_judge", False))
                        and not bool(getattr(profile, "can_manage", False))
                        and (
                            bool(getattr(eff, "read_only", False))
                            or not eff.can_write
                            or bool(getattr(profile, "steward", False))
                        )
                    ):
                        return _block_pre_tool_call(
                            session_id, coords, wn,
                            f"[swarm] Read-only role '{role_profile}' cannot run script/test dispatch via `{wn}`. "
                            "Use read-only inspection commands, or share findings via `hive_post` / `hive_submit`.",
                        )
                    if restricted_paths and (e["is_write"] or ((is_clamped or e["is_exec"]) and e["is_mut_shell"])) and not targets:
                        return _block_pre_tool_call(
                            session_id, coords, wn,
                            f"[swarm] Could not verify target write path(s) for `{wn}` under restricted paths {list(eff.write_paths)} for role '{role_profile}'.",
                        )
                    if targets and restricted_paths:
                        eff_pats = list(eff.write_paths)
                        eff_root = project_root
                        if wt_raw:
                            wt_p = Path(_ig._from_msys_drive_path(wt_raw))
                            pr_roots = [r for r in (project_root, str((scope or {}).get("scope_path") or "").strip(), base_cwd) if r]
                            try:
                                git_ptr = wt_p / ".git"
                                if git_ptr.is_file():
                                    gline = git_ptr.read_text(encoding="utf-8", errors="replace").strip()
                                    if gline.lower().startswith("gitdir:"):
                                        gdir = Path(_ig._from_msys_drive_path(gline.split(":", 1)[1].strip()))
                                        if not gdir.is_absolute():
                                            gdir = (wt_p / gdir).resolve()
                                        if gdir.parent.name == "worktrees" and gdir.parent.parent.name == ".git":
                                            pr_roots.append(str(gdir.parent.parent.parent))
                            except Exception:
                                pass
                            pr_vars = [pv for r in pr_roots for pv in _ig._realpath_variants(Path(_ig._from_msys_drive_path(r)))]
                            eff_pats = []
                            for pat in eff.write_paths:
                                sp = str(pat or "").strip()
                                if not sp:
                                    continue
                                pp = Path(_ig._from_msys_drive_path(sp))
                                rel_found = None
                                if pp.is_absolute() and pr_vars:
                                    for pv in _ig._realpath_variants(pp):
                                        for prv in pr_vars:
                                            if pv == prv or pv.is_relative_to(prv):
                                                rel_found = pv.relative_to(prv)
                                                break
                                        if rel_found is not None:
                                            break
                                if rel_found is not None:
                                    eff_pats.append((wt_p / rel_found).as_posix())
                                else:
                                    eff_pats.append(sp)
                            eff_root = wt_raw
                        for target in targets:
                            _t_str = str(target or "").strip()
                            if not _t_str or _t_str.startswith(("$", "`")) or "$(" in _t_str:
                                continue
                            if not any(_ig._matches_allowed_target(target, pat, base_cwd, eff_root, target_cwd=cd_target) for pat in eff_pats):
                                return _block_pre_tool_call(
                                    session_id, coords, wn,
                                    f"[swarm] Path {target!r} is outside assigned writable paths {list(eff.write_paths)} for role '{role_profile}'. "
                                    f"To request access, call: hive_post(to='@coordinator', message='Request write path {target}', decision=True)",
                                )

                if virtual_rewrites:
                    # Apply the mapped paths to the call the model actually issued. If the envelope
                    # cannot be rebuilt faithfully the call is refused: letting the original
                    # project-root spelling through would execute a path the guard never checked.
                    _v_top = _rebuild_virtual_args(tool_name, eff_args, virtual_rewrites)
                    if _v_top is None:
                        return _block_pre_tool_call(
                            session_id, coords, eff_tool,
                            "[swarm] Could not rewrite this batched `tool_call` into your worktree/scratch. "
                            "Issue one file call per tool call and name the in-lane path directly.",
                        )
                    pending_modify = _v_top

            # 4b. Wave 2.3: an unknown/third-party mutating tool needs a parameter-bound
            # approval on a mutating-capable lane (never a silent run, never a hard block).
            if unknown_mutating and not is_owner:
                gate_res = _unknown_tool_approval_gate(
                    conn, session_id, coords, scope_id, unknown_mutating, role_profile=role_profile
                )
                if gate_res is not None:
                    return gate_res

            # 5. Claims gate
            mode = "warn" if (not _rs._CLAIMS_ENFORCE_OVERRIDE and str((scope or {}).get("tier") or "B").upper() == "A") else (_rs._CLAIMS_ENFORCE_OVERRIDE or "refuse")
            with _rs._CONFIG_LOCK:
                ov = _rs._CLAIMS_ENFORCE_OVERRIDE
            if ov in ("off", "warn", "refuse"):
                mode = ov
            if mode == "off":
                return _allow_or_modify()
            items_scratch = _rs._step_scratch_dir(step, _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member))
            items: list[str] = []
            for e in entry_checks:
                if not (e["is_write"] or e["is_mut_shell"] or e["is_exec"]):
                    continue
                items.extend(
                    _mut_or_policy_targets(
                        e["name"], e["shell_args"] if e["is_shell"] else e["args_dict"],
                        is_write=e["is_write"], is_exec=e["is_exec"], is_shell=e["is_shell"],
                        scratch_dir=items_scratch,
                    )
                )
            items.extend(git_claim_targets)
            items = list(dict.fromkeys(items))
            if not items:
                return _allow_or_modify()
            bus_m = _rs._bus_mod()
            conflict_fn = getattr(bus_m, "claim_conflicts_prefix", None) or getattr(bus_m, "claim_conflicts", None)
            if not callable(conflict_fn):
                return _allow_or_modify()
            conflicts = conflict_fn(conn, scope_id, canon_sid, items)
            if conflicts and mode == "refuse":
                first = conflicts[0]
                holder = first.get("holder_label") or _rs._short_id(str(first.get("holder_session") or first.get("holder") or ""))
                expires_in = first.get("expires_in", "?")
                return _block_pre_tool_call(
                    session_id, coords, eff_tool,
                    f"[swarm] Claim conflict on {first.get('item')!r}: held by {holder} ({expires_in}s left). "
                    "Coordinate via hive_post or wait for release before editing.",
                )
            # 5b. Shared-repo writers must still *own* what they write.  The conflict
            # check above cannot see a lease that expired and was re-issued while this
            # attempt was in flight (ABA): the peer already released, so there is no
            # live holder, yet this caller's view of the file is stale.  Heartbeat the
            # caller's live leases and refuse the write unless it holds every target.
            # Worktree-isolated lanes are safe by construction and read-only lanes never
            # write, so both stay on the unchanged path above.
            gate_eff = locals().get("eff")
            gate_wt = str(locals().get("wt_raw") or "")
            gate_proj = str(locals().get("project_root") or "")
            gate_scratch = tuple(locals().get("own_scratch_dirs") or ())
            if (
                gate_eff is not None
                and bool(getattr(gate_eff, "can_write", False))
                and not bool(getattr(gate_eff, "read_only", False))
                and not gate_wt
            ):
                fence_block = _enforce_shared_repo_claim_fence(
                    conn,
                    scope_id=scope_id,
                    canon_sid=canon_sid,
                    session_id=session_id,
                    coords=coords,
                    tool_name=eff_tool,
                    items=items,
                    step=step,
                    member=member,
                    project_root=gate_proj,
                    scratch_dirs=(*gate_scratch, items_scratch) if items_scratch else gate_scratch,
                    mode=mode,
                )
                if fence_block is not None:
                    return fence_block
            return _allow_or_modify()
        finally:
            _ACTIVE_HOOK_TLS.conn = prev_tls_conn
            _release_gate_conn(conn, must_close)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm pre_tool_call error (fail-open): %s", exc)
        return None
    finally:
        _ACTIVE_HOOK_TLS.args = prev_tls_args
