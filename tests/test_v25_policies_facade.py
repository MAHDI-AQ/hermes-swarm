"""V25.2c — ``policies.py`` is a <=150-line facade over the cohesive ``_policies`` package.

Locks the split's contract: every former symbol still resolves, role/config data is
byte-for-byte the same, the facade works in package *and* bare import modes, and
``pytest.MonkeyPatch`` mutations reach the owning submodule (and undo cleanly).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from _kit import PLUGIN_DIR, load

policies = load("policies")
POLICIES_PKG = policies._FACADE_SUBMODULES  # (profiles, aliases, config, capability)
profiles_mod, aliases_mod, config_mod, capability_mod = POLICIES_PKG

# Symbols the rest of the plugin and the test bank import off ``policies``.
REQUIRED_SYMBOLS = (
    # role profiles & resolution
    "RoleProfile",
    "ROLE_PROFILES",
    "CANONICAL_ROLES",
    "MODEL_TIERS",
    "COORDINATOR_HELPER_ROLES",
    "resolve_role_profile",
    "get_role_profile",
    "is_coordinator_role",
    "is_leaf_role",
    # aliases
    "ROLE_ALIASES",
    "normalize_avatar_role",
    # config
    "DEFAULT_MAX_ATTEMPTS",
    "CONFIG_CHOICES",
    "CONFIG_DEFAULTS",
    "set_record_globs",
    "record_globs",
    # capability / write policy
    "EffectiveWritePolicy",
    "EffectiveCapabilities",
    "resolve_effective_write_policy",
    "resolve_effective_capabilities",
    "match_path_glob",
    "is_publish_path_allowed",
    "intersect_toolsets",
    "resolve_child_toolsets",
    "disallowed_parent_mcp_toolsets",
    "infer_model_family",
    "select_cross_family_judge_model",
    # privates other modules/tests touch
    "_COORDINATOR_COORD_GLOBS",
    "_LOCALIZATION_GLOBS",
    "_DEFAULT_RECORD_GLOBS",
    "_RECORD_GLOBS_OVERRIDE",
    "_coerce_str_tuple",
    "_is_coord_doc_name",
)


def test_facade_is_thin_and_submodules_are_cohesive():
    facade_lines = len((PLUGIN_DIR / "policies.py").read_text(encoding="utf-8").splitlines())
    assert facade_lines <= 150, f"policies.py facade is {facade_lines} lines (cap 150)"
    # v27 §0.1 retracts the old "no module over 1,100 lines" rule: modules are organized by
    # cohesive domain ownership, never by an arbitrary line-count ceiling (an LLM agent that must
    # hit a number starts deleting safety checks). What still matters is that every submodule is a
    # real, importable unit that documents the one domain it owns.
    for mod in POLICIES_PKG:
        path = Path(mod.__file__)
        assert (mod.__doc__ or "").strip(), f"{path.name} lost its domain docstring"
    assert [Path(m.__file__).name for m in POLICIES_PKG] == [
        "profiles.py",
        "aliases.py",
        "config.py",
        "capability.py",
    ]


def test_public_and_private_symbols_all_resolve():
    missing = [name for name in REQUIRED_SYMBOLS if not hasattr(policies, name)]
    assert missing == []

    # Nothing an owning submodule exports may go missing from the facade surface.
    owned = {
        name
        for mod in POLICIES_PKG
        for name in vars(mod)
        if not (name.startswith("__") and name.endswith("__")) and name != "annotations"
    }
    absent = sorted(name for name in owned if not hasattr(policies, name))
    assert absent == []
    assert set(REQUIRED_SYMBOLS) <= set(dir(policies))


def test_role_profile_and_alias_counts_and_identity():
    assert len(policies.ROLE_PROFILES) == 31
    assert len(policies.ROLE_ALIASES) == 125
    assert policies.CANONICAL_ROLES == tuple(policies.ROLE_PROFILES)
    assert policies.ROLE_PROFILES is profiles_mod.ROLE_PROFILES
    assert policies.ROLE_ALIASES is aliases_mod.ROLE_ALIASES

    # Every alias resolves to a canonical profile, in both resolver paths.
    assert {policies.resolve_role_profile(a).name for a in policies.ROLE_ALIASES} <= set(policies.ROLE_PROFILES)
    for alias in ("orchestrator", "scribe", "janitor", "roadmap", "analytics", "leaf", "qa", "l10n", "merger"):
        canonical = policies.ROLE_ALIASES[alias]
        assert policies.resolve_role_profile(alias, strict=True).name == canonical
        assert policies.normalize_avatar_role(alias) == canonical
    assert policies.normalize_avatar_role("metadata-verifier") == "verifier"
    assert policies.get_role_profile is policies.resolve_role_profile


def test_config_choices_and_defaults_parity():
    assert policies.CONFIG_CHOICES is config_mod.CONFIG_CHOICES
    assert policies.CONFIG_DEFAULTS is config_mod.CONFIG_DEFAULTS
    expected_keys = {
        "default_topology",
        "qa_gate_mode",
        "mascot_motion",
        "default_members_density",
        "isolation_mode",
        "tier3_overnight_policy",
        "activation_mode",
        "claims_enforce",
        "sandbox_backend",
        "profile",
        "interaction_mode",
        "proactive_suggestions",
        "ui_placement",
        "rsi_mode",
    }
    assert expected_keys <= set(policies.CONFIG_CHOICES)
    # Every configurable key has a default, and every default is a legal choice.
    for key, choices in policies.CONFIG_CHOICES.items():
        assert key in policies.CONFIG_DEFAULTS, key
        assert policies.CONFIG_DEFAULTS[key] in choices, key
    assert policies.DEFAULT_MAX_ATTEMPTS == 2
    assert policies.CONFIG_DEFAULTS["retention_days"] == 14
    assert policies.CONFIG_DEFAULTS["max_concurrent_children"] == 16
    assert policies.CONFIG_DEFAULTS["record_globs"] == ""


def test_role_profile_objects_round_trip_through_capability_code():
    prof = policies.resolve_role_profile("coder", strict=True)
    assert isinstance(prof, policies.RoleProfile)
    eff = policies.resolve_effective_write_policy(prof, allowed_paths=["src/**"])
    assert eff.profile_name == "coder"
    assert eff.can_write is True
    assert "src/**" in eff.write_paths
    caps = policies.resolve_effective_capabilities(prof, allowed_paths=["src/**"])
    assert caps.profile_name == "coder"
    assert caps.read_only is False
    # Coordinator stays clamped to coordination docs unless code writes are allowed.
    coord = policies.resolve_effective_write_policy("coordinator", allowed_paths=[f"{PLUGIN_DIR}/docs/.."])
    assert coord.clamped is True
    assert coord.can_write is True
    assert any(path.endswith("docs/**") for path in coord.write_paths)
    assert not any(path.strip("/") == "**" for path in coord.write_paths)


def test_monkeypatch_setattr_reaches_the_owning_submodule_and_undoes(monkeypatch):
    sentinel = policies.resolve_role_profile("verifier", strict=True)
    real = policies.resolve_role_profile

    monkeypatch.setattr(policies, "resolve_role_profile", lambda name, **kw: sentinel)
    assert profiles_mod.resolve_role_profile is not real
    assert profiles_mod.resolve_role_profile("coder") is sentinel
    # Internal cross-submodule calls resolve through the patched owner.
    assert capability_mod._profiles.resolve_role_profile("coder") is sentinel
    monkeypatch.undo()

    assert policies.resolve_role_profile is real
    assert profiles_mod.resolve_role_profile("coder").name == "coder"
    assert policies.resolve_role_profile("coder").name == "coder"


def test_monkeypatch_mirror_duplicates_are_written_and_undone(monkeypatch):
    # ``RoleProfile`` is imported by capability for annotations: owner + mirror.
    assert "RoleProfile" in vars(profiles_mod) and "RoleProfile" in vars(capability_mod)
    monkeypatch.setattr(policies, "RoleProfile", "sentinel")
    assert profiles_mod.RoleProfile == "sentinel"
    assert capability_mod.RoleProfile == "sentinel"
    monkeypatch.undo()
    assert profiles_mod.RoleProfile is policies.RoleProfile
    assert capability_mod.RoleProfile is policies.RoleProfile


def test_live_scalar_record_globs_propagates(monkeypatch):
    policies.set_record_globs("")
    assert policies.record_globs() == (".swarm/**",)
    monkeypatch.setattr(policies, "_RECORD_GLOBS_OVERRIDE", (".swarm/**", "custom/**"))
    assert config_mod._RECORD_GLOBS_OVERRIDE == (".swarm/**", "custom/**")
    assert policies._RECORD_GLOBS_OVERRIDE == (".swarm/**", "custom/**")
    # The capability module reads the live config scalar, not an import-time copy.
    assert "custom/**" in policies.resolve_effective_write_policy("coder", allowed_paths=["src/**"]).write_paths
    monkeypatch.undo()
    assert policies._RECORD_GLOBS_OVERRIDE is None
    assert policies.record_globs() == (".swarm/**",)

    # set_record_globs() mutating the submodule global stays visible through the facade.
    policies.set_record_globs("Evidence/**, Claims/**")
    try:
        assert policies.record_globs() == ("Evidence/**", "Claims/**")
        assert "Claims/**" in policies.resolve_effective_write_policy("coder", allowed_paths=["src/**"]).write_paths
    finally:
        policies.set_record_globs("")
    assert policies._RECORD_GLOBS_OVERRIDE is None


def test_bare_path_import_matches_package_import():
    """The dashboard loads ``policies.py`` by path with no package context."""
    code = (
        "import policies, json\n"
        "print(json.dumps({\n"
        "    'profiles': len(policies.ROLE_PROFILES),\n"
        "    'aliases': len(policies.ROLE_ALIASES),\n"
        "    'choices': sorted(policies.CONFIG_CHOICES),\n"
        "    'resolve': policies.resolve_role_profile('orchestrator').name,\n"
        "    'avatar': policies.normalize_avatar_role('scribe'),\n"
        "    'write': policies.resolve_effective_write_policy('coder', allowed_paths=['src/**']).can_write,\n"
        "    'facade': type(policies).__name__,\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(PLUGIN_DIR),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    import json

    bare = json.loads(proc.stdout.strip().splitlines()[-1])
    assert bare == {
        "profiles": len(policies.ROLE_PROFILES),
        "aliases": len(policies.ROLE_ALIASES),
        "choices": sorted(policies.CONFIG_CHOICES),
        "resolve": "coordinator",
        "avatar": "secretary",
        "write": True,
        "facade": "_PoliciesFacadeModule",
    }


def test_private_helpers_keep_their_behavior():
    assert policies._is_coord_doc_name("rubric.md") is True
    assert policies._is_coord_doc_name("module.py") is False
    assert policies._coerce_str_tuple("a, b") == ("a", "b")
    assert policies._coerce_str_tuple('["a", "b"]') == ("a", "b")
    assert policies.match_path_glob("docs/guide/x.md", "docs/**") is True
    assert policies.match_path_glob("src/x.py", "docs/**") is False
    assert policies.infer_model_family("google/gemini-3-pro") == "gemini"
    assert (
        policies.select_cross_family_judge_model("gemini", ["google/gemini-3-pro", "anthropic/claude-sonnet-4"])
        == "anthropic/claude-sonnet-4"
    )
    assert policies.resolve_child_toolsets("coordinator") == (
        "swarm-leaf",
        "swarm-collab",
        "skills",
        "swarm-manage",
        "file",
        "terminal",
    )
