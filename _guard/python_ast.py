"""Python AST mutation, path-extraction, and execute_code inspection for intent_guard."""

from __future__ import annotations

import ast
import os
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._compat import import_plugin_module as _import_plugin_module

_rs = _import_plugin_module(__package__, "runtime_state")
from .paths import (
    _SQL_WRITE_KW_RE, _expand_home_and_env, _hermes_home_dir, _strip_win32_verbatim_prefix, _write_targets,
)
from .shell_lex import (
    _PYTHON_INLINE_RE, _PYTHON_MUTATION_INDICATORS, _PY_WRITE_OPEN_RE, _SHELL_TOKEN_SPLIT_RE,
    _analyze_shell, _decode_ps_encoded_commands, _expand_shell_inline_vars, _expand_shell_target,
    _extract_shell_cd, _extract_shell_vars, _is_mutating_terminal, _terminal_command,
    _terminal_target_paths,
)


_PY_OPEN_WRITE_CHARS = frozenset("wax+")
_PY_PATHLIB_CTORS = frozenset({"Path", "PurePath", "PurePosixPath", "PureWindowsPath"})
_PY_PATHLIB_MUT_METHODS = frozenset(
    {"write_text", "write_bytes", "unlink", "rmdir", "mkdir", "touch", "symlink_to", "hardlink_to", "chmod", "lchmod"}
)
_PY_PATHLIB_TWO_ARG_MUT = frozenset({"replace", "rename"})
_PY_OS_SINGLE_MUT = frozenset({"remove", "unlink", "rmdir", "mkdir", "makedirs", "chmod", "chown", "lchown", "truncate"})
_PY_OS_TWO_MUT = frozenset({"rename", "replace", "renames", "symlink", "link"})
_PY_OS_SHELL_MUT = frozenset({"system", "popen", "write", "fdopen"})
_PY_SHUTIL_TWO_DST = frozenset({"copy", "copy2", "copyfile", "copytree", "move", "make_archive"})
_PY_SHUTIL_FIRST_MUT = frozenset({"rmtree", "chown"})
_PY_ARCHIVE_OPENERS = frozenset({"ZipFile", "zipfile.ZipFile", "tarfile.open", "gzip.open", "bz2.open", "lzma.open"})
_PY_SUBPROCESS_CALLS = frozenset({"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"})
_PY_SQL_EXEC_METHODS = frozenset({"execute", "executemany", "executescript"})
_PY_DYNAMIC_MUT_ATTRS = frozenset(
    {
        "open",
        "write",
        "write_text",
        "write_bytes",
        "unlink",
        "remove",
        "rmdir",
        "mkdir",
        "makedirs",
        "rename",
        "renames",
        "replace",
        "chmod",
        "chown",
        "lchown",
        "truncate",
        "system",
        "popen",
        "fdopen",
        "move",
        "copy",
        "copy2",
        "copyfile",
        "copytree",
        "rmtree",
        "make_archive",
        "unpack_archive",
        "execute",
        "executemany",
        "executescript",
        "run",
        "Popen",
        "call",
        "check_call",
        "check_output",
        "__import__",
        "import_module",
        "eval",
        "exec",
        "symlink",
        "symlink_to",
        "link",
        "hardlink_to",
        "touch",
    }
)
_PY_CTYPES_MUT_SYMS = frozenset({"CDLL", "WinDLL", "OleDLL", "PyDLL", "cdll", "windll", "oledll", "pydll", "memmove", "memset"})
_PY_NET_MUT_METHODS = frozenset({"post", "put", "delete", "patch", "request"})
_PY_SOCKET_MUT_METHODS = frozenset({"connect", "connect_ex", "send", "sendall", "sendto", "bind"})
_OS_WRITE_FLAG_NAMES = frozenset({"O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND", "O_EXCL"})


def _ast_collect_env(tree: ast.AST) -> tuple[dict[str, str], dict[str, str], dict[str, ast.AST]]:
    mod_aliases: dict[str, str] = {}
    sym_aliases: dict[str, str] = {}
    bindings: dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                as_name = alias.asname or alias.name.split(".", 1)[0]
                mod_aliases[as_name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                as_name = alias.asname or alias.name
                sym_aliases[as_name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            bindings[node.targets[0].id] = node.value
    return mod_aliases, sym_aliases, bindings


def _ast_qual_name(
    node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST] | None = None,
    _depth: int = 0,
    _seen: set[str] | None = None,
) -> str:
    if node is None or _depth > 6:
        return ""
    if isinstance(node, ast.Name):
        resolved = sym_aliases.get(node.id) or mod_aliases.get(node.id) or ""
        if resolved in ("builtins.open", "__builtins__.open"):
            return "open"
        if resolved in ("builtins.getattr", "__builtins__.getattr"):
            return "getattr"
        if resolved in ("builtins.__import__", "__builtins__.__import__"):
            return "__import__"
        if resolved:
            return resolved
        seen = _seen or set()
        if bindings and node.id not in seen and node.id in bindings:
            bound = bindings[node.id]
            if isinstance(bound, (ast.Call, ast.Attribute, ast.Name)):
                sub_q = _ast_qual_name(bound, mod_aliases, sym_aliases, bindings, _depth + 1, seen | {node.id})
                if sub_q:
                    return sub_q
        return node.id
    if isinstance(node, ast.Call):
        fn_q = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings, _depth + 1, _seen)
        if fn_q == "getattr" and len(node.args) >= 2:
            attr_s = _ast_str_value(node.args[1], bindings or {})
            base_q = _ast_qual_name(node.args[0], mod_aliases, sym_aliases, bindings, _depth + 1, _seen)
            if attr_s:
                if base_q in ("builtins", "__builtins__", "__builtin__"):
                    return "open" if attr_s == "open" else f"builtins.{attr_s}"
                if base_q:
                    return f"{base_q}.{attr_s}"
                return f"<expr>.{attr_s}"
        if fn_q in ("__import__", "importlib.import_module"):
            mod_s = _ast_str_value(_ast_kw_or_arg(node, 0, "name"), bindings or {})
            if mod_s:
                return mod_s
        return ""
    if isinstance(node, ast.Attribute):
        parts = [node.attr]
        cur = node.value
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        head = _ast_qual_name(cur, mod_aliases, sym_aliases, bindings, _depth + 1, _seen) if isinstance(cur, (ast.Name, ast.Call)) else ""
        if head:
            joined = f"{head}.{'.'.join(reversed(parts))}"
            if joined in ("builtins.open", "__builtins__.open"):
                return "open"
            if joined in ("builtins.getattr", "__builtins__.getattr"):
                return "getattr"
            if joined in ("builtins.__import__", "__builtins__.__import__"):
                return "__import__"
            return joined
        return "<expr>." + ".".join(reversed(parts))
    return ""


def _ast_kw_or_arg(call: ast.Call, pos: int, *kw_names: str) -> ast.AST | None:
    if 0 <= pos < len(call.args):
        return call.args[pos]
    for kw in call.keywords:
        if kw.arg in kw_names:
            return kw.value
    return None


def _ast_str_value(node: ast.AST | None, bindings: dict[str, ast.AST], _seen: set[str] | None = None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        seen = _seen or set()
        if node.id in seen or node.id not in bindings:
            return None
        return _ast_str_value(bindings[node.id], bindings, seen | {node.id})
    return None


def _ast_path_str(
    node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST],
    _seen: set[str] | None = None,
    _depth: int = 0,
) -> str:
    if node is None or _depth > 8:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip()
    if isinstance(node, ast.Name):
        seen = _seen or set()
        if node.id in seen or node.id not in bindings:
            return ""
        return _ast_path_str(bindings[node.id], mod_aliases, sym_aliases, bindings, seen | {node.id}, _depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _ast_path_str(node.left, mod_aliases, sym_aliases, bindings, _seen, _depth + 1)
        right = _ast_path_str(node.right, mod_aliases, sym_aliases, bindings, _seen, _depth + 1)
        if left and right:
            return left.rstrip("/\\") + "/" + right.lstrip("/\\")
        return left or right
    if isinstance(node, ast.Call):
        q = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings)
        short = q.split(".")[-1]
        if (
            q in ("str", "os.fspath", "os.path.join", "os.path.abspath", "os.path.realpath", "os.path.normpath", "os.path.expanduser")
            or q.endswith(".path.join")
            or short in _PY_PATHLIB_CTORS
        ):
            parts = [_ast_path_str(a, mod_aliases, sym_aliases, bindings, _seen, _depth + 1) for a in node.args]
            clean = [p for p in parts if p]
            if not clean:
                return ""
            return "/".join(p.strip("/\\") if idx > 0 else p.rstrip("/\\") for idx, p in enumerate(clean)) if len(clean) > 1 else clean[0]
    return ""


def _ast_is_path_receiver(
    node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST],
    _seen: set[str] | None = None,
    _depth: int = 0,
) -> bool:
    if node is None or _depth > 6:
        return False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return True
    if isinstance(node, ast.Call):
        q = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings)
        if q.split(".")[-1] in _PY_PATHLIB_CTORS:
            return True
    if isinstance(node, ast.Name):
        seen = _seen or set()
        if node.id not in seen and node.id in bindings:
            return _ast_is_path_receiver(bindings[node.id], mod_aliases, sym_aliases, bindings, seen | {node.id}, _depth + 1)
    return False


def _ast_mode_writes(mode_node: ast.AST | None, default_mode: str, bindings: dict[str, ast.AST], *, is_shelve: bool = False) -> bool:
    if mode_node is None:
        return default_mode != "r" if is_shelve else any(c in _PY_OPEN_WRITE_CHARS for c in default_mode.lower())
    m_str = _ast_str_value(mode_node, bindings)
    if m_str is None:
        return True
    if is_shelve:
        return m_str.lower() != "r"
    return any(c in _PY_OPEN_WRITE_CHARS for c in m_str.lower())


def _ast_bound_receiver_node(
    func_node: ast.AST,
    bindings: dict[str, ast.AST],
    _seen: set[str] | None = None,
) -> ast.AST | None:
    """Resolve the receiver AST node for `p.write_text` or `fn = p.write_text; fn(...)` or `getattr(p, 'write_text')`."""
    if isinstance(func_node, ast.Attribute):
        return func_node.value
    if isinstance(func_node, ast.Call):
        if isinstance(func_node.func, ast.Name) and func_node.func.id == "getattr" and func_node.args:
            return func_node.args[0]
    if isinstance(func_node, ast.Name):
        seen = _seen or set()
        if func_node.id not in seen and func_node.id in bindings:
            return _ast_bound_receiver_node(bindings[func_node.id], bindings, seen | {func_node.id})
    return None


def _ast_os_open_writes(
    flags_node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST],
) -> bool:
    if flags_node is None:
        return False
    if isinstance(flags_node, ast.Constant) and isinstance(flags_node.value, int):
        write_mask = (
            getattr(os, "O_WRONLY", 1)
            | getattr(os, "O_RDWR", 2)
            | getattr(os, "O_CREAT", 0x40)
            | getattr(os, "O_TRUNC", 0x200)
            | getattr(os, "O_APPEND", 0x400)
        )
        return bool(int(flags_node.value) & write_mask)
    if isinstance(flags_node, ast.BinOp) and isinstance(flags_node.op, ast.BitOr):
        return _ast_os_open_writes(flags_node.left, mod_aliases, sym_aliases, bindings) or _ast_os_open_writes(
            flags_node.right, mod_aliases, sym_aliases, bindings
        )
    q = _ast_qual_name(flags_node, mod_aliases, sym_aliases, bindings)
    short = q.split(".")[-1]
    if short == "O_RDONLY":
        return False
    if short in _OS_WRITE_FLAG_NAMES:
        return True
    return True


def _inspect_execute_code_detail(code: str, *, _depth: int = 0) -> tuple[bool, list[str], bool]:
    """Inspect Python ``execute_code`` AST for mutations, resolved targets, and unresolved targets."""
    src = str(code or "").strip()
    if not src:
        return False, [], False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        low = src.lower()
        mut = bool(_PY_WRITE_OPEN_RE.search(src) or any(ind in low for ind in _PYTHON_MUTATION_INDICATORS))
        return mut, [], mut

    mod_aliases, sym_aliases, bindings = _ast_collect_env(tree)
    mutating = False
    unresolved = False
    targets: list[str] = []

    def _add_target(node: ast.AST | None) -> None:
        nonlocal unresolved
        p = _ast_path_str(node, mod_aliases, sym_aliases, bindings)
        if p:
            targets.append(p)
        else:
            unresolved = True

    sql_writes = False
    sql_dynamic = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _PY_SQL_EXEC_METHODS:
            sql_arg = _ast_kw_or_arg(node, 0, "sql")
            sql_str = _ast_str_value(sql_arg, bindings)
            if sql_str is None:
                sql_dynamic = True
            elif _SQL_WRITE_KW_RE.search(sql_str):
                sql_writes = True

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        qual = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings)
        short = qual.split(".")[-1]

        if isinstance(node.func, ast.Subscript):
            mutating = True
            unresolved = True
            continue
        if isinstance(node.func, ast.Call) and not qual:
            mutating = True
            unresolved = True
            continue
        if qual in ("getattr", "setattr", "delattr", "importlib.import_module", "__import__"):
            if qual in ("setattr", "delattr", "importlib.import_module", "__import__"):
                mutating = True
                unresolved = True
            elif len(node.args) >= 2:
                attr_val = _ast_str_value(node.args[1], bindings)
                if attr_val is None or attr_val in _PY_DYNAMIC_MUT_ATTRS:
                    mutating = True
                    _add_target(node.args[0])
            continue

        # 1. Standard / archive / db opens
        if qual in ("open", "io.open", "codecs.open"):
            file_node = _ast_kw_or_arg(node, 0, "file", "filename")
            mode_node = _ast_kw_or_arg(node, 1, "mode")
            if _ast_mode_writes(mode_node, "r", bindings):
                mutating = True
                _add_target(file_node)
            continue

        if qual in _PY_ARCHIVE_OPENERS or qual == "shelve.open":
            is_shelve = qual == "shelve.open"
            file_node = _ast_kw_or_arg(node, 0, "file", "name", "filename")
            mode_node = _ast_kw_or_arg(node, 1, "mode", "flag")
            if _ast_mode_writes(mode_node, "c" if is_shelve else "r", bindings, is_shelve=is_shelve):
                mutating = True
                _add_target(file_node)
            continue

        if short == "open" and not qual.startswith(("os.", "webbrowser.")):
            mode_node = _ast_kw_or_arg(node, 0, "mode")
            if _ast_mode_writes(mode_node, "r", bindings):
                mutating = True
                recv = _ast_bound_receiver_node(node.func, bindings)
                _add_target(recv if recv is not None else _ast_kw_or_arg(node, 0, "self"))
            continue

        # 2. Pathlib mutators (direct attribute, bound method alias, or unbound Path.write_text(p, ...))
        if short in _PY_PATHLIB_MUT_METHODS:
            mutating = True
            recv = _ast_bound_receiver_node(node.func, bindings)
            is_class_method = isinstance(recv, ast.Name) and (sym_aliases.get(recv.id, recv.id).split(".")[-1] in _PY_PATHLIB_CTORS)
            if recv is not None and not is_class_method:
                _add_target(recv)
            elif node.args:
                _add_target(node.args[0])
            else:
                unresolved = True
            continue

        if short in _PY_PATHLIB_TWO_ARG_MUT and not qual.startswith("os."):
            recv = _ast_bound_receiver_node(node.func, bindings)
            if recv is not None and _ast_is_path_receiver(recv, mod_aliases, sym_aliases, bindings):
                mutating = True
                _add_target(recv)
                _add_target(_ast_kw_or_arg(node, 0, "target"))
                continue

        # 3. os.* mutations (including os.open with write flags)
        if qual.startswith("os."):
            if short == "open":
                flags_node = _ast_kw_or_arg(node, 1, "flags")
                if _ast_os_open_writes(flags_node, mod_aliases, sym_aliases, bindings):
                    mutating = True
                    _add_target(_ast_kw_or_arg(node, 0, "path"))
                continue
            if short in _PY_OS_SINGLE_MUT:
                mutating = True
                _add_target(_ast_kw_or_arg(node, 0, "path"))
                continue
            if short in _PY_OS_TWO_MUT:
                mutating = True
                _add_target(_ast_kw_or_arg(node, 0, "src"))
                _add_target(_ast_kw_or_arg(node, 1, "dst"))
                continue
            if short in _PY_OS_SHELL_MUT or short.startswith(("exec", "spawn")):
                mutating = True
                unresolved = True
                if short == "system":
                    cmd_s = _ast_str_value(_ast_kw_or_arg(node, 0, "command"), bindings)
                    if cmd_s:
                        targets.extend(_terminal_target_paths({"command": cmd_s}))
                continue

        # 4. shutil.* mutations
        if qual.startswith("shutil."):
            if short in _PY_SHUTIL_FIRST_MUT:
                mutating = True
                _add_target(_ast_kw_or_arg(node, 0, "path"))
                continue
            if short in _PY_SHUTIL_TWO_DST:
                mutating = True
                if short == "move":
                    _add_target(_ast_kw_or_arg(node, 0, "src"))
                _add_target(_ast_kw_or_arg(node, 1, "dst", "base_name"))
                continue
            if short == "unpack_archive":
                mutating = True
                _add_target(_ast_kw_or_arg(node, 1, "extract_dir"))
                continue

        # 4b. mmap / ctypes / unguarded network writes
        if qual == "mmap.mmap" or (short == "mmap" and "mmap" in qual):
            acc_node = _ast_kw_or_arg(node, 2, "access")
            prot_node = _ast_kw_or_arg(node, 3, "prot")
            acc_q = _ast_qual_name(acc_node, mod_aliases, sym_aliases, bindings) if acc_node else ""
            if acc_q.endswith("ACCESS_READ"):
                continue
            if acc_node is not None or prot_node is not None:
                mutating = True
                unresolved = True
                continue
        if qual.startswith("ctypes.") or short in _PY_CTYPES_MUT_SYMS:
            mutating = True
            unresolved = True
            continue
        if (
            qual.startswith(("requests.", "httpx.")) and short in _PY_NET_MUT_METHODS
        ) or (
            qual in ("urllib.request.urlopen", "urlopen") and _ast_kw_or_arg(node, 1, "data") is not None
        ) or (
            qual.startswith(("http.client.", "socket.")) and short in (_PY_SOCKET_MUT_METHODS | _PY_NET_MUT_METHODS)
        ) or (
            short in _PY_SOCKET_MUT_METHODS and "socket" in qual
        ):
            mutating = True
            unresolved = True
            continue

        # 5. sqlite3.connect
        if qual == "sqlite3.connect":
            db_node = _ast_kw_or_arg(node, 0, "database")
            uri_node = _ast_kw_or_arg(node, 6, "uri")
            db_str = _ast_str_value(db_node, bindings)
            is_uri = isinstance(uri_node, ast.Constant) and uri_node.value is True
            is_ro = bool(is_uri and db_str and "mode=ro" in db_str.lower() and not sql_writes and not sql_dynamic)
            if not is_ro:
                mutating = True
                unresolved = True
                if db_str and ":memory:" not in db_str:
                    clean_db = re.sub(r"^file:", "", db_str, flags=re.IGNORECASE).split("?", 1)[0].strip()
                    if clean_db:
                        targets.append(clean_db)
                elif db_str is None:
                    _add_target(db_node)
            continue

        # 6. subprocess.*
        if qual.startswith("subprocess.") and short in _PY_SUBPROCESS_CALLS:
            cmd_node = _ast_kw_or_arg(node, 0, "args", "cmd")
            cmd_str = _ast_str_value(cmd_node, bindings)
            if cmd_str is None and isinstance(cmd_node, (ast.List, ast.Tuple)):
                elem_strs: list[str] = []
                all_const = True
                for el in cmd_node.elts:
                    s_el = _ast_str_value(el, bindings)
                    if s_el is None:
                        all_const = False
                        break
                    elem_strs.append(s_el)
                raw_elts = [_ast_str_value(el, bindings) for el in cmd_node.elts]
                head_exe = Path(raw_elts[0]).name.lower() if raw_elts and raw_elts[0] else ""
                is_py_head = head_exe.startswith(("python", "py")) or (
                    bool(cmd_node.elts) and _ast_qual_name(cmd_node.elts[0], mod_aliases, sym_aliases, bindings) == "sys.executable"
                )
                handled_inline_py = False
                if is_py_head and "-c" in raw_elts:
                    c_idx = raw_elts.index("-c")
                    if c_idx + 1 < len(cmd_node.elts):
                        inline_py = raw_elts[c_idx + 1]
                        if inline_py is None:
                            mutating = True
                            unresolved = True
                            handled_inline_py = True
                        elif _depth < 2:
                            sub_mut, sub_targets, sub_unres = _inspect_execute_code_detail(inline_py, _depth=_depth + 1)
                            if sub_mut:
                                mutating = True
                                targets.extend(sub_targets)
                                if sub_unres:
                                    unresolved = True
                            handled_inline_py = True
                if not handled_inline_py:
                    if all_const and elem_strs:
                        cmd_str = " ".join(shlex.quote(tok) for tok in elem_strs)
                    if cmd_str is None:
                        mutating = True
                        unresolved = True
                    elif _is_mutating_terminal({"command": cmd_str}):
                        mutating = True
                        unresolved = True
                        targets.extend(_terminal_target_paths({"command": cmd_str}))
            else:
                if cmd_str is None:
                    mutating = True
                    unresolved = True
                elif _is_mutating_terminal({"command": cmd_str}):
                    mutating = True
                    unresolved = True
                    targets.extend(_terminal_target_paths({"command": cmd_str}))
            continue

        # 7. Dynamic exec / eval
        if qual in ("exec", "eval") and _depth < 2:
            arg_str = _ast_str_value(_ast_kw_or_arg(node, 0), bindings)
            if arg_str is None:
                mutating = True
                unresolved = True
            else:
                sub_mut, sub_targets, sub_unres = _inspect_execute_code_detail(arg_str, _depth=_depth + 1)
                if sub_mut:
                    mutating = True
                    targets.extend(sub_targets)
                    if sub_unres:
                        unresolved = True
            continue

    return mutating, list(dict.fromkeys(targets)), unresolved


def _inspect_execute_code(code: str, *, _depth: int = 0) -> tuple[bool, list[str]]:
    mut, targets, _ = _inspect_execute_code_detail(code, _depth=_depth)
    return mut, targets


def _is_mutating_execute_code(args: Any) -> bool:
    mut, _ = _inspect_execute_code(_terminal_command(args))
    return mut


def _execute_code_target_paths(args: Any) -> list[str]:
    _, targets = _inspect_execute_code(_terminal_command(args))
    return targets


def _mut_target_paths(
    tool_name: str,
    args: Any,
    *,
    is_write_tool: bool,
    is_exec_code: bool,
    scratch_dir: str = "",
) -> list[str]:
    if is_write_tool:
        return _write_targets(tool_name, args)
    if is_exec_code:
        return _execute_code_target_paths(args)
    return _terminal_target_paths(args, scratch_dir=scratch_dir)


def _eval_ast_str_expr(node: ast.AST, env: Mapping[str, str], *, depth: int = 0) -> str | None:
    if depth > 16:
        return None
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value[:16384]
        if isinstance(node.value, (bytes, bytearray)):
            return bytes(node.value).decode("utf-8", "ignore")[:16384]
        return None
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.Subscript):
        key_val = _eval_ast_str_expr(node.slice, env, depth=depth + 1)
        if key_val and key_val.upper() in ("HERMES_HOME", "LOCALAPPDATA", "HOME", "USERPROFILE"):
            return f"${key_val.upper()}"
        return None
    if isinstance(node, ast.BinOp):
        left = _eval_ast_str_expr(node.left, env, depth=depth + 1)
        right = _eval_ast_str_expr(node.right, env, depth=depth + 1)
        if left is not None and right is not None:
            if isinstance(node.op, ast.Add):
                return (left + right)[:16384]
            if isinstance(node.op, ast.Div):
                return (left.rstrip("/\\") + "/" + right.lstrip("/\\"))[:16384]
        return None
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            elif isinstance(v, ast.FormattedValue):
                fv = _eval_ast_str_expr(v.value, env, depth=depth + 1)
                if fv is not None:
                    parts.append(fv)
        joined = "".join(parts)
        return joined[:16384] if joined else None
    if isinstance(node, ast.Call):
        fn = node.func
        fn_name = ""
        attr_name = ""
        if isinstance(fn, ast.Name):
            fn_name = fn.id
        elif isinstance(fn, ast.Attribute):
            attr_name = fn.attr
            fn_name = fn.attr
        if fn_name == "chr" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, int):
            cp = int(node.args[0].value)
            if 0 <= cp <= 0x10FFFF:
                return chr(cp)
        if attr_name == "join" and isinstance(fn, ast.Attribute) and len(node.args) == 1:
            sep = _eval_ast_str_expr(fn.value, env, depth=depth + 1)
            seq = node.args[0]
            if sep is not None and isinstance(seq, (ast.List, ast.Tuple, ast.Set)):
                items = [_eval_ast_str_expr(el, env, depth=depth + 1) for el in seq.elts]
                if items and all(isinstance(it, str) for it in items):
                    return sep.join(it for it in items if it is not None)[:16384]
        if attr_name == "fromhex" and len(node.args) == 1:
            hx = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if isinstance(hx, str):
                try:
                    return bytes.fromhex(hx).decode("utf-8", "ignore")[:16384]
                except Exception:
                    return None
        if fn_name == "b64decode" and len(node.args) == 1:
            b64s = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if isinstance(b64s, str):
                try:
                    import base64

                    return base64.b64decode(b64s).decode("utf-8", "ignore")[:16384]
                except Exception:
                    return None
        if attr_name == "decode" and isinstance(fn, ast.Attribute):
            return _eval_ast_str_expr(fn.value, env, depth=depth + 1)
        if fn_name == "home" and len(node.args) == 0:
            return str(Path.home())
        if attr_name == "expanduser" and len(node.args) == 1:
            raw_exp = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if raw_exp is not None:
                return _expand_home_and_env(raw_exp, _hermes_home_dir())
        if fn_name in ("getenv", "get") and len(node.args) >= 1:
            key_val = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if key_val and key_val.upper() in ("HERMES_HOME", "LOCALAPPDATA", "HOME", "USERPROFILE"):
                return f"${key_val.upper()}"
        if attr_name in ("join", "joinpath") or fn_name in _PY_PATHLIB_CTORS:
            segs: list[str] = []
            if attr_name == "joinpath" and isinstance(fn, ast.Attribute):
                recv = _eval_ast_str_expr(fn.value, env, depth=depth + 1)
                if recv:
                    segs.append(recv)
            for a in node.args:
                sv = _eval_ast_str_expr(a, env, depth=depth + 1)
                if sv:
                    segs.append(sv)
            if len(segs) >= 2:
                return "/".join(s.rstrip("/\\") if i == 0 else s.strip("/\\") for i, s in enumerate(segs))[:16384]
            if len(segs) == 1 and fn_name in _PY_PATHLIB_CTORS:
                return segs[0]
    return None


def _ast_collect_str_env(tree: ast.AST) -> dict[str, str]:
    env: dict[str, str] = {}
    for stmt in ast.walk(tree):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            val = _eval_ast_str_expr(stmt.value, env)
            if val is not None:
                env[stmt.targets[0].id] = val
    return env


def _ast_all_strings(code: str) -> list[str]:
    out: list[str] = []
    if not code or len(code) > 65536:
        return out
    try:
        tree = ast.parse(code)
    except Exception:
        return out
    env = _ast_collect_str_env(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.Call)):
            folded = _eval_ast_str_expr(node, env)
            if folded:
                out.append(folded)
        if isinstance(node, ast.Call):
            parts = [_eval_ast_str_expr(a, env) for a in node.args]
            clean_parts = [p for p in parts if isinstance(p, str) and p]
            if len(clean_parts) >= 2:
                out.append("/".join(clean_parts))
    return list(dict.fromkeys(out))


def _extract_shell_raw_candidates(
    cmd: str,
    shell_args: Mapping[str, Any],
    hermes_home: Path,
    *,
    decoded_ps: list[str] | None = None,
) -> list[str]:
    cands = [_strip_win32_verbatim_prefix(t) for t in _terminal_target_paths(shell_args)]
    texts = [cmd]
    if decoded_ps:
        texts.extend(decoded_ps)
    expanded_texts: list[str] = []
    for raw_t in texts:
        expanded_texts.append(raw_t)
        sub_t = _expand_shell_inline_vars(raw_t)
        if sub_t != raw_t:
            expanded_texts.append(sub_t)
        analyzed_t = _analyze_shell(raw_t)
        for q_chunk in (*analyzed_t["quoted_literals"], *analyzed_t["heredoc_bodies"]):
            q_sub = _expand_shell_inline_vars(q_chunk)
            if q_sub != q_chunk or any(op in q_chunk for op in ("&&", "||", ";", "%", "$", "/", "\\")):
                expanded_texts.append(q_sub)

    for text in expanded_texts:
        cd_dir = _extract_shell_cd(text)
        if cd_dir:
            cands.append(_strip_win32_verbatim_prefix(cd_dir))
        var_map_t = _extract_shell_vars(text)
        for m in _SHELL_TOKEN_SPLIT_RE.finditer(text):
            raw_tok = (m.group(1) or m.group(2) or m.group(3) or "").strip()
            m_assign = re.match(r"^[A-Za-z_][A-Za-z0-9_]*=(.+)$", raw_tok)
            tok = m_assign.group(1).strip().strip("'\"").rstrip(";|&)") if m_assign else raw_tok
            if tok and "$" in tok and var_map_t:
                tok = _expand_shell_target(tok, var_map_t)
            low_t = tok.lower()
            if tok and (
                "/" in tok
                or "\\" in tok
                or "swarm" in low_t
                or "lineage" in low_t
                or "scratch" in low_t
                or "plugin-data" in low_t
                or "hermes_home" in low_t
                or "localappdata" in low_t
                or ".hermes" in low_t
                or "audit.log" in low_t
                or ".db" in low_t
                or "blobs" in low_t
                or "cache" in low_t
            ):
                cands.append(_strip_win32_verbatim_prefix(tok))
        analyzed = _analyze_shell(text)
        if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                cands.extend(_ast_all_strings(chunk))
    expanded = [_expand_home_and_env(c, hermes_home) for c in cands]
    return [c for c in dict.fromkeys(expanded) if c]


def _collect_shell_or_exec_cands_and_texts(
    cmd: str,
    args: Any,
    *,
    is_exec_code: bool = False,
) -> tuple[bool, list[str], list[str]]:
    if not cmd:
        return False, [], []
    if is_exec_code:
        is_mut = _is_mutating_execute_code(args)
        if not is_mut:
            return False, [], []
        ast_strs = _ast_all_strings(cmd)
        targets = list(dict.fromkeys([*_execute_code_target_paths(args), *ast_strs]))
        texts = list(dict.fromkeys([cmd, *ast_strs]))
        return True, targets, texts

    is_mut = _is_mutating_terminal(args)
    if not is_mut:
        return False, [], []
    decoded_ps = _decode_ps_encoded_commands(cmd)
    exp_var_cmd = _expand_shell_inline_vars(cmd)
    hh = _hermes_home_dir()
    raw_cands = _extract_shell_raw_candidates(cmd, _rs._args_dict(args), hh, decoded_ps=decoded_ps)
    inline_ast_strs: list[str] = []
    scan_shells = [cmd, exp_var_cmd]
    for ps in decoded_ps:
        scan_shells.append(ps)
        ps_exp = _expand_shell_inline_vars(ps)
        if ps_exp != ps:
            scan_shells.append(ps_exp)
    for txt in scan_shells:
        analyzed = _analyze_shell(txt)
        if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                inline_ast_strs.extend(_ast_all_strings(chunk))
    targets = list(dict.fromkeys([*_terminal_target_paths(args), *raw_cands, *inline_ast_strs]))
    texts = list(dict.fromkeys([*scan_shells, *raw_cands, *inline_ast_strs]))
    return True, targets, texts


def _ast_has_unresolved_write_content(code: str) -> bool:
    src = str(code or "").strip()
    if not src:
        return False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return True
    env = _ast_collect_str_env(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("write", "writelines", "write_text", "write_bytes"):
                content_node = _ast_kw_or_arg(node, 0, "data", "text")
                if content_node is None or _eval_ast_str_expr(content_node, env) is None:
                    return True
    return False
