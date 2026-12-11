"""Swarm bus submodule: blobs."""
from __future__ import annotations

import hashlib, json, mimetypes, os, re, shutil, sqlite3, stat, tempfile, threading, time, uuid
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

_RETENTION_LOCK = threading.Lock()
_LAST_RETENTION_TS: dict[str, float] = {}
_RETENTION_INTERVAL_S = 3600.0

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,10}$")

def _safe_blob_root(scope_or_root_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", str(scope_or_root_id or "").strip()).replace("..", "_").strip("._-")
    return (clean[:96] or "default")

def _conn_db_path(conn: sqlite3.Connection) -> str | None:
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                fpath = str(filename or "").strip()
                if fpath:
                    return fpath
                return str(Path(tempfile.gettempdir()) / "hermes-swarm-mem-blobs" / "swarm_bus.db")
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
    if existing is not None:
        dest = existing
    else:
        dest = (vault_res / f"{sha256}{safe_ext}").resolve()
        if not dest.is_relative_to(vault_res):
            raise ValueError("invalid CAS target path")
        tmp = vault_res / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb") as fh:
                fh.write(raw_bytes)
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
        for row in conn.execute("SELECT scope_id, root_swarm_id FROM scopes WHERE state != 'closed' OR closed_ts IS NULL").fetchall():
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


def retention_pass(
    conn: sqlite3.Connection | None,
    *,
    max_budget_ms: float = 50.0,
    bus_root: str | os.PathLike[str] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Time-bounded, hourly-throttled GC for expired closed partitions, old closed events/claim_history, and orphan CAS blobs.

    Never deletes open scopes, recent closed scopes, referenced blobs, or audit_chain rows on live/central DBs.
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

    deadline = time.monotonic() + max(0.01, float(max_budget_ms or 50.0) / 1000.0)
    cutoff = _b._now() - (float(days) * 86400.0)
    partitions_deleted = 0
    events_pruned = 0
    claims_pruned = 0
    blobs_deleted = 0
    base_db = base_dir / "swarm_bus.db"

    # 1. Expired closed per-owner partitions under <bus_root>/sessions/<owner_key>/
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
            expired = False
            ro_c: sqlite3.Connection | None = None
            try:
                ro_c = _b.connect(part_db, read_only=True, pooled=False)
                roots = ro_c.execute(
                    "SELECT state, closed_ts, created_ts FROM scopes WHERE depth=0 AND parent_scope_id IS NULL"
                ).fetchall()
                if roots and all(
                    str(r["state"] or "").lower() == "closed"
                    and r["closed_ts"] is not None
                    and float(r["closed_ts"]) < cutoff
                    for r in roots
                ):
                    expired = True
            except (sqlite3.Error, OSError):
                expired = False
            finally:
                if ro_c is not None:
                    try:
                        ro_c.close()
                    except Exception:
                        pass
            if expired:
                _b._close_pooled_everywhere(part_db, exclude=conn)
                if _rmtree_best_effort(part_dir):
                    partitions_deleted += 1
                    try:
                        _b._lineage_prune_partition(part_dir.name, base_db_path=base_db)
                    except Exception:
                        pass

    # 2. Prune closed-scope events & claim_history older than cutoff in the live/central DB (NEVER touch audit_chain!)
    ref_shas: set[str] = set()
    open_roots: set[str] = set()
    if conn is not None and time.monotonic() < deadline:
        ref_shas, open_roots = _collect_blob_refs_from_conn(conn)
        try:
            closed_old = [
                str(r[0])
                for r in conn.execute(
                    "SELECT scope_id FROM scopes WHERE state='closed' AND closed_ts IS NOT NULL AND closed_ts < ?",
                    (cutoff,),
                ).fetchall()
            ]
        except sqlite3.Error:
            closed_old = []
        if closed_old and time.monotonic() < deadline:
            def _prune_tx() -> tuple[int, int]:
                ph = ",".join("?" * len(closed_old))
                ev_cur = conn.execute(
                    f"DELETE FROM events WHERE scope_id IN ({ph}) AND ts < ?",
                    (*closed_old, cutoff),
                )
                cl_cur = conn.execute(
                    f"DELETE FROM claim_history WHERE scope_id IN ({ph}) AND ts < ?",
                    (*closed_old, cutoff),
                )
                return int(ev_cur.rowcount or 0), int(cl_cur.rowcount or 0)

            try:
                ev_n, cl_n = _b._run_immediate(conn, _prune_tx)
                events_pruned += ev_n
                claims_pruned += cl_n
            except sqlite3.Error:
                pass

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
        "partitions_deleted": partitions_deleted,
        "events_pruned": events_pruned,
        "claims_pruned": claims_pruned,
        "blobs_deleted": blobs_deleted,
    }
