"""Wave 28.15 — ``/swarm hygiene`` Health Doctor.

Grades project and swarm memory hygiene ``A-F``, reports actionable findings,
and (when applied) fixes them after taking timestamped backups under
``$HERMES_HOME/.hermes-swarm-backups/hygiene-<utc>/``. Backups are restorable
with :func:`restore_backup`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

try:
    from . import _common, budget_compactor, canonicalizer, ref_fsck, repo_janitor
except ImportError:  # pragma: no cover - flat fallback
    import _common  # type: ignore
    import budget_compactor  # type: ignore
    import canonicalizer  # type: ignore
    import ref_fsck  # type: ignore
    import repo_janitor  # type: ignore

BACKUP_ROOTNAME = ".hermes-swarm-backups"
BACKUP_PREFIX = "hygiene-"

PENALTIES: dict[str, int] = {
    "typo_filename": 15,
    "dead_ref": 12,
    "soft_target_exceeded": 10,
    "scratch_litter": 6,
}
PENALTY_CAPS: dict[str, int] = {
    "typo_filename": 30,
    "dead_ref": 36,
    "soft_target_exceeded": 20,
    "scratch_litter": 24,
}
SEVERITY: dict[str, str] = {
    "typo_filename": "high",
    "dead_ref": "high",
    "soft_target_exceeded": "medium",
    "scratch_litter": "low",
}


def grade_from_score(score: Any) -> str:
    """Map a 0-100 score to an A-F letter grade."""
    try:
        value = float(score)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 90:
        return "A"
    if value >= 80:
        return "B"
    if value >= 70:
        return "C"
    if value >= 60:
        return "D"
    return "F"


def score_findings(findings: list[dict[str, Any]]) -> int:
    """Compute 0-100 health score from findings (penalties capped per code)."""
    totals: dict[str, int] = {}
    for finding in findings or []:
        code = str(finding.get("code") or "")
        if code not in PENALTIES:
            continue
        totals[code] = totals.get(code, 0) + PENALTIES[code]
    score = 100
    for code, value in totals.items():
        score -= min(value, PENALTY_CAPS.get(code, value))
    return max(0, min(100, score))


def load_hygiene_config(hermes_home: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Best-effort read of soft-target keys from ``$HERMES_HOME/config.yaml``."""
    home = Path(hermes_home).expanduser() if hermes_home is not None else _common.hermes_home_dir()
    path = home / "config.yaml"
    if not path.is_file():
        return {}
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace")) or {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    for source in (
        data.get("config") if isinstance(data.get("config"), dict) else None,
        (data.get("plugins") or {}).get("hermes-swarm", {}).get("config")
        if isinstance(data.get("plugins"), dict)
        and isinstance((data.get("plugins") or {}).get("hermes-swarm"), dict)
        else None,
        data,
    ):
        if not isinstance(source, dict):
            continue
        for key in budget_compactor.DEFAULT_SOFT_TARGETS:
            if key in source and source[key] is not None:
                try:
                    out[key] = max(0, int(source[key]))
                except (TypeError, ValueError):
                    pass
    return out


# ── backups ─────────────────────────────────────────────────────────────────
def backups_root(*, hermes_home: str | os.PathLike[str] | None = None) -> Path:
    home = Path(hermes_home).expanduser() if hermes_home is not None else _common.hermes_home_dir()
    return home / BACKUP_ROOTNAME


def _sha256_file(path: Path) -> str:
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _backup_dest(backup_dir: Path, original: Path, project_root: Path | None, home: Path, idx: int) -> Path:
    try:
        if project_root is not None and _common.is_within(original, project_root):
            rel = original.resolve().relative_to(project_root.resolve())
            return backup_dir / "project" / rel
        if _common.is_within(original, home):
            rel = original.resolve().relative_to(home.resolve())
            return backup_dir / "home" / rel
    except (OSError, ValueError):
        pass
    safe = _common.safe_segment(original.name, default=f"file{idx}")
    return backup_dir / "external" / f"{idx:02d}_{safe}"


def backup_paths(
    paths: list[str | os.PathLike[str]],
    *,
    hermes_home: str | os.PathLike[str] | None = None,
    project_root: str | os.PathLike[str] | None = None,
    now: Any = None,
    extra_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy files into ``$HERMES_HOME/.hermes-swarm-backups/hygiene-<utc>/``."""
    home = Path(hermes_home).expanduser() if hermes_home is not None else _common.hermes_home_dir()
    root = home / BACKUP_ROOTNAME
    stamp = _common.utc_stamp(now)
    backup_dir = root / f"{BACKUP_PREFIX}{stamp}"
    counter = 1
    while backup_dir.exists():
        backup_dir = root / f"{BACKUP_PREFIX}{stamp}-{counter}"
        counter += 1
    backup_dir.mkdir(parents=True, exist_ok=True)
    proj = Path(project_root).expanduser() if project_root is not None else None
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, raw in enumerate(paths or []):
        original = Path(raw).expanduser()
        key = str(original)
        if key in seen:
            continue
        seen.add(key)
        if not original.exists() or not original.is_file():
            continue
        dest = _backup_dest(backup_dir, original, proj, home, idx)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(original), str(dest))
            entries.append(
                {
                    "original_path": str(original),
                    "backup_path": str(dest),
                    "sha256": _sha256_file(original),
                    "size": original.stat().st_size,
                }
            )
        except OSError:
            continue
    manifest = {
        "ok": True,
        "kind": "hygiene",
        "created_at": _common.utc_iso(now),
        "hermes_home": str(home),
        "project_root": str(proj) if proj is not None else "",
        "backup_dir": str(backup_dir),
        "entries": entries,
        "count": len(entries),
        **(extra_manifest or {}),
    }
    manifest_path = backup_dir / "manifest.json"
    _common.atomic_write_text(
        manifest_path, json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    return {
        "ok": True,
        "backup_dir": str(backup_dir),
        "manifest_path": str(manifest_path),
        "entries": entries,
        "count": len(entries),
    }


def update_backup_manifest(backup_dir: str | os.PathLike[str], **updates: Any) -> bool:
    """Merge extra keys/entries updates into a backup manifest."""
    path = Path(backup_dir) / "manifest.json"
    try:
        data = json.loads(_common.read_text(path, "{}"))
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.update(updates)
    return _common.atomic_write_text(
        path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )


def mark_backup_moved(backup_dir: str | os.PathLike[str], original: str, moved_to: str) -> bool:
    path = Path(backup_dir) / "manifest.json"
    try:
        data = json.loads(_common.read_text(path, "{}"))
    except Exception:
        return False
    changed = False
    for entry in data.get("entries") or []:
        try:
            if Path(entry.get("original_path", "")).resolve() == Path(original).resolve():
                entry["moved_to"] = str(moved_to)
                changed = True
        except OSError:
            if entry.get("original_path") == str(original):
                entry["moved_to"] = str(moved_to)
                changed = True
    if changed:
        return _common.atomic_write_text(
            path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        )
    return changed


def restore_backup(
    backup_dir: str | os.PathLike[str],
    *,
    delete_backup: bool = False,
) -> dict[str, Any]:
    """Restore every file in a hygiene backup (reversible spring cleaning)."""
    directory = Path(backup_dir)
    manifest_path = directory / "manifest.json"
    try:
        data = json.loads(_common.read_text(manifest_path, "{}"))
    except Exception as exc:
        return {"ok": False, "error": f"invalid backup manifest: {exc}", "restored": [], "restored_count": 0}
    restored: list[dict[str, str]] = []
    errors: list[str] = []
    for entry in data.get("entries") or []:
        src = Path(str(entry.get("backup_path") or ""))
        dest = Path(str(entry.get("original_path") or ""))
        moved_to = entry.get("moved_to")
        if not src.is_file():
            errors.append(f"missing backup file: {src}")
            continue
        try:
            if moved_to and Path(moved_to).exists() and not dest.exists():
                # Undo a canonicalizing rename before restoring the original.
                target = Path(moved_to)
                if target.is_file():
                    target.unlink()
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dest))
            restored.append({"from": str(src), "to": str(dest)})
        except OSError as exc:
            errors.append(f"{dest}: {exc}")
    result: dict[str, Any] = {
        "ok": not errors,
        "backup_dir": str(directory),
        "restored": restored,
        "restored_count": len(restored),
        "errors": errors,
    }
    if delete_backup and not errors:
        try:
            shutil.rmtree(directory)
            result["deleted_backup"] = not directory.exists()
        except OSError:
            result["deleted_backup"] = False
    return result


# ── scanning ────────────────────────────────────────────────────────────────
def _resolve_swarm_dir(project_root: Path, home: Path | None = None) -> Path:
    """Resolve swarm state dir via ``_brain.layout.resolve_swarm_dir`` (Cut-4 clean-repo aware)."""
    try:
        from .._brain import layout as _layout  # type: ignore
    except Exception:
        try:
            from _brain import layout as _layout  # type: ignore
        except Exception:
            _layout = None  # type: ignore[assignment]
    if _layout is not None and callable(getattr(_layout, "resolve_swarm_dir", None)):
        try:
            return Path(_layout.resolve_swarm_dir(project_root, hermes_home=home))
        except TypeError:
            return Path(_layout.resolve_swarm_dir(project_root))
        except Exception:
            pass
    return project_root / ".swarm"


def _memory_docs(
    project_root: Path | None,
    home: Path,
    config: dict[str, Any],
) -> list[tuple[str, Path]]:
    docs: list[tuple[str, Path]] = []
    if project_root is not None:
        swarm = _resolve_swarm_dir(project_root, home=home)
        docs.append(("pinned", swarm / "PINNED.md"))
        for p in sorted((swarm / "roles").glob("*.memory.md")) if (
            swarm / "roles"
        ).is_dir() else []:
            docs.append(("role_memory", p))
    docs.append(("taste", home / "swarm" / "taste.md"))
    roles_dir = home / "swarm" / "roles"
    if roles_dir.is_dir():
        for p in sorted(roles_dir.glob("*.memory.md")):
            docs.append(("role_memory", p))
    return [(kind, path) for kind, path in docs if path.is_file()]


def _ref_docs(project_root: Path | None, home: Path) -> list[Path]:
    docs: list[Path] = []
    if project_root is not None:
        swarm = _resolve_swarm_dir(project_root, home=home)
        candidates = [
            swarm / "PINNED.md",
            *(sorted((swarm / "brain").glob("*.md")) if (swarm / "brain").is_dir() else []),
            *(sorted((swarm / "wiki").glob("*.md")) if (swarm / "wiki").is_dir() else []),
            *(sorted((swarm / "roles").glob("*.md")) if (swarm / "roles").is_dir() else []),
        ]
        docs.extend(candidates)
    docs.append(home / "swarm" / "taste.md")
    roles_dir = home / "swarm" / "roles"
    if roles_dir.is_dir():
        docs.extend(sorted(roles_dir.glob("*.md")))
    seen: set[str] = set()
    out: list[Path] = []
    for doc in docs:
        key = str(doc)
        if key in seen or not doc.is_file():
            continue
        seen.add(key)
        out.append(doc)
    return out


def scan_hygiene(
    project_root: str | os.PathLike[str] | None = None,
    *,
    hermes_home: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    respect_git: bool = True,
) -> dict[str, Any]:
    """Scan project + swarm memory and return findings with grade A-F."""
    home = Path(hermes_home).expanduser() if hermes_home is not None else _common.hermes_home_dir()
    proj = Path(project_root).expanduser() if project_root is not None else None
    cfg = load_hygiene_config(home)
    if isinstance(config, dict):
        cfg.update({k: v for k, v in config.items() if v is not None})
    findings: list[dict[str, Any]] = []

    if proj is not None and proj.is_dir():
        for typo in canonicalizer.scan_project_typos(proj):
            findings.append(
                {
                    "code": "typo_filename",
                    "severity": SEVERITY["typo_filename"],
                    "path": typo["path"],
                    "relative": typo["relative"],
                    "detail": f"{typo['current']} -> {typo['canonical']}",
                    "current": typo["current"],
                    "canonical": typo["canonical"],
                    "kind": typo["kind"],
                }
            )
        litter = repo_janitor.find_litter(proj, respect_git=respect_git)
        for item in litter.get("candidates", []):
            findings.append(
                {
                    "code": "scratch_litter",
                    "severity": SEVERITY["scratch_litter"],
                    "path": item["path"],
                    "relative": item["relative"],
                    "detail": f"stray scratch {item['relative']}",
                    "kind": item["kind"],
                }
            )

    proj_swarm = _resolve_swarm_dir(proj, home=home) if proj is not None else None
    for doc in _ref_docs(proj, home):
        is_proj_doc = proj is not None and (
            _common.is_within(doc, proj)
            or (proj_swarm is not None and _common.is_within(doc, proj_swarm))
        )
        root = proj if is_proj_doc else doc.parent
        try:
            report = ref_fsck.fsck_markdown_file(doc, project_root=root, apply=False)
        except Exception:
            continue
        for dead in report.get("dead_lines", []):
            findings.append(
                {
                    "code": "dead_ref",
                    "severity": SEVERITY["dead_ref"],
                    "path": str(doc),
                    "detail": f"dead ref(s): {', '.join(dead.get('dead_refs') or [])}",
                    "dead_refs": dead.get("dead_refs") or [],
                    "line": dead.get("line", ""),
                    "project_root": str(root),
                }
            )

    for kind, doc in _memory_docs(proj, home, cfg):
        try:
            lines = len(_common.read_text(doc, "").splitlines())
        except Exception:
            continue
        target = budget_compactor.resolve_soft_target(kind, config=cfg)
        if budget_compactor.is_over_soft_target(lines, target):
            findings.append(
                {
                    "code": "soft_target_exceeded",
                    "severity": SEVERITY["soft_target_exceeded"],
                    "path": str(doc),
                    "detail": f"{kind} file has {lines} lines (soft target {target})",
                    "kind": kind,
                    "lines": lines,
                    "target": target,
                }
            )

    score = score_findings(findings)
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding["code"]] = counts.get(finding["code"], 0) + 1
    return {
        "ok": True,
        "project_root": str(proj) if proj is not None else "",
        "hermes_home": str(home),
        "findings": findings,
        "counts": counts,
        "finding_count": len(findings),
        "score": score,
        "grade": grade_from_score(score),
        "config": cfg,
    }


def _apply_typo_fixes(
    findings: list[dict[str, Any]],
    backup_dir: str,
) -> list[dict[str, Any]]:
    fixes: list[dict[str, Any]] = []
    typo_rows = [f for f in findings if f.get("code") == "typo_filename"]
    # Children first so a misspelled parent directory rename doesn't invalidate children.
    typo_rows.sort(key=lambda f: -len(Path(str(f.get("path") or "")).parts))
    for row in typo_rows:
        src = Path(str(row.get("path") or ""))
        dest = src.with_name(str(row.get("canonical") or src.name))
        if not src.exists() or src.resolve() == dest.resolve():
            continue
        if dest.exists():
            fixes.append(
                {
                    "fix": "canonicalize_filename",
                    "from": str(src),
                    "to": str(dest),
                    "ok": False,
                    "reason": "target exists",
                }
            )
            continue
        try:
            src.rename(dest)
            if backup_dir:
                mark_backup_moved(backup_dir, str(src), str(dest))
            fixes.append(
                {
                    "fix": "canonicalize_filename",
                    "from": str(src),
                    "to": str(dest),
                    "ok": True,
                }
            )
        except OSError as exc:
            fixes.append(
                {
                    "fix": "canonicalize_filename",
                    "from": str(src),
                    "to": str(dest),
                    "ok": False,
                    "reason": str(exc),
                }
            )
    return fixes


def run_hygiene(
    project_root: str | os.PathLike[str] | None = None,
    *,
    hermes_home: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    apply: bool = False,
    fix: bool = False,
    owner: str = "primary",
    scope_id: str = "hygiene",
    data_dir: str | os.PathLike[str] | None = None,
    now: Any = None,
    respect_git: bool = True,
) -> dict[str, Any]:
    """Run the ``/swarm hygiene`` doctor; grade A-F and optionally fix+backup."""
    do_apply = bool(apply or fix)
    home = Path(hermes_home).expanduser() if hermes_home is not None else _common.hermes_home_dir()
    proj = Path(project_root).expanduser() if project_root is not None else None
    before = scan_hygiene(proj, hermes_home=home, config=config, respect_git=respect_git)
    base_report: dict[str, Any] = {
        "ok": True,
        "applied": do_apply,
        "project_root": str(proj) if proj is not None else "",
        "hermes_home": str(home),
        "grade": before["grade"],
        "score": before["score"],
        "findings": before["findings"],
        "counts": before["counts"],
        "finding_count": before["finding_count"],
        "before": {
            "grade": before["grade"],
            "score": before["score"],
            "findings": before["findings"],
            "counts": before["counts"],
        },
        "fixes": [],
        "backups": None,
        "backup_dir": "",
        "sweep": None,
    }
    if not do_apply or not before["findings"]:
        return base_report

    cfg = dict(before.get("config") or {})
    if isinstance(config, dict):
        cfg.update({k: v for k, v in config.items() if v is not None})

    affected: list[str] = []
    for finding in before["findings"]:
        code = finding.get("code")
        if code in {"typo_filename", "dead_ref", "soft_target_exceeded"}:
            affected.append(str(finding.get("path") or ""))
    backup = backup_paths(
        [p for p in affected if p],
        hermes_home=home,
        project_root=proj,
        now=now,
        extra_manifest={"project_root": str(proj) if proj is not None else ""},
    )
    backup_dir = backup["backup_dir"]
    fixes: list[dict[str, Any]] = []

    fixes.extend(_apply_typo_fixes(before["findings"], backup_dir))

    quarantine_dir = Path(backup_dir) / "quarantine"
    seen_dead_docs: set[str] = set()
    for finding in before["findings"]:
        if finding.get("code") != "dead_ref":
            continue
        doc = str(finding.get("path") or "")
        if not doc or doc in seen_dead_docs:
            continue
        seen_dead_docs.add(doc)
        root = finding.get("project_root") or (str(proj) if proj is not None else str(Path(doc).parent))
        result = ref_fsck.fsck_markdown_file(
            doc,
            project_root=root,
            quarantine_dir=quarantine_dir,
            apply=True,
            now=now,
        )
        fixes.append(
            {
                "fix": "quarantine_dead_refs",
                "path": doc,
                "ok": bool(result.get("ok")),
                "dead_count": result.get("dead_count", 0),
                "quarantined_path": result.get("quarantined_path", ""),
            }
        )

    seen_mem: set[tuple[str, str]] = set()
    proj_swarm = _resolve_swarm_dir(proj, home=home) if proj is not None else None
    wiki_path = (proj_swarm / "wiki" / "LESSONS.md") if proj_swarm is not None else None
    for finding in before["findings"]:
        if finding.get("code") != "soft_target_exceeded":
            continue
        kind = str(finding.get("kind") or "pinned")
        doc = str(finding.get("path") or "")
        if not doc or (kind, doc) in seen_mem:
            continue
        seen_mem.add((kind, doc))
        in_proj_tree = (
            _common.is_within(doc, proj or (wiki_path.parent if wiki_path is not None else Path(doc).parent))
            or (proj_swarm is not None and _common.is_within(doc, proj_swarm))
        )
        archive = wiki_path if (wiki_path is not None and in_proj_tree) else None
        result = budget_compactor.apply_soft_target(
            doc,
            kind=kind,
            config=cfg,
            wiki_archive_path=archive,
            dry_run=False,
        )
        fixes.append(
            {
                "fix": "compact_memory",
                "path": doc,
                "kind": kind,
                "ok": bool(result.get("ok")),
                "lines_before": result.get("lines_before"),
                "lines_after": result.get("lines_after"),
                "actions": result.get("actions", []),
            }
        )

    sweep_report: dict[str, Any] | None = None
    if proj is not None and any(f.get("code") == "scratch_litter" for f in before["findings"]):
        sweep_report = repo_janitor.sweep_scratch(
            proj,
            owner=owner,
            scope_id=scope_id,
            data_dir=data_dir,
            respect_git=respect_git,
            now=now,
        )
        fixes.append(
            {
                "fix": "sweep_scratch",
                "ok": bool(sweep_report.get("ok")),
                "swept_count": sweep_report.get("swept_count", 0),
                "archived_dir": sweep_report.get("archived_dir", ""),
                "manifest_path": sweep_report.get("manifest_path", ""),
            }
        )

    if sweep_report is not None:
        update_backup_manifest(
            backup_dir,
            sweep={
                "archived_dir": sweep_report.get("archived_dir", ""),
                "manifest_path": sweep_report.get("manifest_path", ""),
                "swept_count": sweep_report.get("swept_count", 0),
                "items": sweep_report.get("items", []),
            },
            fixes=fixes,
        )
    else:
        update_backup_manifest(backup_dir, fixes=fixes)

    after = scan_hygiene(proj, hermes_home=home, config=config, respect_git=respect_git)
    return {
        **base_report,
        "applied": True,
        "grade": after["grade"],
        "score": after["score"],
        "findings": after["findings"],
        "counts": after["counts"],
        "finding_count": after["finding_count"],
        "after": {
            "grade": after["grade"],
            "score": after["score"],
            "findings": after["findings"],
            "counts": after["counts"],
        },
        "fixes": fixes,
        "backups": backup,
        "backup_dir": backup_dir,
        "sweep": sweep_report,
    }


def format_report(report: dict[str, Any]) -> str:
    """Compact one-glance human output for ``/swarm hygiene``."""
    grade = report.get("grade", "?")
    score = report.get("score", 0)
    counts = report.get("counts") or {}
    parts = [f"Hygiene: {grade} ({score}/100)"]
    if counts:
        parts.append(
            ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
        )
    else:
        parts.append("clean")
    if report.get("backup_dir"):
        parts.append(f"backup={report['backup_dir']}")
    return " | ".join(parts)


# Convenience aliases matching the command name.
hygiene = run_hygiene
hygiene_report = scan_hygiene
doctor = run_hygiene


__all__ = [
    "BACKUP_PREFIX",
    "BACKUP_ROOTNAME",
    "PENALTIES",
    "backup_paths",
    "backups_root",
    "format_report",
    "grade_from_score",
    "hygiene",
    "load_hygiene_config",
    "restore_backup",
    "run_hygiene",
    "scan_hygiene",
    "score_findings",
    "update_backup_manifest",
]
