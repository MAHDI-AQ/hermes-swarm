"""Wave 28.12 — IaC plan-to-Outbox guard.

Read / validate / plan / dry-run invocations of ``terraform``/``tofu``, ``kubectl``,
``helm``, ``ansible``, ``aws``, ``gcloud`` and ``az`` are allowed directly. Mutating
invocations (``apply``, ``destroy``, ``delete``, ``rollout``, ``upgrade``, …) are never
executed by an agent: they are staged into the project's Visual Outbox Tray
(``.swarm/outbox/``) with the plan diff attached and ``requires_approval: true``.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Any

DECISION_ALLOW = "allow"
DECISION_OUTBOX = "outbox"
DECISION_PASS = "pass"

_ALLOW = "allow"
_MUTATE = "outbox"

_LEAD_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPERS = {"sudo", "doas", "env", "time", "nohup", "command", "builtin", "exec", "nice", "timeout", "stdbuf"}
_DRY_RUN_RE = re.compile(r"^--dry[-_]run(?:=(?:client|server|true|1))?$", re.IGNORECASE)

# tool -> verb -> decision (only verbs we explicitly know). Anything else for a mutation-capable
# IaC tool is staged conservatively.
_TOOL_RULES: dict[str, dict[str, str]] = {
    "terraform": {
        "plan": _ALLOW, "show": _ALLOW, "validate": _ALLOW, "fmt": _ALLOW, "init": _ALLOW,
        "providers": _ALLOW, "lock": _ALLOW, "version": _ALLOW, "output": _ALLOW, "graph": _ALLOW,
        "import": _MUTATE, "apply": _MUTATE, "destroy": _MUTATE, "taint": _MUTATE,
        "untaint": _MUTATE, "refresh": _MUTATE, "force-unlock": _MUTATE,
    },
    "tofu": {
        "plan": _ALLOW, "show": _ALLOW, "validate": _ALLOW, "fmt": _ALLOW, "init": _ALLOW,
        "providers": _ALLOW, "version": _ALLOW, "output": _ALLOW, "graph": _ALLOW,
        "import": _MUTATE, "apply": _MUTATE, "destroy": _MUTATE, "taint": _MUTATE,
        "untaint": _MUTATE, "refresh": _MUTATE, "force-unlock": _MUTATE,
    },
    "kubectl": {
        "get": _ALLOW, "describe": _ALLOW, "logs": _ALLOW, "explain": _ALLOW, "diff": _ALLOW,
        "top": _ALLOW, "api-resources": _ALLOW, "api-versions": _ALLOW, "version": _ALLOW,
        "cluster-info": _ALLOW, "wait": _ALLOW, "auth": _ALLOW, "config": _ALLOW,
        "apply": _MUTATE, "create": _MUTATE, "delete": _MUTATE, "replace": _MUTATE,
        "patch": _MUTATE, "edit": _MUTATE, "scale": _MUTATE, "set": _MUTATE, "expose": _MUTATE,
        "run": _MUTATE, "rollout": _MUTATE, "drain": _MUTATE, "cordon": _MUTATE,
        "uncordon": _MUTATE, "taint": _MUTATE, "label": _MUTATE, "annotate": _MUTATE,
        "autoscale": _MUTATE, "exec": _MUTATE, "cp": _MUTATE, "port-forward": _ALLOW,
    },
    "oc": {
        "get": _ALLOW, "describe": _ALLOW, "logs": _ALLOW, "explain": _ALLOW, "diff": _ALLOW,
        "version": _ALLOW, "status": _ALLOW, "project": _ALLOW, "whoami": _ALLOW,
        "apply": _MUTATE, "create": _MUTATE, "delete": _MUTATE, "replace": _MUTATE,
        "patch": _MUTATE, "edit": _MUTATE, "scale": _MUTATE, "rollout": _MUTATE,
        "expose": _MUTATE, "set": _MUTATE, "label": _MUTATE, "annotate": _MUTATE,
    },
    "helm": {
        "template": _ALLOW, "lint": _ALLOW, "status": _ALLOW, "list": _ALLOW, "ls": _ALLOW,
        "get": _ALLOW, "show": _ALLOW, "search": _ALLOW, "version": _ALLOW, "history": _ALLOW,
        "diff": _ALLOW, "verify": _ALLOW, "repo": _ALLOW, "dependency": _ALLOW,
        "install": _MUTATE, "upgrade": _MUTATE, "uninstall": _MUTATE, "delete": _MUTATE,
        "rollback": _MUTATE, "test": _MUTATE,
    },
    "ansible-playbook": {
        "": _MUTATE,  # decided by flags (--check / --syntax-check / --list-tasks)
    },
    "ansible": {
        "": _MUTATE,  # ad-hoc: allowed only with --check
    },
    "ansible-doc": {"": _ALLOW},
    "ansible-inventory": {"": _ALLOW},
    "ansible-galaxy": {"list": _ALLOW, "search": _ALLOW, "info": _ALLOW, "install": _MUTATE, "remove": _MUTATE},
    "aws": {},  # verb-aware, see _classify_aws
    "gcloud": {},  # verb-aware, see _classify_cloud
    "az": {},  # verb-aware, see _classify_cloud
}

_AWS_READ_PREFIXES = (
    "describe-", "list-", "get-", "head-", "batch-get-", "lookup-", "search-", "filter-",
    "query-", "scan", "validate-", "estimate-", "simulate-", "test-", "check-", "generate-", "ls",
)
_AWS_MUTATE_PREFIXES = (
    "create-", "delete-", "update-", "put-", "terminate-", "run-", "start-", "stop-", "modify-",
    "attach-", "detach-", "remove-", "tag-", "untag-", "replace-", "restore-", "set-", "enable-",
    "disable-", "import-", "publish-", "send-", "invoke-", "apply-", "deploy-", "register-",
    "deregister-", "revoke-", "authorize-", "cancel-", "reset-", "reboot-", "associate-",
    "disassociate-", "copy-", "move-", "upload-", "download-", "rm", "cp", "mv", "sync",
    "write-", "add-", "batch-", "execute-", "promote-", "rollback-", "rotate-", "schedule-",
)
_CLOUD_READ_VERBS = {"list", "describe", "get", "show", "exists", "check", "version", "info", "read", "ls", "query", "view", "what-if", "validate", "search", "explain", "diff", "preview", "list-*"}
_CLOUD_MUTATE_VERBS = {
    "create", "delete", "update", "set", "deploy", "apply", "remove", "rm", "restart", "start",
    "stop", "scale", "import", "purge", "patch", "replace", "reset", "resize", "attach", "detach",
    "add", "enable", "disable", "run", "publish", "upgrade", "install", "uninstall", "destroy",
    "provision", "terminate", "kill", "drain", "cordon", "rollback", "sync", "copy", "move",
}


_VALID_DRY_RUN_VALUES: frozenset[str] = frozenset({"client", "server", "true", "1", "yes"})


def _has_effective_dry_run(args: list[str], *, allow_bare_flags: tuple[str, ...] = ("--dry-run",)) -> bool:
    """True only when a dry-run flag enables preview mode (never ``--dry-run=none`` / ``false``)."""
    for a in args:
        low = str(a or "").strip().lower()
        if low in allow_bare_flags:
            return True
        if low.startswith("--dry-run="):
            val = low.split("=", 1)[1].strip()
            if val in _VALID_DRY_RUN_VALUES:
                return True
    return False


def split_command_segments(command: str) -> list[str]:
    """Split a compound shell command on ``&&``/``||``/``&``/``;``/``|`` outside quotes."""
    text = str(command or "")
    segs: list[str] = []
    buf: list[str] = []
    quote = ""
    esc = False
    is_win = os.name == "nt"
    i = 0
    while i < len(text):
        ch = text[i]
        if esc:
            buf.append(ch)
            esc = False
            i += 1
            continue
        if not is_win and ch == "\\" and quote != "'":
            buf.append(ch)
            esc = True
            i += 1
            continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        two = text[i : i + 2]
        if two in ("&&", "||"):
            segs.append("".join(buf))
            buf = []
            i += 2
            continue
        if ch == "&":
            # Keep shell redirections (`2>&1`, `>&2`, `<&`, `&>`) intact; split bare `&`.
            if text[i + 1 : i + 2] == ">" or "".join(buf).rstrip().endswith((">", "<")):
                buf.append(ch)
                i += 1
                continue
            segs.append("".join(buf))
            buf = []
            i += 1
            continue
        if ch in (";", "|", "\n"):
            segs.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    segs.append("".join(buf))
    return [s.strip() for s in segs if s.strip()]


def _strip_wrappers(tokens: list[str]) -> list[str]:
    toks = list(tokens)
    while toks:
        if _LEAD_ASSIGN_RE.match(toks[0]):
            toks.pop(0)
            continue
        head = os.path.basename(toks[0].replace("\\", "/")).lower()
        if head in _WRAPPERS:
            toks.pop(0)
            # wrapper options / duration arguments
            while toks and toks[0].startswith("-"):
                flag = toks.pop(0)
                if flag in ("-u", "-g", "-n", "-k", "-p", "-S") and toks:
                    toks.pop(0)
            if head == "timeout" and toks and re.match(r"^\d+(?:\.\d+)?[smh]?$", toks[0]):
                toks.pop(0)
            continue
        break
    return toks


def _split_tokens(segment: str) -> list[str]:
    try:
        toks = shlex.split(segment, posix=(os.name != "nt"))
        if os.name == "nt":
            toks = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"') else t for t in toks]
        return toks
    except ValueError:
        return segment.split()


def _basename(token: str) -> str:
    name = os.path.basename(str(token or "").replace("\\", "/")).lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if name.endswith(ext):
            return name[: -len(ext)]
    return name


def _terraform_like(tokens: list[str], tool: str) -> dict[str, Any]:
    rules = _TOOL_RULES[tool]
    args = [t for t in tokens[1:] if t not in ("",)]
    verb = ""
    subverb = ""
    rest: list[str] = []
    # Global flags may precede the subcommand (e.g. `-chdir=infra`).
    idx = 0
    while idx < len(args):
        t = args[idx]
        if t.startswith("-"):
            idx += 1
            continue
        verb = t.lower()
        rest = args[idx + 1 :]
        break
    if not verb:
        # `terraform -version` / `terraform -help`
        if any(a in ("-version", "--version", "-help", "--help", "-h") for a in args):
            return {"tool": tool, "verb": "version", "subverb": "", "decision": _ALLOW, "reason": "terraform help/version"}
        return {"tool": tool, "verb": "", "subverb": "", "decision": _MUTATE, "reason": "terraform invocation without a recognised read/plan subcommand"}
    if verb in ("state", "workspace"):
        # Find the sub-subcommand.
        for t in rest:
            if not t.startswith("-"):
                subverb = t.lower()
                break
        allowed = (verb == "state" and subverb in ("list", "show", "pull")) or (
            verb == "workspace" and subverb in ("list", "show")
        )
        decision = _ALLOW if allowed else _MUTATE
        return {"tool": tool, "verb": verb, "subverb": subverb, "decision": decision, "reason": f"{tool} {verb} {subverb or '?'} is {'read-only' if allowed else 'state-mutating'}"}
    decision = rules.get(verb, _MUTATE)
    extra = " ".join(rest).lower()
    # `terraform plan -out=plan.bin` is still a plan; `apply plan.bin` stays outbox.
    reason = f"{tool} {verb} is {'read-only/plan' if decision == _ALLOW else 'mutating'}"
    if decision == _MUTATE and "--dry-run" in extra:
        return {"tool": tool, "verb": verb, "subverb": "", "decision": _MUTATE, "reason": reason}
    return {"tool": tool, "verb": verb, "subverb": "", "decision": decision, "reason": reason}


def _kubectl_like(tokens: list[str], tool: str) -> dict[str, Any]:
    rules = _TOOL_RULES[tool]
    args = tokens[1:]
    dry_run = _has_effective_dry_run(args)
    verb = ""
    subverb = ""
    idx = 0
    # skip global flags before verb (e.g. -n ns, --context ctx, -A)
    while idx < len(args):
        t = args[idx]
        if t.startswith("-"):
            if t in ("-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user") and idx + 1 < len(args):
                idx += 2
            else:
                idx += 1
            continue
        verb = t.lower()
        rest = args[idx + 1 :]
        break
    else:
        rest = []
    if not verb:
        return {"tool": tool, "verb": "", "subverb": "", "decision": _MUTATE, "reason": f"{tool} invocation without a recognised subcommand"}
    if verb in ("rollout", "auth", "config"):
        for t in rest:
            if not t.startswith("-"):
                subverb = t.lower()
                break
    if verb == "rollout":
        allowed = subverb in ("status", "history")
        decision = _ALLOW if allowed else _MUTATE
        return {"tool": tool, "verb": verb, "subverb": subverb, "decision": decision, "reason": f"{tool} rollout {subverb or '?'}"}
    if verb == "auth":
        allowed = subverb == "can-i"
        return {"tool": tool, "verb": verb, "subverb": subverb, "decision": _ALLOW if allowed else _MUTATE, "reason": f"{tool} auth {subverb or '?'}"}
    if verb == "config":
        allowed = subverb in ("view", "current-context", "get-contexts")
        return {"tool": tool, "verb": verb, "subverb": subverb, "decision": _ALLOW if allowed else _MUTATE, "reason": f"{tool} config {subverb or '?'}"}
    decision = rules.get(verb, _MUTATE)
    if decision == _MUTATE and dry_run and verb in ("apply", "create", "delete", "replace", "patch", "scale", "set", "run", "expose"):
        return {"tool": tool, "verb": verb, "subverb": "", "decision": _ALLOW, "reason": f"{tool} {verb} with --dry-run is a preview only"}
    return {"tool": tool, "verb": verb, "subverb": "", "decision": decision, "reason": f"{tool} {verb} is {'read-only' if decision == _ALLOW else 'cluster-mutating'}"}


def _helm_like(tokens: list[str]) -> dict[str, Any]:
    rules = _TOOL_RULES["helm"]
    args = tokens[1:]
    dry_run = _has_effective_dry_run(args)
    idx = 0
    while idx < len(args):
        t = args[idx]
        if t.startswith("-"):
            if t in ("-n", "--namespace", "--kube-context", "--kubeconfig") and idx + 1 < len(args):
                idx += 2
            else:
                idx += 1
            continue
        break
    verb = args[idx].lower() if idx < len(args) else ""
    # `helm repo add/update` only edits local repo cache; keep everything under `repo` allowed.
    if verb == "repo":
        return {"tool": "helm", "verb": "repo", "subverb": "", "decision": _ALLOW, "reason": "helm repo cache management is local"}
    if verb == "dependency":
        sub = args[idx + 1].lower() if idx + 1 < len(args) else ""
        allowed = sub in ("list", "ls", "build", "update")
        decision = _ALLOW if allowed else _MUTATE
        return {"tool": "helm", "verb": "dependency", "subverb": sub, "decision": decision, "reason": f"helm dependency {sub}"}
    if not verb:
        return {"tool": "helm", "verb": "", "subverb": "", "decision": _MUTATE, "reason": "helm invocation without subcommand"}
    decision = rules.get(verb, _MUTATE)
    if decision == _MUTATE and dry_run and verb in ("install", "upgrade", "uninstall", "rollback"):
        return {"tool": "helm", "verb": verb, "subverb": "", "decision": _ALLOW, "reason": f"helm {verb} --dry-run is a preview only"}
    return {"tool": "helm", "verb": verb, "subverb": "", "decision": decision, "reason": f"helm {verb} is {'read-only' if decision == _ALLOW else 'release-mutating'}"}


def _ansible_like(tokens: list[str], tool: str) -> dict[str, Any]:
    # Preserve case: `-C` (uppercase) is `--check` (dry-run); `-c` (lowercase) is `--connection` (MUTATING!).
    raw_args = list(tokens[1:])
    check_flags_ci = ("--check", "--check-mode", "--syntax-check", "--list-tasks", "--list-hosts", "--list-tags")
    is_check = any((a == "-C") or (a.lower() in check_flags_ci) for a in raw_args)
    if tool == "ansible-playbook":
        decision = _ALLOW if is_check else _MUTATE
        reason = "ansible-playbook --check/--syntax-check/--list-* is a dry run" if is_check else "ansible-playbook without --check would mutate hosts"
        return {"tool": tool, "verb": "playbook", "subverb": "", "decision": decision, "reason": reason}
    # ad-hoc `ansible`
    decision = _ALLOW if is_check else _MUTATE
    return {"tool": tool, "verb": "ad-hoc", "subverb": "", "decision": decision, "reason": "ansible --check is a dry run" if is_check else "ansible ad-hoc without --check would mutate hosts"}


def _classify_aws(tokens: list[str]) -> dict[str, Any]:
    args = tokens[1:]
    dry_run = _has_effective_dry_run(args)
    words = [a.lower() for a in args if not a.startswith("-")]
    if not words:
        return {"tool": "aws", "verb": "", "subverb": "", "decision": _MUTATE, "reason": "aws invocation without service/operation"}
    service = words[0]
    op = words[1] if len(words) > 1 else ""
    has_mutate_flag = any(a.lower() in ("--no-cli-pager",) for a in args)
    _ = has_mutate_flag
    if not op:
        # e.g. `aws configure list` / `aws s3 ls`
        if service in ("configure", "sts", "help", "--version"):
            sub = words[1] if len(words) > 1 else ""
            decision = _ALLOW if sub in ("list", "show", "get-caller-identity", "") else _MUTATE
            return {"tool": "aws", "verb": service, "subverb": sub, "decision": decision, "reason": f"aws {service} {sub}"}
        return {"tool": "aws", "verb": service, "subverb": "", "decision": _MUTATE, "reason": f"aws {service} without an operation"}
    if dry_run:
        return {"tool": "aws", "verb": f"{service} {op}", "subverb": service, "decision": _ALLOW, "reason": "aws --dry-run is a preview only"}
    if any(op.startswith(p.rstrip("*")) for p in _AWS_MUTATE_PREFIXES):
        return {"tool": "aws", "verb": f"{service} {op}", "subverb": service, "decision": _MUTATE, "reason": f"aws {service} {op} mutates cloud state"}
    if any(op.startswith(p.rstrip("*")) for p in _AWS_READ_PREFIXES):
        return {"tool": "aws", "verb": f"{service} {op}", "subverb": service, "decision": _ALLOW, "reason": f"aws {service} {op} is read-only"}
    # `aws s3 cp/sync/mv/rm` and other unrecognised verbs: conservative outbox.
    return {"tool": "aws", "verb": f"{service} {op}", "subverb": service, "decision": _MUTATE, "reason": f"aws {service} {op} is not a recognised read-only operation"}


def _classify_cloud(tokens: list[str], tool: str) -> dict[str, Any]:
    args = tokens[1:]
    dry_run = _has_effective_dry_run(args, allow_bare_flags=("--dry-run", "--what-if", "--validate-only"))
    words = [a.lower() for a in args if not a.startswith("-")]
    verb = ""
    for w in words:
        if w in _CLOUD_READ_VERBS or w in _CLOUD_MUTATE_VERBS:
            verb = w
            if w in _CLOUD_READ_VERBS and w != "list":
                break
    if not verb:
        if tool == "gcloud" and any(w in ("config", "version", "info") for w in words):
            return {"tool": tool, "verb": words[0] if words else "", "subverb": "", "decision": _ALLOW, "reason": f"{tool} {words[0]} is read-only"}
        return {"tool": tool, "verb": "", "subverb": "", "decision": _MUTATE, "reason": f"{tool} invocation without a recognised read/plan verb"}
    if dry_run and verb in _CLOUD_MUTATE_VERBS:
        return {"tool": tool, "verb": verb, "subverb": "", "decision": _ALLOW, "reason": f"{tool} {verb} with dry-run/validate/what-if is a preview only"}
    decision = _ALLOW if verb in _CLOUD_READ_VERBS else _MUTATE
    # Special-case `gcloud configuration list` and `az group list` etc. handled by generic verb scan.
    return {"tool": tool, "verb": verb, "subverb": "", "decision": decision, "reason": f"{tool} {verb} is {'read-only' if decision == _ALLOW else 'cloud-mutating'}"}


def classify_segment(segment: str) -> dict[str, Any]:
    """Classify one shell segment; returns {tool, verb, subverb, decision, reason, segment, is_iac}."""
    raw = str(segment or "").strip()
    tokens = _strip_wrappers(_split_tokens(raw)) if raw else []
    if not tokens:
        return {"segment": raw, "is_iac": False, "tool": "", "verb": "", "subverb": "", "decision": DECISION_PASS, "reason": "empty"}
    tool = _basename(tokens[0])
    if tool not in _TOOL_RULES:
        return {"segment": raw, "is_iac": False, "tool": tool, "verb": "", "subverb": "", "decision": DECISION_PASS, "reason": "not an IaC/cloud command"}
    if tool in ("terraform", "tofu"):
        info = _terraform_like(tokens, tool)
    elif tool in ("kubectl", "oc"):
        info = _kubectl_like(tokens, tool)
    elif tool == "helm":
        info = _helm_like(tokens)
    elif tool in ("ansible-playbook", "ansible", "ansible-doc", "ansible-inventory", "ansible-galaxy"):
        if tool in ("ansible-doc", "ansible-inventory"):
            info = {"tool": tool, "verb": "", "subverb": "", "decision": _ALLOW, "reason": f"{tool} is read-only"}
        elif tool == "ansible-galaxy":
            args = [a.lower() for a in tokens[1:] if not a.startswith("-")]
            verb = args[0] if args else ""
            decision = _TOOL_RULES["ansible-galaxy"].get(verb, _MUTATE)
            info = {"tool": tool, "verb": verb, "subverb": "", "decision": decision, "reason": f"ansible-galaxy {verb} is {'read-only' if decision == _ALLOW else 'mutating'}"}
        else:
            info = _ansible_like(tokens, tool)
    elif tool == "aws":
        info = _classify_aws(tokens)
    else:  # gcloud / az
        info = _classify_cloud(tokens, tool)
    out = {
        "segment": raw,
        "is_iac": True,
        "tool": info.get("tool", tool),
        "verb": info.get("verb", ""),
        "subverb": info.get("subverb", ""),
        "decision": info.get("decision", _MUTATE),
        "reason": info.get("reason", ""),
    }
    out["allowed"] = out["decision"] == _ALLOW
    out["requires_approval"] = out["decision"] == _MUTATE
    return out


def classify_command(command: str) -> dict[str, Any]:
    """Classify a (possibly compound) command for IaC execution guarding."""
    text = str(command or "")
    segments = split_command_segments(text)
    results = [classify_segment(seg) for seg in segments]
    iac = [r for r in results if r.get("is_iac")]
    mutating = [r for r in iac if r.get("decision") == _MUTATE]
    if mutating:
        decision = DECISION_OUTBOX
        primary = mutating[0]
    elif iac:
        decision = DECISION_ALLOW
        primary = iac[0]
    else:
        decision = DECISION_PASS
        primary = results[0] if results else {"tool": "", "verb": "", "reason": "empty"}
    return {
        "ok": True,
        "command": text,
        "decision": decision,
        "allowed": decision != DECISION_OUTBOX,
        "requires_approval": decision == DECISION_OUTBOX,
        "is_iac": bool(iac),
        "tool": primary.get("tool", ""),
        "verb": primary.get("verb", ""),
        "subverb": primary.get("subverb", ""),
        "reason": primary.get("reason", ""),
        "segments": results,
        "mutating_segments": [r["segment"] for r in mutating],
    }


def plan_diff_summary(plan_text: str) -> dict[str, Any]:
    """Parse a Terraform-style plan summary (``Plan: 1 to add, 2 to change, 0 to destroy.``)."""
    text = str(plan_text or "")
    out: dict[str, Any] = {"add": 0, "change": 0, "destroy": 0, "lines": len(text.splitlines()), "summary": ""}
    m = re.search(r"Plan:\s*(\d+)\s+to add,\s*(\d+)\s+to change,\s*(\d+)\s+to destroy\.?", text)
    if m:
        out["add"], out["change"], out["destroy"] = int(m.group(1)), int(m.group(2)), int(m.group(3))
        out["summary"] = m.group(0).strip()
    else:
        m2 = re.search(r"No changes\.", text)
        if m2:
            out["summary"] = m2.group(0).strip()
    return out


def _utc_stamp(now: float) -> str:
    return _dt.datetime.fromtimestamp(now, _dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _resolve_outbox_dir(project_root: str | os.PathLike[str]) -> Path:
    """Resolve the IaC outbox directory via ``_brain.layout.resolve_swarm_dir``.

    Preserves ``<project_root>/.swarm/outbox`` when ``.swarm/`` already exists;
    on clean repos routes to external state under ``$HERMES_HOME/plugin-data/hermes-swarm/state/...``.
    """
    root = Path(project_root).expanduser()
    try:
        from .._brain import layout as _layout  # type: ignore
    except Exception:
        try:
            from _brain import layout as _layout  # type: ignore
        except Exception:
            _layout = None  # type: ignore[assignment]
    if _layout is not None and callable(getattr(_layout, "resolve_swarm_dir", None)):
        return Path(_layout.resolve_swarm_dir(root)) / "outbox"
    if (root / ".swarm").exists():
        return root / ".swarm" / "outbox"
    env_home = str(os.environ.get("HERMES_HOME") or "").strip()
    home = Path(env_home).expanduser() if env_home else Path.home() / ".hermes"
    h12 = hashlib.sha256(os.path.normcase(os.path.realpath(str(root))).encode("utf-8", "replace")).hexdigest()[:12]
    return home / "plugin-data" / "hermes-swarm" / "state" / "projects" / h12 / "outbox"


def _display_outbox_path(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def stage_iac_outbox(
    project_root: str | os.PathLike[str],
    analysis: dict[str, Any],
    *,
    command: str = "",
    plan_diff: str = "",
    plan_summary: str = "",
    plan_output: str = "",
    context: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Write a pending Tier-3 IaC record (plus plan diff attachment) into the resolved outbox."""
    root = Path(project_root).expanduser()
    cmd = str(command or analysis.get("command") or "")
    ts = time.time() if now is None else float(now)
    digest = hashlib.sha256(cmd.encode("utf-8", errors="replace")).hexdigest()
    action = str(analysis.get("verb") or "iac").replace(" ", "-")[:32] or "iac"
    stem = f"iac-{action}-{_utc_stamp(ts)}-{digest[:8]}"
    outbox_dir = _resolve_outbox_dir(root)
    outbox_dir.mkdir(parents=True, exist_ok=True)
    diff_text = str(plan_diff or "")
    summary = str(plan_summary or "")
    if not summary and str(plan_output or "").strip():
        parsed = plan_diff_summary(str(plan_output))
        summary = parsed.get("summary", "")
        if not diff_text:
            diff_text = str(plan_output)
    attachments: list[dict[str, Any]] = []
    diff_path: Path | None = None
    if diff_text:
        diff_path = outbox_dir / f"{stem}.diff"
        diff_path.write_text(diff_text, encoding="utf-8")
        attachments.append(
            {
                "kind": "plan_diff",
                "path": _display_outbox_path(diff_path, root),
                "sha256": hashlib.sha256(diff_text.encode("utf-8", errors="replace")).hexdigest(),
                "bytes": len(diff_text.encode("utf-8", errors="replace")),
            }
        )
    record: dict[str, Any] = {
        "id": f"iac-{digest[:12]}",
        "kind": "iac_action",
        "type": "iac",
        "tier": 3,
        "requires_approval": True,
        "status": "pending",
        "created_ts": ts,
        "created_utc": _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).isoformat(),
        "command": cmd,
        "tool": analysis.get("tool", ""),
        "verb": analysis.get("verb", ""),
        "subverb": analysis.get("subverb", ""),
        "decision": "outbox",
        "reason": analysis.get("reason", ""),
        "segments": list(analysis.get("segments") or []),
        "mutating_segments": list(analysis.get("mutating_segments") or []),
        "plan_summary": summary,
        "plan_diff_sha256": hashlib.sha256(diff_text.encode("utf-8", errors="replace")).hexdigest() if diff_text else "",
        "attachments": attachments,
        "context": dict(context or {}),
    }
    json_path = outbox_dir / f"{stem}.json"
    tmp = json_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    tmp.replace(json_path)
    return {
        "ok": True,
        "record": record,
        "path": _display_outbox_path(json_path, root),
        "abs_path": str(json_path),
        "diff_path": _display_outbox_path(diff_path, root) if diff_path else "",
        "diff_abs_path": str(diff_path) if diff_path else "",
    }


def guard_command(
    command: str,
    *,
    project_root: str | os.PathLike[str] = "",
    stage: bool = True,
    plan_diff: str = "",
    plan_summary: str = "",
    plan_output: str = "",
    context: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Classify *command* and, when it is mutating IaC, stage it into the Outbox."""
    analysis = classify_command(command)
    result = dict(analysis)
    result["staged"] = False
    result["outbox_path"] = ""
    if analysis["decision"] == DECISION_OUTBOX and stage and str(project_root or "").strip():
        try:
            staged = stage_iac_outbox(
                project_root,
                analysis,
                command=command,
                plan_diff=plan_diff,
                plan_summary=plan_summary,
                plan_output=plan_output,
                context=context,
                now=now,
            )
            result.update(
                staged=True,
                outbox_path=staged["path"],
                outbox_abs_path=staged["abs_path"],
                outbox_diff_path=staged["diff_path"],
                outbox_record=staged["record"],
            )
        except Exception as exc:  # noqa: BLE001
            result["ok"] = False
            result["error"] = f"outbox staging failed: {type(exc).__name__}: {exc}"
    return result


def list_outbox(project_root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Read staged outbox records (most recent first) from the resolved outbox directory."""
    outbox = _resolve_outbox_dir(project_root)
    if not outbox.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(outbox.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict):
            data.setdefault("path", path.name)
            rows.append(data)
    rows.sort(key=lambda r: float(r.get("created_ts") or 0), reverse=True)
    return rows
