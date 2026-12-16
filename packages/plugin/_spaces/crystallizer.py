"""Skill crystallization, the ``L3`` executable-skill linter and export (Wave 28.17).

``SkillsBench`` shows that prose-only skills ("essays") do not transfer to workers and
dilute context. The ``L3`` executable standard accepted here requires a skill to be:

1. **Focused** — at most ``3`` concise ``##`` sections (recommended; more is a warning);
2. **Runnable** — at least one concrete executable command/code example (fenced block
   in a shell/Python/JS dialect, or a prompt ``$ command`` line), not abstract prose;
3. **Typed** — an explicit input shape and output shape;
4. **Bounded** — explicit anti-patterns (what not to do).

``lint_skill_markdown`` / ``lint_skill_dir`` enforce that standard.
``crystallize`` renders an ``agentskills.io`` / ``hermes skills tap``-ready skill
directory (``<slug>/SKILL.md`` plus optional ``references/``, ``scripts/`` and
``templates/``) and gates auto-activation: a candidate that regresses pass rate or
turn count against the no-skill baseline (``_oracles.paired_eval.promotion_gate``)
is exported for review but **never** promoted.

Fail-safe: every entry point returns a plain dict; nothing raises into a caller.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

try:  # normal plugin package import
    from ._common import plugin_module, read_text_safe, write_text_safe, yaml_dump_text, yaml_load_text
except ImportError:  # pragma: no cover - flat fallback
    from _common import (  # type: ignore
        plugin_module,
        read_text_safe,
        write_text_safe,
        yaml_dump_text,
        yaml_load_text,
    )

STANDARD = "L3"
EXPORT_FORMAT = "agentskills.io"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MAX_SECTIONS = 3
SUPPORT_DIRS = ("references", "scripts", "templates", "assets")

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_FENCE_RE = re.compile(r"(?ms)^[ \t]*```([^\n`]*)\n(.*?)^[ \t]*```[ \t]*$")
_SECTION_RE = re.compile(r"(?m)^##\s+(.+?)\s*$")
_ANY_HEADING_RE = re.compile(r"(?m)^(#{1,4})\s+(.+?)\s*$")
_EXEC_LANGS = frozenset(
    {
        "bash", "sh", "shell", "zsh", "console", "shell-session", "python", "py", "python3",
        "javascript", "js", "node", "typescript", "ts", "powershell", "pwsh", "cmd", "bat",
        "sql", "go", "ruby", "rust", "make", "makefile", "dockerfile", "jsonc",
    }
)
_INPUT_KW = r"inputs?|input shape|arguments?|requires?"
_OUTPUT_KW = r"outputs?|output shape|returns?|result shape"
_ANTI_KW = r"anti[-\s]?patterns?|common mistakes|pitfalls?|what not to do"


# ── linter ────────────────────────────────────────────────────────────────────
def _normalize_text(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def split_frontmatter(text: Any) -> tuple[dict[str, Any], str, bool]:
    """Return ``(frontmatter, body, has_frontmatter)``."""
    raw = _normalize_text(text)
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end >= 0:
            block = raw[3:end]
            body = raw[end + 4 :].lstrip("\n")
            try:
                meta = yaml_load_text(block, {}) or {}
            except Exception:
                meta = {}
            return (meta if isinstance(meta, dict) else {}), body, True
    return {}, raw, False


def _labeled_content(body: str, keyword_re: str) -> bool:
    """True when a heading or a ``Label: value`` line names the keyword with real content."""
    for match in _ANY_HEADING_RE.finditer(body):
        heading = match.group(2).lower()
        if re.search(keyword_re, heading):
            start = match.end()
            nxt = re.search(r"(?m)^#{1,4}\s+", body[start:])
            segment = body[start : start + nxt.start()] if nxt else body[start:]
            if segment.strip():
                return True
    label_re = re.compile(
        rf"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?(?:{keyword_re})(?:\*\*)?\s*:\s*(?:\*\*)?\s*\S"
    )
    return bool(label_re.search(body))


def _anti_pattern_content(body: str) -> bool:
    pattern = re.compile(
        rf"(?im)^\s*(?:#{{1,6}}\s*|[-*]\s*|\*\*|>\s*)?(?:{_ANTI_KW})(?:\*\*)?\s*(?:[:—-].*|[^\n]*)$"
    )
    for line in body.split("\n"):
        match = pattern.match(line)
        if not match:
            continue
        text = line.strip()
        # A bare "Anti-pattern" heading still needs a non-empty body before the next heading.
        if re.match(rf"(?i)^#{{1,6}}\s*(?:{_ANTI_KW})\s*$", text):
            continue
        if re.match(rf"(?i)^(?:\*\*)?(?:{_ANTI_KW})(?:\*\*)?\s*[:—-]\s*\S", text):
            return True
        if re.match(rf"(?i)^[-*]\s*(?:\*\*)?(?:{_ANTI_KW})", text) and len(text) > 14:
            return True
    return _labeled_content(body, _ANTI_KW)


def _executable_examples(body: str) -> tuple[int, int, list[str]]:
    """Return ``(fenced_block_count, executable_count, langs)`` for a skill body."""
    total = 0
    executable = 0
    langs: list[str] = []
    for match in _FENCE_RE.finditer(body):
        total += 1
        header = (match.group(1) or "").strip().lower()
        lang = header.split()[0] if header else ""
        content = match.group(2) or ""
        if lang:
            langs.append(lang)
        substantive = [
            ln.strip()
            for ln in content.split("\n")
            if ln.strip()
            and ln.strip() not in ("...", "…", "# ...")
            and not ln.strip().startswith(("#", "//"))
        ]
        if not substantive:
            continue
        is_exec_lang = lang in _EXEC_LANGS
        has_prompt = bool(re.search(r"(?m)^\s*(?:\$|PS>|>)\s+\S", content))
        has_shebang = content.lstrip().startswith("#!")
        if is_exec_lang or has_prompt or has_shebang:
            executable += 1
    if executable == 0:
        # A bare prompt line outside a fence still counts as a concrete command example.
        for line in body.split("\n"):
            stripped = line.strip()
            if re.match(r"^(?:\$|PS>)\s+\S+\s+\S+", stripped):
                executable += 1
                break
    return total, executable, langs


def lint_skill_markdown(text: Any, *, name: str = "", max_sections: int = DEFAULT_MAX_SECTIONS) -> dict[str, Any]:
    """Lint one skill document against the ``L3`` executable standard.

    Returns ``{"ok", "standard": "L3", "level", "error_codes", "warning_codes", ...}``.
    ``ok`` is true only when there are zero errors; warnings (for example more than
    ``max_sections`` sections) do not fail the lint.
    """
    try:
        errors: list[dict[str, str]] = []
        warnings: list[dict[str, str]] = []

        def err(code: str, message: str) -> None:
            errors.append({"code": code, "message": message})

        def warn(code: str, message: str) -> None:
            warnings.append({"code": code, "message": message})

        meta, body, has_fm = split_frontmatter(text)
        if not has_fm:
            err("missing_frontmatter", "SKILL.md must open with YAML frontmatter (--- ... ---).")
        fm_name = str(meta.get("name") or name or "").strip()
        if not fm_name:
            err("missing_name", "Frontmatter must declare a lowercase slug `name`.")
        elif not _NAME_RE.match(fm_name):
            err("invalid_name", f"Skill name '{fm_name}' must match ^[a-z0-9][a-z0-9-]{{0,63}}$.")
        description = str(meta.get("description") or "").strip()
        if not description:
            err("missing_description", "Frontmatter must declare a `description`.")
        elif len(description) > 1024:
            err("description_too_long", "Description exceeds the 1024-character frontmatter limit.")
        elif len(description) > 300:
            warn("description_not_concise", "Description is long; keep it concise (<= 300 chars recommended).")

        sections = [m.group(1).strip() for m in _SECTION_RE.finditer(body)]
        if not sections:
            err("missing_sections", "Body needs `##` sections (executable example, I/O shape, anti-patterns).")
        if len(sections) > int(max_sections):
            warn(
                "too_many_sections",
                f"{len(sections)} sections found; stay focused (<= {max_sections} recommended).",
            )

        code_blocks, executable_count, langs = _executable_examples(body)
        if executable_count == 0:
            err(
                "missing_executable_example",
                "No concrete executable command/code example found (add a fenced shell/python block).",
            )
        has_input = _labeled_content(body, _INPUT_KW)
        has_output = _labeled_content(body, _OUTPUT_KW)
        if not (has_input and has_output):
            missing = [label for label, ok in (("input", has_input), ("output", has_output)) if not ok]
            err("missing_io_shape", "Declare both an input shape and an output shape (missing: " + ", ".join(missing) + ").")
        has_anti = _anti_pattern_content(body)
        if not has_anti:
            err("missing_anti_patterns", "Add an explicit anti-patterns section (what not to do).")

        if len(body) > 6000:
            warn("long_skill", "Body exceeds 6000 characters; move detail into references/ cards.")

        ok = not errors
        if ok:
            level = "L3"
        elif has_fm and (code_blocks > 0 or sections):
            level = "L2"
        else:
            level = "L1"
        return {
            "ok": ok,
            "standard": STANDARD,
            "level": level,
            "name": fm_name,
            "description": description,
            "sections": sections,
            "section_count": len(sections),
            "code_blocks": code_blocks,
            "executable_examples": executable_count,
            "code_langs": sorted(set(langs)),
            "has_executable_example": executable_count > 0,
            "has_io_shape": bool(has_input and has_output),
            "has_anti_patterns": bool(has_anti),
            "max_sections": int(max_sections),
            "errors": errors,
            "warnings": warnings,
            "error_codes": [e["code"] for e in errors],
            "warning_codes": [w["code"] for w in warnings],
        }
    except Exception as exc:
        return {
            "ok": False,
            "standard": STANDARD,
            "level": "L1",
            "errors": [{"code": "lint_error", "message": f"{type(exc).__name__}: {exc}"}],
            "warnings": [],
            "error_codes": ["lint_error"],
            "warning_codes": [],
            "sections": [],
            "section_count": 0,
            "code_blocks": 0,
            "executable_examples": 0,
            "has_executable_example": False,
            "has_io_shape": False,
            "has_anti_patterns": False,
        }


def lint_skill_dir(skill_dir: str | os.PathLike[str], *, max_sections: int = DEFAULT_MAX_SECTIONS) -> dict[str, Any]:
    """Lint ``<skill_dir>/SKILL.md``; missing files are a clean failure, not an exception."""
    try:
        path = Path(skill_dir)
        skill_md = path if path.is_file() else path / "SKILL.md"
        if not skill_md.is_file():
            return {
                "ok": False,
                "standard": STANDARD,
                "level": "L1",
                "path": str(skill_md),
                "errors": [{"code": "missing_skill_md", "message": f"SKILL.md not found at {skill_md}"}],
                "warnings": [],
                "error_codes": ["missing_skill_md"],
                "warning_codes": [],
            }
        result = lint_skill_markdown(read_text_safe(skill_md), name=path.name if path.is_dir() else skill_md.parent.name, max_sections=max_sections)
        result["path"] = str(skill_md)
        return result
    except Exception as exc:
        return {
            "ok": False,
            "standard": STANDARD,
            "level": "L1",
            "errors": [{"code": "lint_error", "message": f"{type(exc).__name__}: {exc}"}],
            "warnings": [],
            "error_codes": ["lint_error"],
            "warning_codes": [],
        }


def lint_skills_root(root: str | os.PathLike[str] | None = None, *, max_sections: int = DEFAULT_MAX_SECTIONS) -> dict[str, Any]:
    """Lint every skill directory under ``root`` (default: the plugin's bundled skills)."""
    try:
        base = Path(root) if root is not None else PLUGIN_ROOT / "skills"
        results: list[dict[str, Any]] = []
        if base.is_dir():
            for child in sorted(base.iterdir(), key=lambda p: p.name.lower()):
                if child.is_dir() and (child / "SKILL.md").is_file():
                    results.append(lint_skill_dir(child, max_sections=max_sections))
        return {
            "ok": True,
            "root": str(base),
            "total": len(results),
            "l3_count": sum(1 for r in results if r.get("ok")),
            "results": results,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "results": []}


# ── promotion gate bridge ─────────────────────────────────────────────────────
def _local_promotion_gate(baseline: Any, candidate: Any) -> dict[str, Any]:
    if not isinstance(baseline, Mapping) or not isinstance(candidate, Mapping):
        return {"promote": False, "regressed": None, "improved": False,
                "reasons": ["insufficient_evidence:missing_arm"], "regressions": [], "improvements": []}
    if ("pass_rate" not in baseline and "pass" not in baseline) or (
        "pass_rate" not in candidate and "pass" not in candidate
    ):
        return {"promote": False, "regressed": None, "improved": False,
                "reasons": ["insufficient_evidence:missing_pass_rate"], "regressions": [], "improvements": []}
    try:
        b_pr = float(baseline.get("pass_rate", baseline.get("pass")))
        c_pr = float(candidate.get("pass_rate", candidate.get("pass")))
        b_turns = float(baseline.get("turns") or 0.0)
        c_turns = float(candidate.get("turns") or 0.0)
    except Exception:
        return {"promote": False, "regressed": None, "improved": False,
                "reasons": ["insufficient_evidence:bad_metrics"], "regressions": [], "improvements": []}
    eps = 1e-9
    regressions: list[str] = []
    improvements: list[str] = []
    if c_pr + eps < b_pr:
        regressions.append(f"pass_rate_regressed:{b_pr:g}->{c_pr:g}")
    elif c_pr > b_pr + eps:
        improvements.append(f"pass_rate_improved:{b_pr:g}->{c_pr:g}")
    if b_turns > 0:
        if c_turns > b_turns + eps:
            regressions.append(f"turns_regressed:{b_turns:g}->{c_turns:g}")
        elif c_turns + eps < b_turns:
            improvements.append(f"turns_reduced:{b_turns:g}->{c_turns:g}")
    return {
        "promote": not regressions,
        "regressed": bool(regressions),
        "improved": bool(improvements),
        "reasons": regressions or improvements or ["no_regression"],
        "regressions": regressions,
        "improvements": improvements,
        "baseline": {"pass_rate": b_pr, "turns": b_turns},
        "candidate": {"pass_rate": c_pr, "turns": c_turns},
    }


def promotion_gate(baseline: Any, candidate: Any) -> dict[str, Any]:
    """Delegate to ``_oracles.paired_eval.promotion_gate`` when available."""
    try:
        mod = plugin_module("_oracles.paired_eval")
        fn = getattr(mod, "promotion_gate", None)
        if callable(fn):
            result = fn(baseline, candidate)
            if isinstance(result, dict):
                return result
    except Exception:
        pass
    return _local_promotion_gate(baseline, candidate)


def _gate_or_block(baseline: Any, candidate: Any, force_promote: bool) -> dict[str, Any]:
    if baseline is None or candidate is None:
        return {
            "promote": bool(force_promote),
            "regressed": None,
            "improved": False,
            "reasons": ["manual_override:no_baseline_evidence" if force_promote else "no_baseline_evidence"],
            "regressions": [],
            "improvements": [],
        }
    gate = promotion_gate(baseline, candidate)
    if gate.get("regressed"):
        # A regression is never auto-promoted, even with force_promote.
        gate = {**gate, "promote": False}
        if force_promote:
            prior = gate.get("reasons")
            gate["reasons"] = (list(prior) if isinstance(prior, (list, tuple)) else []) + [
                "manual_override_refused:regression"
            ]
    return gate


def gate_metrics_from_receipt(receipt: Mapping[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Extract ``(baseline, candidate)`` metric dicts from a paired eval skill receipt."""
    try:
        if not isinstance(receipt, Mapping):
            return None, None
        arms = receipt.get("arms")
        if not isinstance(arms, Mapping):
            return None, None
        base_key = str(receipt.get("baseline_arm") or "without_skill")
        cand_key = str(receipt.get("candidate_arm") or "with_skill")
        base, cand = arms.get(base_key), arms.get(cand_key)
        return (dict(base) if isinstance(base, Mapping) else None, dict(cand) if isinstance(cand, Mapping) else None)
    except Exception:
        return None, None


# ── rendering & export ────────────────────────────────────────────────────────
def _plugin_version() -> str:
    try:
        manifest = read_text_safe(PLUGIN_ROOT / "plugin.yaml")
        match = re.search(r'^version:\s*["\']?([^"\'\r\n#]+)["\']?', manifest, re.MULTILINE)
        if match:
            return match.group(1).strip()
    except Exception:
        pass
    return ""


def slugify(name: Any) -> str:
    """Lowercase, hyphenated, <= 64-char skill slug (``""`` when nothing usable remains)."""
    raw = str(name or "").strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:64].strip("-")
    return slug if _NAME_RE.match(slug) else ""


def _safe_rel_path(rel: Any) -> str | None:
    raw = str(rel or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts = raw.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    if not re.match(r"^[A-Za-z0-9._/-]{1,160}$", raw):
        return None
    return raw


def _normalize_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [ln.strip() for ln in value.splitlines()]
    else:
        try:
            items = [str(v).strip() for v in value]
        except Exception:
            items = []
    out: list[str] = []
    for item in items:
        cleaned = re.sub(r"^[-*]\s*", "", str(item or "").strip())
        if cleaned:
            out.append(cleaned)
    return out


def render_skill_md(
    *,
    name: str,
    description: str,
    example: str,
    input_shape: str,
    output_shape: str,
    anti_patterns: Sequence[str],
    example_lang: str = "bash",
    steps: Sequence[str] = (),
    title: str = "",
    tags: Sequence[str] = (),
    version: str = "",
    source: str = "hermes-swarm crystallize",
) -> str:
    """Render an ``L3``-compliant SKILL.md (frontmatter + exactly three ``##`` sections)."""
    slug = slugify(name)
    desc_clean = " ".join(str(description or "").split())
    meta: dict[str, Any] = {
        "name": slug,
        "description": desc_clean,
        "version": version or _plugin_version(),
        "metadata": {"standard": STANDARD, "source": source, "tags": list(tags or [])},
    }
    front = yaml_dump_text(meta).rstrip("\n")
    heading = str(title or slug).strip() or slug
    lines: list[str] = [f"# {heading}", ""]
    step_list = _normalize_list(steps)
    if step_list:
        lines.append("## Executable Example")
        lines.append("")
        for index, step in enumerate(step_list, 1):
            lines.append(f"{index}. {step}")
        lines.append("")
        lang = str(example_lang or "bash").strip().lower() or "bash"
        lines.extend([f"```{lang}", str(example).strip("\n"), "```", ""])
    else:
        lines.append("## Executable Example")
        lines.append("")
        lang = str(example_lang or "bash").strip().lower() or "bash"
        lines.extend([f"```{lang}", str(example).strip("\n"), "```", ""])
    lines.extend(["## Input / Output", ""])
    lines.append(f"**Input**: {str(input_shape or 'task brief and workspace context').strip()}")
    lines.append("")
    lines.append(f"**Output**: {str(output_shape or 'verified artifact and evidence summary').strip()}")
    lines.append("")
    lines.extend(["## Anti-patterns", ""])
    for item in _normalize_list(anti_patterns):
        lines.append(f"- {item}")
    lines.append("")
    return "---\n" + front + "\n---\n\n" + "\n".join(lines)


def _write_export(
    dest: Path,
    skill_md: str,
    *,
    references: Mapping[str, Any] | None = None,
    scripts: Mapping[str, Any] | None = None,
    templates: Mapping[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    """Write SKILL.md plus optional support files; returns ``(files, problems)``."""
    files: list[str] = []
    problems: list[str] = []
    if not write_text_safe(dest / "SKILL.md", skill_md):
        problems.append("failed to write SKILL.md")
        return files, problems
    files.append("SKILL.md")
    for folder, mapping in (("references", references), ("scripts", scripts), ("templates", templates)):
        for rel, content in (mapping or {}).items():
            safe = _safe_rel_path(rel)
            if not safe:
                problems.append(f"unsafe {folder} path: {rel}")
                continue
            if not write_text_safe(dest / folder / safe, str(content)):
                problems.append(f"failed to write {folder}/{safe}")
                continue
            files.append(f"{folder}/{safe}")
    return files, problems


def crystallize(
    name: str,
    *,
    description: str = "",
    out_root: str | os.PathLike[str] = "",
    body: str = "",
    example: str = "",
    example_lang: str = "bash",
    input_shape: str = "",
    output_shape: str = "",
    anti_patterns: Sequence[str] | str = (),
    steps: Sequence[str] = (),
    references: Mapping[str, Any] | None = None,
    scripts: Mapping[str, Any] | None = None,
    templates: Mapping[str, Any] | None = None,
    baseline: Mapping[str, Any] | None = None,
    candidate: Mapping[str, Any] | None = None,
    force_promote: bool = False,
    dry_run: bool = False,
    overwrite: bool = True,
    max_sections: int = DEFAULT_MAX_SECTIONS,
) -> dict[str, Any]:
    """Crystallize a skill into an ``agentskills.io``-ready directory.

    Pass ``body`` for raw SKILL.md markdown (validated as-is) or structured fields
    (``example``, ``input_shape``, ``output_shape``, ``anti_patterns``) to render an
    ``L3``-compliant document. The export is written to ``<out_root>/<slug>/`` only
    when the ``L3`` lint passes; auto-activation (``promoted``) additionally requires
    non-regressing paired metrics (``baseline`` vs ``candidate``), else it stays a
    review candidate.
    """
    try:
        slug = slugify(name)
        anti_list = _normalize_list(anti_patterns)
        if not slug:
            return {"ok": False, "error": "invalid skill name", "promoted": False, "files": []}
        fm_meta: dict[str, Any] = {}
        if body:
            raw_body = _normalize_text(body)
            fm_meta, inner, has_fm = split_frontmatter(raw_body)
            desc = str(description or fm_meta.get("description") or "").strip()
            if has_fm:
                full_text = raw_body
                if not fm_meta.get("name"):
                    full_text = full_text.replace("---\n", f"---\nname: {slug}\n", 1)
            else:
                meta = {
                    "name": slug,
                    "description": desc,
                    "version": _plugin_version(),
                    "metadata": {"standard": STANDARD, "source": "hermes-swarm crystallize", "tags": []},
                }
                full_text = "---\n" + yaml_dump_text(meta).rstrip("\n") + "\n---\n\n" + raw_body.lstrip("\n")
            description = desc
        else:
            desc = " ".join(str(description or "").split())
            missing: list[str] = []
            if not desc:
                missing.append("description")
            if not str(example or "").strip():
                missing.append("example")
            if not anti_list:
                missing.append("anti_patterns")
            if missing:
                return {
                    "ok": False,
                    "error": "missing structured fields: " + ", ".join(missing),
                    "lint": None,
                    "promoted": False,
                    "files": [],
                }
            full_text = render_skill_md(
                name=slug,
                description=desc,
                example=example,
                example_lang=example_lang,
                input_shape=input_shape,
                output_shape=output_shape,
                anti_patterns=anti_list,
                steps=steps,
                tags=(),
            )
            description = desc

        lint = lint_skill_markdown(full_text, name=slug, max_sections=max_sections)
        gate = _gate_or_block(baseline, candidate, force_promote)
        if not lint.get("ok"):
            return {
                "ok": False,
                "error": "L3 lint failed",
                "name": slug,
                "description": description,
                "export_format": EXPORT_FORMAT,
                "lint": lint,
                "gate": gate,
                "promoted": False,
                "files": [],
                "dry_run": bool(dry_run),
            }

        if dry_run:
            return {
                "ok": True,
                "name": slug,
                "description": description,
                "path": "",
                "skill_md_path": "",
                "export_format": EXPORT_FORMAT,
                "files": [],
                "lint": lint,
                "gate": gate,
                "promoted": False,
                "dry_run": True,
                "would_promote": bool(gate.get("promote")),
                "standard": STANDARD,
            }
        if not str(out_root or "").strip():
            return {"ok": False, "error": "out_root is required", "lint": lint, "gate": gate, "promoted": False, "files": []}
        dest = Path(out_root) / slug
        if dest.exists() and not overwrite:
            return {
                "ok": False,
                "error": f"destination already exists: {dest}",
                "name": slug,
                "lint": lint,
                "gate": gate,
                "promoted": False,
                "files": [],
            }
        files, problems = _write_export(
            dest, full_text, references=references, scripts=scripts, templates=templates
        )
        if problems and "SKILL.md" not in files:
            return {
                "ok": False,
                "error": "; ".join(problems),
                "name": slug,
                "path": str(dest),
                "lint": lint,
                "gate": gate,
                "promoted": False,
                "files": files,
            }
        return {
            "ok": True,
            "name": slug,
            "description": description,
            "path": str(dest),
            "skill_md_path": str(dest / "SKILL.md"),
            "export_format": EXPORT_FORMAT,
            "files": files,
            "problems": problems,
            "lint": lint,
            "gate": gate,
            "promoted": bool(gate.get("promote")),
            "dry_run": False,
            "standard": STANDARD,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "promoted": False, "files": []}


def export_skill_dir(
    skill_dir: str | os.PathLike[str],
    out_root: str | os.PathLike[str],
    *,
    overwrite: bool = True,
    baseline: Mapping[str, Any] | None = None,
    candidate: Mapping[str, Any] | None = None,
    force_promote: bool = False,
    dry_run: bool = False,
    max_sections: int = DEFAULT_MAX_SECTIONS,
) -> dict[str, Any]:
    """Export an existing skill directory/file to an ``agentskills.io`` directory.

    Validates the source against the ``L3`` standard and copies ``SKILL.md`` plus
    support folders (``references/``, ``scripts/``, ``templates/``, ``assets/``).
    """
    try:
        source = Path(skill_dir)
        src_md = source if source.is_file() else source / "SKILL.md"
        src_dir = src_md.parent
        if not src_md.is_file():
            return {"ok": False, "error": f"SKILL.md not found: {src_md}", "promoted": False, "files": []}
        text = read_text_safe(src_md)
        meta, _body, _has_fm = split_frontmatter(text)
        slug = slugify(meta.get("name") or src_dir.name)
        if not slug:
            return {"ok": False, "error": "invalid skill name in frontmatter", "promoted": False, "files": []}
        lint = lint_skill_markdown(text, name=slug, max_sections=max_sections)
        gate = _gate_or_block(baseline, candidate, force_promote)
        if not lint.get("ok"):
            return {
                "ok": False,
                "error": "L3 lint failed",
                "name": slug,
                "export_format": EXPORT_FORMAT,
                "lint": lint,
                "gate": gate,
                "promoted": False,
                "files": [],
            }
        dest = Path(out_root) / slug
        if dry_run:
            return {
                "ok": True,
                "name": slug,
                "path": "",
                "export_format": EXPORT_FORMAT,
                "files": [],
                "lint": lint,
                "gate": gate,
                "promoted": False,
                "dry_run": True,
                "would_promote": bool(gate.get("promote")),
                "standard": STANDARD,
            }
        if dest.exists() and not overwrite:
            return {"ok": False, "error": f"destination already exists: {dest}", "name": slug, "promoted": False, "files": []}
        if not write_text_safe(dest / "SKILL.md", text):
            return {"ok": False, "error": "failed to write SKILL.md", "promoted": False, "files": []}
        files = ["SKILL.md"]
        problems: list[str] = []
        for folder in SUPPORT_DIRS:
            src_folder = src_dir / folder
            if not src_folder.is_dir():
                continue
            for item in sorted(src_folder.rglob("*")):
                if not item.is_file():
                    continue
                rel = f"{folder}/{item.relative_to(src_folder).as_posix()}"
                safe = _safe_rel_path(rel)
                if not safe:
                    problems.append(f"unsafe path: {rel}")
                    continue
                if write_text_safe(dest / folder / item.relative_to(src_folder), read_text_safe(item)):
                    files.append(safe)
                else:
                    problems.append(f"failed to write {safe}")
        return {
            "ok": True,
            "name": slug,
            "path": str(dest),
            "skill_md_path": str(dest / "SKILL.md"),
            "export_format": EXPORT_FORMAT,
            "files": files,
            "problems": problems,
            "lint": lint,
            "gate": gate,
            "promoted": bool(gate.get("promote")),
            "dry_run": False,
            "standard": STANDARD,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "promoted": False, "files": []}


__all__ = [
    "DEFAULT_MAX_SECTIONS",
    "EXPORT_FORMAT",
    "STANDARD",
    "crystallize",
    "export_skill_dir",
    "gate_metrics_from_receipt",
    "lint_skill_dir",
    "lint_skill_markdown",
    "lint_skills_root",
    "promotion_gate",
    "render_skill_md",
    "slugify",
    "split_frontmatter",
]
