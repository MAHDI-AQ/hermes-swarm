"""Row 44 — Wave 28.21C multi-profile repo lock, en/ar RTL locales and cockpit a11y.

* the cross-profile repo lock (``.git/hermes-swarm.lock`` + temp mirror) lets the same
  pid/profile re-enter, refuses a competing profile (``work`` vs ``bot``) with holder identity,
  releases cleanly, and reaps a dead-PID stale lock;
* the manifest declares ``provides_locales`` (en + ar RTL), both catalogs have identical keys
  with non-empty strings, Arabic carries ``rtl: true`` and translated cockpit labels, and the
  installer parity check accepts the repo packs and rejects drift;
* the desktop keyboard layer implements ``j/k/r/a/u/1-5/Esc`` without firing while typing,
  ships ARIA/roving-tabindex attributes, exposes the shortcut hints in EN and AR, and the
  committed bundle carries the same contract.
"""

from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

import yaml
from _kit import load

from ..harness import git, write_text
from .base import Case, Scenario, as_json

lineage = load("_bus.lineage")


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="cross-profile lock, RTL locales and keyboard a11y verified",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def _flat(node, prefix: str = "", out: dict | None = None) -> dict:
    out = {} if out is None else out
    if isinstance(node, dict):
        for k, v in node.items():
            _flat(v, f"{prefix}.{k}" if prefix else str(k), out)
    else:
        out[prefix] = node
    return out


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship multi-profile locking, locales and a11y", paths=["README.md"], profile="P5")

    plugin_dir = Path(__file__).resolve().parents[3]
    repo_root = plugin_dir
    desktop = plugin_dir / "desktop"

    # ── cross-profile repo lock: work vs bot ─────────────────────────────────
    tmp_root = room.tmp / "tmpdir"
    tmp_root.mkdir(parents=True, exist_ok=True)
    prev_env = {k: os.environ.get(k) for k in ("TMPDIR", "TEMP", "TMP")}
    try:
        for k in prev_env:
            os.environ[k] = str(tmp_root)
        paths = lineage.cross_profile_lock_paths(room.project)
        case.extras["lock_paths"] = {"git_lock": paths["git_lock"].name, "temp_lock": paths["temp_lock"].name}
        case.check("lock_paths_live_in_git_and_temp_mirror", paths["git_lock"] == room.project / ".git" / "hermes-swarm.lock" and paths["temp_lock"].name == f"{paths['key']}.lock" and paths["temp_lock"].parent.name == "hermes-swarm-locks", as_json({k: str(v) for k, v in paths.items()})[:300])
        case.check("load_root_config_is_mapping", isinstance(lineage.load_root_config(), dict), str(type(lineage.load_root_config())))

        with lineage.cross_profile_repo_lock(room.project, profile="work", owner=room.owner, timeout_s=1.0) as held:
            case.check("same_profile_lock_acquired", held.get("acquired") is True and held.get("profile") == "work", as_json(held)[:250])
            case.check("lock_files_and_metadata_written", paths["git_lock"].is_file() and paths["temp_lock"].is_file(), "lock files exist")
            meta = json.loads(paths["git_lock"].read_text(encoding="utf-8"))
            case.check("lock_metadata_names_profile_and_pid", meta.get("profile") == "work" and int(meta.get("pid") or 0) > 0, as_json(meta)[:250])
            live = lineage.cross_profile_lock_status(room.project)
            case.check("lock_status_reports_live_holder", live.get("held") is True and live.get("live") is True and live.get("holder", {}).get("profile") == "work", as_json(live)[:300])
            with lineage.cross_profile_repo_lock(room.project, profile="work", timeout_s=0.5) as again:
                case.check("same_pid_profile_is_reentrant", again.get("reentrant") is True, as_json(again)[:250])
            refused_error = None
            try:
                with lineage.cross_profile_repo_lock(room.project, profile="bot", timeout_s=0.15):
                    pass
            except lineage.CrossProfileRepoLockError as exc:
                refused_error = exc
            case.check("competing_profile_is_refused_with_holder", refused_error is not None and refused_error.holder.get("profile") == "work" and refused_error.paths.get("same_profile") is False, str(refused_error)[:300])
        case.check("lock_released_cleanly", not paths["git_lock"].exists() and not paths["temp_lock"].exists() and lineage.cross_profile_lock_status(room.project).get("held") is False, "released")
        paths["git_lock"].write_text(
            json.dumps({"pid": 99999999, "profile": "bot", "ts": time.time()}), encoding="utf-8"
        )
        with lineage.cross_profile_repo_lock(room.project, profile="work", timeout_s=0.5) as reaped:
            case.check("dead_pid_stale_lock_is_reaped", reaped.get("acquired") is True and json.loads(paths["git_lock"].read_text(encoding="utf-8")).get("profile") == "work", as_json(reaped)[:250])
        case.check("reaped_lock_released_after_exit", not paths["git_lock"].exists(), str(paths["git_lock"]))
    finally:
        for k, v in prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ── locales: en + ar RTL, manifest parity, installer verification ────────
    manifest = yaml.safe_load((plugin_dir / "plugin.yaml").read_text(encoding="utf-8"))
    raw_locales = manifest["provides_locales"]
    ids = [entry["id"] for entry in raw_locales]
    meta_by_id = {entry["id"]: entry for entry in raw_locales}
    case.check("manifest_declares_en_and_ar_locales", ids == ["en", "ar"], as_json(ids))
    case.check("manifest_marks_arabic_rtl_and_endonym", meta_by_id["ar"]["rtl"] is True and bool(meta_by_id["ar"].get("endonym")) and meta_by_id["en"]["rtl"] is False, as_json(meta_by_id)[:300])
    try:
        from hermes_cli.plugins_manifest import parse_provides_locales

        parsed_ids, parsed_meta = parse_provides_locales(raw_locales, "hermes-swarm")
        case.check("host_locale_parser_accepts_manifest", parsed_ids == ["en", "ar"] and parsed_meta["ar"]["rtl"] is True, as_json(parsed_ids))
    except Exception as exc:
        case.note(f"host parse_provides_locales unavailable here: {type(exc).__name__}")

    catalogs: dict[str, dict] = {}
    for lid in ids:
        # Wave 29.5: `locales/` stays a host-compatible (possibly empty) pack; the plugin-owned
        # Cockpit strings that used to live there are now in `i18n/<lid>.yaml` and registered via
        # `ctx.register_locale`, so parity/translation is checked against the i18n catalog.
        host_doc = yaml.safe_load((plugin_dir / "locales" / f"{lid}.yaml").read_text(encoding="utf-8"))
        case.check(f"host_locale_{lid}_is_mapping", isinstance(host_doc, dict), type(host_doc).__name__)
        i18n_doc = yaml.safe_load((plugin_dir / "i18n" / f"{lid}.yaml").read_text(encoding="utf-8"))
        flat = _flat(i18n_doc)
        case.check(f"locale_{lid}_strings_non_empty", bool(flat) and all(isinstance(v, str) and v for v in flat.values()), f"{len(flat)} keys")
        catalogs[lid] = flat
    case.check("locale_catalogs_have_matching_keys", set(catalogs.get("en", {})) == set(catalogs.get("ar", {})) and bool(catalogs.get("ar")), "en/ar key parity")
    case.check("arabic_catalog_carries_rtl_and_translation", "rtl: true" in (plugin_dir / "i18n" / "ar.yaml").read_text(encoding="utf-8") and "سرب" in str(catalogs["ar"].get("swarm.cockpit.title") or ""), str(catalogs["ar"].get("swarm.cockpit.title")))

    install_script = repo_root / "scripts" / "install.py"
    if install_script.is_file():
        spec = importlib.util.spec_from_file_location("install_script_2823b44", install_script)
        install_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(install_mod)
        issues: list[str] = []
        verified = install_mod._verify_locale_packs(plugin_dir, manifest, issues)
        case.check("installer_locale_parity_accepts_repo_packs", verified == 2 and issues == [], f"verified={verified} issues={issues}")
        bad_root = room.tmp / "broken-locales"
        (bad_root / "locales").mkdir(parents=True, exist_ok=True)
        for lid in ("en", "ar"):
            (bad_root / "locales" / f"{lid}.yaml").write_text(
                (plugin_dir / "locales" / f"{lid}.yaml").read_text(encoding="utf-8"), encoding="utf-8"
            )
        broken_issues: list[str] = []
        install_mod._verify_locale_packs(bad_root, {"provides_locales": [{"id": "en", "rtl": False}, {"id": "ar", "rtl": False}]}, broken_issues)
        case.check("installer_locale_parity_rejects_wrong_rtl_flag", any("rtl: true" in item for item in broken_issues), as_json(broken_issues)[:300])
        missing_issues: list[str] = []
        install_mod._verify_locale_packs(bad_root, {"provides_locales": ["en", "fr"]}, missing_issues)
        case.check("installer_locale_parity_rejects_missing_pack", any("fr" in item and "missing" in item for item in missing_issues), as_json(missing_issues)[:300])
    else:
        case.note("scripts/install.py retired in unified Marketplace package; parity verified via plugin.yaml + i18n/{en,ar}.yaml above")

    # ── keyboard a11y j/k/r/a/u/1-5/Esc + ARIA in source and bundle ───────────
    desktop_src = plugin_dir / "desktop-src"
    keyboard = (desktop_src / "src" / "10z-keyboard.js").read_text(encoding="utf-8")
    panel = (desktop_src / "src" / "11-panel.js").read_text(encoding="utf-8")
    chrome = (desktop_src / "src" / "07a-overview-chrome.js").read_text(encoding="utf-8")
    i18n = (desktop_src / "src" / "13-i18n.js").read_text(encoding="utf-8")
    bundle = (desktop / "plugin.js").read_text(encoding="utf-8")
    case.check("keyboard_shortcut_keys_cover_jkrau_1to5_esc", "COCKPIT_SHORTCUT_KEYS" in keyboard and all(f"'{k}'" in keyboard for k in ("j", "k", "r", "a", "u", "Escape")) and all(f"'{k}'" in keyboard for k in ("1", "2", "3", "4", "5")), "COCKPIT_SHORTCUT_KEYS")
    case.check("keyboard_guard_ignores_typing_and_modifiers", "isEditableTarget(event.target)" in keyboard and "ctrlKey" in keyboard and "metaKey" in keyboard and "altKey" in keyboard, "editable/modifier guard")
    case.check("shortcut_resolver_binds_expected_actions", "type: 'tab.step'" in keyboard and "type: 'refresh'" in keyboard and "type: 'palette'" in keyboard and "type: 'scope.up'" in keyboard and "type: 'escape'" in keyboard and "type: 'tab.select'" in keyboard, "resolver actions")
    case.check("roving_tablist_rtl_navigation_resolver", "resolveTablistNavigation" in keyboard and "rtl ? -1 : 1" in keyboard, "rtl roving tabs")
    case.check("panel_exposes_a11y_marker_and_aria_shortcuts", "'data-hsw-a11y': 'shortcuts+aria'" in panel and "aria-keyshortcuts" in chrome, "a11y markers")
    case.check("shortcut_hints_localised_in_en_and_ar", "shortcutsHint" in i18n and "j / k" in i18n and "اختصارات لوحة المفاتيح" in i18n, "en/ar hints")
    case.check("committed_bundle_carries_a11y_contract", "data-hsw-a11y" in bundle and "COCKPIT_SHORTCUT_KEYS" in bundle and "shortcutsHint" in bundle, "bundle parity")
    case.check("rtl_direction_resolver_in_bundle", "isRtlLocale" in bundle and "resolveTextDir" in bundle, "direction resolver")

    _settle(room, case)


SCENARIO = Scenario(
    number=44,
    title="Cross-profile repo lock refuses work vs bot collisions, en/ar RTL locale packs validate and j/k/r/a/u/1-5/Esc a11y ships",
    row="Wave 28.21 Multi-Profile, Locales & a11y (cross-profile load_root_config() repo lock preventing -p work vs -p bot collisions, provides_locales en+ar RTL validation, keyboard j/k/r/a/u/1-5/Esc + ARIA a11y)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)
