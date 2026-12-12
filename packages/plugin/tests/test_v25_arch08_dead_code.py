"""v25 ARCH-08: dead helpers and no-op compatibility stubs are deleted or pinned.

ARCH-08 (P2) found eleven module-level helpers whose only textual occurrence was their
own ``def`` line — including a self-described no-op middleware stub — plus eight
documented ``bus``/DomainPack functions with zero call sites and zero tests. This file
is the regression gate for both halves:

* the deleted private helpers stay absent, and the modules they lived in carry no
  unreferenced top-level definition at all (an AST + token reference scan, not a grep);
* the eight public facade functions are *kept* — external consumers import them as
  ``bus.<name>`` / ``domain_packs.<name>`` — and each one has a behaviour test here, so
  the schema drift the finding predicted fails CI instead of rotting silently.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, REPO_ROOT, load

BUS = load("bus")
BUS_PKG = load("_bus")
DOMAIN_PACKS = load("domain_packs")

# (module, symbol) pairs deleted for ARCH-08. The first eleven are the finding's own
# list; ``_shell_mutating_abs_operands`` is the same class of dead one-line delegate
# found by the same scan in a module the fix already touched.
REMOVED_HELPERS: tuple[tuple[str, str], ...] = (
    ("__init__", "_register_optional_middleware"),
    ("_guard.shell_lex", "_scrub_shell_for_redirects"),
    ("_guard.shell_lex", "_shell_mutating_abs_operands"),
    ("_hooks.config", "_coerce_int_clamped"),
    ("_hooks.config", "_coerce_float_clamped"),
    ("_hooks.db_queries", "_latest_owned_closed_root_scope_locked"),
    ("_hooks.db_queries", "_has_non_cancelled_closed_root_scope_ro"),
    ("_hooks.telemetry_budget", "_classify_tool_activity"),
    ("_hooks.telemetry_store", "_resolve_telemetry_coords"),
    ("_runner.hermes_bridge", "_resolve_model_tier"),
    ("_runner.state", "get_facade"),
    ("_tools.common", "_connect"),
)

# Modules the ARCH-08 fix touched: each must stay free of unreferenced top-level defs.
GATED_MODULES: tuple[str, ...] = (
    "__init__.py",
    "_guard/shell_lex.py",
    "_hooks/config.py",
    "_hooks/db_queries.py",
    "_hooks/telemetry_budget.py",
    "_hooks/telemetry_store.py",
    "_runner/hermes_bridge.py",
    "_runner/state.py",
    "_tools/common.py",
)

# Public facade API kept for external consumers (documented, behaviour-tested below).
BUS_COMPAT = frozenset(
    {
        "worktree_register",
        "worktree_mark_cleaned",
        "worktree_list",
        "claim_acquire",
        "claim_renew",
        "review_list",
    }
)
DOMAIN_PACK_COMPAT = frozenset({"workstream_labels_for_domain", "infer_workstream"})

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _corpus() -> dict[Path, str]:
    """Every shipped and script .py file: the reference universe for a dead-code scan."""
    root = REPO_ROOT
    files: list[Path] = []
    for base in (PLUGIN_DIR, root / "scripts"):
        files.extend(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)
    return {p: p.read_text(encoding="utf-8", errors="replace") for p in files}


def _top_level_defs(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]


# --------------------------------------------------------------------------- #
# Deleted helpers stay deleted
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "module,symbol",
    REMOVED_HELPERS,
    ids=[f"{mod}:{sym}" for mod, sym in REMOVED_HELPERS],
)
def test_arch08_removed_helper_is_absent(module: str, symbol: str) -> None:
    mod = load(module)
    assert not hasattr(mod, symbol), f"{module}.{symbol} is back; it had zero call sites"
    source = Path(mod.__file__).read_text(encoding="utf-8")
    assert f"def {symbol}(" not in source, f"{symbol} re-appeared in {module}"


def test_arch08_touched_modules_have_no_unreferenced_top_level_defs() -> None:
    corpus = _corpus()
    counts: dict[str, int] = {}
    for text in corpus.values():
        for token in _IDENT.findall(text):
            counts[token] = counts.get(token, 0) + 1

    offenders: list[str] = []
    for rel in GATED_MODULES:
        path = PLUGIN_DIR / rel
        for name in _top_level_defs(path):
            # One hit is the definition itself; a live symbol is named somewhere else.
            if counts.get(name, 0) <= 1:
                offenders.append(f"{rel}:{name}")
    assert not offenders, "unreferenced top-level definitions: " + ", ".join(sorted(offenders))


# --------------------------------------------------------------------------- #
# The public facade half is explicit and documented
# --------------------------------------------------------------------------- #


def test_arch08_bus_compat_surface_is_declared_and_exported() -> None:
    assert frozenset(BUS_PKG.PUBLIC_COMPAT_API) == BUS_COMPAT
    for name in BUS_COMPAT:
        fn = getattr(BUS, name)
        assert callable(fn), f"bus.{name} is not importable"
        assert "PUBLIC_COMPAT_API" in (fn.__doc__ or ""), f"bus.{name} lacks its public-API note"


def test_arch08_domain_pack_compat_surface_is_declared_and_exported() -> None:
    assert frozenset(DOMAIN_PACKS.PUBLIC_COMPAT_API) == DOMAIN_PACK_COMPAT
    for name in DOMAIN_PACK_COMPAT:
        fn = getattr(DOMAIN_PACKS, name)
        assert callable(fn), f"domain_packs.{name} is not importable"
        assert "PUBLIC_COMPAT_API" in (fn.__doc__ or ""), f"{name} lacks its public-API note"


# --------------------------------------------------------------------------- #
# Behaviour pins for the kept public surface
# --------------------------------------------------------------------------- #


@pytest.fixture()
def bus_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = BUS.db_path()
    conn = BUS.connect(db)
    scope_id = "sw-arch08-bus"
    BUS.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="owner_a",
        tier="B",
        vision_anchor=scope_id,
        scope_id=scope_id,
    )
    try:
        yield conn, scope_id
    finally:
        BUS.close_pooled(db)


def test_arch08_worktree_lifecycle_round_trip(bus_env) -> None:
    conn, scope_id = bus_env
    created = BUS.worktree_register(
        conn,
        scope_id,
        "/tmp/wt-arch08",
        lane_key="lane-a",
        branch_name="lane/a",
        base_sha="0" * 40,
    )
    # step_id is NOT NULL DEFAULT 0: a lane without a step must land as 0, not NULL.
    assert created["step_id"] == 0
    assert created["status"] == "active" and created["cleaned_ts"] is None

    rows = BUS.worktree_list(conn, scope_id)
    assert [r["wt_path"] for r in rows] == ["/tmp/wt-arch08"]

    assert BUS.worktree_mark_cleaned(conn, scope_id, "/tmp/wt-arch08") == 1
    assert BUS.worktree_list(conn, scope_id, status="active") == []
    cleaned = BUS.worktree_list(conn, scope_id, status="cleaned")
    assert len(cleaned) == 1 and cleaned[0]["cleaned_ts"] is not None

    assert BUS.worktree_list(conn, "") == []
    assert BUS.worktree_mark_cleaned(conn, "") == 0


def test_arch08_claim_acquire_matches_claim_upsert_and_refuses_takeover(bus_env) -> None:
    conn, scope_id = bus_env
    granted = BUS.claim_acquire(conn, scope_id, "src/a.py", "holder_a")
    assert granted["ok"] is True and granted["lease_gen"] == 1
    assert granted["item"] == BUS.normalize_claim_item("src/a.py")

    rival = BUS.claim_acquire(conn, scope_id, "src/a.py", "holder_b")
    assert rival["ok"] is False and rival["held_by"] == "holder_a"

    # The wrapper is the same operation as the canonical lease path, not a loose copy.
    fresh = BUS.claim_upsert(conn, scope_id, "src/b.py", "holder_c")
    wrapped = BUS.claim_acquire(conn, scope_id, "src/b.py", "holder_c")
    assert fresh["ok"] is wrapped["ok"] is True
    assert wrapped["lease_gen"] == fresh["lease_gen"]


def test_arch08_claim_renew_reports_not_held(bus_env) -> None:
    conn, scope_id = bus_env
    assert BUS.claim_acquire(conn, scope_id, "src/live.py", "holder_a")["ok"] is True
    renewed = BUS.claim_renew(conn, scope_id, "src/live.py", "holder_a", ttl=600)
    assert renewed["ok"] is True and renewed["expires_in"] == 600

    stolen = BUS.claim_renew(conn, scope_id, "src/live.py", "holder_b")
    assert stolen["ok"] is False and stolen["error_code"] == "not_held"

    missing = BUS.claim_renew(conn, scope_id, "src/never.py", "holder_a")
    assert missing["ok"] is False and missing["error_code"] == "not_held"
    assert [h for h in missing["held_claims"] if h.endswith("live.py")], missing["held_claims"]


def test_arch08_review_list_reflects_scope_reviews(bus_env) -> None:
    conn, scope_id = bus_env
    assert BUS.review_list(conn, scope_id) == []

    opened = BUS.review_open(
        conn,
        scope_id,
        "artifact:arch08",
        author_session="owner_a",
        reviewers=["rev_a"],
        blind=True,
    )
    assert opened["ok"] is True and opened["state"] == "open"

    listed = BUS.review_list(conn, scope_id)
    assert len(listed) == 1
    assert listed[0]["artifact_ref"] == "artifact:arch08"
    assert listed[0]["review_id"] == opened["review_id"]
    # A listed reviewer sees the same row through the sealed-bid viewer path.
    assert [r["review_id"] for r in BUS.review_list(conn, scope_id, viewer_session="rev_a")] == [
        opened["review_id"]
    ]
    # The wrapper inherits review_status' guard instead of inventing a silent empty list.
    with pytest.raises(ValueError):
        BUS.review_list(conn, "")


def test_arch08_workstream_labels_for_domain_covers_default_bucket() -> None:
    labels = DOMAIN_PACKS.workstream_labels_for_domain()
    assert labels == DOMAIN_PACKS.workstream_labels_for_domain("software")
    assert labels["general"] == "General"
    assert all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in labels.items())
    assert "core" in labels and "verification" in labels


def test_arch08_infer_workstream_delegates_to_the_taxonomy() -> None:
    assert DOMAIN_PACKS.infer_workstream("fix the API endpoint", role_profile="coder") == (
        "core",
        "Core & Logic",
    )
    assert DOMAIN_PACKS.infer_workstream({"name": "write docs"}, explicit_tag="docs") == (
        "docs",
        "Docs & Knowledge",
    )
    assert DOMAIN_PACKS.infer_workstream("") == ("general", "General")
    assert DOMAIN_PACKS.infer_workstream("unrelated prose", role_profile="unknown-role") == (
        "general",
        "General",
    )
