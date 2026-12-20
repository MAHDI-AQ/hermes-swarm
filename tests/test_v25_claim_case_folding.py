"""v25 OS-02: claim keys and containment must fold case on case-insensitive volumes.

The residual this covers
------------------------
``os.path.normcase`` is the identity on POSIX, so on a default (case-insensitive) APFS or
HFS+ volume ``src/Auth.py`` and ``src/auth.py`` are one file but used to be two claim keys,
two lane allocations and two guard prefixes.  macOS also stores filenames decomposed (NFD),
so the same file typed in NFC and read back from ``readdir`` in NFD compared unequal.

What is asserted here
---------------------
* the volume itself is probed with a couple of ``os.stat`` calls and no writes: a case-toggled
  spelling that resolves to the same ``st_dev``/``st_ino`` means the volume folds case;
* a case-sensitive volume keeps two distinct keys (the historical behaviour);
* claim keys, glob overlap and ``is_within_root`` fold through NFC + ``str.casefold`` only
  when the probe says so, and the stored claim keeps its display spelling;
* an undecidable probe (permission error, no inode numbers, no lettered path component)
  answers "case-sensitive", which is the old behaviour rather than a guess.

Honesty notes
-------------
The APFS assertion needs a macOS host, so ``test_real_macos_volume_is_probed`` skips (with a
reason, not a pass) everywhere else - a green Windows/Linux run does not measure APFS.  On a
Windows dev box ``os.path.normcase`` lowercases unconditionally, so the case-sensitive
claims are driven through an identity ``normcase`` shim (exactly what POSIX does) to keep the
rest of the claim path production code.
"""

from __future__ import annotations

import os
import sys
import unicodedata

import pytest
from _kit import load

bus = load("bus")
claims_mod = load("_bus.claims")
path_utils = load("path_utils")
store_schema = load("store_schema")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _reset_probe() -> None:
    path_utils.set_case_insensitivity_override(None)
    path_utils.clear_case_insensitivity_cache()


@pytest.fixture(autouse=True)
def _clean_probe_state():
    _reset_probe()
    yield
    _reset_probe()


def _emulate_posix_normcase(monkeypatch) -> None:
    """Make ``normalize_claim_item`` keep case, exactly as POSIX ``os.path.normcase`` does.

    Only the platform seam is replaced; every other claim step (normalizer, comparison keys,
    SQLite rows) stays production code.  On POSIX this is a no-op change of object identity.
    """
    def _posix_normcase(item: str) -> str:
        cleaned = store_schema._strip_claim_trailing_wildcards(item)
        if not cleaned:
            return ""
        return os.path.normpath(unicodedata.normalize("NFC", cleaned))

    monkeypatch.setattr(bus, "normalize_claim_item", _posix_normcase)


def _fake_volume_stat(monkeypatch, root, verdict: str):
    """Patch the probe's stat seam: ``insensitive``, ``missing`` or ``denied``."""
    real_stat = os.stat
    root_name = str(root).rstrip("\\/").rsplit(os.sep, 1)[-1]
    toggled_name = root_name.swapcase()

    def _fake(p, *args, **kwargs):
        text = str(p).rstrip("\\/")
        name = text.rsplit(os.sep, 1)[-1]
        if toggled_name != root_name and name == toggled_name:
            if verdict == "insensitive":
                return real_stat(str(root))
            if verdict == "missing":
                raise FileNotFoundError(text)
            raise PermissionError(text)
        return real_stat(p, *args, **kwargs)

    monkeypatch.setattr(path_utils, "_stat_for_probe", _fake)


@pytest.fixture()
def posix_probe(monkeypatch):
    """Exercise the POSIX probe path on any host (no ``pathlib`` flavour change)."""
    monkeypatch.setattr(path_utils, "_CASE_PROBE_PLATFORM", "posix")
    yield monkeypatch


def _open(conn, scope_id: str, owner: str = "owner_os02") -> None:
    bus.scope_open(conn, root_swarm_id=scope_id, owner_session=owner, tier="B", vision_anchor=scope_id, scope_id=scope_id)


@pytest.fixture()
def swarm_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        yield {"conn": conn, "db": db, "root": tmp_path}
    finally:
        bus.close_pooled(db)


# --------------------------------------------------------------------------- #
# the probe
# --------------------------------------------------------------------------- #
def test_probe_finds_a_case_insensitive_volume(tmp_path, posix_probe):
    """A toggled spelling that resolves to the same inode means the volume folds case."""
    root = tmp_path / "Repo"
    root.mkdir()
    _fake_volume_stat(posix_probe, root, "insensitive")
    assert path_utils.is_case_insensitive_dir(root) is True


def test_probe_finds_a_case_sensitive_volume(tmp_path, posix_probe):
    """A toggled spelling that does not exist means the volume does not fold case."""
    root = tmp_path / "Repo"
    root.mkdir()
    _fake_volume_stat(posix_probe, root, "missing")
    assert path_utils.is_case_insensitive_dir(root) is False


def test_probe_is_conservative_when_the_volume_cannot_be_measured(tmp_path, posix_probe):
    """Permission trouble answers 'case-sensitive', never a guess."""
    root = tmp_path / "Repo"
    root.mkdir()
    _fake_volume_stat(posix_probe, root, "denied")
    assert path_utils._probe_case_insensitive(root) is None
    assert path_utils.is_case_insensitive_dir(root) is False


def test_probe_verdict_is_cached_per_directory(tmp_path, posix_probe, monkeypatch):
    """A couple of os.stat calls once per directory, nothing afterwards (no idle polling)."""
    root = tmp_path / "Repo"
    root.mkdir()
    _fake_volume_stat(posix_probe, root, "insensitive")
    calls = 0
    original = path_utils._stat_for_probe

    def _counting(p, *args, **kwargs):
        nonlocal calls
        calls += 1
        return original(p, *args, **kwargs)

    monkeypatch.setattr(path_utils, "_stat_for_probe", _counting)
    assert path_utils.is_case_insensitive_dir(root) is True
    first = calls
    assert first >= 1
    for _ in range(5):
        assert path_utils.is_case_insensitive_dir(root) is True
    assert calls == first, "a cached verdict must not stat the volume again"


def test_real_macos_volume_is_probed(tmp_path):
    """macOS CI: the real APFS tmp volume must be measured, not assumed.

    Skips with a reason on every other host and on a case-sensitive APFS volume, so a green
    Windows/Linux run never claims to have measured APFS.
    """
    if sys.platform != "darwin":
        pytest.skip("APFS case folding can only be measured on a macOS host")
    probe_dir = tmp_path / "Repo"
    probe_dir.mkdir()
    verdict = path_utils._probe_case_insensitive(probe_dir)
    if verdict is None:
        pytest.skip("case-sensitivity probe unavailable on this volume")
    if verdict is False:
        pytest.skip("tmp volume on this runner is case-sensitive; nothing to fold")
    assert path_utils.is_case_insensitive_dir(probe_dir) is True
    (probe_dir / "src").mkdir()
    (probe_dir / "src" / "Auth.py").write_text("x", encoding="utf-8")
    # Same file, two spellings: one containment answer, one claim key.
    assert path_utils.is_within_root(probe_dir / "src" / "auth.py", probe_dir) is True
    assert claims_mod._claim_match_key(str(probe_dir / "src" / "Auth.py")) == claims_mod._claim_match_key(
        str(probe_dir / "src" / "auth.py")
    )


# --------------------------------------------------------------------------- #
# claim keys
# --------------------------------------------------------------------------- #
def test_claims_fold_case_on_a_case_insensitive_volume(swarm_env, monkeypatch):
    """On a folding volume a differently-cased spelling is the same lease, display case kept."""
    _emulate_posix_normcase(monkeypatch)
    path_utils.set_case_insensitivity_override(True)  # simulated APFS/HFS+ volume
    conn, sid = swarm_env["conn"], "sw-os02-fold"
    _open(conn, sid)

    first = bus.claim_upsert(conn, sid, "src/Auth.py", "holder_a", ttl=600)
    assert first["ok"] is True
    second = bus.claim_upsert(conn, sid, "src/auth.py", "holder_b", ttl=600)
    assert second["ok"] is False and second["held_by"] == "holder_a", second

    held = bus.claim_list(conn, sid)
    assert len(held) == 1
    assert held[0]["holder_session"] == "holder_a"
    assert held[0]["item"] == "src/Auth.py", "the stored lease keeps the holder's display spelling"


def test_claims_keep_two_keys_on_a_case_sensitive_volume(swarm_env, monkeypatch):
    """The old behaviour is still correct where the volume really is case-sensitive."""
    _emulate_posix_normcase(monkeypatch)
    path_utils.set_case_insensitivity_override(False)  # simulated ext4 / case-sensitive APFS
    conn, sid = swarm_env["conn"], "sw-os02-distinct"
    _open(conn, sid)

    assert bus.claim_upsert(conn, sid, "src/Auth.py", "holder_a", ttl=600)["ok"] is True
    assert bus.claim_upsert(conn, sid, "src/auth.py", "holder_b", ttl=600)["ok"] is True
    items = sorted(entry["item"] for entry in bus.claim_list(conn, sid))
    assert items == ["src/Auth.py", "src/auth.py"]
    assert len({claims_mod._claim_match_key(i) for i in items}) == 2


def test_claims_fold_across_nfc_and_nfd_spellings(swarm_env):
    """macOS stores NFD: NFC and NFD spellings of one file must be one key."""
    nfc = "src/" + unicodedata.normalize("NFC", "café.py")
    nfd = "src/" + unicodedata.normalize("NFD", "café.py")
    assert nfc != nfd
    path_utils.set_case_insensitivity_override(True)
    assert claims_mod._claim_match_key(nfc) == claims_mod._claim_match_key(nfd)


def test_paths_overlap_folds_only_when_the_volume_folds(swarm_env, monkeypatch):
    """The glob oracle honours the same verdict as the keys."""
    _emulate_posix_normcase(monkeypatch)
    assert claims_mod._paths_overlap("src/app/Auth.py", "src/app/*.py", case_insensitive=True) is True
    assert claims_mod._paths_overlap("src/app/Auth.py", "src/app/*.py", case_insensitive=False) is True
    assert claims_mod._paths_overlap("src/app/Auth.py", "src/APP/*.py", case_insensitive=True) is True
    assert claims_mod._paths_overlap("src/app/Auth.py", "src/APP/*.py", case_insensitive=False) is False


def test_containment_folds_on_a_case_insensitive_volume(tmp_path):
    """``is_within_root`` answers for a path whose spelling differs only by case."""
    root = tmp_path / "Repo"
    (root / "src").mkdir(parents=True)
    path_utils.set_case_insensitivity_override(True)
    assert path_utils.is_within_root(root / "src" / "Auth.py", root) is True
    assert path_utils.is_within_root(root / "src" / "Auth.py", root / "SRC") is True
    if os.name != "nt":
        # ``os.path.normcase`` folds unconditionally on Windows, so only a POSIX host can
        # show that the folding branch is what decides the answer.
        path_utils.set_case_insensitivity_override(False)
        assert path_utils.is_within_root(root / "src" / "Auth.py", root / "SRC") is False


def test_compare_key_always_folds_unicode_but_case_only_on_request():
    """NFC is unconditional (canonical), case folding is the volume's decision."""
    nfc = unicodedata.normalize("NFC", "src/café.py")
    nfd = unicodedata.normalize("NFD", "src/café.py")
    assert nfc != nfd
    assert path_utils.path_compare_key(nfc, fold=False) == path_utils.path_compare_key(nfd, fold=False)
    assert path_utils.path_compare_key("src/Auth.py", fold=True) == path_utils.path_compare_key("src/auth.py", fold=True)
    assert path_utils.path_compare_key("src/Auth.py", fold=False) != path_utils.path_compare_key("src/auth.py", fold=False)


def test_guard_patterns_fold_case_and_unicode_spellings():
    """The intent guard's prefix globs no longer miss an NFD or differently-cased spelling."""
    paths = load("_guard.paths")
    nfc = unicodedata.normalize("NFC", "café.py")
    nfd = unicodedata.normalize("NFD", "café.py")
    assert paths._matches_pattern(nfc, nfd) is True
    assert paths._matches_pattern("src/Auth.py", "src/auth.py") is True
    assert paths._matches_pattern("src/other.py", "src/auth.py") is False
