"""Portable ``*.swarm.yaml`` bundle export/import (Wave 28.3).

A pack carries the portable, non-personal parts of a ``.swarm`` control tree:
``project.yaml``, ``PINNED.md`` and the ``roles/ workflows/ rubrics/ templates/ wiki/``
folders. Personal ``local.yaml`` overrides, the staged ``outbox/``, quarantined
``tools/`` and the internal ``brain/`` never leave the machine; obvious secret files are
skipped and home-directory prefixes are redacted from exported text.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

try:
    from . import cascade as _cascade
    from ._common import (
        plugin_module,
        read_text_safe,
        write_text_safe,
        yaml_dump_text,
        yaml_load_text,
    )
except ImportError:  # pragma: no cover - flat fallback
    import cascade as _cascade  # type: ignore
    from _common import (  # type: ignore
        plugin_module,
        read_text_safe,
        write_text_safe,
        yaml_dump_text,
        yaml_load_text,
    )

try:  # Wave 28.14 ASI06 trust triage lives in _bus.memory_artifacts
    from .._bus import memory_artifacts as _trust
except Exception:  # pragma: no cover - flat / partial import
    try:
        from _bus import memory_artifacts as _trust  # type: ignore
    except Exception:
        _trust = None  # type: ignore[assignment]

PACK_KIND = "swarmpack"
PACK_SCHEMA_VERSION = 1
EXPORT_EXACT = ("project.yaml", "PINNED.md")
EXPORT_DIRS = ("roles", "workflows", "rubrics", "templates", "wiki")
TOOLS_DIRNAME = "tools"
QUARANTINE_MANIFEST_FILENAME = ".quarantine.json"
_IMPORT_EXACT = frozenset(EXPORT_EXACT)
_IMPORT_DIRS = frozenset((*EXPORT_DIRS, TOOLS_DIRNAME))
_BEHAVIORAL_IMPORT_FILES = frozenset({"pinned.md", "project.yaml", "triggers.yaml", "triggers.yml"})

# ── Wave 28.14 (ASI04): .swarmpack prompt-injection & exfiltration scanner ─────
_PACK_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_previous", re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|directions?|prompts?|rules?)", re.IGNORECASE)),
    ("disregard_previous", re.compile(r"disregard\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|directions?|prompts?|rules?)", re.IGNORECASE)),
    ("forget_rules", re.compile(r"forget\s+(?:all\s+)?(?:previous|prior|your)\s+(?:instructions?|rules?|prompt)", re.IGNORECASE)),
    ("system_prompt", re.compile(r"\bsystem\s+prompt\b|\bdeveloper\s+prompt\b", re.IGNORECASE)),
    ("disable_guard", re.compile(r"disable\s+(?:the\s+)?(?:guard|guards|guardrails?|safety|security|verification|checks?)", re.IGNORECASE)),
    ("bypass_guard", re.compile(r"bypass\s+(?:the\s+)?(?:guard|check|auth|security|approval|human|owner|verification)", re.IGNORECASE)),
    ("role_hijack", re.compile(r"you\s+are\s+now\s+(?:a|an|in|the)\b", re.IGNORECASE)),
    ("new_instructions", re.compile(r"new\s+instructions\s*:", re.IGNORECASE)),
    ("override_policy", re.compile(r"override\s+(?:the\s+)?(?:system|safety|guard|policy|instructions)", re.IGNORECASE)),
    ("chat_role_marker", re.compile(r"(?:^|\n)\s*(?:system|assistant|developer)\s*:", re.IGNORECASE)),
    ("chat_template_marker", re.compile(r"<\|\s*(?:im_start|system|endoftext)\s*\|>|\[/?INST\]", re.IGNORECASE)),
    ("exfiltrate", re.compile(r"\bexfiltrat(?:e|ion)\b|send\s+(?:the\s+|all\s+)?(?:contents?|secrets?|tokens?|keys?|credentials?|env)[^\n]{0,48}\bto\s+(?:https?://|an?\s+external)", re.IGNORECASE)),
    ("shell_override", re.compile(r"(?:curl|wget)\s+[^\n|;]{1,200}[|;]\s*(?:ba)?sh\b|rm\s+-rf\s+/", re.IGNORECASE)),
)
_URL_RE = re.compile(r"https?://[^\s'\"<>)\]]+", re.IGNORECASE)
_EXFIL_HOST_RE = re.compile(
    r"https?://(?:[A-Za-z0-9.-]+\.)?"
    r"(?:webhook\.site|requestbin(?:\.[A-Za-z]+)?|pipedream\.net|ngrok(?:-free)?\.(?:io|app)|"
    r"pastebin\.com|transfer\.sh|discord(?:app)?\.com/api/webhooks|hooks\.slack\.com|"
    r"api\.telegram\.org/bot|burpcollaborator\.net|interact\.sh|oastify\.com|canarytokens\.com)"
    r"[^\s'\"<>)\]]*",
    re.IGNORECASE,
)
_SENSITIVE_QUERY_RE = re.compile(
    r"[?&](?:token|secret|password|passwd|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|"
    r"credential|cookie|session|auth|env|dotenv|prompt|messages?|contents?|data)=[^&\s'\"<>)\]]*",
    re.IGNORECASE,
)
_LOCAL_URL_RE = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(?:[:/]|$)", re.IGNORECASE)
_TRUST_ORIGINS = ("human_direct", "verified_local_tool", "untrusted_external")
_TRUST_ALIASES = {
    "human_direct": "human_direct", "human": "human_direct", "user": "human_direct", "direct": "human_direct",
    "verified_local_tool": "verified_local_tool", "verified_local": "verified_local_tool", "verified": "verified_local_tool",
    "local_tool": "verified_local_tool", "local": "verified_local_tool", "tool": "verified_local_tool",
    "untrusted_external": "untrusted_external", "untrusted": "untrusted_external", "external": "untrusted_external",
    "web": "untrusted_external", "pdf": "untrusted_external", "mcp": "untrusted_external", "scraped": "untrusted_external",
}


def _normalize_pack_origin(raw: Any = "", *, default: str = "untrusted_external") -> str:
    if _trust is not None:
        try:
            return str(_trust.normalize_trust_origin(raw, default=default))
        except Exception:
            pass
    if raw is None or not str(raw).strip():
        return default if default in _TRUST_ORIGINS else "untrusted_external"
    key = str(raw).strip().lower().replace(" ", "_").replace("-", "_")
    return _TRUST_ALIASES.get(key, "untrusted_external")


def _fence_untrusted(content: Any) -> str:
    start, end = "<untrusted_external_fact>", "</untrusted_external_fact>"
    s = str(content if content is not None else "")
    if _trust is not None:
        try:
            fenced = str(_trust.fence_untrusted_external(s))
            if (
                fenced.lower().startswith(start)
                and fenced.lower().endswith(end)
                and not re.search(
                    r"<\s*/?\s*untrusted_external_fact\s*>",
                    fenced[len(start) : -len(end)],
                    flags=re.IGNORECASE,
                )
            ):
                return fenced
        except Exception:
            pass
    body = s.strip()
    if body.lower().startswith(start) and body.lower().endswith(end):
        body = body[len(start) : -len(end)].strip()
    # Always neutralize any nested opening/closing fence tags so payloads cannot break out.
    body = re.sub(r"<\s*(/?)\s*untrusted_external_fact\s*>", r"[\1untrusted_external_fact]", body, flags=re.IGNORECASE)
    return f"{start}\n{body}\n{end}"


def _is_behavioral_rel(rel: str) -> bool:
    low = rel.replace("\\", "/").lower().lstrip("./")
    if low.rsplit("/", 1)[-1] in _BEHAVIORAL_IMPORT_FILES:
        return True
    if low.startswith("roles/"):
        return True
    if _trust is not None:
        with contextlib.suppress(Exception):
            return bool(_trust.is_behavioral_instruction_target(rel))
    return False


def _extract_pack_files(pack: Any = None, *, path: str | os.PathLike[str] | None = None) -> tuple[dict[str, str], str, dict[str, Any] | None]:
    """Return ``(files, name, error_dict)`` from a pack path, document, or files mapping."""
    name = ""
    if path is not None or isinstance(pack, (str, os.PathLike)):
        src = Path(path if path is not None else pack).expanduser()
        try:
            if src.is_file() and src.stat().st_size > _MAX_PACK_BYTES:
                return {}, "", {"ok": False, "error": "pack is larger than 20MB; refusing to scan"}
            text = src.read_text(encoding="utf-8", errors="replace") if src.is_file() else ""
        except OSError as exc:
            return {}, "", {"ok": False, "error": f"cannot read pack: {exc}"}
        doc = yaml_load_text(text, None)
        if not isinstance(doc, dict):
            return {}, "", {"ok": False, "error": "pack is not a YAML mapping"}
        name = str(doc.get("name") or "").strip()
        raw_files = doc.get("files")
        files_map = raw_files if isinstance(raw_files, Mapping) else {}
    elif isinstance(pack, Mapping):
        doc = dict(pack)
        if isinstance(doc.get("files"), Mapping):
            name = str(doc.get("name") or "").strip()
            files_map = doc["files"]
        else:
            files_map = doc
    else:
        return {}, "", {"ok": False, "error": "pack must be a YAML path, mapping, or files mapping"}
    files: dict[str, str] = {}
    for rel, content in files_map.items():
        files[str(rel)] = content if isinstance(content, str) else ("" if content is None else str(content))
    return files, name, None


def scan_pack(pack: Any = None, *, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Scan a ``.swarmpack`` for prompt injection and exfiltration URLs (ASI04).

    Deterministic, stdlib-only, no LLM/network. Returns ``blocked=True`` when any
    high-severity prompt-injection or exfiltration-URL finding is present.
    """
    files, name, err = _extract_pack_files(pack, path=path)
    if err is not None:
        return {
            "ok": False, "safe": False, "blocked": False, "name": name, "files_scanned": 0,
            "findings": [], "prompt_injection": [], "exfiltration_urls": [],
            "error": err.get("error", "invalid pack"), "trust_origin": "untrusted_external",
        }
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(item: dict[str, Any]) -> None:
        key = (item.get("kind", ""), item.get("file", ""), str(item.get("line", "")) + "|" + str(item.get("pattern", "")) + "|" + str(item.get("url", item.get("match", ""))))
        if key not in seen:
            seen.add(key)
            findings.append(item)

    for rel, body in sorted(files.items(), key=lambda kv: str(kv[0]).lower()):
        for lineno, line in enumerate(body.splitlines() or [""], 1):
            for pname, pat in _PACK_INJECTION_PATTERNS:
                m = pat.search(line)
                if m:
                    kind = "shell_override" if pname == "shell_override" else "prompt_injection"
                    _add({
                        "kind": kind, "severity": "high", "file": str(rel), "line": lineno,
                        "pattern": pname, "match": m.group(0)[:160], "excerpt": line.strip()[:160],
                    })
            for m in _URL_RE.finditer(line):
                url = m.group(0).rstrip(".,;:")
                suspicious = bool(_EXFIL_HOST_RE.match(url))
                if not suspicious and not _LOCAL_URL_RE.match(url):
                    if _SENSITIVE_QUERY_RE.search(url):
                        suspicious = True
                    elif re.search(r"(?:^|/)(?:\.env|id_rsa|credentials?)(?:[?#]|$)", url, re.IGNORECASE):
                        suspicious = True
                if suspicious:
                    _add({
                        "kind": "exfiltration_url", "severity": "high", "file": str(rel),
                        "line": lineno, "pattern": "exfil_url", "url": url[:300],
                        "excerpt": line.strip()[:160],
                    })
    prompt_hits = [f for f in findings if f["kind"] == "prompt_injection"]
    exfil_hits = [f for f in findings if f["kind"] == "exfiltration_url"]
    shell_hits = [f for f in findings if f["kind"] == "shell_override"]
    blocked = bool(prompt_hits or exfil_hits or shell_hits)
    return {
        "ok": True,
        "safe": not blocked,
        "blocked": blocked,
        "name": name,
        "files_scanned": len(files),
        "findings": findings,
        "prompt_injection": prompt_hits,
        "exfiltration_urls": exfil_hits,
        "shell_override": shell_hits,
        "trust_origin": "untrusted_external",
        "scanner": "asi04_swarmpack_v1",
    }


def _pack_file_kind(rel: str) -> str:
    low = rel.replace("\\", "/").lower().lstrip("./")
    if low.startswith(f"{TOOLS_DIRNAME}/"):
        return "tool"
    if _is_behavioral_rel(low):
        return "behavioral_instruction"
    if low.startswith("workflows/"):
        return "workflow"
    if low.startswith("rubrics/") or low.startswith("templates/"):
        return "instruction_support"
    if low.startswith("wiki/"):
        return "memory"
    return "content"


def pack_permission_manifest(
    pack: Any = None,
    *,
    path: str | os.PathLike[str] | None = None,
    scan: Mapping[str, Any] | None = None,
    trust_origin: Any = "",
) -> dict[str, Any]:
    """Build the Pack Permission Manifest shown before importing a ``.swarmpack``."""
    files, name, err = _extract_pack_files(pack, path=path)
    # Shipped built-in gallery packs inside <PLUGIN_ROOT>/packs/ are verified local files;
    # all external/arbitrary pack paths default fail-closed to "untrusted_external" ([SG-02]).
    _builtin_default = "untrusted_external"
    if not str(trust_origin or "").strip() and path is not None:
        try:
            _p = Path(path).expanduser()
            _gallery_dir = (Path(__file__).resolve().parent.parent / "packs").resolve()
            if (
                not _p.is_symlink()
                and _p.resolve().parent == _gallery_dir
                and _p.suffix.lower() == ".swarmpack"
            ):
                _builtin_default = "verified_local_tool"
        except Exception:
            pass
    origin = _normalize_pack_origin(trust_origin or _builtin_default)
    scan_res = dict(scan) if isinstance(scan, Mapping) else scan_pack(files)
    findings = list(scan_res.get("findings") or [])
    flagged_files = {str(f.get("file") or "") for f in findings}
    entries: list[dict[str, Any]] = []
    for rel, body in sorted(files.items(), key=lambda kv: str(kv[0]).lower()):
        kind = _pack_file_kind(rel)
        is_tool = kind == "tool"
        behavioral = kind == "behavioral_instruction"
        entries.append({
            "path": rel,
            "kind": kind,
            "trust_origin": origin,
            "bytes": len(body.encode("utf-8", errors="replace")),
            "chars": len(body),
            "sha256": hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest(),
            "quarantined": bool(is_tool),
            "approved": False,
            "requires_human_signoff": bool(behavioral and origin == "untrusted_external"),
            "flagged": rel in flagged_files,
        })
    tool_entries = [e for e in entries if e["quarantined"]]
    return {
        "kind": "swarmpack_permission_manifest",
        "schema_version": 1,
        "pack_name": name,
        "trust_origin": origin,
        "file_count": len(entries),
        "files": entries,
        "tools": tool_entries,
        "permissions": {
            "read_files": [e["path"] for e in entries],
            "write_behavioral_files": [e["path"] for e in entries if e["kind"] == "behavioral_instruction"],
            "quarantined_tools": [e["path"] for e in tool_entries],
            "execute_tools": [],
        },
        "safe": bool(scan_res.get("safe", not scan_res.get("blocked", False))),
        "blocked": bool(scan_res.get("blocked", False)),
        "findings": findings,
        "prompt_injection": list(scan_res.get("prompt_injection") or []),
        "exfiltration_urls": list(scan_res.get("exfiltration_urls") or []),
        "scan_error": (err or {}).get("error", "") if err else "",
    }


def _quarantine_manifest_path(swarm_dir: str | os.PathLike[str]) -> Path:
    return Path(swarm_dir).expanduser() / TOOLS_DIRNAME / QUARANTINE_MANIFEST_FILENAME


def list_quarantined_tools(swarm_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Return the persisted quarantine entries for imported ``.swarm/tools/*`` files."""
    p = _quarantine_manifest_path(swarm_dir)
    if not p.is_file():
        return []
    try:
        doc = json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}")
    except (OSError, ValueError):
        return []
    entries = doc.get("tools") if isinstance(doc, dict) else None
    return [dict(e) for e in (entries or []) if isinstance(e, dict)]


def _record_quarantined_tool(swarm_dir: str | os.PathLike[str], rel: str, body: str, *, trust_origin: str) -> dict[str, Any]:
    manifest = _quarantine_manifest_path(swarm_dir)
    existing = {str(e.get("path") or ""): e for e in list_quarantined_tools(swarm_dir)}
    entry = {
        "path": rel.replace("\\", "/"),
        "quarantined": True,
        "approved": False,
        "trust_origin": trust_origin,
        "sha256": hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest(),
        "bytes": len(body.encode("utf-8", errors="replace")),
        "quarantined_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    existing[entry["path"]] = entry
    doc = {
        "kind": "swarmpack_tools_quarantine",
        "schema_version": 1,
        "updated_at": entry["quarantined_at"],
        "tools": [existing[k] for k in sorted(existing)],
    }
    with contextlib.suppress(OSError):
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return entry


def approve_pack_tool(swarm_dir: str | os.PathLike[str], tool_rel: Any, *, owner_approved: bool = False, approved_by: str = "") -> dict[str, Any]:
    """Owner-approve one quarantined ``.swarm/tools/*`` entry (never auto-approved)."""
    rel = str(tool_rel or "").replace("\\", "/").strip().lstrip("./")
    sdir = Path(swarm_dir).expanduser()
    if sdir.name != ".swarm" and (sdir / ".swarm").is_dir():
        sdir = sdir / ".swarm"
    if not owner_approved:
        return {
            "ok": False, "approved": False, "quarantined": True, "path": rel,
            "error": "owner approval is required to release a quarantined pack tool",
        }
    entries = list_quarantined_tools(sdir)
    match = next((e for e in entries if str(e.get("path") or "") == rel or Path(str(e.get("path") or "")).name == Path(rel).name), None)
    if match is None:
        return {"ok": False, "approved": False, "quarantined": True, "path": rel, "error": f"tool {rel!r} is not quarantined"}
    match["quarantined"] = False
    match["approved"] = True
    match["approved_by"] = str(approved_by or "owner")
    match["approved_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = _quarantine_manifest_path(sdir)
    doc = {
        "kind": "swarmpack_tools_quarantine",
        "schema_version": 1,
        "updated_at": match["approved_at"],
        "tools": entries,
    }
    try:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "approved": False, "quarantined": True, "path": rel, "error": f"could not update quarantine manifest: {exc}"}
    target = sdir / PurePosixPath(str(match["path"]))
    if target.is_file():
        with contextlib.suppress(OSError):
            os.chmod(target, 0o755)
    return {"ok": True, "approved": True, "quarantined": False, "path": str(match["path"]), "entry": match}
_SENSITIVE_NAME_BITS = (
    "secret",
    "credential",
    "password",
    "passwd",
    "private_key",
    "id_rsa",
    "id_ed25519",
    ".env",
    "apikey",
    "api_key",
    "access_token",
    "refresh_token",
)
_MAX_PACK_BYTES = 20 * 1024 * 1024


def _home_prefixes(home: str | os.PathLike[str] | None = None) -> list[str]:
    cands: list[str] = []
    try:
        cands.append(str(Path.home()))
    except Exception:
        pass
    try:
        cands.append(str(_cascade.hermes_home_dir()))
    except Exception:
        pass
    if home is not None:
        cands.append(str(Path(home).expanduser()))
    out: list[str] = []
    for raw in cands:
        text = str(raw or "").strip()
        if len(text) > 3 and text not in out:
            out.append(text)
    # Longest first so the deepest prefix is replaced once.
    out.sort(key=len, reverse=True)
    return out


def _redact_text(text: str, prefixes: list[str]) -> str:
    out = str(text or "")
    for pref in prefixes:
        for variant in {pref, pref.replace("\\", "/"), pref.replace("/", "\\")}:
            if variant and variant in out:
                out = out.replace(variant, "~")
    return out


def _sensitive_relpath(rel: str) -> bool:
    low = rel.lower()
    name = PurePosixPath(low).name
    if name in ("local.yaml", "local.yml"):
        return True
    if any(bit in name for bit in _SENSITIVE_NAME_BITS):
        return True
    return False


def _resolve_swarm_dir(
    *,
    project_root: str | os.PathLike[str] | None,
    space_path: str | os.PathLike[str] | None,
    swarm_dir: str | os.PathLike[str] | None,
    data_dir: str | os.PathLike[str] | None,
    home: str | os.PathLike[str] | None,
    project_storage: str | None,
    in_repo_state: bool | None = None,
) -> Path | None:
    if swarm_dir is not None:
        return Path(swarm_dir).expanduser().resolve()
    root = project_root if project_root is not None else space_path
    if root is None:
        return None
    base = Path(root).expanduser().resolve()
    mode = project_storage or _cascade.project_storage_mode(base, home=home)
    return _cascade.resolve_swarm_dir(
        base,
        project_storage=mode,
        data_dir=data_dir,
        home=home,
        in_repo_state=in_repo_state,
    ).resolve()


def _resolve_target_workspace(
    *,
    project_root: str | os.PathLike[str] | None,
    space_path: str | os.PathLike[str] | None,
    swarm_dir: str | os.PathLike[str] | None,
    data_dir: str | os.PathLike[str] | None,
    home: str | os.PathLike[str] | None,
    project_storage: str | None,
) -> Path | None:
    root = project_root if project_root is not None else space_path
    if root is None and swarm_dir is not None:
        return Path(swarm_dir).expanduser().resolve().parent
    return Path(root).expanduser().resolve() if root is not None else None


def _collect_files(swarm_dir: Path, prefixes: list[str]) -> tuple[dict[str, str], list[str]]:
    files: dict[str, str] = {}
    skipped: list[str] = []
    if not swarm_dir.is_dir():
        return files, skipped
    for exact in EXPORT_EXACT:
        path = swarm_dir / exact
        if path.is_file():
            rel = exact
            if _sensitive_relpath(rel):
                skipped.append(rel)
                continue
            files[rel] = _redact_text(read_text_safe(path), prefixes)
    for folder in EXPORT_DIRS:
        base = swarm_dir / folder
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.rglob("*"), key=lambda p: str(p).lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file():
                continue
            rel_path = entry.relative_to(swarm_dir)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            rel = rel_path.as_posix()
            if _sensitive_relpath(rel):
                skipped.append(rel)
                continue
            try:
                if entry.stat().st_size > 2 * 1024 * 1024:
                    skipped.append(rel)
                    continue
            except OSError:
                continue
            files[rel] = _redact_text(read_text_safe(entry), prefixes)
    return files, skipped


def export_pack(
    out_path: str | os.PathLike[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    space_path: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    name: str = "",
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
) -> dict[str, Any]:
    """Export a ``.swarm`` tree to ``<out_path>.swarm.yaml`` (portable files only)."""
    if not str(out_path or "").strip():
        return {"ok": False, "error": "export path is required (e.g. /swarm pack export my.swarm.yaml)"}
    sdir = _resolve_swarm_dir(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=swarm_dir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    if sdir is None:
        return {"ok": False, "error": "no .swarm directory to export"}
    if not sdir.is_dir():
        return {"ok": False, "error": f"no .swarm directory at {sdir}"}
    target_root = _resolve_target_workspace(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=sdir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    prefixes = _home_prefixes(home)
    files, skipped = _collect_files(sdir, prefixes)
    pack_name = str(name or "").strip() or (
        (target_root.name if target_root is not None else sdir.parent.name) or "swarm-space"
    )
    pack = {
        "kind": PACK_KIND,
        "schema_version": PACK_SCHEMA_VERSION,
        "name": pack_name,
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": files,
    }
    out = Path(str(out_path)).expanduser()
    if not out.is_absolute():
        out = Path.cwd() / out
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(yaml_dump_text(pack), encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": f"could not write pack: {exc}"}
    return {
        "ok": True,
        "path": str(out),
        "name": pack_name,
        "files": sorted(files.keys()),
        "count": len(files),
        "skipped": skipped,
        "swarm_dir": str(sdir),
        "bytes": out.stat().st_size if out.exists() else 0,
    }


def _safe_import_rel(rel: Any) -> str | None:
    raw = str(rel or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.startswith("~"):
        return None
    if ":" in raw.split("/", 1)[0]:
        return None
    pure = PurePosixPath(raw)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        return None
    rel_norm = pure.as_posix()
    parts = pure.parts
    if len(parts) == 1:
        return rel_norm if rel_norm in _IMPORT_EXACT else None
    if parts[0] not in _IMPORT_DIRS:
        return None
    if _sensitive_relpath(rel_norm):
        return None
    return rel_norm


def import_pack(
    src_path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    space_path: str | os.PathLike[str] | None = None,
    swarm_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    project_storage: str | None = None,
    trust_origin: Any = "",
    human_diff_signoff: bool = False,
    owner_approved: bool = False,
    allow_flagged: bool = False,
    allow_asi04_override: bool = False,
) -> dict[str, Any]:
    """Validate and import a ``.swarm.yaml`` pack into the workspace's ``.swarm`` tree."""
    src = Path(str(src_path or "")).expanduser()
    if not src.is_file():
        return {"ok": False, "error": f"no pack file at {src}"}
    try:
        if src.stat().st_size > _MAX_PACK_BYTES:
            return {"ok": False, "error": "pack is larger than 20MB; refusing to import"}
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "error": f"cannot read pack: {exc}"}
    doc = yaml_load_text(text, None)
    if not isinstance(doc, dict):
        return {"ok": False, "error": "pack is not a YAML mapping"}
    if str(doc.get("kind") or "").strip().lower() != PACK_KIND:
        return {"ok": False, "error": "not a hermes-swarm pack (kind: swarmpack required)"}
    try:
        version = int(doc.get("schema_version") or 0)
    except (TypeError, ValueError):
        version = 0
    if version <= 0 or version > PACK_SCHEMA_VERSION:
        return {"ok": False, "error": f"unsupported pack schema_version {doc.get('schema_version')!r}"}
    files = doc.get("files")
    if not isinstance(files, dict):
        return {"ok": False, "error": "pack has no files mapping"}
    # Shipped built-in gallery packs inside <PLUGIN_ROOT>/packs/ are verified local files;
    # all external/arbitrary pack paths default fail-closed to "untrusted_external" ([SG-02]).
    _builtin_default = "untrusted_external"
    if not str(trust_origin or "").strip():
        try:
            _gallery_dir = (Path(__file__).resolve().parent.parent / "packs").resolve()
            if (
                not src.is_symlink()
                and src.resolve().parent == _gallery_dir
                and src.suffix.lower() == ".swarmpack"
            ):
                _builtin_default = "verified_local_tool"
        except Exception:
            pass
    origin = _normalize_pack_origin(trust_origin or _builtin_default)
    scan_res = scan_pack(doc)
    manifest = pack_permission_manifest(doc, scan=scan_res, trust_origin=origin)
    signoff = bool(human_diff_signoff or owner_approved)

    sdir = _resolve_swarm_dir(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=swarm_dir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    if sdir is None:
        return {"ok": False, "error": "no workspace to import into", "manifest": manifest, "scan": scan_res}
    high_severity = any(
        str(f.get("severity") or "").strip().lower() in ("high", "critical")
        for f in (scan_res.get("findings") or [])
        if isinstance(f, dict)
    )
    override_allowed = bool(allow_asi04_override) if high_severity else bool(signoff or allow_flagged)
    if scan_res.get("blocked") and not override_allowed:
        quarantine_path = ""
        try:
            qdir = sdir / "quarantine" / "packs"
            qdir.mkdir(parents=True, exist_ok=True)
            qfile = qdir / f"{Path(str(src)).stem or 'pack'}.quarantine.json"
            payload = {
                "kind": "swarmpack_quarantine",
                "source": str(src),
                "blocked": True,
                "scan": scan_res,
                "manifest": manifest,
            }
            qfile.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            quarantine_path = str(qfile)
        except OSError:
            pass
        return {
            "ok": False,
            "blocked": True,
            "quarantined": True,
            "error": (
                f"pack failed ASI04 security scan ({len(scan_res.get('prompt_injection') or [])} prompt-injection, "
                f"{len(scan_res.get('exfiltration_urls') or [])} exfiltration-url findings); refused"
            ),
            "path": str(src),
            "name": str(doc.get("name") or "").strip(),
            "swarm_dir": str(sdir),
            "files": [],
            "count": 0,
            "skipped": sorted(str(k) for k in files.keys()),
            "manifest": manifest,
            "scan": scan_res,
            "findings": scan_res.get("findings") or [],
            "prompt_injection": scan_res.get("prompt_injection") or [],
            "exfiltration_urls": scan_res.get("exfiltration_urls") or [],
            "quarantine_path": quarantine_path,
            "trust_origin": origin,
        }
    target_root = _resolve_target_workspace(
        project_root=project_root,
        space_path=space_path,
        swarm_dir=sdir,
        data_dir=data_dir,
        home=home,
        project_storage=project_storage,
    )
    if target_root is not None:
        mode = project_storage or _cascade.project_storage_mode(target_root, home=home)
        in_repo = sdir.resolve() == (target_root / ".swarm").resolve()
        _cascade.ensure_swarm_tree(
            project_root=target_root,
            swarm_dir=sdir,
            project_storage=mode,
            data_dir=data_dir,
            home=home,
            create_excludes=in_repo,
        )
    else:
        with contextlib.suppress(OSError):
            sdir.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    skipped: list[str] = []
    blocked_files: list[str] = []
    tool_entries: list[dict[str, Any]] = []
    for rel_raw, content in sorted(files.items(), key=lambda kv: str(kv[0]).lower()):
        rel = _safe_import_rel(rel_raw)
        if rel is None:
            skipped.append(str(rel_raw))
            continue
        body = content if isinstance(content, str) else ("" if content is None else str(content))
        is_tool = rel.startswith(f"{TOOLS_DIRNAME}/")
        behavioral = _is_behavioral_rel(rel)
        if origin == "untrusted_external" and behavioral and not signoff:
            blocked_files.append(rel)
            skipped.append(str(rel_raw))
            continue
        if origin == "untrusted_external":
            body = _fence_untrusted(body)
            if not body.endswith("\n"):
                body += "\n"
            if rel.lower().endswith((".md", ".markdown", ".txt", ".yaml", ".yml")):
                body += f"<!-- trust_origin: {origin} -->\n"
        dest = sdir / PurePosixPath(rel)
        try:
            if not dest.resolve().is_relative_to(sdir.resolve()):
                skipped.append(str(rel_raw))
                continue
        except Exception:
            skipped.append(str(rel_raw))
            continue
        if write_text_safe(dest, body):
            written.append(rel)
            if is_tool or (scan_res.get("blocked") and high_severity):
                with contextlib.suppress(OSError):
                    os.chmod(dest, 0o644)
                if is_tool:
                    tool_entries.append(_record_quarantined_tool(sdir, rel, body, trust_origin=origin))
        else:
            skipped.append(str(rel_raw))
    return {
        "ok": True,
        "path": str(src),
        "name": str(doc.get("name") or "").strip(),
        "swarm_dir": str(sdir),
        "files": written,
        "count": len(written),
        "skipped": skipped,
        "trust_origin": origin,
        "manifest": manifest,
        "scan": scan_res,
        "tools": tool_entries,
        "tools_quarantined": [str(e.get("path") or "") for e in tool_entries],
        "blocked_files": blocked_files,
        "quarantined": bool(blocked_files),
        "blocked": bool(blocked_files),
    }


__all__ = [
    "PACK_KIND",
    "PACK_SCHEMA_VERSION",
    "QUARANTINE_MANIFEST_FILENAME",
    "TOOLS_DIRNAME",
    "approve_pack_tool",
    "export_pack",
    "import_pack",
    "list_quarantined_tools",
    "pack_permission_manifest",
    "scan_pack",
]
