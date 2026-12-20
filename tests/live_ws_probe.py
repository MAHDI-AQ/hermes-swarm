"""Live acceptance probe: run a slash command on the RUNNING desktop backend
through the app's own ``/api/ws`` JSON-RPC transport — the real path a typed
``/swarm`` takes, not a simulation. This is the gate that catches "the command
works in unit tests but not in the running app".

Usage (hermes venv python, any cwd):
    python live_ws_probe.py [session-suffix] [command]

- session-suffix: pick the stored session whose id ends with this (default:
  the most recent desktop session).
- command: slash command to run (default: /swarm).

Exit codes: 0 completed RPC (output printed verbatim); 2 no live backend;
3 no matching session; 4 resume failed.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

# The Hermes runtime this probe drives is the installed app, not this repo.
# HERMES_HOME defaults to ~/.hermes (or %LOCALAPPDATA%\hermes on Windows).
HERMES_HOME = Path(
    os.environ.get("HERMES_HOME")
    or (
        Path(os.environ["LOCALAPPDATA"]) / "hermes"
        if os.environ.get("LOCALAPPDATA")
        else Path.home() / ".hermes"
    )
)
os.environ.setdefault("HERMES_HOME", str(HERMES_HOME))
sys.path.insert(0, str(HERMES_HOME / "hermes-agent"))

from gateway import host_rendezvous as hr  # noqa: E402
import websockets  # noqa: E402


async def rpc(ws, rid, method, params):
    await ws.send(json.dumps({"id": rid, "method": method, "params": params}) + "\n")
    while True:
        frame = await asyncio.wait_for(ws.recv(), timeout=60)
        try:
            data = json.loads(frame)
        except Exception:
            continue
        if data.get("id") == rid:
            return data


async def main() -> int:
    suffix = sys.argv[1] if len(sys.argv) > 1 else ""
    command = sys.argv[2] if len(sys.argv) > 2 else "/swarm"
    rec = hr.read_record("desktop-serve")
    token = hr.read_token("desktop-serve")
    if not rec or not rec.port:
        print("no live desktop-serve backend (start the desktop app first)")
        return 2
    url = f"ws://127.0.0.1:{rec.port}/api/ws?token={token}"
    async with websockets.connect(url, max_size=2 ** 22) as ws:
        await asyncio.wait_for(ws.recv(), timeout=15)  # gateway.ready
        lst = await rpc(ws, 1, "session.list", {})
        sessions = (lst.get("result") or {}).get("sessions") or []
        target = None
        for s in sessions:
            if suffix and str(s.get("id") or "").endswith(suffix):
                target = s
                break
        if target is None and not suffix and sessions:
            target = sessions[0]
        if target is None:
            print(
                f"no session matches suffix {suffix!r}; sessions: "
                + ", ".join(str(s.get("id")) for s in sessions[:8])
            )
            return 3
        resumed = await rpc(ws, 2, "session.resume", {"session_id": target["id"]})
        res = resumed.get("result") or {}
        sid = res.get("session_id")
        if not sid:
            print("resume failed:", json.dumps(resumed)[:400])
            return 4
        out = await rpc(ws, 3, "slash.exec", {"command": command, "session_id": sid})
        payload = (out.get("result") or {}).get("output")
        print(payload if payload is not None else json.dumps(out)[:800])
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
