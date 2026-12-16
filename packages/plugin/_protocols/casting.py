"""Turn-0 Casting Director over 5 immutable security skeletons (Wave 28.10).

A workflow or team may mint domain-authentic personas (for example
``@cuda_occupancy_analyst``, ``@commercial_lease_skeptic`` or ``@gulf_copy_chief``) with a
custom mascot badge, but every persona is *bound strictly* to one of five fixed capability
skeletons:

=========================  ===================  =======  ======  ======  =========
skeleton                   canonical profile    manage   write   judge   read-only
=========================  ===================  =======  ======  ======  =========
``orchestrator``           coordinator          yes      yes     no      no
``readonly_researcher``    researcher           no       no      no      yes
``scoped_creator``         coder                no       yes     no      no
``blinded_judge``          verifier             no       no      yes     yes
``synthesizer``            synthesizer          no       yes     no      no
=========================  ===================  =======  ======  ======  =========

The capability table lives here, frozen, and is the only authority: a persona definition in
``.swarm/roles/<name>.{yaml,md}`` (or a workflow's inline cast entry) that tries to claim
``can_manage``, ``can_write``, ``can_judge`` or a stronger ``role_profile`` than its skeleton
is refused instead of being silently granted the wider capabilities.
"""
from __future__ import annotations

import json
import os
import re
import sys
from types import MappingProxyType
from typing import Any

#: The five immutable capability skeletons, in rendering order.
SKELETON_ORDER: tuple[str, ...] = (
    "orchestrator",
    "readonly_researcher",
    "scoped_creator",
    "blinded_judge",
    "synthesizer",
)

_SKELETON_SPECS: dict[str, dict[str, Any]] = {
    "orchestrator": {
        "role_profile": "coordinator",
        "hermes_role": "orchestrator",
        "can_manage": True,
        "can_write": True,
        "can_judge": False,
        "read_only": False,
        "blinded_review": False,
        "scoped_write": False,
        "allow_mutating_shell": False,
        "allowed_toolsets": ("swarm-leaf", "swarm-collab", "skills", "swarm-manage", "file", "terminal"),
        "allowed_path_globs": ("docs/**", "*.md", "**/*.md", ".swarm/**"),
        "mascot": {"emoji": "🧭", "label": "Conductor", "color": "#7c5cff"},
        "summary": "Owns orchestration, delegation and integration; never a blind judge.",
    },
    "readonly_researcher": {
        "role_profile": "researcher",
        "hermes_role": "researcher",
        "can_manage": False,
        "can_write": False,
        "can_judge": False,
        "read_only": True,
        "blinded_review": False,
        "scoped_write": False,
        "allow_mutating_shell": False,
        "allowed_toolsets": ("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision"),
        "allowed_path_globs": (),
        "mascot": {"emoji": "🔎", "label": "Scout", "color": "#2d8cff"},
        "summary": "Read-only investigation, source gathering and evidence gathering.",
    },
    "scoped_creator": {
        "role_profile": "coder",
        "hermes_role": "coder",
        "can_manage": False,
        "can_write": True,
        "can_judge": False,
        "read_only": False,
        "blinded_review": False,
        "scoped_write": True,
        "allow_mutating_shell": True,
        "allowed_toolsets": ("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        "allowed_path_globs": ("**",),
        "mascot": {"emoji": "🛠️", "label": "Maker", "color": "#16a34a"},
        "summary": "Builds inside its declared paths and claim; never manages or judges.",
    },
    "blinded_judge": {
        "role_profile": "verifier",
        "hermes_role": "reviewer",
        "can_manage": False,
        "can_write": False,
        "can_judge": True,
        "read_only": True,
        "blinded_review": True,
        "scoped_write": False,
        "allow_mutating_shell": False,
        "allowed_toolsets": ("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "browser", "vision"),
        "allowed_path_globs": (),
        "mascot": {"emoji": "⚖️", "label": "Blind Judge", "color": "#dc2626"},
        "summary": "Independent blinded verifier/critic; read-only, never edits the deliverable.",
    },
    "synthesizer": {
        "role_profile": "synthesizer",
        "hermes_role": "researcher",
        "can_manage": False,
        "can_write": True,
        "can_judge": False,
        "read_only": False,
        "blinded_review": False,
        "scoped_write": True,
        "allow_mutating_shell": False,
        "allowed_toolsets": ("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
        "allowed_path_globs": ("docs/**", "*.md", "**/*.md"),
        "mascot": {"emoji": "🧵", "label": "Synthesizer", "color": "#d97706"},
        "summary": "Reconciles lane outputs into one written synthesis inside docs paths.",
    },
}


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, MappingProxyType) or isinstance(value, dict):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(v) for v in value]
    return value


#: Frozen public skeleton table (mapping proxy; capabilities cannot be mutated in place).
SKELETONS: MappingProxyType = _freeze(_SKELETON_SPECS)
SKELETON_NAMES: tuple[str, ...] = SKELETON_ORDER

#: Canonical role profile name -> skeleton. Unknown/aliased roles resolve through the profile
#: table lazily when ``skeleton_for_role`` is called, but these are fixed in the core.
_ROLE_TO_SKELETON: dict[str, str] = {
    "coordinator": "orchestrator",
    "lead": "orchestrator",
    "researcher": "readonly_researcher",
    "analyst": "readonly_researcher",
    "librarian": "readonly_researcher",
    "briefer": "readonly_researcher",
    "coder": "scoped_creator",
    "debugger": "scoped_creator",
    "perf": "scoped_creator",
    "devops": "scoped_creator",
    "designer": "scoped_creator",
    "documenter": "scoped_creator",
    "editor": "scoped_creator",
    "refinery": "scoped_creator",
    "secretary": "scoped_creator",
    "chore": "scoped_creator",
    "planner": "scoped_creator",
    "architect": "scoped_creator",
    "strategist": "scoped_creator",
    "verifier": "blinded_judge",
    "critic": "blinded_judge",
    "auditor": "blinded_judge",
    "breaker": "blinded_judge",
    "security": "blinded_judge",
    "synthesizer": "synthesizer",
}

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

#: Keys in a persona definition that attempt to assert capabilities.
_CAP_CLAIM_KEYS: tuple[str, ...] = (
    "can_manage",
    "can_write",
    "allow_write",
    "allow_write_by_default",
    "can_judge",
    "blinded_review",
    "allow_mutating_shell",
    "allow_mutating_shell_by_default",
    "allow_scoped_shell",
    "read_only",
)

_CAP_TARGET: dict[str, str] = {
    "can_manage": "can_manage",
    "can_write": "can_write",
    "allow_write": "can_write",
    "allow_write_by_default": "can_write",
    "can_judge": "can_judge",
    "blinded_review": "blinded_review",
    "allow_mutating_shell": "allow_mutating_shell",
    "allow_mutating_shell_by_default": "allow_mutating_shell",
    "allow_scoped_shell": "allow_mutating_shell",
}


def is_skeleton(name: Any) -> bool:
    return str(name or "").strip().lower() in SKELETONS


def skeleton_names() -> list[str]:
    return list(SKELETON_ORDER)


def _caps_from_spec(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "role_profile": spec["role_profile"],
        "hermes_role": spec["hermes_role"],
        "can_manage": bool(spec["can_manage"]),
        "can_write": bool(spec["can_write"]),
        "can_judge": bool(spec["can_judge"]),
        "read_only": bool(spec["read_only"]),
        "blinded_review": bool(spec["blinded_review"]),
        "scoped_write": bool(spec["scoped_write"]),
        "allow_mutating_shell": bool(spec["allow_mutating_shell"]),
        "allowed_toolsets": list(spec["allowed_toolsets"]),
        "allowed_path_globs": list(spec["allowed_path_globs"]),
    }


def skeleton_spec(name: Any) -> dict[str, Any] | None:
    """A deep copy of one skeleton spec (``None`` when the skeleton is unknown)."""
    raw = SKELETONS.get(str(name or "").strip().lower())
    if raw is None:
        return None
    out = _thaw(raw)
    out["capabilities"] = _caps_from_spec(out)
    return out


def skeleton_capabilities(name: Any) -> dict[str, Any] | None:
    """A fresh mutable copy of the skeleton's authoritative capabilities."""
    spec = skeleton_spec(name)
    return spec["capabilities"] if spec else None


def skeleton_for_role(role: Any) -> str | None:
    """Map a role/profile name onto one of the 5 skeletons (``None`` when unknown)."""
    key = str(role or "").strip().lower().lstrip("@")
    if not key:
        return None
    if key in SKELETONS:
        return key
    if key in _ROLE_TO_SKELETON:
        return _ROLE_TO_SKELETON[key]
    prof = _role_profile(key)
    if prof is None:
        return None
    caps = _caps_from_spec(SKELETONS[prof.name]) if prof.name in SKELETONS else None
    if caps is not None:
        return prof.name
    if bool(getattr(prof, "can_manage", False)):
        return "orchestrator"
    if bool(getattr(prof, "can_judge", False)):
        return "blinded_judge"
    if str(prof.name) == "synthesizer":
        return "synthesizer"
    if bool(getattr(prof, "allow_write_by_default", False)):
        return "scoped_creator"
    return "readonly_researcher"


def _role_profile(role: str) -> Any | None:
    """Resolve a canonical role profile without importing the bus facade."""
    try:
        from .._policies import profiles as _profiles  # type: ignore[import-not-found]

        return _profiles.resolve_role_profile(role, strict=True)
    except Exception:
        pass
    try:
        from _policies import profiles as _profiles  # type: ignore[no-redef]

        return _profiles.resolve_role_profile(role, strict=True)
    except Exception:
        pass
    for mod in list(sys.modules.values()):
        name = str(getattr(mod, "__name__", "") or "")
        if name.endswith("._policies.profiles") or name == "_policies.profiles":
            resolver = getattr(mod, "resolve_role_profile", None)
            if callable(resolver):
                try:
                    return resolver(role, strict=True)
                except Exception:
                    return None
    return None


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n", ""):
        return False
    return default


def _clean_name(raw: Any) -> str:
    return str(raw or "").strip().lstrip("@").strip().lower()


def _display_name(name: str, raw: Any = "") -> str:
    explicit = str(raw or "").strip()
    if explicit:
        return explicit[:128]
    return " ".join(part.capitalize() for part in re.split(r"[._-]+", name) if part)[:128]


def _normalize_mascot(raw: Any, skeleton: str, *, badge: Any = None) -> dict[str, str]:
    base = _thaw(SKELETONS[skeleton]["mascot"])
    if isinstance(raw, str) and raw.strip():
        raw = {"label": raw.strip()}
    if isinstance(raw, dict):
        for key in ("emoji", "label", "color", "badge"):
            if raw.get(key) is not None and str(raw.get(key)).strip():
                base[key] = str(raw.get(key)).strip()
    if badge is not None and str(badge).strip():
        base["label"] = str(badge).strip()
    label = str(base.get("label") or skeleton).strip()[:64]
    base["label"] = label
    base["badge"] = str(base.get("badge") or label).strip()[:64]
    emoji = str(base.get("emoji") or "🤖").strip()[:16]
    base["emoji"] = emoji
    color = str(base.get("color") or "#64748b").strip()
    base["color"] = color if _COLOR_RE.match(color) else "#64748b"
    base["skeleton_badge"] = str(_thaw(SKELETONS[skeleton]["mascot"]).get("emoji") or "🤖")
    return base


def _claim_violations(raw: dict[str, Any], skeleton: str) -> list[str]:
    """Every capability/role claim in *raw* that exceeds the bound skeleton."""
    spec = _thaw(SKELETONS[skeleton])
    violations: list[str] = []
    raw_caps = raw.get("capabilities")
    caps_claim: dict[str, Any] = raw_caps if isinstance(raw_caps, dict) else {}
    merged: dict[str, Any] = {**raw, **caps_claim}
    for key in _CAP_CLAIM_KEYS:
        if key not in merged:
            continue
        claimed = _as_bool(merged.get(key), default=False)
        if key == "read_only":
            if bool(spec["read_only"]) and not claimed:
                violations.append("read_only:false asks to widen a read-only skeleton")
            continue
        target = _CAP_TARGET.get(key, key)
        if claimed and not bool(spec.get(target, False)):
            violations.append(f"{key}: true exceeds skeleton {skeleton}")
    for key in ("role_profile", "role", "hermes_role"):
        val = str(merged.get(key) or "").strip().lower()
        if not val:
            continue
        if val in (str(spec["role_profile"]), str(spec["hermes_role"])):
            continue
        mapped = skeleton_for_role(val)
        if mapped is None or mapped != skeleton:
            violations.append(f"{key}: {val!r} is not confined to skeleton {skeleton}")
    return violations


def _read_yaml_or_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
    except OSError:
        return None
    if not raw.strip():
        return None
    if path.lower().endswith(".md"):
        match = re.match(r"^\ufeff?\s*---\s*\n(.*?)\n---\s*(?:\n|$)", raw, flags=re.DOTALL)
        if not match:
            return None
        raw = match.group(1)
    try:
        import yaml  # noqa: PLC0415 - optional dependency, host ships it

        return yaml.safe_load(raw)
    except Exception:
        pass
    try:
        return json.loads(raw)
    except Exception:
        return None


def _role_file(name: str, project_root: str = "") -> str:
    root = str(project_root or "").strip()
    if not root:
        return ""
    base = os.path.join(root, ".swarm", "roles")
    for candidate in (f"{name}.yaml", f"{name}.yml", f"{name}.md"):
        path = os.path.join(base, candidate)
        if os.path.isfile(path):
            return path
    return ""


def _persona_record(
    *,
    name: str,
    skeleton: str,
    display_name: str,
    domain: str,
    tagline: str,
    mascot: Any,
    badge: Any,
    source: str,
    rejected: list[str] | None = None,
) -> dict[str, Any]:
    spec = _thaw(SKELETONS[skeleton])
    caps = _caps_from_spec(spec)
    mascot_row = _normalize_mascot(mascot, skeleton, badge=badge)
    return {
        "ok": True,
        "name": name,
        "handle": f"@{name}",
        "display_name": display_name,
        "skeleton": skeleton,
        "role_profile": caps["role_profile"],
        "hermes_role": caps["hermes_role"],
        "capabilities": caps,
        "mascot": mascot_row,
        "badge": mascot_row["badge"],
        "domain": str(domain or "").strip()[:64],
        "tagline": str(tagline or "").strip()[:240],
        "summary": str(spec.get("summary") or ""),
        "source": source,
        "confinement": {
            "skeleton_locked": True,
            "skeleton": skeleton,
            "violations": [],
            "rejected_overrides": list(rejected or []),
            "note": "Capabilities are derived from the immutable skeleton; persona metadata cannot widen them.",
        },
    }


def cast_persona(
    spec: str | dict[str, Any],
    *,
    skeleton: str = "",
    mascot: Any = None,
    badge: Any = None,
    display_name: str = "",
    domain: str = "",
    tagline: str = "",
    project_root: str = "",
    strict: bool = True,
) -> dict[str, Any]:
    """Mint or resolve a persona bound strictly to one of the 5 security skeletons.

    *spec* may be a persona name/handle or a mapping with ``name``/``skeleton``/``mascot``
    metadata. When ``.swarm/roles/<name>.{yaml,md}`` exists its ``skeleton`` binds the persona
    and any capability escalation in that file is refused (``strict=True``).
    """
    raw_spec: dict[str, Any] = {}
    if isinstance(spec, dict):
        raw_spec = dict(spec)
        name = _clean_name(raw_spec.get("name") or raw_spec.get("persona") or raw_spec.get("handle"))
    else:
        name = _clean_name(spec)
    if not name or not _NAME_RE.match(name):
        return {
            "ok": False,
            "error": "a persona name (2-64 chars: lowercase letters, digits, '.', '_' or '-') is required",
            "error_code": "invalid_persona_name",
        }
    skel = str(skeleton or raw_spec.get("skeleton") or "").strip().lower()
    file_path = _role_file(name, project_root=project_root)
    file_data: dict[str, Any] = {}
    if file_path:
        parsed = _read_yaml_or_json(file_path)
        if isinstance(parsed, dict):
            file_data = parsed
        elif parsed is not None:
            return {
                "ok": False,
                "error": f"role file {file_path} must contain a mapping",
                "error_code": "role_file_invalid",
                "source": file_path.replace("\\", "/"),
            }
        else:
            return {
                "ok": False,
                "error": f"role file {file_path} could not be parsed",
                "error_code": "role_file_unreadable",
                "source": file_path.replace("\\", "/"),
            }
    file_skel = str(file_data.get("skeleton") or file_data.get("capability_skeleton") or "").strip().lower()
    if file_skel and skel and file_skel != skel:
        return {
            "ok": False,
            "error": f"persona {name!r} is bound to skeleton {file_skel!r}; {skel!r} conflicts with it",
            "error_code": "skeleton_conflict",
            "skeleton": file_skel,
        }
    skel = skel or file_skel
    if not skel and name in SKELETONS:
        skel = name
    if not skel:
        return {
            "ok": False,
            "error": f"persona {name!r} must declare one of the 5 skeletons: {', '.join(SKELETON_ORDER)}",
            "error_code": "skeleton_required",
            "known_skeletons": list(SKELETON_ORDER),
        }
    if skel not in SKELETONS:
        return {
            "ok": False,
            "error": f"unknown skeleton {skel!r} (expected one of: {', '.join(SKELETON_ORDER)})",
            "error_code": "unknown_skeleton",
            "known_skeletons": list(SKELETON_ORDER),
        }
    violations = _claim_violations(file_data, skel) + _claim_violations(raw_spec, skel)
    if violations:
        if strict:
            return {
                "ok": False,
                "error": (
                    f"persona {name!r} claims capabilities outside skeleton {skel!r}; "
                    "skeleton confinement refused the definition"
                ),
                "error_code": "skeleton_escalation_refused",
                "skeleton": skel,
                "violations": list(dict.fromkeys(violations)),
                "capabilities": skeleton_capabilities(skel),
                "persona": name,
            }
    merged_meta = {**file_data, **raw_spec}
    return _persona_record(
        name=name,
        skeleton=skel,
        display_name=_display_name(name, display_name or merged_meta.get("display_name") or merged_meta.get("title")),
        domain=domain or str(merged_meta.get("domain") or ""),
        tagline=tagline or str(merged_meta.get("tagline") or merged_meta.get("summary") or ""),
        mascot=mascot if mascot is not None else (merged_meta.get("mascot") if merged_meta.get("mascot") is not None else merged_meta.get("badge")),
        badge=badge,
        source=file_path.replace("\\", "/") if file_path else "builtin",
        rejected=violations,
    )


def mint_persona(name: str, *, skeleton: str, **kwargs: Any) -> dict[str, Any]:
    """Convenience wrapper for ``cast_persona(name, skeleton=..., project_root=...)``."""
    return cast_persona(name, skeleton=skeleton, **kwargs)


def resolve_persona(spec: str | dict[str, Any], *, project_root: str = "", skeleton: str = "") -> dict[str, Any]:
    """Resolve a persona from ``.swarm/roles/`` or mint it from its bound skeleton."""
    return cast_persona(spec, skeleton=skeleton, project_root=project_root)


def validate_persona(persona: Any) -> dict[str, Any]:
    """Verify a persona record still matches its skeleton's immutable capabilities."""
    if not isinstance(persona, dict):
        return {"ok": False, "error": "persona must be a mapping", "violations": []}
    name = _clean_name(persona.get("name") or persona.get("handle"))
    skel = str(persona.get("skeleton") or "").strip().lower()
    if skel not in SKELETONS:
        return {"ok": False, "error": f"persona {name!r} has unknown skeleton {skel!r}", "violations": ["unknown skeleton"]}
    expected = skeleton_capabilities(skel)
    assert expected is not None
    caps = persona.get("capabilities") if isinstance(persona.get("capabilities"), dict) else {}
    violations: list[str] = []
    for cap in ("can_manage", "can_write", "can_judge", "read_only", "blinded_review", "scoped_write", "allow_mutating_shell"):
        if cap in caps and _as_bool(caps.get(cap)) != bool(expected.get(cap)):
            violations.append(f"capability {cap}={caps.get(cap)!r} exceeds skeleton {skel}={expected.get(cap)!r}")
    if caps.get("role_profile") and str(caps.get("role_profile")) != str(expected["role_profile"]):
        violations.append(f"role_profile {caps.get('role_profile')!r} is not confined to skeleton {skel}")
    if persona.get("role_profile") and str(persona.get("role_profile")) != str(expected["role_profile"]):
        violations.append(f"role_profile {persona.get('role_profile')!r} is not confined to skeleton {skel}")
    return {
        "ok": not violations,
        "persona": name,
        "skeleton": skel,
        "violations": violations,
        "capabilities": expected,
    }


def cast_director(
    requests: list[Any] | tuple[Any, ...] | None,
    *,
    goal: str = "",
    project_root: str = "",
    default_skeleton: str = "",
) -> dict[str, Any]:
    """Turn-0 Casting Director: mint every requested persona against the 5 skeletons."""
    cast: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for item in list(requests or []):
        spec: dict[str, Any]
        if isinstance(item, str):
            spec = {"name": item}
        elif isinstance(item, dict):
            spec = dict(item)
        else:
            errors.append({"ok": False, "error": "cast entry must be a name or mapping", "error_code": "invalid_cast_entry"})
            continue
        if not spec.get("skeleton") and default_skeleton:
            spec["skeleton"] = default_skeleton
        res = cast_persona(spec, project_root=project_root)
        if res.get("ok"):
            cast.append(res)
        else:
            errors.append({"name": spec.get("name") or spec.get("persona") or "", **res})
    return {
        "ok": not errors,
        "goal": str(goal or "").strip()[:400],
        "cast": cast,
        "errors": errors,
        "skeletons": list(SKELETON_ORDER),
        "count": len(cast),
    }


def _role_profile_caps(role: str) -> dict[str, Any] | None:
    """Map an arbitrary role to the skeleton capabilities it would hold (None if unknown)."""
    skel = skeleton_for_role(role)
    return skeleton_capabilities(skel) if skel else None


def cast_for_workflow(template: dict[str, Any], *, project_root: str = "", goal: str = "") -> dict[str, Any]:
    """Cast every persona/skeleton a workflow declares and confine each step's effective role.

    A step's ``persona`` binds its capabilities. If the step also names a ``role`` that would
    grant more than the persona's skeleton, the skeleton wins and the step is recorded as
    clamped (never escalated); non-cast steps keep their declared role.
    """
    if not isinstance(template, dict):
        return {"ok": False, "error": "template must be a mapping", "cast": [], "errors": []}
    template_cast: list[dict[str, Any]] = []
    template_by_name: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, Any]] = []
    for item in template.get("cast") or []:
        res = cast_persona(item, project_root=project_root)
        if res.get("ok"):
            template_cast.append(res)
            template_by_name[res["name"]] = res
        else:
            errors.append(res)
    casts: list[dict[str, Any]] = []
    for step in template.get("steps") or []:
        if not isinstance(step, dict):
            continue
        step_name = str(step.get("name") or "")
        persona_name = str(step.get("persona") or "").strip().lstrip("@")
        declared_skel = str(step.get("skeleton") or "").strip().lower()
        declared_role = str(step.get("role") or "").strip().lower()
        if not persona_name and not declared_skel:
            casts.append(
                {
                    "ok": True,
                    "step": step_name,
                    "skeleton": "",
                    "role_profile": declared_role or "coder",
                    "cast": False,
                    "capabilities": _role_profile_caps(declared_role) or {},
                }
            )
            continue
        if persona_name:
            known = template_by_name.get(persona_name)
            if known is not None and (not declared_skel or declared_skel == known["skeleton"]):
                res = known
            elif known is not None and declared_skel and declared_skel != known["skeleton"]:
                res = {
                    "ok": False,
                    "error": f"step skeleton {declared_skel!r} conflicts with declared persona {persona_name!r} skeleton {known['skeleton']!r}",
                    "error_code": "skeleton_conflict",
                }
            else:
                res = cast_persona(persona_name, skeleton=declared_skel, project_root=project_root)
        else:
            res = cast_persona(
                f"{declared_skel}_{step_name}".lower().replace(" ", "_") if step_name else declared_skel,
                skeleton=declared_skel,
                project_root=project_root,
            )
        if not res.get("ok"):
            errors.append({"step": step_name, **res})
            continue
        skel_caps = res["capabilities"]
        effective_role = str(skel_caps["role_profile"])
        clamped = False
        if declared_role and declared_role not in (effective_role, str(skel_caps["hermes_role"])):
            # Compare declared role capabilities with the skeleton; wider claims are clamped.
            declared_caps = _role_profile_caps(declared_role) or {}
            wider = any(
                bool(declared_caps.get(cap)) and not bool(skel_caps.get(cap))
                for cap in ("can_manage", "can_write", "can_judge", "blinded_review", "allow_mutating_shell")
            )
            if wider or declared_role != effective_role:
                clamped = True
        casts.append(
            {
                "ok": True,
                "step": step_name,
                "persona": res.get("handle") or f"@{res['name']}",
                "persona_name": res["name"],
                "skeleton": res["skeleton"],
                "role_profile": effective_role,
                "declared_role": declared_role,
                "role_clamped": clamped,
                "cast": True,
                "capabilities": dict(skel_caps),
                "mascot": res.get("mascot") or {},
            }
        )
    return {
        "ok": not errors,
        "workflow": str(template.get("name") or ""),
        "goal": str(goal or "").strip()[:400],
        "template_cast": template_cast,
        "casts": casts,
        "errors": errors,
        "count": len(casts),
    }
