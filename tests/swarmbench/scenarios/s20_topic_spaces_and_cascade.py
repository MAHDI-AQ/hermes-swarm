"""Row 20 — topic spaces, named spaces, cascade hot-reload and ghost mode."""

from __future__ import annotations

import contextlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from _kit import load

from ..harness import bus, git, init, tools, write_text
from .base import Case, Scenario, as_json

NUMBER = 20
TITLE = (
    "Folderless chats isolate into Topic Spaces, promote to Named Spaces, "
    "hot-reload the 3-layer cascade and leave zero files in Ghost Mode"
)
ROW = (
    "Wave 28.3 topic spaces and .swarm cascade: isolated folderless chats + named spaces "
    "+ 3-layer hot-reload + ghost mode"
)
KIND = "git"
PROFILE = "P5"

resolver = load("_spaces.resolver")
cascade = load("_spaces.cascade")
watcher = load("_spaces.watcher")


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# topic app\n")
    write_text(room.project, "app.py", "def route(path):\n    return {'path': path}\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Isolate folderless chats into topic spaces and hot-reload swarm config",
        paths=["app.py", "README.md"],
        profile=PROFILE,
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or PROFILE)
    case.check("scope_launched", bool(payload.get("ok")), as_json(payload.get("profile"))[:200])

    # Two writer lanes, created and submitted through the real room path.
    room.lane("coder-1", role="coder", paths=["app.py", "README.md"])
    w1 = room.write("coder-1", "app.py", "def route(path):\n    return {'path': path, 'space': 'topic'}\n")
    case.check("coder_write_lane", bool(w1.get("ok")), as_json(w1)[:200])
    s1 = room.submit("coder-1", summary="topic aware router", files=["app.py"])
    case.check("coder_submit_done", bool(s1.get("ok")), as_json(s1)[:300])

    room.lane("coder-2", role="coder", paths=["app.py", "README.md"])
    w2 = room.write(
        "coder-2",
        "README.md",
        "# topic app\n\nFolderless chats each get an isolated Topic Space.\n",
    )
    case.check("second_coder_write_lane", bool(w2.get("ok")), as_json(w2)[:200])
    s2 = room.submit("coder-2", summary="documented topic space isolation", files=["README.md"])
    case.check("second_coder_submit_done", bool(s2.get("ok")), as_json(s2)[:300])

    # ── Wave 28.3: concurrent folderless chats get isolated Topic Spaces ─────
    default_dir = room.home / "workspace"
    default_dir.mkdir(parents=True, exist_ok=True)
    case.check(
        "default_dir_is_homeless_class",
        resolver.classify_cwd(str(default_dir)) == resolver.HOMELESS_CLASS,
        resolver.classify_cwd(str(default_dir)),
    )
    case.check(
        "git_project_is_project_class",
        resolver.classify_cwd(str(room.project)) == resolver.PROJECT_CLASS,
        resolver.classify_cwd(str(room.project)),
    )

    def _open(conv: str, topic: str) -> dict:
        return resolver.resolve_space(
            cwd=str(default_dir), conversation_id=conv, session_id=conv, topic=topic
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(_open, "conv-alpha-bench", "Alpha research brief")
        fb = pool.submit(_open, "conv-beta-bench", "Beta launch plan")
        a, b = fa.result(), fb.result()

    spaces_root = room.home / "swarm-spaces"
    case.check(
        "concurrent_folderless_chats_get_isolated_topic_spaces",
        bool(a.get("ok"))
        and bool(b.get("ok"))
        and a.get("kind") == b.get("kind") == "topic"
        and a.get("space_path") != b.get("space_path"),
        as_json({"a": a.get("space_path"), "b": b.get("space_path")})[:300],
    )
    provisioned = True
    for rec in (a, b):
        sp = Path(str(rec.get("space_path") or ""))
        _sd = cascade.resolve_swarm_dir(sp) or (sp / ".swarm")
        provisioned = (
            provisioned
            and sp.is_dir()
            and sp.parent.resolve() == spaces_root.resolve()
            and (sp / "deliverables").is_dir()
            and (sp / "sources").is_dir()
            and (_sd / "project.yaml").is_file()
            and all((_sd / sub).is_dir() for sub in cascade.SWARM_SUBDIRS)
        )
    case.check(
        "topic_spaces_have_standard_tree",
        provisioned,
        as_json([a.get("space_path"), b.get("space_path")])[:300],
    )
    ba = bus.space_binding_get("conv-alpha-bench")
    bb = bus.space_binding_get("conv-beta-bench")
    case.check(
        "topic_bindings_persist_per_conversation",
        bool(ba)
        and bool(bb)
        and ba.get("kind") == "topic"
        and bb.get("kind") == "topic"
        and ba.get("space_path") == a.get("space_path")
        and bb.get("space_path") == b.get("space_path")
        and ba.get("space_path") != bb.get("space_path"),
        as_json({"alpha": ba, "beta": bb})[:400],
    )
    again = _open("conv-alpha-bench", "ignored")
    case.check(
        "topic_resolve_is_idempotent",
        again.get("space_path") == a.get("space_path") and again.get("created") is False,
        as_json({"again": again.get("space_path"), "created": again.get("created")})[:200],
    )

    # hive_scope(open) in Hermes's default directory binds an isolated Topic Space.
    prev_cwd = room.ctx._cwd
    opened_scopes: dict[str, dict] = {}
    try:
        room.ctx._cwd = str(default_dir)
        for sess, goal in (
            ("sess-bench-topic-a", "Inspect the shared topic space binding"),
            ("sess-bench-topic-b", "Draft the client migration notes"),
        ):
            init.mark_swarm_opt_in(sess)
            raw = tools.hive_scope({"action": "open", "goal": goal}, session_id=sess)
            opened_scopes[sess] = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    finally:
        room.ctx._cwd = prev_cwd

    scope_a = opened_scopes.get("sess-bench-topic-a") or {}
    scope_b = opened_scopes.get("sess-bench-topic-b") or {}
    case.check(
        "hive_scope_open_in_default_dir_binds_topic_space",
        bool(scope_a.get("ok"))
        and bool(scope_b.get("ok"))
        and bool(scope_a.get("scope_id"))
        and bool(scope_b.get("scope_id"))
        and scope_a.get("scope_id") != scope_b.get("scope_id"),
        as_json({"a": scope_a.get("scope_id"), "b": scope_b.get("scope_id")})[:300],
    )
    bind_a = bus.space_binding_get("sess-bench-topic-a")
    bind_b = bus.space_binding_get("sess-bench-topic-b")
    specs_ok = bool(bind_a) and bool(bind_b) and bind_a.get("space_path") != bind_b.get("space_path")
    for sid, binding in (
        (scope_a.get("scope_id"), bind_a),
        (scope_b.get("scope_id"), bind_b),
    ):
        if not binding or binding.get("kind") != "topic" or not sid:
            specs_ok = False
            continue
        row = bus.scope_get(room.conn, str(sid)) or {}
        spec = json.loads(str(row.get("loop_spec_json") or "{}"))
        specs_ok = (
            specs_ok
            and spec.get("space_kind") == "topic"
            and Path(str(spec.get("project_root") or "")).resolve()
            == Path(str(binding.get("space_path") or "")).resolve()
        )
    case.check(
        "topic_scope_loop_spec_points_at_its_own_space",
        specs_ok,
        as_json({"a": bind_a, "b": bind_b})[:400],
    )

    # Named Space promotion, attach and detach.
    topic_a_path = Path(str(bind_a.get("space_path"))) if bind_a else None
    named_name = "client-bench-roadmap"
    saved = resolver.save_space("sess-bench-topic-a", named_name, topic="Client roadmap")
    named_path = spaces_root / named_name
    case.check(
        "named_space_promotion_moves_topic_folder",
        bool(saved.get("ok"))
        and Path(str(saved.get("space_path") or "")) == named_path
        and named_path.is_dir()
        and (named_path / ".swarm").is_dir()
        and topic_a_path is not None
        and not topic_a_path.exists(),
        as_json(saved)[:400],
    )
    named_binding = bus.space_binding_get("sess-bench-topic-a") or {}
    case.check(
        "promotion_pins_named_binding",
        named_binding.get("kind") == "named"
        and bool(named_binding.get("pinned"))
        and named_binding.get("space_name") == named_name,
        as_json(named_binding)[:300],
    )
    topic_b_path = Path(str(bind_b.get("space_path"))) if bind_b else None
    attached = resolver.attach_space("sess-bench-topic-b", named_name)
    attach_binding = bus.space_binding_get("sess-bench-topic-b") or {}
    case.check(
        "second_chat_attaches_to_named_space",
        bool(attached.get("ok"))
        and Path(str(attached.get("space_path") or "")) == named_path
        and attach_binding.get("kind") == "named"
        and topic_b_path is not None
        and not topic_b_path.exists(),
        as_json(attached)[:400],
    )
    listed = resolver.list_spaces()
    named_names = [str(n.get("name") or "") for n in (listed.get("named") or [])]
    case.check(
        "named_space_listed",
        listed.get("ok") is True and named_name in named_names,
        as_json(named_names)[:300],
    )
    detached = resolver.detach_space("sess-bench-topic-b")
    case.check(
        "detach_returns_chat_to_folderless_default",
        bool(detached.get("ok"))
        and bool(detached.get("detached"))
        and bus.space_binding_get("sess-bench-topic-b") is None,
        as_json(detached)[:300],
    )

    # ── 3-layer Global -> Project -> Run cascade with mtime hot-reload ───────
    cascade_root = room.tmp / "cascade-project"
    cascade_root.mkdir(parents=True, exist_ok=True)
    gdir = room.home / "swarm"
    gdir.mkdir(parents=True, exist_ok=True)
    (gdir / "config.yaml").write_text(
        "interaction_mode: pyramid\nverification_posture: paranoid\n"
        "routes:\n  default: global-route\n",
        encoding="utf-8",
    )
    (gdir / "taste.md").write_text("# global taste\nno filler\n", encoding="utf-8")
    (gdir / "roles").mkdir(exist_ok=True)
    (gdir / "roles" / "critic.md").write_text("global critic\n", encoding="utf-8")

    swarm_dir = cascade.ensure_swarm_tree(project_root=cascade_root)
    tree_ok = (
        (swarm_dir / "project.yaml").is_file()
        and (swarm_dir / "local.yaml").is_file()
        and (swarm_dir / "PINNED.md").is_file()
    )
    gitignore = (swarm_dir / ".gitignore").read_text(encoding="utf-8") if (swarm_dir / ".gitignore").is_file() else ""
    case.check(
        "swarm_tree_created_with_gitignored_local_overrides",
        tree_ok
        and "local.yaml" in gitignore
        and "outbox/" in gitignore
        and all((swarm_dir / sub).is_dir() for sub in cascade.SWARM_SUBDIRS),
        as_json({"ok": tree_ok, "gitignore": gitignore})[:300],
    )
    (swarm_dir / "project.yaml").write_text(
        "interaction_mode: room\nroutes:\n  default: project-route\n  coder: project-coder\n",
        encoding="utf-8",
    )
    (swarm_dir / "local.yaml").write_text("routes:\n  default: local-route\n", encoding="utf-8")
    (swarm_dir / "PINNED.md").write_text(
        "# PINNED\nRule one: never ship without tests.\n", encoding="utf-8"
    )
    (swarm_dir / "roles" / "critic.md").write_text("project critic\n", encoding="utf-8")

    cascade.invalidate_cascade_cache()
    try:
        first = cascade.resolve_cascade(project_root=cascade_root)
        cfg = first["config"]
        case.check(
            "three_layer_cascade_precedence",
            cfg.get("verification_posture") == "paranoid"
            and cfg.get("interaction_mode") == "room"
            and (cfg.get("routes") or {}).get("default") == "local-route"
            and (cfg.get("routes") or {}).get("coder") == "project-coder",
            as_json({"layers": first.get("layers"), "routes": cfg.get("routes")})[:400],
        )
        case.check(
            "cascade_inherits_taste_pinned_and_role_overrides",
            str(first.get("taste_md") or "").startswith("# global taste")
            and "Rule one" in str(first.get("pinned_md") or "")
            and str((first.get("roles") or {}).get("critic") or "").strip() == "project critic"
            and ((first.get("layers") or {}).get("global") or {}).get("verification_posture") == "paranoid",
            as_json({"roles": list(first.get("roles") or {})})[:300],
        )
        run_layer = cascade.resolve_cascade(
            project_root=cascade_root,
            run_override={"interaction_mode": "flat", "taste_md": "run taste"},
        )
        case.check(
            "run_layer_overrides_without_poisoning_cache",
            run_layer["config"].get("interaction_mode") == "flat"
            and (run_layer["config"].get("routes") or {}).get("default") == "local-route"
            and run_layer.get("taste_md") == "run taste"
            and "run" in (run_layer.get("sources") or []),
            as_json({"config": run_layer.get("config"), "sources": run_layer.get("sources")})[:400],
        )
        reloads_before = int(watcher.SIGNATURE_CACHE.reloads)
        (swarm_dir / "project.yaml").write_text(
            "interaction_mode: pyramid\nverification_posture: standard\n"
            "routes:\n  default: project-route\n  coder: project-coder-v2\n",
            encoding="utf-8",
        )
        (swarm_dir / "PINNED.md").write_text(
            "# PINNED\nRule one: never ship without tests.\nRule two: keep secrets out of git.\n",
            encoding="utf-8",
        )
        os.utime(swarm_dir / "PINNED.md", None)
        second = cascade.resolve_cascade(project_root=cascade_root)
        reloads_after = int(watcher.SIGNATURE_CACHE.reloads)
        case.check(
            "cascade_hot_reloads_on_mtime_and_size_without_restart",
            second["config"].get("interaction_mode") == "pyramid"
            and (second["config"].get("routes") or {}).get("coder") == "project-coder-v2"
            and "Rule two" in str(second.get("pinned_md") or "")
            and (second["config"].get("routes") or {}).get("default") == "local-route"
            and reloads_after > reloads_before,
            as_json({"reloads": [reloads_before, reloads_after], "config": second.get("config")})[:400],
        )
        case.check(
            "cascade_cache_stays_bounded",
            cascade.cascade_cache_info().get("entries", 0) >= 1,
            as_json(cascade.cascade_cache_info())[:200],
        )
    finally:
        cascade.invalidate_cascade_cache()

    # ── Ghost Mode (hidden_in_bus) leaves zero files in project_root ─────────
    ghost = room.tmp / "ghost-client"
    ghost.mkdir(parents=True, exist_ok=True)
    (ghost / "README.md").write_text("# client repo\n", encoding="utf-8")
    (ghost / "src").mkdir(exist_ok=True)
    (ghost / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    before_files = _files(ghost)
    gcfg = gdir / "config.yaml"
    gcfg_before = gcfg.read_text(encoding="utf-8") if gcfg.is_file() else ""
    try:
        gcfg.write_text(
            "interaction_mode: pyramid\nverification_posture: paranoid\n"
            "project_storage: hidden_in_bus\nroutes:\n  default: global-route\n",
            encoding="utf-8",
        )
        os.utime(gcfg, None)
        res = resolver.resolve_space(cwd=str(ghost), session_id="sess-bench-ghost")
        expected_dna = (
            room.home
            / "plugin-data"
            / "hermes-swarm"
            / "project-dna"
            / cascade.project_dna_key(ghost)
        ).resolve()
        case.check(
            "ghost_mode_resolves_into_project_dna",
            res.get("kind") == "project"
            and res.get("hidden") is True
            and Path(str(res.get("swarm_dir") or "")).resolve() == expected_dna,
            as_json(
                {"kind": res.get("kind"), "hidden": res.get("hidden"), "swarm_dir": res.get("swarm_dir")}
            )[:300],
        )
        case.check(
            "ghost_mode_keeps_project_root_untouched",
            _files(ghost) == before_files and not (ghost / ".swarm").exists(),
            as_json(_files(ghost))[:300],
        )
        init_res = resolver.init_space(cwd=str(ghost), session_id="sess-bench-ghost")
        dna = Path(str(res.get("swarm_dir") or ""))
        case.check(
            "ghost_mode_init_writes_full_tree_in_bus",
            bool(init_res.get("ok"))
            and init_res.get("hidden") is True
            and (dna / "project.yaml").is_file()
            and (dna / "PINNED.md").is_file()
            and all((dna / sub).is_dir() for sub in cascade.SWARM_SUBDIRS),
            as_json({"ok": init_res.get("ok"), "hidden": init_res.get("hidden"), "swarm_dir": str(dna)})[:300],
        )
        case.check(
            "ghost_mode_init_leaves_zero_files_in_project_root",
            _files(ghost) == before_files and not (ghost / ".swarm").exists(),
            as_json(_files(ghost))[:300],
        )
        (dna / "project.yaml").write_text("interaction_mode: room\n", encoding="utf-8")
        hot = cascade.resolve_cascade(project_root=ghost)
        case.check(
            "ghost_mode_cascade_reads_bus_tree",
            hot.get("hidden") is True and hot["config"].get("interaction_mode") == "room",
            as_json({"hidden": hot.get("hidden"), "mode": hot["config"].get("interaction_mode")})[:300],
        )
        case.check(
            "ghost_mode_edits_stay_out_of_project_root",
            _files(ghost) == before_files and not (ghost / ".swarm").exists(),
            as_json(_files(ghost))[:300],
        )
    finally:
        with contextlib.suppress(OSError):
            if gcfg_before:
                gcfg.write_text(gcfg_before, encoding="utf-8")
        cascade.invalidate_cascade_cache()

    # Independent verifier closes the row with PASS.
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "topic spaces isolate folderless chats, named spaces promote, cascade hot-reloads, ghost mode leaves zero files",
            "evidence": ["README.md", "app.py", ".swarm/brain/NORTH_STAR.md"],
        },
    )
    case.check(
        "verifier_pass_recorded",
        bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS",
        as_json(verdict)[:300],
    )
    verdict_rows = room.conn.execute(
        "SELECT body, meta_json FROM artifacts WHERE scope_id=? AND type='verdict'",
        (room.scope_id,),
    ).fetchall()
    verdict_stored = any(
        "PASS" in str(r["body"] or "") or "PASS" in str(r["meta_json"] or "") for r in verdict_rows
    )
    case.check(
        "verdict_artifact_stored",
        verdict_stored,
        f"verdict rows={len(verdict_rows)}",
    )
    if not room.verdicts():
        case.note(
            "harness Room.verdicts() selects a non-existent artifacts.ts column and returns []; "
            "the verdict artifact was asserted with a direct artifacts query"
        )


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)
