"""Persisted audit-chain anchor: the tamper-evidence fence for ``audit_chain`` (v25 DATA-07).

Why this module exists
----------------------
``audit_chain`` rows are individually hash-chained, so *any prefix of a valid chain is
itself a valid chain*.  Without an out-of-band record of "how long the chain is and
which hash its head carries", deleting the tail (or a whole middle segment) and then
appending a freshly forged row verifies green: every surviving row still recomputes.

Contract
--------
* ``audit_chain_anchor`` (single row, ``id = 1``) stores the committed chain state after
  the last trusted append: ``chain_count``, ``head_seq``, ``head_hash``, ``generation``,
  ``reset_count`` and ``updated_ts``.
* ``audit_append`` validates the *pre-append* state against the anchor inside the same
  ``BEGIN IMMEDIATE`` transaction, inserts only if they agree, and re-anchors in that
  same transaction.  A divergent chain therefore **cannot be re-anchored** by appending:
  the append is refused with ``error_code = "audit_chain_tampered"``.
* ``audit_verify`` (full) and ``_audit_verify_incremental`` (board ``/state`` + ``/ws``)
  compare the live table against the anchor on every call.  Any divergence fails closed
  with the typed code ``audit_chain_tampered``; a non-empty chain with no anchor fails
  closed with ``audit_anchor_missing``.
* Two escapes exist and both are deliberate:
  - a *fully emptied* chain (``COUNT(*) = 0``) may restart the anchor (``generation``
    and ``reset_count`` are incremented, and the external receipt, when one exists, is
    archived instead of deleted).  There is no surviving history left to anchor.
  - ``audit_chain_reanchor()`` re-seeds the anchor only after a full hash re-verification
    (operational escape hatch for restore/compaction).
* The anchor lives in the same SQLite file as the chain.  It defends truncation,
  reordering and in-place rewrite of the row stream; it does not defend deletion of the
  anchor row itself.  The JSONL receipt beside the database (see
  :func:`auto_receipt_path`) is the second, file-level anchor for that case.

``error_code`` values
---------------------
``audit_chain_tampered``
    The live chain disagrees with the persisted anchor (truncated / extended /
    re-ordered / head rewritten) or the row hashes do not recompute.
``audit_anchor_missing``
    The chain has entries but no anchor row exists (or the anchor table is absent), so
    non-truncation cannot be proven; fail closed.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

ANCHOR_TABLE = "audit_chain_anchor"
ANCHOR_ID = 1
ZERO_HASH = "0" * 64

ERROR_TAMPERED = "audit_chain_tampered"
ERROR_ANCHOR_MISSING = "audit_anchor_missing"

RECEIPT_FILENAME = "audit_receipts.jsonl"

ANCHOR_DDL = (
    f"CREATE TABLE IF NOT EXISTS {ANCHOR_TABLE} ("
    " id INTEGER PRIMARY KEY CHECK (id = 1),"
    " chain_count INTEGER NOT NULL,"
    " head_seq INTEGER NOT NULL,"
    " head_hash TEXT NOT NULL,"
    " generation INTEGER NOT NULL DEFAULT 1,"
    " reset_count INTEGER NOT NULL DEFAULT 0,"
    " updated_ts REAL NOT NULL"
    ")"
)

#: Live chain shape in one statement (count / seq bounds / head row).
CHAIN_STATE_SQL = (
    "SELECT COUNT(*), COALESCE(MAX(seq), 0), COALESCE(MIN(seq), 0),"
    " (SELECT seq FROM audit_chain ORDER BY seq DESC LIMIT 1),"
    " (SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1)"
    " FROM audit_chain"
)

#: Live chain shape **plus** the persisted anchor **plus** SQLite's data_version, in a
#: single statement so the incremental verifier still issues exactly one query.
INCREMENTAL_STATE_SQL = (
    "SELECT COUNT(*), COALESCE(MAX(seq), 0), COALESCE(MIN(seq), 0),"
    " (SELECT seq FROM audit_chain ORDER BY seq DESC LIMIT 1),"
    " (SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1),"
    " (SELECT chain_count FROM audit_chain_anchor WHERE id = 1),"
    " (SELECT head_seq FROM audit_chain_anchor WHERE id = 1),"
    " (SELECT head_hash FROM audit_chain_anchor WHERE id = 1)"
    " FROM audit_chain"
)

ANCHOR_STATE_SQL = (
    "SELECT chain_count, head_seq, head_hash, generation, reset_count, updated_ts"
    f" FROM {ANCHOR_TABLE} WHERE id = 1"
)


class AuditChainTamperedError(RuntimeError):
    """Typed fail-closed error raised by :func:`packages.plugin._bus.governance.audit_verify_strict`."""

    code = ERROR_TAMPERED

    def __init__(
        self,
        message: str = "audit_chain integrity check failed",
        *,
        anomalies: Iterable[str] | None = None,
        error_code: str = ERROR_TAMPERED,
        **detail: Any,
    ) -> None:
        super().__init__(message)
        self.error_code = str(error_code or ERROR_TAMPERED)
        self.anomalies = [str(a) for a in (anomalies or ())]
        self.detail = dict(detail)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error": str(self),
            "error_code": self.error_code,
            "retryable": False,
            "verified": False,
            "anomalies": list(self.anomalies),
        }
        out.update(self.detail)
        return out


def _values(row: Any) -> tuple[Any, ...]:
    return tuple(row) if row is not None else ()


def anchor_table_exists(conn: sqlite3.Connection) -> bool:
    """True when ``audit_chain_anchor`` is present in this database."""
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (ANCHOR_TABLE,),
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def ensure_anchor_table(conn: sqlite3.Connection) -> None:
    """Create the anchor table if absent. Only call on a writable connection/transaction."""
    conn.execute(ANCHOR_DDL)


def read_anchor(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Return the persisted anchor row, or ``None`` when absent (never raises)."""
    try:
        row = conn.execute(ANCHOR_STATE_SQL).fetchone()
    except sqlite3.Error:
        return None
    vals = _values(row)
    if not vals or len(vals) < 6:
        return None
    return {
        "chain_count": int(vals[0] or 0),
        "head_seq": int(vals[1] or 0),
        "head_hash": str(vals[2] or ""),
        "generation": int(vals[3] or 0),
        "reset_count": int(vals[4] or 0),
        "updated_ts": float(vals[5] or 0.0),
    }


def live_chain_state(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return ``{count, max_seq, min_seq, head_seq, head_hash}`` for the live chain."""
    vals = _values(conn.execute(CHAIN_STATE_SQL).fetchone())
    while len(vals) < 5:
        vals = vals + (None,)
    return {
        "count": int(vals[0] or 0),
        "max_seq": int(vals[1] or 0),
        "min_seq": int(vals[2] or 0),
        "head_seq": int(vals[3] or 0),
        "head_hash": str(vals[4] or ""),
    }


def anchor_anomalies(
    anchor: dict[str, Any] | None,
    *,
    count: int,
    head_seq: int,
    head_hash: str,
) -> list[str]:
    """Compare a live chain shape against the anchor; empty list means "trusted".

    A non-empty chain without an anchor is **not** trusted (``audit_anchor_missing``):
    an unanchored prefix cannot be distinguished from a truncated one.
    """
    n = int(count or 0)
    if anchor is None:
        return [ERROR_ANCHOR_MISSING] if n > 0 else []
    a_count = int(anchor.get("chain_count") or 0)
    a_head_seq = int(anchor.get("head_seq") or 0)
    a_head_hash = str(anchor.get("head_hash") or "")
    if n == 0 and a_count == 0:
        return []
    out: list[str] = []
    if n < a_count:
        out.append("chain_truncated")
    elif n > a_count:
        out.append("chain_extended")
    if n > 0 and int(head_seq or 0) != a_head_seq:
        out.append("chain_head_seq_mismatch")
    if n > 0 and str(head_hash or "") != a_head_hash:
        out.append("chain_head_hash_mismatch")
    return out


def write_anchor(
    conn: sqlite3.Connection,
    *,
    count: int,
    head_seq: int,
    head_hash: str,
    now: float | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """Upsert the anchor from inside the append transaction and return the new row."""
    ts = float(now if now is not None else time.time())
    current = read_anchor(conn)
    gen = int((current or {}).get("generation") or 0)
    resets = int((current or {}).get("reset_count") or 0)
    if reset:
        resets += 1
    gen = gen + 1 if (reset or gen <= 0) else gen
    conn.execute(
        f"INSERT INTO {ANCHOR_TABLE}"
        "(id, chain_count, head_seq, head_hash, generation, reset_count, updated_ts)"
        " VALUES(1, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET"
        " chain_count=excluded.chain_count,"
        " head_seq=excluded.head_seq,"
        " head_hash=excluded.head_hash,"
        " generation=excluded.generation,"
        " reset_count=excluded.reset_count,"
        " updated_ts=excluded.updated_ts",
        (int(count), int(head_seq), str(head_hash or ""), gen, resets, ts),
    )
    return {
        "chain_count": int(count),
        "head_seq": int(head_seq),
        "head_hash": str(head_hash or ""),
        "generation": gen,
        "reset_count": resets,
        "updated_ts": ts,
    }


def db_file_path(conn: sqlite3.Connection) -> Path | None:
    """Return the on-disk path of the ``main`` database, or ``None`` for ``:memory:``."""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        vals = _values(row)
        if len(vals) < 3:
            continue
        if str(vals[1] or "") != "main":
            continue
        name = str(vals[2] or "")
        if not name or name == ":memory:":
            return None
        return Path(name)
    return None


def auto_receipt_path(conn: sqlite3.Connection) -> Path | None:
    """Derive the default JSONL receipt beside the database (``audit_receipts.jsonl``).

    Production verification (``/audit/verify``, ``/state``) calls ``audit_verify`` without a
    ``receipt_path``; deriving it from the DB file is what makes the receipt an external
    anchor in production instead of a test-only feature.
    """
    dbp = db_file_path(conn)
    if dbp is None:
        return None
    try:
        return dbp.parent / RECEIPT_FILENAME
    except OSError:
        return None


def rotate_receipt(receipt_path: str | os.PathLike[str] | None, generation: int) -> Path | None:
    """Archive a receipt file before a chain generation restart; never deletes evidence."""
    if receipt_path is None:
        return None
    p = Path(receipt_path)
    try:
        if not p.is_file():
            return None
        suffix = f".gen{int(generation or 0)}-{int(time.time())}"
        target = p.with_name(p.name + suffix)
        idx = 1
        while target.exists():
            target = p.with_name(f"{p.name}{suffix}-{idx}")
            idx += 1
        p.replace(target)
        return target
    except OSError:
        return None
