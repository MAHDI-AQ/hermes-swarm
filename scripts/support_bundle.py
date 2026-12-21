#!/usr/bin/env python3
"""Collect a redacted support bundle for hermes-swarm (OPS-05).

    python scripts/support_bundle.py                       # -> ./hermes-swarm-support-<utc>.zip
    python scripts/support_bundle.py --out /tmp/bundle.zip
    python scripts/support_bundle.py --log-lines 400 --no-doctor

The bundle contains, and nothing else:

* ``meta.json`` — versions (installed vs this checkout), Python/platform, whether
  each installed half is present, the install manifest summary, dependency
  availability, and the ``HERMES_HOME`` path rewritten to ``$HERMES_HOME``;
* ``health.json`` — bus counters only (scopes by state, members, steps, messages,
  claims, verdicts, artifacts, DB size, ``PRAGMA integrity_check``). No message
  bodies, no goal text, no member names;
* ``doctor.txt`` — ``hermes plugins doctor hermes-swarm --ci`` when the CLI exists;
* ``logs/gateway-tail.log`` — the last ``--log-lines`` lines of the host gateway log;
* ``verify.txt`` — only with ``--verify`` (runs ``dev-link.py --verify``);
* ``README.txt`` — what was collected and what was deliberately left out.

Every text member passes through :func:`redact`: the home path, the user name,
API keys/tokens/passwords, bearer headers, ``sk-``/``ghp_`` style keys, and email
addresses are replaced before anything is written to disk.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _prereq  # noqa: E402

ID = "hermes-swarm"
DB_REL = Path("plugin-data") / "swarm-bus" / "swarm_bus.db"
MANIFEST_NAME = ".install-manifest.json"
DEFAULT_LOG = Path("logs") / "gateway.log"
COUNTED_TABLES = (
    "scopes",
    "roster",
    "steps",
    "messages",
    "facts",
    "claims",
    "claim_history",
    "artifacts",
    "cursors",
    "events",
    "reviews",
    "workstreams",
    "worktrees",
    "audit_chain",
)

_KEY_RE = re.compile(
    r"(?i)(\b(?:api[_-]?key|apikey|token|secret|password|passwd|authorization|session[_-]?key|"
    r"access[_-]?token|refresh[_-]?token|client[_-]?secret)\b[\"']?\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|\S+)"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]+")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}")
_GHP_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,})")
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}")


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def resolve_home(override: str = "") -> Path:
    if override and override.strip():
        return Path(override.strip()).expanduser()
    env = str(os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        local_app = str(os.environ.get("LOCALAPPDATA") or "").strip()
        if local_app:
            cand = Path(local_app) / "hermes"
            if (cand).exists():
                return cand
            dot = Path.home() / ".hermes"
            return dot if dot.exists() else cand
    return Path.home() / ".hermes"


def _user_name() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return ""


def redact(text: str, *, home: Path) -> str:
    """Remove paths, user names, and credentials from *text*."""
    out = str(text or "")
    home_variants = {
        str(home),
        str(home).replace("\\", "/"),
        str(home).replace("/", "\\"),
    }
    try:
        resolved = str(home.resolve())
        home_variants |= {resolved, resolved.replace("\\", "/"), resolved.replace("/", "\\")}
    except Exception:
        pass
    for variant in sorted(home_variants, key=len, reverse=True):
        if variant and len(variant) > 3:
            out = out.replace(variant, "$HERMES_HOME")
    user = _user_name()
    if user and len(user) > 2:
        out = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", "<user>", out)
    out = _BEARER_RE.sub(r"\1 <redacted>", out)
    out = _KEY_RE.sub(r"\1<redacted>", out)
    out = _SK_RE.sub("sk-<redacted>", out)
    out = _GHP_RE.sub("<redacted>", out)
    out = _EMAIL_RE.sub("<email>", out)
    return out


def _read_yaml_version(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = re.search(r'^version:\s*["\']?([^"\'\s#]+)', text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _manifest_summary(plugin_dir: Path) -> dict:
    path = plugin_dir / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"present": False}
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    return {
        "present": True,
        "version": data.get("version"),
        "schema_version": data.get("schema_version"),
        "file_count": len(files),
        "partial_locked": bool(data.get("partial_locked")),
        "installed_at": data.get("installed_at") or data.get("created_at"),
    }


def _meta(home: Path) -> dict:
    plugin_dir = home / "plugins" / ID
    desktop_dir = home / "desktop-plugins" / ID
    skills = {}
    skills_src = home / "skills"
    if skills_src.is_dir():
        for child in sorted(skills_src.iterdir()):
            if child.is_dir() and (child / "SKILL.md").is_file():
                skills[child.name] = _read_yaml_version(child / "SKILL.md")
    return {
        "bundle_generated_at": _utc(),
        "plugin": ID,
        "hermes_home": "$HERMES_HOME",
        "installed_version": _read_yaml_version(plugin_dir / "plugin.yaml"),
        "checkout_version": _read_yaml_version(REPO_ROOT / "plugin.yaml"),
        "desktop_installed": desktop_dir.is_dir() or (plugin_dir / "desktop" / "plugin.js").is_file(),
        "plugin_installed": plugin_dir.is_dir(),
        "installed_skills": skills,
        "manifest": _manifest_summary(plugin_dir),
        "dependencies": {
            "pyyaml": "missing" if _prereq.missing_requirements() else "ok",
        },
        "runtime": {
            "python": sys.version.split()[0],
            "executable": redact(sys.executable, home=home),
            "platform": platform.platform(),
            "machine": platform.machine(),
        },
    }


def _health(home: Path) -> dict:
    db = home / DB_REL
    out: dict = {"db_present": db.is_file(), "db_bytes": db.stat().st_size if db.is_file() else 0}
    if not db.is_file():
        return out
    conn = None
    try:
        uri = f"{db.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.execute("PRAGMA busy_timeout=3000")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        out["integrity_check"] = str(integrity[0] if integrity else "unknown")
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        counts: dict[str, int] = {}
        for table in COUNTED_TABLES:
            if table not in tables:
                continue
            try:
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except sqlite3.Error:
                continue
        out["counts"] = counts
        if "scopes" in tables:
            try:
                out["scopes_by_state"] = {
                    str(state or "unknown"): int(n)
                    for state, n in conn.execute("SELECT state, COUNT(*) FROM scopes GROUP BY state")
                }
            except sqlite3.Error:
                pass
            try:
                row = conn.execute("SELECT MAX(created_ts) FROM scopes").fetchone()
                out["latest_scope_created_ts"] = str(row[0] or "") if row else ""
            except sqlite3.Error:
                pass
        out["table_count"] = len(tables)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return out


def _doctor(home: Path, *, enabled: bool) -> str:
    if not enabled:
        return "doctor: skipped (--no-doctor)\n"
    exe = shutil.which("hermes")
    if not exe:
        return "doctor: skipped (hermes CLI not on PATH)\n"
    try:
        kw: dict[str, object] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": {**os.environ, "HERMES_HOME": str(home)},
            "timeout": 120,
            "check": False,
        }
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if os.name == "nt" and cf:
            kw["creationflags"] = cf
        proc = subprocess.run([exe, "plugins", "doctor", ID, "--ci"], **kw)  # type: ignore[arg-type]
    except Exception as exc:
        return f"doctor: failed to run ({type(exc).__name__}: {exc})\n"
    return f"doctor: exit {proc.returncode}\n\n{proc.stdout or ''}\n{proc.stderr or ''}"


def _tail(path: Path, lines: int) -> str:
    if not path.is_file():
        return ""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            block = min(size, max(4096, lines * 400))
            fh.seek(size - block)
            raw = fh.read()
    except OSError:
        return ""
    text = raw.decode("utf-8", "replace")
    return "\n".join(text.splitlines()[-lines:])


def _verify(home: Path) -> str:
    script = REPO_ROOT / "scripts" / "dev-link.py"
    if _prereq.missing_requirements():
        return "verify: skipped (PyYAML missing)\n"
    if not script.is_file():
        return "verify: skipped (scripts/dev-link.py missing)\n"
    try:
        kw: dict[str, object] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": {**os.environ, "PYTHONUTF8": "1"},
            "timeout": 300,
            "check": False,
        }
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if os.name == "nt" and cf:
            kw["creationflags"] = cf
        proc = subprocess.run(
            [sys.executable, str(script), "--verify", "--hermes-home", str(home)],
            **kw,  # type: ignore[arg-type]
        )
    except Exception as exc:
        return f"verify: failed to run ({type(exc).__name__}: {exc})\n"
    return f"verify: exit {proc.returncode}\n\n{proc.stdout or ''}\n{proc.stderr or ''}"


README = """hermes-swarm support bundle

Collected by scripts/support_bundle.py. Contents:

  meta.json              versions, platform, manifest summary, dependency status
  health.json            bus counters and integrity_check (no message bodies)
  doctor.txt             `hermes plugins doctor hermes-swarm --ci` when available
  logs/gateway-tail.log  tail of the host gateway log
  verify.txt             only when the bundle was built with --verify
  README.txt             this file

Deliberately omitted: message/step bodies, goal text, member names, auth tokens,
environment variables, and the absolute HERMES_HOME path (rewritten to
$HERMES_HOME). API keys, tokens, passwords, bearer headers, sk-/ghp_ keys, emails,
and the OS user name are redacted from every text member before it is written.

Read it before sharing: it is diagnostics, not a data export.
"""


def build(home: Path, *, out: Path, log_lines: int, doctor: bool, verify: bool) -> dict:
    members: dict[str, str] = {
        "README.txt": README,
        "meta.json": json.dumps(_meta(home), indent=2, sort_keys=True),
        "health.json": json.dumps(_health(home), indent=2, sort_keys=True),
        "doctor.txt": _doctor(home, enabled=doctor),
    }
    tail = _tail(home / DEFAULT_LOG, log_lines)
    members["logs/gateway-tail.log"] = tail or "(no gateway log found)\n"
    if verify:
        members["verify.txt"] = _verify(home)

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, text in members.items():
            zf.writestr(name, redact(text, home=home))
    return {"path": str(out), "entries": sorted(members), "bytes": out.stat().st_size if out.exists() else 0}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description="Write a redacted hermes-swarm support bundle.")
    parser.add_argument("--hermes-home", default="", help="Override target $HERMES_HOME directory")
    parser.add_argument("--out", default="", help="Output zip path (default: ./hermes-swarm-support-<utc>.zip)")
    parser.add_argument("--log-lines", type=int, default=200, help="Gateway log lines to include (default 200)")
    parser.add_argument("--no-doctor", action="store_true", help="Skip `hermes plugins doctor`")
    parser.add_argument("--verify", action="store_true", help="Also run dev-link.py --verify (slower)")
    args = parser.parse_args(argv)

    home = resolve_home(args.hermes_home)
    out = Path(args.out).expanduser() if args.out else Path.cwd() / f"hermes-swarm-support-{_stamp()}.zip"
    try:
        receipt = build(
            home,
            out=out,
            log_lines=max(1, int(args.log_lines)),
            doctor=not args.no_doctor,
            verify=bool(args.verify),
        )
    except Exception as exc:
        print(f"ERROR: could not build the support bundle: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"support bundle: {receipt['path']} ({len(receipt['entries'])} entries, {receipt['bytes']} bytes)")
    for name in receipt["entries"]:
        print(f"  - {name}")
    print("redacted: $HERMES_HOME, user name, api keys/tokens/passwords, bearer/sk-/ghp_ keys, emails")
    return 0


if __name__ == "__main__":
    sys.exit(main())
