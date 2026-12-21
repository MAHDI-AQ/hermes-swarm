"""Confined CAS blob resolution and read-only ``/artifact`` and ``/attachment`` routes."""

from __future__ import annotations

import base64
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from . import auth as _auth
from .auth import Request, Response


_SENSITIVE_ATT_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".pem", ".key", ".p12", ".pfx")
_SENSITIVE_ATT_NAMES = frozenset(
    {
        ".env",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "config.yaml",
        "audit.log",
        "auth.json",
        "credentials",
        "credentials.json",
    }
)


def _is_disallowed_attachment(p: Path) -> bool:
    """Shared sensitive-file & internal-store blocklist for ``/say`` attachments (SG-03)."""
    raw = str(p)
    pkg_root = (__package__ or "").rpartition(".")[0]
    for cand in ([f"{pkg_root}._guard.secrets"] if pkg_root else []) + ["_guard.secrets"]:
        try:
            import importlib

            sec_mod = importlib.import_module(cand)
            fn = getattr(sec_mod, "is_sensitive_store_path", None)
            if callable(fn) and fn(raw):
                return True
            break
        except Exception:
            continue
    for cand in ([f"{pkg_root}._tools.confinement_roots"] if pkg_root else []) + ["_tools.confinement_roots"]:
        try:
            import importlib

            conf_mod = importlib.import_module(cand)
            fn = getattr(conf_mod, "_is_disallowed_attachment_file", None)
            if callable(fn) and fn(p):
                return True
            break
        except Exception:
            continue
    low_name = p.name.lower()
    low_suf = p.suffix.lower()
    if low_suf in _SENSITIVE_ATT_SUFFIXES:
        return True
    if low_name in _SENSITIVE_ATT_NAMES:
        return True
    if low_name.startswith(".env.") and not low_name.endswith((".example", ".sample", ".template")):
        return True
    if low_name.endswith(("-wal", "-shm", "-journal")) and (".db" in low_name or ".sqlite" in low_name):
        return True
    return False


def _parse_optional_positive_int(raw: Any) -> tuple[int, bool]:
    """Parse an optional positive int query/payload value without raising ``ValueError``."""
    if raw is None or raw == "":
        return 0, True
    if isinstance(raw, bool):
        return 0, False
    if isinstance(raw, int):
        return (raw, True) if raw >= 0 else (0, False)
    text = str(raw).strip()
    if not text:
        return 0, True
    if not text.isdigit():
        return 0, False
    return int(text), True


def _detect_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _blob_vault_roots(
    bus_mod: Any,
    root_id: str,
    scope_ids: list[str],
    *,
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
) -> list[Path]:
    target_db = (db_file or _auth._bus_db()).resolve()
    own = str(owner_session or "").strip()
    if is_legacy is None:
        is_legacy = not (target_db.name == "swarm.db" and target_db.parent.parent.name == "sessions")
    if not is_legacy and own and bus_mod is not None and callable(getattr(bus_mod, "session_dir_for_owner", None)):
        blobs_base = (Path(bus_mod.session_dir_for_owner(own, base_db_path=target_db)) / "blobs").resolve()
    elif not is_legacy and target_db.name == "swarm.db" and target_db.parent.parent.name == "sessions":
        blobs_base = (target_db.parent / "blobs").resolve()
    else:
        blobs_base = (_auth._data_dir() / "blobs").resolve()

    roots: list[Path] = []
    seen: set[Path] = set()
    owner_vault_fn = getattr(bus_mod, "blob_root_for_owner", None) if bus_mod is not None else None
    vault_fn = getattr(bus_mod, "blob_vault_dir", None) if bus_mod is not None else None

    def _add(cand: Path | None) -> None:
        if cand is None:
            return
        try:
            res = cand.resolve()
        except Exception:
            return
        if not res.is_relative_to(blobs_base):
            return
        if res not in seen:
            seen.add(res)
            roots.append(res)

    for sid in [root_id, *scope_ids]:
        if not sid:
            continue
        if not is_legacy and own and callable(owner_vault_fn):
            try:
                _add(Path(owner_vault_fn(own, sid, base_db_path=target_db)))
            except Exception:
                pass
        elif callable(vault_fn):
            try:
                _add(Path(vault_fn(sid, db_path=target_db, owner_session=own if not is_legacy else "")))
            except TypeError:
                try:
                    _add(Path(vault_fn(sid, db_path=target_db)))
                except TypeError:
                    try:
                        _add(Path(vault_fn(sid)))
                    except Exception:
                        pass
                except Exception:
                    pass
            except Exception:
                pass
        safe_sid = re.sub(r"[^A-Za-z0-9_.-]", "_", sid) or "default"
        _add(blobs_base / safe_sid)
        if safe_sid != sid:
            _add(blobs_base / sid)
    return roots


def _resolve_confined_blob(
    bus_mod: Any,
    *,
    root_id: str,
    allowed_scope_ids: list[str],
    sha256: str = "",
    uri: str = "",
    meta_path: str = "",
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
) -> Path | None:
    sha = (sha256 or "").strip().lower()
    if not sha and uri:
        m = _auth._BLOB_URI_RE.match(uri.strip())
        if m:
            sha = m.group(2).lower()
    target_db = db_file or _auth._bus_db()
    own = str(owner_session or "").strip()
    if is_legacy is None:
        try:
            rp_db = target_db.resolve()
            is_legacy = not (rp_db.name == "swarm.db" and rp_db.parent.parent.name == "sessions")
        except Exception:
            is_legacy = True
    eff_own = own if not is_legacy else ""
    roots = _blob_vault_roots(
        bus_mod,
        root_id,
        allowed_scope_ids,
        db_file=target_db,
        owner_session=own,
        is_legacy=is_legacy,
    )
    if not roots:
        return None

    def _is_safe_file(p: Path) -> Path | None:
        try:
            rp = p.resolve()
        except Exception:
            return None
        if not rp.is_file():
            return None
        for rdir in roots:
            try:
                if rp.is_relative_to(rdir):
                    return rp
            except Exception:
                continue
        return None

    if uri and bus_mod is not None and callable(getattr(bus_mod, "blob_path_for_uri", None)):
        try:
            cand_u = bus_mod.blob_path_for_uri(uri, db_path=target_db, owner_session=eff_own)
            if cand_u is not None:
                safe_u = _is_safe_file(Path(cand_u))
                if safe_u is not None:
                    return safe_u
        except TypeError:
            pass
        except Exception:
            pass

    if sha and _auth._SHA256_RE.match(sha):
        res_fn = getattr(bus_mod, "blob_resolve", None) if bus_mod is not None else None
        if callable(res_fn):
            for sid in [root_id, *allowed_scope_ids]:
                if not sid:
                    continue
                try:
                    cand = res_fn(sid, sha, db_path=target_db, owner_session=eff_own)
                except TypeError:
                    try:
                        cand = res_fn(sid, sha, db_path=target_db)
                    except TypeError:
                        try:
                            cand = res_fn(sid, sha)
                        except Exception:
                            cand = None
                    except Exception:
                        cand = None
                except Exception:
                    cand = None
                if cand is not None:
                    safe = _is_safe_file(Path(cand))
                    if safe is not None:
                        return safe
        for rdir in roots:
            if not rdir.is_dir():
                continue
            for sub in (rdir, rdir / sha[:2]):
                if not sub.is_dir():
                    continue
                direct = _is_safe_file(sub / sha)
                if direct is not None:
                    return direct
                try:
                    for item in sub.glob(f"{sha}.*"):
                        safe = _is_safe_file(item)
                        if safe is not None:
                            return safe
                except Exception:
                    continue

    if meta_path:
        safe = _is_safe_file(Path(meta_path))
        if safe is not None:
            return safe
    return None


def _format_attachment_payload(
    raw_bytes: bytes,
    *,
    name: str,
    raw_type: str = "",
    claimed_mime: str = "",
) -> dict[str, Any]:
    """Validate magic bytes / SVG safety / size caps and return JSON payload fields."""
    img_mime = _detect_image_mime(raw_bytes)
    if img_mime:
        if len(raw_bytes) > _auth._ARTIFACT_MAX_IMAGE_BYTES:
            return {"ok": False, "error": "attachment exceeds 10MB image limit"}
        return {
            "ok": True,
            "name": name,
            "mime": img_mime,
            "bytes": len(raw_bytes),
            "kind": "image",
            "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
        }

    ext = os.path.splitext(name.lower())[1] if name else ""
    cm = (claimed_mime or "").strip().lower()
    rt = (raw_type or "").strip().lower()
    is_svg = ext == ".svg" or "svg" in cm or raw_bytes.lstrip()[:256].lower().startswith(b"<svg")

    if not is_svg and (cm.startswith("image/") or (ext in (".png", ".jpg", ".jpeg", ".webp", ".gif") and cm != "text/plain")):
        return {"ok": False, "error": "invalid or unsupported image magic bytes"}

    if b"\x00" in raw_bytes[:8192]:
        return {"ok": False, "error": "unsupported binary attachment"}
    if len(raw_bytes) > _auth._ARTIFACT_MAX_TEXT_BYTES:
        return {"ok": False, "error": "attachment exceeds 2MB text limit"}

    text_val = raw_bytes.decode("utf-8", errors="replace")
    if is_svg:
        # SVG is ALWAYS returned as inert text, never executable SVG/HTML or image data URL.
        return {
            "ok": True,
            "name": name,
            "mime": "text/plain",
            "bytes": len(raw_bytes),
            "kind": "svg",
            "text": text_val,
        }
    if rt in ("diff", "patch") or ext in (".diff", ".patch") or "diff" in cm:
        mime_out = "text/x-diff"
        kind_out = "diff"
    elif ext == ".json" or "json" in cm:
        mime_out = "application/json"
        kind_out = rt or "data"
    elif ext == ".md" or "markdown" in cm:
        mime_out = "text/markdown"
        kind_out = rt or "report"
    else:
        mime_out = "text/plain"
        kind_out = rt or "file"
    return {
        "ok": True,
        "name": name,
        "mime": mime_out,
        "bytes": len(raw_bytes),
        "kind": kind_out,
        "text": text_val,
    }


def _read_confined_blob_response(
    blob_path: Path,
    *,
    name: str,
    raw_type: str = "",
    claimed_mime: str = "",
) -> dict[str, Any]:
    try:
        sz = int(blob_path.stat().st_size)
    except OSError as exc:
        return {"ok": False, "error": f"attachment unreadable: {_auth._redact_error_text(exc)}"}
    if sz > _auth._ARTIFACT_MAX_IMAGE_BYTES:
        return {"ok": False, "error": "attachment exceeds 10MB image limit"}
    try:
        raw_bytes = blob_path.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": f"attachment unreadable: {_auth._redact_error_text(exc)}"}
    return _format_attachment_payload(
        raw_bytes,
        name=name or blob_path.name,
        raw_type=raw_type,
        claimed_mime=claimed_mime,
    )


def _payload_failure(payload: dict[str, Any], response: Any = None) -> dict[str, Any]:
    """Render a legacy ``{ok: false, error}`` payload as a typed error envelope (API-06).

    Never returns HTTP 200 for a failure: an unknown artifact/attachment is a 404, an
    unreadable blob is a 503, an oversized one is a 413, and anything else the formatter
    rejected is bad input (400).
    """
    err = str(payload.get("error") or "attachment unavailable")
    if payload.get("error_code"):
        return _auth._error_payload(
            str(payload["error_code"]),
            err,
            response=response,
            status=payload.get("http_status"),
        )
    low = err.lower()
    if "exceed" in low or "limit" in low:
        code = "too_large"
    elif "unreadable" in low or "unavailable" in low:
        code = "unavailable"
    elif "not found" in low:
        code = "not_found"
    else:
        code = "invalid_request"
    return _auth._error_payload(code, err, response=response)


def _artifact_by_id_for_conn(
    bus: sqlite3.Connection,
    bus_mod: Any,
    *,
    root_id: str,
    art_id: int,
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
    response: Any = None,
) -> dict[str, Any]:
    if art_id <= 0:
        return _auth._error_payload("invalid_request", "artifact id is required", response=response)
    art_cols = _auth._table_columns(bus, "artifacts")
    mime_c = "a.mime_type" if "mime_type" in art_cols else "'' AS mime_type"
    byte_c = "a.byte_size" if "byte_size" in art_cols else "0 AS byte_size"
    sha_c = "a.sha256" if "sha256" in art_cols else "'' AS sha256"
    uri_c = "a.uri" if "uri" in art_cols else "'' AS uri"
    ver_c = "a.version" if "version" in art_cols else "1 AS version"
    row = bus.execute(
        f"SELECT a.id, a.scope_id, a.step_id, a.attempt, a.name, a.type, a.body, "
        f"a.meta_json, a.git_tree_sha, a.producer_session, a.created_ts, "
        f"{mime_c}, {byte_c}, {sha_c}, {uri_c}, {ver_c} "
        f"FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
        f"WHERE a.id=? AND s.root_swarm_id=? LIMIT 1",
        (art_id, root_id),
    ).fetchone()
    if row is None:
        return _auth._error_payload(
            "not_found", f"artifact #{art_id} not found in this room", response=response
        )

    meta = _auth._parse_json_field(row["meta_json"], {})
    if not isinstance(meta, dict):
        meta = {}
    name = str(row["name"] or f"artifact-{art_id}")
    raw_type = str(row["type"] or "file")
    claimed_mime = str(row["mime_type"] or meta.get("mime") or meta.get("mime_type") or "")
    sha_val = str(row["sha256"] or meta.get("sha256") or "")
    uri_val = str(row["uri"] or meta.get("uri") or "")
    meta_path = str(meta.get("path") or meta.get("file_path") or "")

    scope_ids = [
        str(r[0]) for r in bus.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (root_id,)).fetchall()
    ]
    eff_owner = str(owner_session or "").strip()
    if not eff_owner:
        try:
            r_own = bus.execute(
                "SELECT owner_session FROM scopes WHERE root_swarm_id=? AND depth=0 LIMIT 1",
                (root_id,),
            ).fetchone()
            if r_own is not None:
                eff_owner = str(r_own[0] or "").strip()
        except Exception:
            pass
    blob_path = _resolve_confined_blob(
        bus_mod,
        root_id=root_id,
        allowed_scope_ids=scope_ids,
        sha256=sha_val,
        uri=uri_val,
        meta_path=meta_path,
        db_file=db_file,
        owner_session=eff_owner,
        is_legacy=is_legacy,
    )
    if blob_path is not None:
        payload = _read_confined_blob_response(
            blob_path,
            name=name,
            raw_type=raw_type,
            claimed_mime=claimed_mime,
        )
    else:
        body_text = str(row["body"] or "")
        # v9 self-healing: an external cleaner may delete files under blobs/. The artifact row still
        # knows its name, type, SHA, summary and verdict, so answer a metadata tombstone (never an
        # empty 200 and never a 500) instead of pretending the evidence is intact.
        if not body_text.strip():
            summary_text = str(meta.get("summary") or meta.get("caption") or "").strip()[:400]
            verdict_text = str(meta.get("verdict") or "").strip()[:32]
            tomb_text = f"[blob missing] {name} ({raw_type or 'file'})"
            if sha_val:
                tomb_text += f" sha256={sha_val[:12]}"
            if summary_text:
                tomb_text += f"\n{summary_text}"
            payload = {
                "ok": True,
                "name": name,
                "mime": "text/plain",
                "bytes": 0,
                "kind": raw_type or "file",
                "text": tomb_text,
                "blob_missing": True,
                "summary": summary_text,
                "verdict": verdict_text,
                "tombstone": True,
            }
        else:
            payload = _format_attachment_payload(
                body_text.encode("utf-8"),
                name=name,
                raw_type=raw_type,
                claimed_mime=claimed_mime,
            )
            if bool(meta.get("blob_missing")):
                payload["blob_missing"] = True
                payload["tombstone"] = True
    if not payload.get("ok"):
        return _payload_failure(payload, response)
    art_scope_id = str(row["scope_id"])
    annotations: list[dict[str, Any]] = []
    ann_fn = getattr(bus_mod, "artifact_annotations_list", None) if bus_mod is not None else None
    if callable(ann_fn):
        try:
            raw_anns = ann_fn(bus, art_scope_id, int(row["id"]))
            if isinstance(raw_anns, list):
                annotations = [dict(a) for a in raw_anns if isinstance(a, dict)]
        except Exception:
            annotations = []
    else:
        try:
            has_ann_tbl = bus.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifact_annotations' LIMIT 1"
            ).fetchone()
            if has_ann_tbl:
                for an_r in bus.execute(
                    "SELECT id, scope_id, artifact_id, author_session, author_name, severity, anchor_json, body, resolved, created_ts "
                    "FROM artifact_annotations WHERE scope_id=? AND artifact_id=? ORDER BY id ASC",
                    (art_scope_id, int(row["id"])),
                ).fetchall():
                    ad_r = dict(an_r)
                    annotations.append(
                        {
                            "id": int(ad_r["id"]),
                            "scope_id": str(ad_r["scope_id"]),
                            "artifact_id": int(ad_r["artifact_id"]),
                            "author_session": str(ad_r.get("author_session") or ""),
                            "author_name": str(ad_r.get("author_name") or ""),
                            "severity": str(ad_r.get("severity") or "nit"),
                            "anchor": _auth._parse_json_field(ad_r.get("anchor_json"), {}),
                            "body": str(ad_r.get("body") or ""),
                            "resolved": bool(ad_r.get("resolved")),
                            "created_ts": ad_r.get("created_ts"),
                        }
                    )
        except Exception:
            annotations = []
    return {
        **payload,
        "id": int(row["id"]),
        "artifact_id": int(row["id"]),
        "scope_id": art_scope_id,
        "step_id": int(row["step_id"] or 0),
        "attempt": int(row["attempt"] or 1),
        "version": int(row["version"] or 1),
        "type": raw_type,
        "sha256": sha_val,
        "uri": uri_val,
        "git_tree_sha": str(row["git_tree_sha"] or ""),
        "producer_session": str(row["producer_session"] or ""),
        "created_ts": row["created_ts"],
        "meta": meta,
        "annotations": annotations,
        "annotations_count": len(annotations),
        "blob_missing": bool(payload.get("blob_missing")),
    }


def _resolve_workspace_or_proof_by_sha256(
    bus: sqlite3.Connection,
    *,
    root_id: str,
    scope_ids: list[str],
    sha256: str,
) -> tuple[Path | None, str, str, str]:
    """Confined fallback for L5 ``ws-*`` deliverables and ``proof-*`` scratch files (F2 #3)."""
    import hashlib

    target_sha = str(sha256 or "").strip().lower()
    if not target_sha:
        return None, "", "", ""
    roots: list[tuple[Path, str]] = []
    seen_roots: set[Path] = set()
    sc_cols = _auth._table_columns(bus, "scopes")
    if scope_ids:
        marks = ",".join("?" * len(scope_ids))
        sp_sel = "scope_path" if "scope_path" in sc_cols else "'' AS scope_path"
        ls_sel = "loop_spec_json" if "loop_spec_json" in sc_cols else "'{}' AS loop_spec_json"
        for row in bus.execute(
            f"SELECT scope_id, {sp_sel}, {ls_sel} FROM scopes WHERE scope_id IN ({marks})",
            tuple(scope_ids),
        ).fetchall():
            sp = str(row["scope_path"] or "").strip()
            if sp and sp != "/":
                try:
                    rp = Path(sp).expanduser().resolve()
                    if rp.is_dir() and rp not in seen_roots:
                        seen_roots.add(rp)
                        roots.append((rp, "file"))
                except Exception:
                    pass
            ls = _auth._parse_json_field(row["loop_spec_json"], {})
            if isinstance(ls, dict):
                for key in ("project_root", "scratch_dir"):
                    raw_d = str(ls.get(key) or "").strip()
                    if raw_d:
                        try:
                            rp = Path(raw_d).expanduser().resolve()
                            if rp.is_dir() and rp not in seen_roots:
                                seen_roots.add(rp)
                                roots.append((rp, "proof" if key == "scratch_dir" else "file"))
                        except Exception:
                            pass
    try:
        import path_utils as _pu

        st_root = _pu.hermes_swarm_state_root()
        for sid in scope_ids:
            for sub in ("scratch", "proof", "artifacts"):
                cand_d = (st_root / "scopes" / str(sid) / sub).resolve()
                if cand_d.is_dir() and cand_d not in seen_roots:
                    seen_roots.add(cand_d)
                    roots.append((cand_d, "proof"))
    except Exception:
        pass

    skip_dirs = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache"}
    max_scanned = 400
    scanned = 0
    for base_dir, kind_hint in roots:
        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for fn in filenames:
                if scanned >= max_scanned:
                    return None, "", "", ""
                cand = Path(dirpath) / fn
                try:
                    rp = cand.resolve()
                    if not rp.is_file():
                        continue
                    if os.path.commonpath([str(base_dir), str(rp)]) != str(base_dir):
                        continue
                    if _is_disallowed_attachment(rp):
                        continue
                    if rp.stat().st_size > _auth._ARTIFACT_MAX_IMAGE_BYTES:
                        continue
                except Exception:
                    continue
                scanned += 1
                try:
                    h = hashlib.sha256()
                    with open(rp, "rb") as fh:
                        for chunk in iter(lambda: fh.read(65536), b""):
                            h.update(chunk)
                    if h.hexdigest().lower() == target_sha:
                        rel_name = rp.relative_to(base_dir).as_posix()
                        return rp, rel_name, kind_hint, ""
                except Exception:
                    continue
    return None, "", "", ""


def _sha256_belongs_to_room(
    bus: sqlite3.Connection,
    *,
    root_id: str,
    sha256: str,
    req_scope_id: str = "",
) -> tuple[bool, str, str, str]:
    """Verify ``sha256`` belongs to an artifact or message attachment in ``root_id``."""
    sha = sha256.lower()
    art_cols = _auth._table_columns(bus, "artifacts")
    scope_filter = "AND a.scope_id=?" if req_scope_id else ""
    params: tuple[Any, ...] = (root_id, req_scope_id) if req_scope_id else (root_id,)
    if "sha256" in art_cols:
        mime_c = "a.mime_type" if "mime_type" in art_cols else "'' AS mime_type"
        row = bus.execute(
            f"SELECT a.name, a.type, {mime_c} FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
            f"WHERE s.root_swarm_id=? {scope_filter} AND lower(a.sha256)=? LIMIT 1",
            (*params, sha),
        ).fetchone()
        if row is not None:
            return True, str(row["name"] or ""), str(row["type"] or "file"), str(row["mime_type"] or "")
    for row in bus.execute(
        f"SELECT a.name, a.type, a.meta_json FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
        f"WHERE s.root_swarm_id=? {scope_filter} AND a.meta_json LIKE ?",
        (*params, f"%{sha}%"),
    ).fetchall():
        meta = _auth._parse_json_field(row["meta_json"], {})
        if isinstance(meta, dict):
            m_sha = str(meta.get("sha256") or "").strip().lower()
            m_uri = str(meta.get("uri") or "")
            if m_sha == sha or sha in m_uri.lower():
                return True, str(row["name"] or ""), str(row["type"] or "file"), str(meta.get("mime") or meta.get("mime_type") or "")

    msg_cols = _auth._table_columns(bus, "messages")
    if "attachments_json" in msg_cols:
        m_scope_filter = "AND m.scope_id=?" if req_scope_id else ""
        m_params: tuple[Any, ...] = (root_id, req_scope_id, f"%{sha}%") if req_scope_id else (root_id, f"%{sha}%")
        for mrow in bus.execute(
            f"SELECT m.attachments_json FROM messages m JOIN scopes s ON m.scope_id=s.scope_id "
            f"WHERE s.root_swarm_id=? {m_scope_filter} AND m.attachments_json LIKE ?",
            m_params,
        ).fetchall():
            atts = _auth._parse_json_field(mrow["attachments_json"], [])
            if isinstance(atts, list):
                for att in atts:
                    if not isinstance(att, dict):
                        continue
                    asha = str(att.get("sha256") or "").strip().lower()
                    auri = str(att.get("uri") or "").lower()
                    if asha == sha or sha in auri:
                        return True, str(att.get("name") or ""), str(att.get("kind") or "file"), str(att.get("mime") or att.get("mime_type") or "")
    return False, "", "", ""


def artifact(
    id: Any = 0,
    artifact_id: Any = 0,
    viewer: str = "",
    swarm: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read a room-scoped artifact (full DB body or confined CAS blob) for the board UI."""
    if response is not None:
        response.headers["X-Content-Type-Options"] = "nosniff"
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(request, viewer, stored_session, response)
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="artifact_read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited
    ref = (swarm or "").strip()
    bus_path, resolved_owner, is_legacy = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")
    raw_art = artifact_id if artifact_id not in (None, "", 0) else id
    art_id, ok_id = _parse_optional_positive_int(raw_art)
    if not ok_id or art_id <= 0:
        return _auth._error_payload("invalid_request", "valid integer id or artifact_id is required", response=response)

    try:
        bus = _auth._open_ro(bus_path)
    except sqlite3.Error as exc:
        return _auth._error_payload(
            "unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response
        )
    try:
        board = _auth._board_state()
        root_id = board.resolve_room(bus, ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._refused_payload(
                "forbidden", "no swarm room for this viewer", response=response
            )
        try:
            bus_mod = _auth._bus_module()
        except Exception:
            bus_mod = None
        return _artifact_by_id_for_conn(
            bus,
            bus_mod,
            root_id=root_id,
            art_id=art_id,
            db_file=bus_path,
            owner_session=resolved_owner,
            is_legacy=is_legacy,
            response=response,
        )
    finally:
        _auth._close_quietly(bus)


def attachment(
    sha256: str = "",
    artifact_id: Any = 0,
    id: Any = 0,
    scope_id: str = "",
    viewer: str = "",
    swarm: str = "",
    stored_session: str = "",
    request: Request = None,
    response: Response = None,
) -> dict[str, Any]:
    """Read a room-authenticated attachment by ``artifact_id`` or CAS ``sha256``."""
    if response is not None:
        response.headers["X-Content-Type-Options"] = "nosniff"
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(request, viewer, stored_session, response)
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="attachment_read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited
    ref = (swarm or "").strip()
    bus_path, resolved_owner, is_legacy = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return _auth._error_payload("no_room", "no_room")

    raw_art = artifact_id if artifact_id not in (None, "", 0) else id
    art_id, ok_id = _parse_optional_positive_int(raw_art)
    if not ok_id:
        return _auth._error_payload("invalid_request", "artifact_id must be a positive integer", response=response)

    try:
        bus = _auth._open_ro(bus_path)
    except sqlite3.Error as exc:
        return _auth._error_payload(
            "unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response
        )
    try:
        board = _auth._board_state()
        root_id = board.resolve_room(bus, ref, eff_viewer, viewer_aliases=aliases)
        if not root_id:
            return _auth._refused_payload(
                "forbidden", "no swarm room for this viewer", response=response
            )
        try:
            bus_mod = _auth._bus_module()
        except Exception:
            bus_mod = None

        if art_id > 0:
            return _artifact_by_id_for_conn(
                bus,
                bus_mod,
                root_id=root_id,
                art_id=art_id,
                db_file=bus_path,
                owner_session=resolved_owner,
                is_legacy=is_legacy,
                response=response,
            )

        sha = (sha256 or "").strip().lower()
        if not sha or not _auth._SHA256_RE.match(sha):
            return _auth._error_payload(
                "invalid_request", "valid sha256 or artifact_id is required", response=response
            )

        req_scope = (scope_id or "").strip()
        if req_scope.lower() == "all":
            req_scope = ""
        scope_ids = [
            str(r[0]) for r in bus.execute("SELECT scope_id FROM scopes WHERE root_swarm_id=?", (root_id,)).fetchall()
        ]
        if req_scope and req_scope not in scope_ids:
            return _auth._error_payload(
                "scope_not_found",
                f"scope {req_scope!r} does not belong to this room",
                response=response,
            )

        found, att_name, att_kind, claimed_mime = _sha256_belongs_to_room(
            bus, root_id=root_id, sha256=sha, req_scope_id=req_scope
        )
        ws_proof_path: Path | None = None
        if not found:
            ws_proof_path, ws_name, ws_kind, ws_mime = _resolve_workspace_or_proof_by_sha256(
                bus,
                root_id=root_id,
                scope_ids=([req_scope] if req_scope else scope_ids),
                sha256=sha,
            )
            if ws_proof_path is not None:
                found, att_name, att_kind, claimed_mime = True, ws_name, ws_kind, ws_mime
        if not found:
            return _auth._error_payload(
                "not_found", f"attachment {sha[:12]} not found in this room", response=response
            )

        _, eff_owner, _ = _auth._effective_root_owner(bus, board, root_id)
        blob_path = ws_proof_path or _resolve_confined_blob(
            bus_mod,
            root_id=root_id,
            allowed_scope_ids=([req_scope] if req_scope else scope_ids),
            sha256=sha,
            db_file=bus_path,
            owner_session=resolved_owner or eff_owner,
            is_legacy=is_legacy,
        )
        if blob_path is None:
            return _auth._error_payload(
                "not_found", f"attachment blob {sha[:12]} unavailable", response=response
            )
        out = _read_confined_blob_response(
            blob_path,
            name=att_name or blob_path.name,
            raw_type=att_kind,
            claimed_mime=claimed_mime,
        )
        if not out.get("ok"):
            return _payload_failure(out, response)
        return {
            **out,
            "sha256": sha,
            "scope_id": req_scope or root_id,
        }
    finally:
        _auth._close_quietly(bus)


def _resolve_say_attachments(
    conn: sqlite3.Connection,
    bus_mod: Any,
    *,
    root_id: str,
    scope_id: str,
    raw_attachments: Any,
    db_file: Path | None = None,
    owner_session: str = "",
    is_legacy: bool | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(raw_attachments, list) or not raw_attachments:
        return []
    out: list[dict[str, Any]] = []
    store_fn = getattr(bus_mod, "blob_store_file", None)
    target_db = db_file or _auth._bus_db()
    if is_legacy is None:
        try:
            rp_db = target_db.resolve()
            is_legacy = not (rp_db.name == "swarm.db" and rp_db.parent.parent.name == "sessions")
        except Exception:
            is_legacy = True
    eff_own = str(owner_session or "").strip() if not is_legacy else ""
    scope_rows = conn.execute(
        "SELECT scope_id, scope_path FROM scopes WHERE root_swarm_id=?",
        (root_id,),
    ).fetchall()
    allowed_dirs: list[Path] = _blob_vault_roots(
        bus_mod,
        root_id,
        [str(r["scope_id"]) for r in scope_rows],
        db_file=target_db,
        owner_session=owner_session,
        is_legacy=is_legacy,
    )
    for sr in scope_rows:
        sp = str(sr["scope_path"] or "").strip()
        if sp and sp != "/":
            try:
                allowed_dirs.append(Path(sp).resolve())
            except Exception:
                pass
    for rr in conn.execute(
        "SELECT r.worktree_path FROM roster r JOIN scopes s ON r.scope_id=s.scope_id WHERE s.root_swarm_id=?",
        (root_id,),
    ).fetchall():
        wp = str(rr["worktree_path"] or "").strip()
        if wp:
            try:
                allowed_dirs.append(Path(wp).resolve())
            except Exception:
                pass

    for item in raw_attachments[:16]:
        if isinstance(item, str):
            item_dict: dict[str, Any] = {"path": item.strip()}
        elif isinstance(item, dict):
            item_dict = dict(item)
        else:
            continue
        sha = str(item_dict.get("sha256") or "").strip().lower()
        raw_item_art = item_dict.get("artifact_id") if item_dict.get("artifact_id") not in (None, "") else item_dict.get("id")
        art_id, ok_item_id = _parse_optional_positive_int(raw_item_art)
        if not ok_item_id:
            art_id = 0
        uri = str(item_dict.get("uri") or "").strip()
        if sha and _auth._SHA256_RE.match(sha):
            ok, nm, kd, mm = _sha256_belongs_to_room(conn, root_id=root_id, sha256=sha)
            if ok:
                out.append(
                    {
                        "sha256": sha,
                        "name": str(item_dict.get("name") or nm),
                        "kind": str(item_dict.get("kind") or kd),
                        "mime": str(item_dict.get("mime") or mm),
                        "uri": uri or f"swarm-blob://{root_id}/{sha}",
                        "caption": str(item_dict.get("caption") or "")[:160],
                    }
                )
            continue
        if art_id > 0:
            row = conn.execute(
                "SELECT a.id, a.name, a.type FROM artifacts a JOIN scopes s ON a.scope_id=s.scope_id "
                "WHERE a.id=? AND s.root_swarm_id=? LIMIT 1",
                (art_id, root_id),
            ).fetchone()
            if row is not None:
                out.append(
                    {
                        "artifact_id": int(row["id"]),
                        "name": str(item_dict.get("name") or row["name"]),
                        "kind": str(item_dict.get("kind") or row["type"]),
                        "caption": str(item_dict.get("caption") or "")[:160],
                    }
                )
            continue
        raw_p = str(item_dict.get("path") or "").strip()
        if raw_p and callable(store_fn):
            try:
                rp = Path(raw_p).resolve()
            except Exception:
                continue
            if not rp.is_file() or _is_disallowed_attachment(rp) or not any(rp.is_relative_to(ad) for ad in allowed_dirs):
                continue
            try:
                stored = store_fn(
                    rp,
                    root_id,
                    kind=str(item_dict.get("kind") or ""),
                    name=str(item_dict.get("name") or rp.name),
                    caption=str(item_dict.get("caption") or ""),
                    db_path=target_db,
                    owner_session=eff_own,
                )
                if isinstance(stored, dict):
                    out.append(stored)
            except TypeError:
                try:
                    stored = store_fn(
                        rp,
                        root_id,
                        kind=str(item_dict.get("kind") or ""),
                        name=str(item_dict.get("name") or rp.name),
                        caption=str(item_dict.get("caption") or ""),
                        db_path=target_db,
                    )
                    if isinstance(stored, dict):
                        out.append(stored)
                except Exception as exc:
                    _auth.logger.debug("say blob_store_file skipped (%s): %s", rp, exc)
            except Exception as exc:
                _auth.logger.debug("say blob_store_file skipped (%s): %s", rp, exc)
    return out
