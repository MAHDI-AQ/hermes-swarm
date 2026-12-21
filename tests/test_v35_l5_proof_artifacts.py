"""v0.35.0 Lane L5 tests: artifact tiering, auto-indexing, proof gallery, and CDP runner hardening."""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

from _board import artifacts_board, labels
from _oracles import visual


# ---------------------------------------------------------------------------
# 1. Artifact tier classification & MIME/SHA helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("art_type", "name", "mime", "kind", "body_len", "expected_tier"),
    [
        # Internal plumbing (mirroring sw-94bbfff0c2 shapes)
        ("evidence", "evidence:abc123", "", "evidence", 400, "internal"),
        ("context_pack", "brief:step-1", "", "context_pack", 800, "internal"),
        ("delta", "submit", "", "note", 500, "internal"),
        ("report", "structured-output-1", "", "report", 600, "internal"),
        ("report", "structured-output-4", "application/json", "report", 1200, "internal"),
        ("report", "chore_sweep:sw-demo01", "", "report", 900, "internal"),
        ("report", "completion-receipt.json", "application/json", "report", 81262, "internal"),
        ("report", "artifact.md", "text/markdown", "report", 73, "internal"),
        ("verdict", "verdict-step-2", "", "verdict", 300, "internal"),
        ("scope_digest", "digest", "", "scope_digest", 400, "internal"),
        ("note", "scratch-note", "", "note", 250, "internal"),
        ("log", "random-output.txt", "text/plain", "log", 200, "internal"),
        # Real deliverables
        ("file", "audio.js", "text/javascript", "file", 37077, "deliverable"),
        ("file", "index.html", "text/html", "file", 4096, "deliverable"),
        ("file", "README.md", "text/markdown", "file", 1024, "deliverable"),
        ("diff", "feature.patch", "text/x-diff", "diff", 512, "deliverable"),
        ("url", "preview", "", "url", 0, "deliverable"),
        ("data", "metrics.json", "application/json", "data", 640, "deliverable"),
        ("report", "architecture-report.md", "text/markdown", "report", 2400, "deliverable"),
        # Proof artifacts (domain-agnostic by MIME / extension / output kind)
        ("screenshot", "desktop-home.png", "image/png", "image", 12000, "proof"),
        ("visual_diff", "compare-after.webp", "image/webp", "image", 9000, "proof"),
        ("image", "diagram.svg", "image/svg+xml", "image", 3500, "proof"),
        ("file", "snapshot.png", "", "file", 8000, "proof"),
        ("log", "qa2-verify-output.txt", "text/plain", "log", 1800, "proof"),
        ("proof_log", "pytest-run.log", "text/plain", "proof_log", 900, "proof"),
        ("proof_report", "audit-summary.md", "text/markdown", "proof_report", 1100, "proof"),
    ],
)
def test_classify_artifact_tier(
    art_type: str,
    name: str,
    mime: str,
    kind: str,
    body_len: int,
    expected_tier: str,
) -> None:
    actual = labels.classify_artifact_tier(
        art_type,
        name=name,
        mime=mime,
        kind=kind,
        body_len=body_len,
    )
    assert actual == expected_tier


def test_classify_artifact_tier_dict_and_meta_proof_flag() -> None:
    assert labels.classify_artifact_tier({"type": "log", "name": "run.txt", "meta": {"exit_code": 0}}) == "proof"
    assert labels.classify_artifact_tier({"type": "report", "name": "summary.md", "meta": {"tier": "proof"}, "body_len": 500}) == "proof"
    # Hard internal names cannot be promoted even with meta tier=proof
    assert labels.classify_artifact_tier({"type": "report", "name": "completion-receipt.json", "meta": {"tier": "proof"}, "body_len": 5000}) == "internal"


def test_sensitive_index_path_rejects_secrets_and_traversal() -> None:
    for bad in (
        "",
        "../outside.txt",
        "src/../../secret.txt",
        ".env",
        "config/.env.local",
        "auth.json",
        "credentials.json",
        "certs/server.pem",
        "keys/private.key",
        "state/swarm_bus.db",
        "state/swarm_bus.db-wal",
        "node_modules/pkg/index.js",
        ".git/config",
        "__pycache__/mod.pyc",
    ):
        assert labels._is_sensitive_index_path(bad) is True, f"expected sensitive: {bad}"
    for ok in ("src/app.js", "index.html", "docs/README.md", "qa/verify-output.txt"):
        assert labels._is_sensitive_index_path(ok) is False, f"expected allowed: {ok}"


def test_guess_mime_and_sha256(tmp_path: Path) -> None:
    target = tmp_path / "module.mjs"
    content = b"export const answer = 42;\n"
    target.write_bytes(content)
    mime, size, sha = labels.guess_mime_and_sha256(str(target))
    assert mime == "text/javascript"
    assert size == len(content)
    assert sha == hashlib.sha256(content).hexdigest()

    # Files larger than max_bytes keep mime + size and omit partial hash
    _m2, size2, sha2 = labels.guess_mime_and_sha256(str(target), max_bytes=4)
    assert size2 == len(content)
    assert sha2 == ""


# ---------------------------------------------------------------------------
# 2. _build_unified_files_slice: tiering, auto-indexing, proof gallery, caps
# ---------------------------------------------------------------------------


def _sample_artifact(art_id: int, *, art_type: str, name: str, mime: str = "", body_len: int = 200, path: str = "", sha256: str = "", kind: str = "file", category: str = "diff") -> dict:
    return {
        "id": art_id,
        "artifact_id": art_id,
        "scope_id": "sw-test",
        "scope_label": "Primary",
        "step_id": 1,
        "name": name,
        "type": art_type,
        "kind": kind,
        "category": category,
        "friendly_kind": labels._friendly_kind_label(kind, art_type),
        "mime": mime,
        "sha256": sha256,
        "bytes": body_len,
        "body": "x" * min(body_len, 40),
        "body_len": body_len,
        "truncated": body_len > 40,
        "path": path,
        "uri": "",
        "producer_label": "builder",
        "lock_holder": "",
        "annotations_count": 0,
        "created_ts": 1000.0 + art_id,
        "version": 1,
        "meta": {},
    }


def test_unified_files_slice_separates_tiers_and_indexes_workspace_and_scratch(tmp_path: Path) -> None:
    proj = tmp_path / "project"
    proj.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("do not index", encoding="utf-8")

    js_dir = proj / "js"
    js_dir.mkdir()
    render_js = js_dir / "render.js"
    render_bytes = b"export function render() { return true; }\n"
    render_js.write_bytes(render_bytes)
    render_sha = hashlib.sha256(render_bytes).hexdigest()

    audio_js = js_dir / "audio.js"
    audio_bytes = b"export function beep() {}\n"
    audio_js.write_bytes(audio_bytes)
    audio_sha = hashlib.sha256(audio_bytes).hexdigest()

    # Sensitive files inside project_root must never be indexed
    (proj / ".env").write_text("SECRET=demo\n", encoding="utf-8")
    (proj / "swarm_bus.db").write_bytes(b"sqlite-placeholder")
    (proj / "cert.pem").write_text("dummy", encoding="utf-8")

    # Scratch dir with proof image + proof log + unrelated non-proof file + empty file
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    png_file = scratch / "after-ui.png"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    png_file.write_bytes(png_bytes)
    proof_log = scratch / "qa-verify-output.txt"
    proof_log.write_text("PASS 12/12\n", encoding="utf-8")
    (scratch / "draft-notes.txt").write_text("not a proof file\n", encoding="utf-8")
    (scratch / "empty-screenshot.png").write_bytes(b"")

    db_artifacts = [
        _sample_artifact(1, art_type="evidence", name="evidence:111", kind="evidence", category="check"),
        _sample_artifact(2, art_type="context_pack", name="brief:s1", kind="context_pack", category="note"),
        _sample_artifact(3, art_type="delta", name="submit", kind="note", category="note", body_len=500),
        _sample_artifact(4, art_type="report", name="structured-output-1", kind="report", category="note", body_len=400),
        _sample_artifact(5, art_type="report", name="chore_sweep:sw-test", kind="report", category="note", body_len=700),
        _sample_artifact(6, art_type="report", name="completion-receipt.json", kind="report", category="note", body_len=80000),
        _sample_artifact(7, art_type="report", name="artifact.md", kind="report", category="note", body_len=73),
        _sample_artifact(8, art_type="verdict", name="verdict-1", kind="verdict", category="check"),
        _sample_artifact(9, art_type="log", name="qa2-verify-output.txt", mime="text/plain", kind="log", category="diff", body_len=350),
        _sample_artifact(10, art_type="file", name="audio.js", mime="text/javascript", path="js/audio.js", sha256=audio_sha, body_len=len(audio_bytes)),
    ]

    claims = [
        {
            "scope_id": "sw-test",
            "scope_label": "Primary",
            "item": "sw-test/js/render.js",
            "display_item": "js/render.js",
            "holder": "s1",
            "holder_session": "s1",
            "holder_label": "builder",
            "expires_in": 60,
            "heartbeat_ts": 100.0,
            "ts": 100.0,
        },
        {
            "scope_id": "sw-test",
            "scope_label": "Primary",
            "item": "../outside.txt",
            "display_item": "../outside.txt",
            "holder": "s1",
            "holder_session": "s1",
            "holder_label": "builder",
            "expires_in": 60,
            "heartbeat_ts": 100.0,
            "ts": 100.0,
        },
        {
            "scope_id": "sw-test",
            "scope_label": "Primary",
            "item": ".env",
            "display_item": ".env",
            "holder": "s1",
            "holder_session": "s1",
            "holder_label": "builder",
            "expires_in": 60,
            "heartbeat_ts": 100.0,
            "ts": 100.0,
        },
    ]
    claim_history = [
        {
            "id": 1,
            "scope_id": "sw-test",
            "scope_label": "Primary",
            "item": "js/audio.js",
            "display_item": "js/audio.js",
            "holder_session": "s1",
            "holder_label": "builder",
            "actor_label": "builder",
            "ts": 99.0,
        },
        {
            "id": 2,
            "scope_id": "sw-test",
            "scope_label": "Primary",
            "item": "swarm_bus.db",
            "display_item": "swarm_bus.db",
            "holder_session": "s1",
            "holder_label": "builder",
            "actor_label": "builder",
            "ts": 99.0,
        },
    ]

    deliverables, claims_summary, files_payload = artifacts_board._build_unified_files_slice(
        claims=claims,
        artifacts=db_artifacts,
        claim_history=claim_history,
        total_raw_evidence=1,
        files_prose_map={},
        timeline_messages=[],
        lookup_lock_holder=lambda *args: "",
        ann_counts_by_art={},
        project_root=str(proj),
        scratch_dirs=(str(scratch),),
        workspace_files=["cert.pem", str(outside)],
    )

    # Overview deliverables exclude internal plumbing
    assert {d["name"] for d in deliverables} == {"audio.js", "qa2-verify-output.txt"}
    assert claims_summary["deliverables_count"] == 2

    # Backwards-compatible keys preserved
    for req_key in ("items", "locks", "counts", "proof_gallery", "deliverables", "internal_logs"):
        assert req_key in files_payload
    for cnt_key in ("all", "images", "notes", "diffs", "checks", "deliverables", "proof", "internal"):
        assert cnt_key in files_payload["counts"]

    # Every item carries tier
    assert all(it.get("tier") in ("deliverable", "proof", "internal") for it in files_payload["items"])

    # Real deliverables: audio.js (DB, deduplicated against claim_history!) + render.js (auto-indexed!)
    deliv_names = [it["name"] for it in files_payload["deliverables"]]
    assert sorted(deliv_names) == ["audio.js", "render.js"]
    render_entry = next(it for it in files_payload["deliverables"] if it["name"] == "render.js")
    assert render_entry["mime"] == "text/javascript"
    assert render_entry["bytes"] == len(render_bytes)
    assert render_entry["sha256"] == render_sha

    # Proof gallery: qa2-verify-output.txt (DB) + after-ui.png (scratch) + qa-verify-output.txt (scratch)
    proof_names = sorted(it["name"] for it in files_payload["proof_gallery"])
    assert proof_names == ["after-ui.png", "qa-verify-output.txt", "qa2-verify-output.txt"]
    png_entry = next(it for it in files_payload["proof_gallery"] if it["name"] == "after-ui.png")
    assert png_entry["mime"] == "image/png"
    assert png_entry["sha256"] == hashlib.sha256(png_bytes).hexdigest()

    # Internal plumbing isolated cleanly; excluded evidence/context_pack never reappear
    internal_names = {it["name"] for it in files_payload["internal_logs"]}
    assert internal_names == {
        "submit",
        "structured-output-1",
        "chore_sweep:sw-test",
        "completion-receipt.json",
        "artifact.md",
        "verdict-1",
    }
    all_names = {it["name"] for it in files_payload["items"]}
    assert all_names.isdisjoint({".env", "swarm_bus.db", "cert.pem", "outside.txt", "draft-notes.txt", "empty-screenshot.png", "evidence:111", "brief:s1"})

    # Count parity
    counts = files_payload["counts"]
    assert counts["all"] == len(files_payload["items"])
    assert counts["deliverables"] == len(files_payload["deliverables"]) == 2
    assert counts["proof"] == len(files_payload["proof_gallery"]) == 3
    assert counts["internal"] == len(files_payload["internal_logs"]) == 6
    assert counts["deliverables"] + counts["proof"] + counts["internal"] == counts["all"]


def test_unified_files_slice_enforces_index_caps(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    wf_list = []
    for i in range(6):
        f = proj / f"mod_{i}.js"
        f.write_text(f"export const v = {i};\n", encoding="utf-8")
        wf_list.append(f"mod_{i}.js")

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    for i in range(5):
        (scratch / f"shot_{i}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([i]) * 16)

    _deliv, _cs, files_payload = artifacts_board._build_unified_files_slice(
        claims=[],
        artifacts=[],
        claim_history=[],
        total_raw_evidence=0,
        files_prose_map={},
        timeline_messages=[],
        lookup_lock_holder=lambda *args: "",
        ann_counts_by_art={},
        project_root=str(proj),
        scratch_dirs=(str(scratch),),
        workspace_files=wf_list,
        max_indexed_deliverables=3,
        max_indexed_proofs=2,
    )
    assert len(files_payload["deliverables"]) == 3
    assert len(files_payload["proof_gallery"]) == 2


# ---------------------------------------------------------------------------
# 3. _oracles/visual.py CDP readiness, retry/backoff, teardown & proof meta
# ---------------------------------------------------------------------------


def _start_cdp_stub(fail_count: int = 0):
    state = {"hits": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            state["hits"] += 1
            if self.path != "/json/version":
                self.send_response(404)
                self.end_headers()
                return
            if state["hits"] <= fail_count:
                self.send_response(503)
                self.end_headers()
                return
            body = json.dumps({"Browser": "Chrome/Stub", "webSocketDebuggerUrl": "ws://127.0.0.1/stub"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, state


def test_probe_cdp_version_and_wait_for_cdp_ready() -> None:
    ok_bad_port, err_bad_port = visual.probe_cdp_version(0)
    assert ok_bad_port is False
    assert "out of range" in err_bad_port["error"]

    server, port, state = _start_cdp_stub(fail_count=2)
    try:
        ok_first, err_first = visual.probe_cdp_version(port, timeout_s=1.0)
        assert ok_first is False
        assert err_first["status"] == 503

        payload = visual.wait_for_cdp_ready(port, total_timeout_s=3.0, retry_interval_s=0.05, max_interval_s=0.1)
        assert payload["Browser"] == "Chrome/Stub"
        assert state["hits"] == 3
    finally:
        server.shutdown()
        server.server_close()


def test_run_with_cdp_retry_transient_vs_fatal() -> None:
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("WebSocket handshake failed: ECONNRESET")
        return "connected"

    assert visual.run_with_cdp_retry(flaky, attempts=4, base_delay_s=0.05, max_delay_s=0.1) == "connected"
    assert calls["n"] == 3

    fatal_calls = {"n": 0}

    def non_transient() -> str:
        fatal_calls["n"] += 1
        raise ValueError("invalid selector syntax")

    with pytest.raises(ValueError, match="invalid selector"):
        visual.run_with_cdp_retry(non_transient, attempts=4, base_delay_s=0.05, max_delay_s=0.1)
    assert fatal_calls["n"] == 1


def test_run_chrome_cli_timeout_kills_tree_and_retries_transient(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    killed: list[int] = []
    monkeypatch.setattr(visual, "_kill_process_tree", lambda pid: killed.append(pid))

    class _TimeoutProc:
        def __init__(self, *args, **kwargs):
            self.pid = 424242
            self.returncode = None
            self._calls = 0

        def communicate(self, timeout=None):
            self._calls += 1
            if self._calls == 1:
                raise subprocess.TimeoutExpired(cmd="chrome", timeout=timeout or 5.0)
            return ("", "")

        def poll(self):
            return -9

    monkeypatch.setattr(visual.subprocess, "Popen", _TimeoutProc)
    shot = tmp_path / "timeout.png"
    res = visual._run_chrome_cli("chrome", "http://127.0.0.1:9999/", shot, timeout_s=5.0)
    assert res["ok"] is False
    assert res["rc"] == 124
    assert killed == [424242]

    # Retry once on transient startup failure and succeed on attempt 2
    attempts = {"n": 0}

    class _RetryProc:
        def __init__(self, *args, **kwargs):
            attempts["n"] += 1
            self.pid = 100 + attempts["n"]
            self.returncode = 1 if attempts["n"] == 1 else 0

        def communicate(self, timeout=None):
            if attempts["n"] == 1:
                return ("", "ERROR: profile appears to be in use")
            shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x01" * 16)
            return ("<html><body>ok</body></html>", "")

        def poll(self):
            return self.returncode

    monkeypatch.setattr(visual.subprocess, "Popen", _RetryProc)
    res_ok = visual._run_chrome_cli("chrome", "http://127.0.0.1:9999/", shot, timeout_s=5.0, max_attempts=2)
    assert res_ok["ok"] is True
    assert attempts["n"] == 2


def test_attachment_meta_sets_proof_tier_bytes_and_sha256(tmp_path: Path) -> None:
    after = tmp_path / "after.png"
    data = b"\x89PNG\r\n\x1a\n" + b"demo-proof"
    after.write_bytes(data)
    meta = visual.attachment_meta({"screenshots": {"after": str(after)}, "url": "http://127.0.0.1:8000/", "backend": "chrome-cli"})
    assert meta["tier"] == "proof"
    assert meta["bytes"] == len(data)
    assert meta["sha256"] == hashlib.sha256(data).hexdigest()
    assert meta["mime"] == "image/png"
