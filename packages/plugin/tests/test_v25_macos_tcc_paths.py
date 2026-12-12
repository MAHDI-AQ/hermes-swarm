"""v25 OS-02 (sandbox half): macOS-protected paths must refuse typed, never crash or read as absent.

What this covers
----------------
``test_v25_claim_case_folding.py`` measures the APFS half of OS-02 (case folding, NFD).  The
other half is macOS TCC: when a Hermes home, worktree or repo lives under a privacy-protected
location (``~/Documents``, ``~/Desktop``, ``~/Downloads``, ``~/Library/Safari``) the OS refuses
the *read* while ``os.stat`` still succeeds.  That asymmetry is the trap this module pins down:

* a check that only stats a path sees a healthy directory and reports success — a silent
  false green, because the first real ``open``/``listdir``/``copytree`` then fails;
* a check that does not catch ``PermissionError`` at all surfaces it as a traceback instead of
  a refusal an operator can act on.

Asserted here, on a macOS host only
----------------------------------
* every protected candidate that refuses this process refuses with a typed ``PermissionError``
  whose errno is ``EPERM`` (the OS-privacy/sandbox signature, "Operation not permitted") or
  ``EACCES`` (an ordinary mode-bit denial) — never ``FileNotFoundError``, never a crash;
* at least one candidate carries the ``EPERM`` signature, i.e. a refusal that the file mode
  does not explain (this is the TCC-shaped measurement);
* the plugin's fail-closed path seams answer on that exact path without raising
  (``is_case_insensitive_dir`` -> ``bool``, ``_probe_case_insensitive`` -> ``bool | None``,
  ``norm_case_key``/``is_within_root`` -> a value, not an exception);
* the installer's production error mapping turns the *real* errno into the typed
  ``HOME_NOT_WRITABLE`` envelope with a ``fix:`` line and no traceback, and
  ``preflight_home`` refuses when ``os.access`` sees the denial.

Honesty notes
-------------
* ``EPERM`` is shared by TCC, SIP and the app sandbox.  Userspace cannot tell which one
  refused, so this module asserts the *class* (an OS-enforced refusal the mode bits do not
  explain), not a specific TCC client attribution.  The skip/pass reason states which
  signature was seen so the audit can tell the difference between "TCC measured" and
  "only a POSIX mode denial measured".
* GitHub's ``macos-latest`` may expose no denied path to the runner process (an image that
  pre-grants Full Disk Access, or a runner whose paths are all plain 0755 dirs) — in that
  case every test in this module SKIPS with the per-candidate classification in the reason.
  A skip here is not a pass: ``docs/v25/os02-macos-tcc-evidence.md`` records exactly what a
  macOS run has to show before OS-02 can be scored.
* One ``UserWarning`` per run carries the same classification into the pytest log
  (``-q`` prints the warnings summary), so the CI artifact records what was probed even when
  the module skips.
* The classifier itself is exercised on every OS by
  ``test_probe_classifier_is_not_a_false_green``; only the real OS denial needs macOS.
"""

from __future__ import annotations

import contextlib
import errno
import importlib.util
import io
import os
import stat
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from _kit import load

path_utils = load("path_utils")

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALL = REPO_ROOT / "scripts" / "install.py"

DARWIN_ONLY = pytest.mark.skipif(
    sys.platform != "darwin",
    reason="macOS TCC/sandbox enforcement can only be measured on a macOS host",
)

_SCAN_CACHE: list["Access"] | None = None
_REPORTED = False


# --------------------------------------------------------------------------- #
# candidates and classification
# --------------------------------------------------------------------------- #
def _protected_candidates() -> tuple[Path, ...]:
    """Paths macOS protects from a process without Full Disk Access.

    Ordered strongest-first: TCC's own per-user store (EPERM even for its owner), then the
    user-content folders TCC gates behind a prompt, then the system TCC store (a plain
    ``EACCES`` for a non-root user, kept as the fallback that always exists).
    """
    home = Path.home()
    support = home / "Library" / "Application Support"
    return (
        support / "com.apple.TCC" / "TCC.db",
        support / "com.apple.TCC",
        home / "Library" / "Safari",
        home / "Library" / "Messages",
        home / "Library" / "Mail",
        home / "Documents",
        home / "Desktop",
        home / "Downloads",
        Path("/Library/Application Support/com.apple.TCC/TCC.db"),
        Path("/Library/Application Support/com.apple.TCC"),
    )


@dataclass(frozen=True)
class Access:
    """One candidate's answer: what the metadata layer said and what the content layer did."""

    path: Path
    kind: str  # "readable" | "denied" | "absent" | "error"
    stage: str = ""  # "stat" | "read"
    err: OSError | None = field(default=None, repr=False)
    is_dir: bool = False

    @property
    def errno_value(self) -> int | None:
        return self.err.errno if isinstance(self.err, OSError) else None

    @property
    def errno_name(self) -> str:
        value = self.errno_value
        if value is None:
            return ""
        return errno.errorcode.get(value, str(value))

    @property
    def is_tcc_signature(self) -> bool:
        """True for the refusal the file mode does not explain (TCC/SIP/sandbox: EPERM)."""
        return self.kind == "denied" and self.errno_value == errno.EPERM

    def describe(self) -> str:
        if self.kind == "denied":
            return f"denied[{self.stage}:{self.errno_name}]"
        if self.kind == "error":
            return f"error[{self.stage}:{type(self.err).__name__ if self.err else '?'}]"
        return self.kind


def _read_contents(path: Path, st: os.stat_result) -> None:
    """Exercise the content layer the way the plugin eventually would (indirection for tests)."""
    if stat.S_ISDIR(st.st_mode):
        os.listdir(path)
        return
    with open(path, "rb") as fh:  # noqa: PTH123 - the raw syscall is the point
        fh.read(1)


def _probe_access(path: Path) -> Access:
    """Classify *path* without writing and without turning a denial into "absent"."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return Access(path, "absent", "stat")
    except PermissionError as exc:
        return Access(path, "denied", "stat", exc)
    except OSError as exc:
        return Access(path, "error", "stat", exc)
    is_dir = stat.S_ISDIR(st.st_mode)
    try:
        _read_contents(path, st)
    except PermissionError as exc:
        return Access(path, "denied", "read", exc, is_dir)
    except OSError as exc:
        return Access(path, "error", "read", exc, is_dir)
    return Access(path, "readable", "read", None, is_dir)


def _scan() -> list[Access]:
    global _SCAN_CACHE
    if _SCAN_CACHE is None:
        _SCAN_CACHE = [_probe_access(path) for path in _protected_candidates()]
    return _SCAN_CACHE


def _display(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _detail(accesses: list[Access]) -> str:
    return ", ".join(f"{_display(a.path)}={a.describe()}" for a in accesses)


def _denied(accesses: list[Access]) -> list[Access]:
    return [a for a in accesses if a.kind == "denied"]


def _report_once(accesses: list[Access]) -> None:
    """Put the classification into the pytest log exactly once (``-q`` prints warnings)."""
    global _REPORTED
    if _REPORTED:
        return
    _REPORTED = True
    denied = _denied(accesses)
    if not denied:
        headline = "no candidate refuses this process"
    elif any(a.is_tcc_signature for a in denied):
        headline = "EPERM denial present (TCC/SIP-class, not explained by mode bits)"
    else:
        headline = "POSIX mode (EACCES) denials only; no TCC-signature refusal"
    warnings.warn(f"OS-02 TCC probe on darwin: {headline}. {_detail(accesses)}", stacklevel=2)


def _skip_unless_denied(accesses: list[Access], *, need: str) -> None:
    if _denied(accesses):
        return
    pytest.skip(
        "no TCC- or POSIX-denied path is visible to this process, so "
        f"{need} cannot be measured on this runner (it exposes no protected path this "
        f"process is refused on): {_detail(accesses)}"
    )


def _denied_dir(accesses: list[Access]) -> Access | None:
    return next((a for a in _denied(accesses) if a.is_dir), None)


def _load_install_module():
    """Import ``scripts/install.py`` untouched so the production envelope is what is asserted."""
    spec = importlib.util.spec_from_file_location("install_v25_os02_tcc", INSTALL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- #
# the classifier (runs on every OS: a broken classifier must not wait for macOS)
# --------------------------------------------------------------------------- #
def test_probe_classifier_is_not_a_false_green(tmp_path, monkeypatch):
    """Absent, readable, EPERM-denied and EACCES-denied must stay four distinct answers."""
    absent = _probe_access(tmp_path / "not-there")
    assert absent.kind == "absent", absent.describe()

    readable = tmp_path / "readable"
    readable.mkdir()
    (readable / "f.txt").write_text("x", encoding="utf-8")
    ok = _probe_access(readable)
    assert ok.kind == "readable" and ok.is_dir, ok.describe()

    def _eperm(path, st):
        raise PermissionError(errno.EPERM, "Operation not permitted", str(path))

    with monkeypatch.context() as m:
        m.setattr(sys.modules[__name__], "_read_contents", _eperm)
        denied = _probe_access(readable)
    assert denied.kind == "denied", denied.describe()
    assert denied.stage == "read", "metadata still resolved; the denial is at the content layer"
    assert denied.is_dir, "a stat-only check would have called this path healthy"
    assert denied.errno_name == "EPERM" and denied.is_tcc_signature, denied.describe()

    def _eacces(path, st):
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    with monkeypatch.context() as m:
        m.setattr(sys.modules[__name__], "_read_contents", _eacces)
        posix = _probe_access(readable)
    assert posix.kind == "denied" and posix.errno_name == "EACCES", posix.describe()
    assert not posix.is_tcc_signature, "EACCES is explained by mode bits; it is not TCC evidence"

    def _vanished(path, st):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))

    with monkeypatch.context() as m:
        m.setattr(sys.modules[__name__], "_read_contents", _vanished)
        gone = _probe_access(readable)
    # It resolved at stat time and disappeared before the read, so "absent" would be a lie
    # and "denied" would be worse: a vanished read is a race, reported as an error.
    assert gone.kind == "error", gone.describe()
    assert gone.stage == "read"


# --------------------------------------------------------------------------- #
# the real macOS measurements
# --------------------------------------------------------------------------- #
@DARWIN_ONLY
def test_macos_protected_path_refuses_typed_not_crash():
    """A protected path refuses with ``PermissionError``, and never reads as absent."""
    accesses = _scan()
    _report_once(accesses)
    _skip_unless_denied(accesses, need="the typed refusal")
    denied = _denied(accesses)

    for access in denied:
        err = access.err
        assert isinstance(err, PermissionError), f"{_display(access.path)}: {access.describe()}"
        assert not isinstance(err, FileNotFoundError), "a denial must not look like absence"
        assert access.errno_value in (errno.EPERM, errno.EACCES), access.describe()
        assert err.strerror, f"errno {access.errno_value} carried no OS message"
        assert "Permission denied" in err.strerror or "Operation not permitted" in err.strerror


@DARWIN_ONLY
def test_macos_denial_is_at_the_content_layer_not_metadata():
    """The refusal hits the read, after ``os.stat`` said the path was fine.

    A stat-only check is the false green OS-02 is about: it sees a healthy directory and the
    first real ``open``/``listdir``/``copytree`` then fails. On a runner that only exposes
    metadata-layer denials this skips (with the reason) instead of pretending to have
    measured the asymmetry.
    """
    accesses = _scan()
    _report_once(accesses)
    _skip_unless_denied(accesses, need="the stat-then-read asymmetry")
    read_denials = [a for a in _denied(accesses) if a.stage == "read"]
    if not read_denials:
        pytest.skip(
            "every denial on this runner was at the metadata layer, so the stat-then-read "
            f"asymmetry was not exercised: {_detail(accesses)}"
        )
    target = read_denials[0]
    st = os.stat(target.path)  # still resolves: this is why a stat-only check is a false green
    assert stat.S_ISDIR(st.st_mode) == target.is_dir
    with pytest.raises(PermissionError):
        _read_contents(target.path, st)


@DARWIN_ONLY
def test_macos_exposes_a_tcc_signature_denial():
    """At least one refusal must be ``EPERM`` — the part mode bits cannot explain."""
    accesses = _scan()
    _report_once(accesses)
    _skip_unless_denied(accesses, need="a TCC-signature refusal")
    signed = [a for a in _denied(accesses) if a.is_tcc_signature]
    if not signed:
        pytest.skip(
            "this runner exposes only POSIX mode denials (EACCES), which a chmod could "
            f"reproduce anywhere; no TCC-class refusal was measured: {_detail(accesses)}"
        )
    for access in signed:
        assert access.errno_name == "EPERM", access.describe()


@DARWIN_ONLY
def test_plugin_fail_closed_seams_survive_the_denial():
    """The guard's path seams must answer on a refused path, not raise through it."""
    accesses = _scan()
    _report_once(accesses)
    _skip_unless_denied(accesses, need="the plugin fail-closed seams")
    target = _denied_dir(accesses) or _denied(accesses)[0]

    path_utils.clear_case_insensitivity_cache()
    assert isinstance(path_utils.is_case_insensitive_dir(target.path), bool)
    assert path_utils._probe_case_insensitive(target.path) in (True, False, None)
    assert path_utils.norm_abs_path(target.path)  # pure string work, never a stat
    assert path_utils.norm_case_key(target.path)  # probe verdict -> key, no exception
    child = target.path / "os02-child.txt"
    assert path_utils.is_within_root(child, target.path) is True
    assert path_utils.is_within_root(child, target.path / "elsewhere") is False


@DARWIN_ONLY
def test_installer_maps_the_real_errno_to_a_typed_refusal():
    """The installer's production mapping turns the real denial into an actionable envelope."""
    accesses = _scan()
    _report_once(accesses)
    _skip_unless_denied(accesses, need="the installer's typed envelope")
    install = _load_install_module()
    target = _denied_dir(accesses) or _denied(accesses)[0]
    home = target.path / "hermes-home"

    envelope = install._failure_from_oserror(target.err, home)
    assert isinstance(envelope, install.InstallFailure)
    assert envelope.error_code == "HOME_NOT_WRITABLE", envelope.error_code
    assert "permission denied" in envelope.message
    assert envelope.path, "the envelope must name the path that was refused"
    assert envelope.fix and "hermes-home" in envelope.fix, "the fix must offer a real way out"
    assert envelope.cause.startswith("PermissionError"), envelope.cause
    assert target.errno_name in envelope.cause, envelope.cause

    captured = io.StringIO()
    with contextlib.redirect_stderr(captured):
        rc = install._report_failure(envelope)
    rendered = captured.getvalue()
    assert rc == install.EXIT_ERROR == 1
    assert "install: FAILED [HOME_NOT_WRITABLE]" in rendered
    assert "fix:" in rendered
    assert "Traceback (most recent call last)" not in rendered, rendered


@DARWIN_ONLY
def test_installer_preflight_refuses_a_denied_home():
    """``preflight_home`` is read-only and must refuse before anything is copied."""
    accesses = _scan()
    _report_once(accesses)
    _skip_unless_denied(accesses, need="the installer preflight")
    target = _denied_dir(accesses)
    if target is None:
        pytest.skip(
            "only file-level denials were observed, so there is no directory to install into: "
            f"{_detail(accesses)}"
        )
    assert target is not None
    if os.access(str(target.path), os.W_OK):
        pytest.skip(
            f"{_display(target.path)} refuses content reads but os.access(W_OK) still says "
            "writable, so preflight's access() gate cannot be asserted on this runner; the "
            "copy seam (HOME_NOT_WRITABLE) stays the typed backstop"
        )

    install = _load_install_module()
    home = target.path / "hermes-home"
    with pytest.raises(install.InstallFailure) as excinfo:
        install.preflight_home(home)
    failure = excinfo.value
    assert failure.error_code == "HOME_NOT_WRITABLE", failure.error_code
    assert "not writable" in failure.message
    assert failure.fix
    assert not home.exists(), "preflight must not have created the home it refused"


# --------------------------------------------------------------------------- #
# the oracle needs a macOS runner to exist at all
# --------------------------------------------------------------------------- #
def test_ci_keeps_a_macos_runner_and_runs_this_suite():
    """Without the matrix entry this module never leaves its non-darwin skip."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "macos-latest" in workflow, "no macOS runner: the TCC probe can never execute"
    assert "packages/plugin/tests" in workflow, "the macOS job no longer runs the plugin suite"
