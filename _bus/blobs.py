"""Swarm bus submodule: blobs."""
from __future__ import annotations

import hashlib, json, mimetypes, os, re, shutil, sqlite3, stat, subprocess, tempfile, threading, time, uuid
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

_RETENTION_LOCK = threading.Lock()
_LAST_RETENTION_TS_CAP = 128
_LAST_RETENTION_TS: dict[str, float] = {}
_RETENTION_INTERVAL_S = 3600.0


def _git_exec_mod() -> Any:
    """Lazily load ``_runner.git_exec`` in package or flat import mode."""
    try:
        from .._runner import git_exec as mod

        return mod
    except Exception:
        pass
    try:
        import importlib

        return importlib.import_module("_runner.git_exec")
    except Exception:
        return None


def _worktrees_git_mod() -> Any:
    """Lazily load ``_runner.worktrees_git`` in package or flat import mode."""
    try:
        from .._runner import worktrees_git as mod

        return mod
    except Exception:
        pass
    try:
        import importlib

        return importlib.import_module("_runner.worktrees_git")
    except Exception:
        return None

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,10}$")

def _safe_blob_root(scope_or_root_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", str(scope_or_root_id or "").strip()).replace("..", "_").strip("._-")
    return (clean[:96] or "default")

def _mem_blobs_dir() -> Path:
    """Resolve EL-13 external tmp dir for :memory: blob vaults (never repo root/cwd)."""
    env_home = str(os.environ.get("HERMES_HOME") or "").strip()
    try:
        import path_utils as _pu  # noqa: PLC0415

        base = _pu.hermes_swarm_tmp_root() / "mem-blobs"
    except Exception:
        if env_home:
            base = Path(env_home).expanduser() / "plugin-data" / "hermes-swarm" / "state" / "tmp" / "mem-blobs"
        else:
            base = Path.home() / ".hermes" / "plugin-data" / "hermes-swarm" / "state" / "tmp" / "mem-blobs"
    try:
        plugin_root = Path(__file__).resolve().parent.parent
        cwd = Path.cwd().resolve()
        cand = base.resolve(strict=False)
        if cand.is_relative_to(plugin_root) or cand == cwd:
            base = Path(tempfile.gettempdir()) / "hermes-swarm-mem-blobs"
    except OSError:
        pass
    return base


def _conn_db_path(conn: sqlite3.Connection) -> str | None:
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                fpath = str(filename or "").strip()
                if fpath:
                    return fpath
                return str(_mem_blobs_dir() / "swarm_bus.db")
    except Exception:
        pass
    return None

def blob_vault_dir(scope_or_root_id: str, db_path: str | os.PathLike[str] | None = None, *, owner_session: str = "") -> Path:
    """Return confined CAS blob vault directory (per-owner partition when owner_session is supplied, else <db_dir>/blobs/<safe_root>)."""
    own = str(owner_session or "").strip()
    if own:
        return _b.blob_root_for_owner(own, scope_or_root_id, db_path)
    base_p = Path(os.fspath(db_path)).resolve() if db_path is not None else Path(_b._default_db_path()).resolve()
    db_dir = base_p if base_p.is_dir() else base_p.parent
    blobs_root = (db_dir / "blobs").resolve()
    vault = (blobs_root / _safe_blob_root(scope_or_root_id)).resolve()
    if not vault.is_relative_to(blobs_root):
        raise ValueError("invalid blob vault path")
    return vault

def _safe_blob_ext(raw_ext: str, default: str = ".bin") -> str:
    cleaned = "." + re.sub(r"[^a-z0-9]", "", str(raw_ext or "").strip().lower().lstrip("."))[:10]
    return cleaned if _SAFE_EXT_RE.match(cleaned) else default

def _is_utf8_text(sample: bytes) -> bool:
    if not sample or b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False

def _detect_blob_mime_ext(data: bytes, *, filename: str = "", default_ext: str = ".txt", default_mime: str = "text/plain") -> tuple[str, str]:
    head = data[:64]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf", ".pdf"
    src_ext = _safe_blob_ext(Path(filename).suffix, "") if filename else _safe_blob_ext(default_ext, "")
    if src_ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"):
        return ("text/plain", ".txt") if _is_utf8_text(data[:4096]) else ("application/octet-stream", ".bin")
    if src_ext == ".svg":
        return "image/svg+xml", ".svg"
    if src_ext in (".diff", ".patch"):
        return "text/x-diff", src_ext
    if src_ext in (".md", ".markdown"):
        return "text/markdown", src_ext
    if src_ext == ".json":
        return "application/json", ".json"
    if src_ext in (".log", ".txt", ".csv", ".py", ".js", ".mjs", ".ts", ".css", ".html", ".xml", ".yaml", ".yml", ".toml", ".ini"):
        guessed, _ = mimetypes.guess_type("x" + src_ext)
        return guessed or "text/plain", src_ext
    if _is_utf8_text(data[:4096]):
        return (default_mime or "text/plain"), (src_ext or _safe_blob_ext(default_ext, ".txt"))
    return (default_mime or "application/octet-stream"), (src_ext or _safe_blob_ext(default_ext, ".bin"))

def _infer_blob_kind(explicit_kind: str, mime: str, safe_ext: str, name: str) -> str:
    k = (explicit_kind or "").strip().lower()
    if k in _b.ARTIFACT_TYPES:
        return k
    if mime in ("image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"):
        return "screenshot" if any(tok in (name or "").lower() for tok in ("shot", "screen", "preview")) else "image"
    if safe_ext in (".diff", ".patch"):
        return "diff"
    if safe_ext == ".log":
        return "log"
    if safe_ext in (".md", ".markdown"):
        return "report"
    return "file"

def _is_symlink_or_reparse(path_obj: Path) -> bool:
    fn = getattr(_b._path_utils, "is_symlink_or_reparse", None) if _b._path_utils is not None else None
    if callable(fn):
        return bool(fn(path_obj))
    try:
        return bool(path_obj.is_symlink())
    except OSError:
        return True


def _scan_vault_for_sha(vault: Path, clean_sha: str) -> Path | None:
    if not vault.is_dir() or _is_symlink_or_reparse(vault):
        return None
    vault_res = vault.resolve()
    for cand in sorted(vault_res.glob(f"{clean_sha}*")):
        if cand.name != clean_sha and not cand.name.startswith(clean_sha + "."):
            continue
        if _is_symlink_or_reparse(cand):
            continue
        try:
            rp = cand.resolve(strict=True)
        except OSError:
            continue
        if rp.is_file() and rp.is_relative_to(vault_res):
            return rp
    return None


def blob_resolve(scope_or_root_id: str, sha256: str, *, db_path: str | os.PathLike[str] | None = None, owner_session: str = "") -> Path | None:
    """Resolve a CAS sha256 inside the confined blob vault, returning None on traversal or missing blob."""
    clean_sha = str(sha256 or "").strip().lower()
    if not _HEX64_RE.match(clean_sha):
        return None
    vault = blob_vault_dir(scope_or_root_id, db_path=db_path, owner_session=owner_session)
    found = _scan_vault_for_sha(vault, clean_sha)
    if found is not None:
        return found
    if not str(owner_session or "").strip():
        base_p = Path(os.fspath(db_path)).resolve() if db_path is not None else Path(_b._default_db_path()).resolve()
        db_dir = base_p if base_p.is_dir() else base_p.parent
        sess_root = db_dir / "sessions"
        if sess_root.is_dir() and not _is_symlink_or_reparse(sess_root):
            safe_root = _safe_blob_root(scope_or_root_id)
            try:
                sess_res = sess_root.resolve()
                for part_dir in sorted(sess_root.iterdir()):
                    if not part_dir.is_dir() or _is_symlink_or_reparse(part_dir):
                        continue
                    cand_vault = part_dir / "blobs" / safe_root
                    if cand_vault.is_dir() and not _is_symlink_or_reparse(cand_vault):
                        cand_res = cand_vault.resolve()
                        if cand_res.is_relative_to(sess_res):
                            hit = _scan_vault_for_sha(cand_res, clean_sha)
                            if hit is not None:
                                return hit
            except OSError:
                pass
    return None

def blob_path_for_uri(uri: str, *, db_path: str | os.PathLike[str] | None = None, owner_session: str = "") -> Path | None:
    """Resolve a swarm-blob://<root_or_scope>/<sha256> URI cleanly inside the confined blob vault."""
    raw = str(uri or "").strip()
    if not raw.startswith("swarm-blob://"):
        return None
    rest = raw[len("swarm-blob://"):]
    if not rest or "\\" in rest or "?" in rest or "#" in rest:
        return None
    parts = rest.split("/")
    if len(parts) != 2:
        return None
    root_part, sha_tail = parts[0].strip(), parts[1].strip()
    if not root_part or root_part in (".", "..") or not sha_tail:
        return None
    clean_sha = sha_tail.split(".", 1)[0].strip().lower()
    if not _HEX64_RE.match(clean_sha):
        return None
    return blob_resolve(root_part, clean_sha, db_path=db_path, owner_session=owner_session)

def _write_cas_blob(raw_bytes: bytes, scope_or_root_id: str, *, mime: str, safe_ext: str, kind: str, name: str, caption: str, db_path: str | os.PathLike[str] | None = None, owner_session: str = "") -> dict[str, Any]:
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    safe_root = _safe_blob_root(scope_or_root_id)
    vault = blob_vault_dir(scope_or_root_id, db_path=db_path, owner_session=owner_session)
    vault.mkdir(parents=True, exist_ok=True)
    vault_res = vault.resolve()
    existing = blob_resolve(scope_or_root_id, sha256, db_path=db_path, owner_session=owner_session)
    need_write = True
    if existing is not None:
        dest = existing
        try:
            if existing.stat().st_size == len(raw_bytes):
                # Spot-verify SHA-256 on existing blobs to self-heal silent truncation/corruption.
                if hashlib.sha256(existing.read_bytes()).hexdigest() == sha256:
                    need_write = False
        except OSError:
            need_write = True
    else:
        dest = (vault_res / f"{sha256}{safe_ext}").resolve()
        if not dest.is_relative_to(vault_res):
            raise ValueError("invalid CAS target path")
    if need_write:
        tmp = vault_res / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb") as fh:
                fh.write(raw_bytes)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp, dest)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    clean_name = Path(name or f"{sha256[:12]}{safe_ext}").name[:128] or f"{sha256[:12]}{safe_ext}"
    return {
        "sha256": sha256,
        "kind": _infer_blob_kind(kind, mime, safe_ext, clean_name),
        "name": clean_name,
        "mime": mime,
        "bytes": len(raw_bytes),
        "path": str(dest),
        "uri": f"swarm-blob://{safe_root}/{sha256}",
        "caption": (caption or "")[:500],
    }

def blob_store_bytes(
    data: bytes,
    scope_or_root_id: str,
    *,
    ext: str = ".txt",
    kind: str = "report",
    name: str = "",
    mime: str = "text/plain",
    caption: str = "",
    db_path: str | os.PathLike[str] | None = None,
    owner_session: str = "",
) -> dict[str, Any]:
    """Store raw bytes in CAS blob vault with magic-byte verification."""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("data must be bytes")
    raw = bytes(data)
    if len(raw) > _b._BLOB_MAX_BYTES:
        raise ValueError(f"blob exceeds max size {_b._BLOB_MAX_BYTES} bytes")
    det_mime, det_ext = _detect_blob_mime_ext(raw, filename=name or f"blob{ext}", default_ext=ext or ".txt", default_mime=mime or "text/plain")
    return _write_cas_blob(
        raw,
        scope_or_root_id,
        mime=det_mime,
        safe_ext=det_ext,
        kind=kind,
        name=name,
        caption=caption,
        db_path=db_path,
        owner_session=owner_session,
    )

def blob_store_file(
    src_path: str | os.PathLike[str],
    scope_or_root_id: str,
    *,
    kind: str = "",
    name: str = "",
    caption: str = "",
    db_path: str | os.PathLike[str] | None = None,
    owner_session: str = "",
) -> dict[str, Any]:
    """Safely store a regular non-symlink file in the CAS blob vault with magic-byte image detection."""
    raw_p = Path(os.fspath(src_path))
    if _is_symlink_or_reparse(raw_p):
        raise ValueError(f"refusing symlink or reparse source for blob_store_file: {src_path!r}")
    resolved = raw_p.resolve(strict=True)
    if _is_symlink_or_reparse(resolved):
        raise ValueError(f"refusing symlink or reparse source for blob_store_file: {src_path!r}")
    st = resolved.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"blob source is not a regular file: {src_path!r}")
    if st.st_size > _b._BLOB_MAX_BYTES:
        raise ValueError(f"blob exceeds max size {_b._BLOB_MAX_BYTES} bytes")
    raw = resolved.read_bytes()
    det_mime, det_ext = _detect_blob_mime_ext(raw, filename=resolved.name, default_ext=resolved.suffix or ".bin", default_mime="application/octet-stream")
    return _write_cas_blob(
        raw,
        scope_or_root_id,
        mime=det_mime,
        safe_ext=det_ext,
        kind=kind,
        name=name or resolved.name,
        caption=caption,
        db_path=db_path,
        owner_session=owner_session,
    )


def _collect_blob_refs_from_conn(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
    """Collect (referenced_sha256s, open_scope_safe_roots) from a SQLite connection."""
    ref_shas: set[str] = set()
    open_roots: set[str] = set()
    try:
        for row in conn.execute("SELECT scope_id, root_swarm_id FROM scopes WHERE state NOT IN ('closed', 'cancelled', 'canceled') OR closed_ts IS NULL").fetchall():
            sid = str(row[0] or "").strip()
            rid = str(row[1] or "").strip()
            if sid:
                open_roots.add(_safe_blob_root(sid))
            if rid:
                open_roots.add(_safe_blob_root(rid))
    except sqlite3.Error:
        pass
    try:
        for row in conn.execute("SELECT sha256 FROM artifacts WHERE COALESCE(sha256, '') != ''").fetchall():
            s = str(row[0] or "").strip().lower()
            if _HEX64_RE.match(s):
                ref_shas.add(s)
    except sqlite3.Error:
        pass
    try:
        for row in conn.execute("SELECT attachments_json FROM messages WHERE COALESCE(attachments_json, '') NOT IN ('', '[]')").fetchall():
            try:
                atts = json.loads(str(row[0] or "[]"))
            except Exception:
                continue
            if isinstance(atts, list):
                for item in atts:
                    if isinstance(item, dict):
                        s = str(item.get("sha256") or "").strip().lower()
                        if _HEX64_RE.match(s):
                            ref_shas.add(s)
    except sqlite3.Error:
        pass
    return ref_shas, open_roots


def _rmtree_best_effort(target: Path) -> bool:
    if not target.exists():
        return True
    try:
        shutil.rmtree(target)
        return not target.exists()
    except OSError:
        return False


# ── v9.0 parent-coupled two-tier retention ───────────────────────────────────
# Wave 2.2 splits retention into two clocks so day 14 is never a surprise:
#   * Tier 1 (``TIER1_SCRATCH_HOURS`` after close): scratch directories and already-merged
#     worktree directories go; branch refs always stay.
#   * Tier 2 (``retention_days``): unreferenced intermediate blobs and VACUUM, but a swarm
#     database (and therefore its close capsule) is only removed when the host session store is
#     readable AND its owner/tip sessions are actually gone. When they are gone the same sweep
#     purges the partition completely — the privacy tombstone ("Delete chat" must not leave prompt
#     data on disk). An unreadable host store falls back to the pre-v9 age rule.
TIER1_SCRATCH_HOURS = 24.0
_WORKTREE_MERGED_STATES = ("merged", "landed", "cleaned", "removed", "abandoned")
_GIT_TIMEOUT_S = 20.0


def _state_db_candidates(bus_root: Path) -> list[Path]:
    """Host ``state.db`` locations relative to the bus root and ``HERMES_HOME``."""
    out: list[Path] = []
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        out.append(Path(env_home) / "state.db")
    try:
        root = Path(bus_root).resolve()
        out.extend((root.parent.parent / "state.db", root / "state.db"))
    except OSError:
        pass
    return out


def _host_state_db(bus_root: Path) -> Path | None:
    for cand in _state_db_candidates(bus_root):
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _host_session_presence(state_db: Path | None, sessions: list[str]) -> tuple[bool, set[str]]:
    """Return ``(readable, present)``: which of ``sessions`` still exist in the host store.

    ``readable`` is False when the store is absent or has no recognisable session table, in which
    case the caller must not conclude that a session was deleted.
    """
    wanted = [str(s).strip() for s in (sessions or []) if str(s or "").strip()]
    if not wanted:
        return False, set()
    if state_db is None or not Path(state_db).is_file():
        return False, set()
    host: sqlite3.Connection | None = None
    try:
        host = sqlite3.connect(f"{Path(state_db).resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
        host.execute("PRAGMA busy_timeout=2000")
        tables = {str(r[0]) for r in host.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "sessions" not in tables and "messages" not in tables:
            return False, set()
        marks = ",".join("?" * len(wanted))
        present: set[str] = set()
        readable = False
        if "sessions" in tables:
            readable = True
            for row in host.execute(f"SELECT id FROM sessions WHERE id IN ({marks})", wanted).fetchall():
                present.add(str(row[0]))
        if "messages" in tables:
            readable = True
            for row in host.execute(
                f"SELECT DISTINCT session_id FROM messages WHERE session_id IN ({marks})", wanted
            ).fetchall():
                if row[0]:
                    present.add(str(row[0]))
        return readable, present
    except Exception:
        return False, set()
    finally:
        if host is not None:
            try:
                host.close()
            except Exception:
                pass


def _catalog_pinned(base_db: Path, root_ids: list[str]) -> bool:
    """True when any of ``root_ids`` is pinned in the cross-session catalog (best-effort)."""
    ids = [str(r).strip() for r in (root_ids or []) if str(r or "").strip()]
    if not ids:
        return False
    for path in (Path(base_db), Path(base_db).parent / "session_lineage.db"):
        if not path.is_file():
            continue
        try:
            c = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1.0)
        except Exception:
            continue
        try:
            marks = ",".join("?" * len(ids))
            rows = c.execute(
                f"SELECT pinned FROM swarm_catalog WHERE root_swarm_id IN ({marks})", ids
            ).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            try:
                c.close()
            except Exception:
                pass
        if any(int(r[0] or 0) for r in rows):
            return True
    return False


def _partition_lifecycle(part_db: Path) -> dict[str, Any]:
    """Read a partition's root scopes, member sessions and project root (read-only)."""
    out: dict[str, Any] = {"roots": [], "sessions": [], "project_root": ""}
    ro: sqlite3.Connection | None = None
    try:
        ro = _b.connect(part_db, read_only=True, pooled=False)
        cols = {str(r[1]) for r in ro.execute("PRAGMA table_info(scopes)").fetchall()}
        capsule_col = "close_capsule_json" if "close_capsule_json" in cols else "'' AS close_capsule_json"
        rows = ro.execute(
            f"SELECT scope_id, state, closed_ts, owner_session, loop_spec_json, plan_json, {capsule_col}"
            " FROM scopes WHERE depth=0 AND parent_scope_id IS NULL"
        ).fetchall()
        for r in rows:
            lp = {}
            for raw in (r["loop_spec_json"], r["plan_json"]):
                try:
                    parsed = json.loads(str(raw or "{}"))
                except Exception:
                    parsed = {}
                if isinstance(parsed, dict):
                    lp.update({k: v for k, v in parsed.items() if v not in (None, "")})
            out["roots"].append({
                "scope_id": str(r["scope_id"] or ""),
                "state": str(r["state"] or "").lower(),
                "closed_ts": (float(r["closed_ts"]) if r["closed_ts"] is not None else None),
                "owner_session": str(r["owner_session"] or ""),
                "has_capsule": bool(str(r["close_capsule_json"] or "").strip() not in ("", "{}")),
            })
            if not out["project_root"]:
                out["project_root"] = str(lp.get("project_root") or lp.get("cwd") or "")
    except (sqlite3.Error, OSError):
        return out
    finally:
        if ro is not None:
            try:
                ro.close()
            except Exception:
                pass
    sessions: list[str] = []
    # Every root's owner session is the identity that must still exist in the host store.
    for root in out["roots"]:
        own = str(root.get("owner_session") or "").strip()
        if own and own not in sessions:
            sessions.append(own)
    try:
        ro2 = _b.connect(part_db, read_only=True, pooled=False)
    except (sqlite3.Error, OSError):
        ro2 = None
    if ro2 is not None:
        try:
            for r in ro2.execute("SELECT child_session, tip_session_id FROM roster").fetchall():
                for val in (r["child_session"], r["tip_session_id"]):
                    s = str(val or "").strip()
                    if s and s not in sessions:
                        sessions.append(s)
        except sqlite3.Error:
            pass
        finally:
            try:
                ro2.close()
            except Exception:
                pass
    out["sessions"] = sessions
    return out


def _prune_scratch_dirs(part_dir: Path, cutoff: float) -> int:
    """Tier 1: remove expired scratch entries under a closed partition (``scratch/`` only)."""
    scratch = part_dir / "scratch"
    if not scratch.is_dir() or _is_symlink_or_reparse(scratch):
        return 0
    removed = 0
    try:
        entries = sorted(scratch.iterdir(), reverse=True)
    except OSError:
        return 0
    for entry in entries:
        if _is_symlink_or_reparse(entry):
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            continue
        if entry.is_dir():
            if _rmtree_best_effort(entry):
                removed += 1
        else:
            try:
                entry.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    return removed


def _worktree_is_confined(wt_path: Path, bus_root: Path) -> bool:
    try:
        return Path(wt_path).resolve().is_relative_to((Path(bus_root) / "wt").resolve())
    except OSError:
        return False


def _abs_worktree_path(bus_root: Path, stored: Any) -> Path:
    """Resolve a stored worktree path that may be bus-relative (LIFE2-10) to an absolute one."""
    raw = str(stored or "").strip()
    if not raw:
        return Path("")
    p = Path(raw)
    return p if p.is_absolute() else Path(bus_root) / p


def _branch_merged(repo: str, branch: str, base: str) -> bool:
    """True only when git positively reports ``branch`` merged into ``base``/HEAD."""
    if not (repo and branch):
        return False
    try:
        tests = [["git", "-C", repo, "merge-base", "--is-ancestor", branch, base]] if base else []
        tests.append(["git", "-C", repo, "merge-base", "--is-ancestor", branch, "HEAD"])
    except Exception:
        return False
    for argv in tests:
        try:
            gex = _git_exec_mod()
            if gex is not None:
                proc = gex.run_git(argv[3:], cwd=repo, timeout=_GIT_TIMEOUT_S, text=False, readonly=True)
            else:
                git_env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_SUPER_PREFIX", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES", "GIT_CONFIG", "GIT_EXEC_PATH", "GIT_NAMESPACE"))}
                git_env["GIT_TERMINAL_PROMPT"] = "0"
                cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
                proc = subprocess.run(argv, capture_output=True, timeout=_GIT_TIMEOUT_S, check=False, env=git_env, creationflags=cflags)
        except Exception:
            continue
        if proc.returncode == 0:
            return True
    return False


def _prune_partition_worktrees(
    part_db: Path,
    part_dir: Path,
    bus_root: Path,
    *,
    cutoff: float,
    project_root: str = "",
) -> tuple[int, int]:
    """Tier 1: drop already-merged worktree directories, never their branch refs.

    A worktree row is only removed when the checkout lives under ``<bus_root>/wt/``, the owning
    scope closed before ``cutoff``, and either the row is already recorded as merged/cleaned or git
    positively reports the branch an ancestor of the base/HEAD. Anything ambiguous is kept.
    """
    ro: sqlite3.Connection | None = None
    rows: list[Any] = []
    try:
        ro = _b.connect(part_db, read_only=True, pooled=False)
        rows = ro.execute(
            "SELECT id, scope_id, wt_path, branch_name, base_sha, status FROM worktrees"
        ).fetchall()
    except (sqlite3.Error, OSError):
        rows = []
    finally:
        if ro is not None:
            try:
                ro.close()
            except Exception:
                pass
    if not rows:
        return 0, 0
    removed = 0
    kept = 0
    cleaned_ids: list[int] = []
    scope_of: dict[int, str] = {}
    for r in rows:
        wt_path = str(r["wt_path"] or "").strip()
        if not wt_path:
            continue
        path = _abs_worktree_path(bus_root, wt_path)
        if not _worktree_is_confined(path, bus_root):
            kept += 1
            continue
        if path.exists():
            try:
                if path.stat().st_mtime >= cutoff:
                    kept += 1
                    continue
            except OSError:
                kept += 1
                continue
        status = str(r["status"] or "").strip().lower()
        merged = status in _WORKTREE_MERGED_STATES
        if not merged and path.exists():
            merged = _branch_merged(
                str(project_root or ""), str(r["branch_name"] or ""), str(r["base_sha"] or "")
            )
        if not merged:
            kept += 1
            continue
        if path.exists() and not _rmtree_best_effort(path):
            kept += 1
            continue
        removed += 1
        cleaned_ids.append(int(r["id"] or 0))
        scope_of[int(r["id"] or 0)] = str(r["scope_id"] or "")
    if cleaned_ids:
        # Record the removal so a later fsck does not mistake an intentional tier-1 prune for damage.
        # SILENT-02: route through the shared lifecycle helper so the row write and its event agree.
        mark = getattr(_b, "worktree_mark_cleaned", None)
        rw: sqlite3.Connection | None = None
        done: set[int] = set()
        if callable(mark):
            try:
                rw = sqlite3.connect(str(part_db), timeout=5.0)
                rw.row_factory = sqlite3.Row
                for wid in cleaned_ids:
                    if wid > 0:
                        try:
                            mark(rw, str(scope_of.get(wid) or ""), wt_id=wid, bus_root=str(bus_root))
                            done.add(wid)
                        except Exception:
                            continue
                rw.commit()
            except sqlite3.Error:
                pass
            finally:
                if rw is not None:
                    try:
                        rw.close()
                    except Exception:
                        pass
        leftover = [wid for wid in cleaned_ids if wid > 0 and wid not in done]
        if leftover:
            rw = None
            try:
                rw = sqlite3.connect(str(part_db), timeout=5.0)
                rw.executemany(
                    "UPDATE worktrees SET status='cleaned', cleaned_ts=COALESCE(cleaned_ts, ?) WHERE id=?",
                    [(time.time(), wid) for wid in leftover],
                )
                rw.commit()
            except sqlite3.Error:
                pass
            finally:
                if rw is not None:
                    try:
                        rw.close()
                    except Exception:
                        pass
    return removed, kept


def _referenced_blob_shas(part_db: Path) -> set[str]:
    refs: set[str] = set()
    ro: sqlite3.Connection | None = None
    try:
        ro = _b.connect(part_db, read_only=True, pooled=False)
        refs, _roots = _collect_blob_refs_from_conn(ro)
    except (sqlite3.Error, OSError):
        refs = set()
    finally:
        if ro is not None:
            try:
                ro.close()
            except Exception:
                pass
    return refs


def _prune_partition_blobs(part_db: Path, part_dir: Path, cutoff: float) -> int:
    """Tier 2 (non-destructive half): delete unreferenced intermediate blobs in a kept partition."""
    blobs_root = part_dir / "blobs"
    if not blobs_root.is_dir() or _is_symlink_or_reparse(blobs_root):
        return 0
    refs = _referenced_blob_shas(part_db)
    deleted = 0
    try:
        root_dirs = sorted(blobs_root.iterdir())
    except OSError:
        return 0
    for rdir in root_dirs:
        if not rdir.is_dir() or _is_symlink_or_reparse(rdir):
            continue
        try:
            entries = sorted(rdir.iterdir())
        except OSError:
            continue
        for entry in entries:
            if _is_symlink_or_reparse(entry) or not entry.is_file():
                continue
            if entry.name.startswith(".tmp-"):
                continue
            sha_head = entry.name.split(".", 1)[0].strip().lower()
            if sha_head in refs:
                continue
            try:
                if float(entry.stat().st_mtime) >= cutoff:
                    continue
                entry.unlink(missing_ok=True)
                deleted += 1
            except OSError:
                continue
    return deleted


def _vacuum_db(path: Path) -> bool:
    """Compact a partition database only when no thread holds a live pooled handle to it."""
    p = Path(path)
    if not p.is_file():
        return False
    # Never close live pooled handles on other threads (CRASH-03).
    pool_mod = _b._pool_map if hasattr(_b, "_pool_map") else None
    key_fn = _b._pool_key if hasattr(_b, "_pool_key") else None
    if callable(pool_mod) and callable(key_fn):
        try:
            tkey = key_fn(p)
            active_tx = getattr(_b, "_TX_DEPTH", {})
            if isinstance(active_tx, dict) and active_tx:
                return False
            conns = pool_mod()
            if isinstance(conns, dict) and tkey in conns:
                return False
        except Exception:
            pass
    try:
        sz = p.stat().st_size
        if shutil.disk_usage(p.parent).free < sz * 2:
            return False
    except OSError:
        return False
    c: sqlite3.Connection | None = None
    try:
        c = sqlite3.connect(str(p), timeout=5.0)
        c.execute("PRAGMA busy_timeout=5000")
        freelist = int(c.execute("PRAGMA freelist_count").fetchone()[0] or 0)
        if freelist <= 0:
            return False
        c.execute("VACUUM")
        return True
    except sqlite3.Error:
        return False
    finally:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass


def _partition_is_pinned(base_db: Path, roots: list[dict[str, Any]]) -> bool:
    return _catalog_pinned(base_db, [str(r.get("scope_id") or "") for r in roots])


def _purge_partition(part_dir: Path, part_db: Path, base_db: Path, roots: list[dict[str, Any]], exclude: sqlite3.Connection | None) -> bool:
    """Delete one closed partition (database, CAS blobs, scratch, worktrees) and its catalog rows."""
    try:
        _b._close_pooled_everywhere(part_db, exclude=exclude)
    except Exception:
        pass
    if not _rmtree_best_effort(part_dir):
        return False
    for root in roots:
        rid = str(root.get("scope_id") or "").strip()
        if rid:
            try:
                _b.catalog_delete(rid, base_db_path=base_db)
            except Exception:
                pass
    try:
        _b._lineage_prune_partition(part_dir.name, base_db_path=base_db)
    except Exception:
        pass
    return True


def storage_fsck(
    conn: sqlite3.Connection,
    *,
    root_id: str = "",
    bus_root: str | os.PathLike[str] | None = None,
    repair: bool = False,
    limit: int = 400,
) -> dict[str, Any]:
    """Audit (and optionally repair) artifacts whose CAS blob is gone and worktrees that vanished.

    A missing blob is not an error: the artifact row keeps its name, type, SHA, summary and verdict,
    so ``/artifact``/``/attachment`` answer a metadata tombstone instead of a 500. ``repair=True``
    stamps ``blob_missing`` into the artifact metadata and re-materializes tracked worktree
    directories from ``swarm/<scope>/<lane>`` when git can do so.
    """
    db_path = _conn_db_path(conn) or ""
    base_dir = Path(os.fspath(bus_root)).resolve() if bus_root is not None else _b.swarm_bus_root(db_path or None).resolve()
    room = str(root_id or "").strip()
    scope_filter = " AND s.root_swarm_id=?" if room else ""
    params: tuple[Any, ...] = (room,) if room else ()
    report: dict[str, Any] = {
        "ok": True,
        "swarm_id": room,
        "bus_root": str(base_dir),
        "checked_artifacts": 0,
        "checked_worktrees": 0,
        "missing_blobs": [],
        "missing_worktrees": [],
        "repaired": 0,
        "rematerialized": 0,
        "repaired_worktrees": 0,
        "repair": bool(repair),
    }
    try:
        art_rows = conn.execute(
            "SELECT a.id, a.scope_id, a.step_id, a.name, a.type, a.sha256, a.uri, a.meta_json, a.body,"
            " a.byte_size, a.git_tree_sha, s.owner_session, s.root_swarm_id"
            " FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id"
            f" WHERE 1=1{scope_filter} ORDER BY a.id DESC LIMIT ?",
            (*params, max(1, int(limit or 400))),
        ).fetchall()
    except sqlite3.Error:
        art_rows = []
    for r in art_rows:
        report["checked_artifacts"] += 1
        meta_raw = str(r["meta_json"] or "{}")
        try:
            meta = json.loads(meta_raw) if meta_raw.strip() else {}
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        sha_val = str(r["sha256"] or meta.get("sha256") or "").strip().lower()
        uri_val = str(r["uri"] or meta.get("uri") or "").strip()
        meta_path = str(meta.get("path") or meta.get("file_path") or "").strip()
        if not (sha_val or uri_val or meta_path):
            continue
        owner = str(r["owner_session"] or "").strip()
        found: Path | None = None
        # Try the partitioned vault first, then the legacy/central layout: an artifact written
        # before per-owner partitioning (or by a session outside it) must still resolve.
        for own_hint in ((owner, "") if owner else ("",)):
            if sha_val and _HEX64_RE.match(sha_val):
                found = blob_resolve(str(r["scope_id"]), sha_val, db_path=db_path or None, owner_session=own_hint)
                if found is not None:
                    break
            if uri_val:
                found = blob_path_for_uri(uri_val, db_path=db_path or None, owner_session=own_hint)
                if found is not None:
                    break
        if found is None and meta_path:
            try:
                cand = Path(meta_path)
                if cand.is_file():
                    found = cand
            except OSError:
                found = None
        if found is not None:
            if bool(meta.get("blob_missing")):
                meta.pop("blob_missing", None)
                meta.pop("tombstone_ts", None)
                if repair:
                    try:
                        conn.execute("UPDATE artifacts SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), int(r["id"])))
                    except sqlite3.Error:
                        pass
            continue
        body_text = str(r["body"] or "")
        tombstone = {
            "artifact_id": int(r["id"] or 0),
            "scope_id": str(r["scope_id"] or ""),
            "root_swarm_id": str(r["root_swarm_id"] or ""),
            "step_id": int(r["step_id"] or 0),
            "name": str(r["name"] or ""),
            "type": str(r["type"] or ""),
            "sha256": sha_val,
            "uri": uri_val,
            "git_tree_sha": str(r["git_tree_sha"] or ""),
            "summary": str(meta.get("summary") or meta.get("caption") or "")[:400],
            "verdict": str(meta.get("verdict") or "")[:32],
            "blob_missing": True,
            "body_present": bool(body_text.strip()),
        }
        report["missing_blobs"].append(tombstone)
        if repair and not bool(meta.get("blob_missing")):
            meta["blob_missing"] = True
            meta["tombstone_ts"] = time.time()
            meta["tombstone_sha256"] = sha_val
            try:
                conn.execute(
                    "UPDATE artifacts SET meta_json=? WHERE id=?",
                    (json.dumps(meta, ensure_ascii=False), int(r["id"])),
                )
                report["repaired"] += 1
            except sqlite3.Error:
                pass
    wt_rows: list[Any] = []
    wt_filter = " AND s.root_swarm_id=?" if room else ""
    try:
        wt_rows = conn.execute(
            "SELECT w.id, w.scope_id, w.step_id, w.wt_path, w.branch_name, w.base_sha, w.status,"
            " s.owner_session, s.root_swarm_id FROM worktrees w JOIN scopes s ON w.scope_id=s.scope_id"
            f" WHERE w.status='active' AND s.state!='closed' AND s.closed_ts IS NULL{wt_filter} LIMIT ?",
            (*params, max(1, int(limit or 400))),
        ).fetchall()
    except sqlite3.Error:
        wt_rows = []
    for r in wt_rows:
        report["checked_worktrees"] += 1
        wt_path = str(r["wt_path"] or "").strip()
        if wt_path and Path(wt_path).exists():
            continue
        report["missing_worktrees"].append({
            "worktree_id": int(r["id"] or 0),
            "scope_id": str(r["scope_id"] or ""),
            "step_id": int(r["step_id"] or 0),
            "wt_path": wt_path,
            "branch_name": str(r["branch_name"] or ""),
            "base_sha": str(r["base_sha"] or ""),
            "status": str(r["status"] or ""),
        })
        if repair:
            res = rematerialize_worktree(conn, int(r["id"] or 0), bus_root=base_dir)
            if res.get("rematerialized"):
                report["rematerialized"] += 1
                report["repaired_worktrees"] += 1
    return report


def rematerialize_worktree(
    conn: sqlite3.Connection,
    worktree_id: int,
    *,
    bus_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Re-create a tracked worktree directory from ``swarm/<scope>/<lane>`` (bounded, best-effort).

    Only paths inside ``<bus_root>/wt/`` are eligible, so a stale row can never make the plugin run
    git against a user's arbitrary directory.
    """
    base_dir = Path(os.fspath(bus_root)).resolve() if bus_root is not None else _b.swarm_bus_root(_conn_db_path(conn) or None).resolve()
    try:
        row = conn.execute(
            "SELECT w.id, w.scope_id, w.wt_path, w.branch_name, w.base_sha, s.loop_spec_json, s.plan_json"
            " FROM worktrees w JOIN scopes s ON w.scope_id=s.scope_id WHERE w.id=?",
            (int(worktree_id),),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is None:
        return {"ok": False, "rematerialized": False, "error": "worktree row not found"}
    wt_path = str(row["wt_path"] or "").strip()
    if not wt_path:
        return {"ok": False, "rematerialized": False, "error": "worktree row has no path"}
    path = _abs_worktree_path(base_dir, wt_path)
    if not _worktree_is_confined(path, base_dir):
        return {"ok": False, "rematerialized": False, "error": "worktree path is outside <bus_root>/wt"}
    if path.exists():
        return {"ok": True, "rematerialized": False, "reason": "already_present", "wt_path": str(path)}
    project_root = ""
    for raw in (row["loop_spec_json"], row["plan_json"]):
        try:
            parsed = json.loads(str(raw or "{}"))
        except Exception:
            parsed = {}
        if isinstance(parsed, dict) and not project_root:
            project_root = str(parsed.get("project_root") or parsed.get("cwd") or "")
    if not project_root:
        return {"ok": False, "rematerialized": False, "error": "scope records no project_root"}
    ref = str(row["branch_name"] or "").strip() or str(row["base_sha"] or "").strip()
    if not ref:
        return {"ok": False, "rematerialized": False, "error": "no branch or base sha to restore from"}
    try:
        import contextlib as _cl

        if path.is_symlink() or (hasattr(os, "lstat") and bool(getattr(os.lstat(path.parent), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)) if path.parent.exists() else False):
            return {"ok": False, "rematerialized": False, "error": "worktree path or parent is a symlink/reparse point"}
        path.parent.mkdir(parents=True, exist_ok=True)
        wg = _worktrees_git_mod()
        lock_cm = wg._git_repo_lock(project_root) if (wg is not None and callable(getattr(wg, "_git_repo_lock", None))) else _cl.nullcontext()
        with lock_cm:
            if wg is not None and callable(getattr(wg, "_add_worktree_native", None)):
                proc = wg._add_worktree_native(project_root, str(path), str(path), ref)
            else:
                gex = _git_exec_mod()
                if gex is not None:
                    proc = gex.run_git(["worktree", "add", str(path), ref], cwd=project_root, timeout=_GIT_TIMEOUT_S, text=False)
                else:
                    git_env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_SUPER_PREFIX", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES", "GIT_CONFIG", "GIT_EXEC_PATH", "GIT_NAMESPACE"))}
                    git_env["GIT_TERMINAL_PROMPT"] = "0"
                    cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
                    proc = subprocess.run(
                        ["git", "-c", "core.quotepath=false", *(["-c", "core.longpaths=true"] if os.name == "nt" else []), "-C", project_root, "worktree", "add", str(path), ref],
                        capture_output=True,
                        timeout=_GIT_TIMEOUT_S,
                        check=False,
                        env=git_env,
                        creationflags=cflags,
                    )
            if proc.returncode == 0 and wg is not None:
                if callable(getattr(wg, "_ensure_submodules", None)):
                    with _cl.suppress(Exception):
                        wg._ensure_submodules(str(path))
                if callable(getattr(wg, "_write_wt_sidecar", None)):
                    with _cl.suppress(Exception):
                        wg._write_wt_sidecar(str(path), str(row["scope_id"]), str(row["branch_name"] or "").rsplit("/", 1)[-1] or "lane", str(row["branch_name"] or ""))
    except Exception as exc:
        return {"ok": False, "rematerialized": False, "error": f"git worktree add failed: {exc}"}
    if proc.returncode != 0:
        raw_err = proc.stderr if isinstance(proc.stderr, (bytes, bytearray)) else str(proc.stderr or "").encode("utf-8", errors="replace")
        stderr = raw_err.decode("utf-8", errors="replace").strip()[:240]
        return {"ok": False, "rematerialized": False, "error": stderr or "git worktree add failed"}
    # SILENT-02: a re-materialized checkout is live again, so the row must stop claiming "missing".
    reg = getattr(_b, "worktree_register", None)
    if callable(reg):
        try:
            reg(
                conn,
                str(row["scope_id"]),
                str(path),
                branch_name=str(row["branch_name"] or ""),
                base_sha=str(row["base_sha"] or ""),
                bus_root=str(base_dir),
                status="active",
            )
        except Exception:
            pass
    return {"ok": True, "rematerialized": True, "wt_path": str(path), "ref": ref}


def repair_open_worktrees(
    conn: sqlite3.Connection,
    *,
    bus_root: str | os.PathLike[str] | None = None,
    limit: int = 32,
) -> dict[str, Any]:
    """Re-materialize missing worktrees belonging to *open* scopes (wake-time self-healing)."""
    out: dict[str, Any] = {"ok": True, "checked": 0, "rematerialized": 0, "errors": []}
    try:
        rows = conn.execute(
            "SELECT w.id FROM worktrees w JOIN scopes s ON w.scope_id=s.scope_id"
            " WHERE w.status='active' AND s.state!='closed' AND s.closed_ts IS NULL ORDER BY w.id ASC LIMIT ?",
            (max(1, int(limit or 32)),),
        ).fetchall()
    except sqlite3.Error:
        return out
    base_dir = Path(os.fspath(bus_root)).resolve() if bus_root is not None else _b.swarm_bus_root(_conn_db_path(conn) or None).resolve()
    for r in rows:
        out["checked"] += 1
        try:
            wt_path = conn.execute("SELECT wt_path FROM worktrees WHERE id=?", (int(r["id"]),)).fetchone()
        except sqlite3.Error:
            continue
        if wt_path is not None and str(wt_path[0] or "").strip() and Path(str(wt_path[0])).exists():
            continue
        res = rematerialize_worktree(conn, int(r["id"]), bus_root=base_dir)
        if res.get("rematerialized"):
            out["rematerialized"] += 1
        elif res.get("error"):
            out["errors"].append({"worktree_id": int(r["id"]), "error": str(res["error"])[:200]})
    return out


def retention_pass(
    conn: sqlite3.Connection | None,
    *,
    max_budget_ms: float = 50.0,
    bus_root: str | os.PathLike[str] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Time-bounded, hourly-throttled two-tier GC for closed partitions, blobs and old ledger rows.

    Tier 1 (24 h after close): scratch and already-merged worktree directories.
    Tier 2 (``retention_days``): unreferenced intermediate blobs + VACUUM, and the partition itself
    only when the host session store is readable and every owner/tip session is gone (privacy
    tombstone). A live session — or an unreadable host store — always keeps the database and its
    close capsule. Never deletes open scopes, pinned swarms, referenced blobs, or audit_chain rows.
    """
    days = _b.set_retention_days(_b._RETENTION_DAYS)
    if days <= 0:
        return {"ok": True, "skipped": "disabled"}

    base_dir = Path(os.fspath(bus_root)).resolve() if bus_root is not None else _b.swarm_bus_root(_conn_db_path(conn) if conn is not None else None).resolve()
    throttle_key = os.path.normcase(str(base_dir))
    now_mono = time.monotonic()
    with _RETENTION_LOCK:
        last_ts = _LAST_RETENTION_TS.get(throttle_key)
        if not force and last_ts is not None and (now_mono - last_ts) < float(_RETENTION_INTERVAL_S):
            return {"ok": True, "skipped": "throttled"}
        _LAST_RETENTION_TS[throttle_key] = now_mono
        if len(_LAST_RETENTION_TS) > _LAST_RETENTION_TS_CAP:
            oldest_k = min(_LAST_RETENTION_TS, key=lambda k: _LAST_RETENTION_TS[k])
            if oldest_k != throttle_key:
                _LAST_RETENTION_TS.pop(oldest_k, None)

    deadline = time.monotonic() + max(0.01, float(max_budget_ms or 50.0) / 1000.0)
    now = _b._now()
    cutoff = now - (float(days) * 86400.0)
    tier1_cutoff = now - (TIER1_SCRATCH_HOURS * 3600.0)
    partitions_deleted = 0
    events_pruned = 0
    claims_pruned = 0
    blobs_deleted = 0
    scratch_pruned = 0
    worktrees_pruned = 0
    worktrees_kept = 0
    vacuumed = 0
    kept_alive = 0
    kept_no_host = 0
    pinned_kept = 0
    tombstoned = 0
    host_store = "absent"
    base_db = base_dir / "swarm_bus.db"
    state_db = _host_state_db(base_dir)
    if state_db is not None:
        host_store = "readable"

    # 1. Closed per-owner partitions under <bus_root>/sessions/<owner_key>/
    sessions_dir = base_dir / "sessions"
    if sessions_dir.is_dir() and not _is_symlink_or_reparse(sessions_dir):
        try:
            part_dirs = sorted(sessions_dir.iterdir())
        except OSError:
            part_dirs = []
        for part_dir in part_dirs:
            if time.monotonic() >= deadline:
                break
            if not part_dir.is_dir() or _is_symlink_or_reparse(part_dir):
                continue
            part_db = part_dir / "swarm.db"
            if not part_db.is_file():
                continue
            lifecycle = _partition_lifecycle(part_db)
            roots = lifecycle.get("roots") or []
            if not roots:
                continue
            closed_ts_all = [r.get("closed_ts") for r in roots]
            fully_closed = all(
                r.get("state") == "closed" and r.get("closed_ts") is not None for r in roots
            )
            if not fully_closed:
                # An open root keeps its scratch and worktrees: the swarm may still be running.
                continue
            oldest_close = min(float(t or 0.0) for t in closed_ts_all)
            pinned = _partition_is_pinned(base_db, roots)

            # Tier 1: 24 h after close.
            if oldest_close < tier1_cutoff:
                scratch_pruned += _prune_scratch_dirs(part_dir, tier1_cutoff)
                wt_removed, wt_kept = _prune_partition_worktrees(
                    part_db,
                    part_dir,
                    base_dir,
                    cutoff=tier1_cutoff,
                    project_root=str(lifecycle.get("project_root") or ""),
                )
                worktrees_pruned += wt_removed
                worktrees_kept += wt_kept

            if oldest_close >= cutoff:
                continue  # still inside the retention window: nothing else to do
            if pinned:
                pinned_kept += 1
                continue

            # Tier 2: the database (and its capsule) may only go when the host says the sessions are gone.
            readable, present = _host_session_presence(state_db, lifecycle.get("sessions") or [])
            if readable:
                if present:
                    kept_alive += 1
                    blobs_deleted += _prune_partition_blobs(part_db, part_dir, cutoff)
                    if time.monotonic() < deadline and _vacuum_db(part_db):
                        vacuumed += 1
                    continue
                # Privacy tombstone: every owner/tip session the swarm belonged to is deleted.
                if _purge_partition(part_dir, part_db, base_db, roots, conn):
                    partitions_deleted += 1
                    tombstoned += 1
                continue
            # Host store absent/unreadable: keep the partition (LIFE2-05). A relocated
            # ``HERMES_HOME``, an isolated profile or a copied bus can make ``state.db``
            # unresolvable while the parent chat is still alive; age alone is not evidence that
            # the session is gone, and deleting the capsule would destroy live prompt data. Only
            # the non-destructive blob prune still runs.
            kept_no_host += 1
            blobs_deleted += _prune_partition_blobs(part_db, part_dir, cutoff)
            if time.monotonic() < deadline and _vacuum_db(part_db):
                vacuumed += 1

    # 2. Prune closed-scope events & claim_history older than cutoff in the live/central DB (NEVER touch audit_chain!)
    ref_shas: set[str] = set()
    open_roots: set[str] = set()
    if conn is not None and time.monotonic() < deadline:
        ref_shas, open_roots = _collect_blob_refs_from_conn(conn)
        try:
            closed_old = [
                str(r[0])
                for r in conn.execute(
                    "SELECT scope_id FROM scopes WHERE state IN ('closed', 'cancelled', 'canceled') AND closed_ts IS NOT NULL AND closed_ts < ?",
                    (cutoff,),
                ).fetchall()
            ]
        except sqlite3.Error:
            closed_old = []
        if closed_old and time.monotonic() < deadline:
            # Chunk IN(...) clauses <= 400 IDs to stay well below SQLITE_MAX_VARIABLE_NUMBER (LEAK-03).
            for i in range(0, len(closed_old), 400):
                if time.monotonic() >= deadline:
                    break
                batch = closed_old[i : i + 400]
                def _prune_tx(b: list[str] = batch) -> tuple[int, int]:
                    ph = ",".join("?" * len(b))
                    ev_cur = conn.execute(
                        f"DELETE FROM events WHERE scope_id IN ({ph}) AND ts < ?",
                        (*b, cutoff),
                    )
                    cl_cur = conn.execute(
                        f"DELETE FROM claim_history WHERE scope_id IN ({ph}) AND ts < ?",
                        (*b, cutoff),
                    )
                    return int(ev_cur.rowcount or 0), int(cl_cur.rowcount or 0)

                try:
                    ev_n, cl_n = _b._run_immediate(conn, _prune_tx)
                    events_pruned += ev_n
                    claims_pruned += cl_n
                except sqlite3.Error:
                    break

    # 3. GC unreferenced CAS blobs under <bus_root>/blobs/<root_dir>/ older than cutoff (excluding open scopes)
    blobs_dir = base_dir / "blobs"
    if conn is not None and blobs_dir.is_dir() and not _is_symlink_or_reparse(blobs_dir) and time.monotonic() < deadline:
        try:
            root_dirs = sorted(blobs_dir.iterdir())
        except OSError:
            root_dirs = []
        for rdir in root_dirs:
            if time.monotonic() >= deadline:
                break
            if not rdir.is_dir() or _is_symlink_or_reparse(rdir):
                continue
            if rdir.name in open_roots:
                continue
            try:
                entries = sorted(rdir.iterdir())
            except OSError:
                continue
            for entry in entries:
                if time.monotonic() >= deadline:
                    break
                if _is_symlink_or_reparse(entry) or not entry.is_file():
                    continue
                sha_head = entry.name.split(".", 1)[0].strip().lower()
                if sha_head in ref_shas:
                    continue
                try:
                    st = entry.stat()
                    if float(st.st_mtime) < cutoff:
                        entry.unlink(missing_ok=True)
                        blobs_deleted += 1
                except OSError:
                    continue

    return {
        "ok": True,
        "retention_days": days,
        "tier1_hours": TIER1_SCRATCH_HOURS,
        "partitions_deleted": partitions_deleted,
        "events_pruned": events_pruned,
        "claims_pruned": claims_pruned,
        "blobs_deleted": blobs_deleted,
        "scratch_pruned": scratch_pruned,
        "worktrees_pruned": worktrees_pruned,
        "worktrees_kept": worktrees_kept,
        "vacuumed": vacuumed,
        "kept_alive": kept_alive,
        "kept_no_host_store": kept_no_host,
        "pinned_kept": pinned_kept,
        "tombstoned": tombstoned,
        "host_store": host_store,
    }
