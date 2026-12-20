"""JavaScript / Node.js mutation indicators and bracket/concat normalizer for intent_guard."""

from __future__ import annotations

import re


_JS_MUTATION_INDICATORS: tuple[str, ...] = (
    "writefilesync",
    "appendfilesync",
    "fs.write",
    "fs.promises.write",
    "fspromises.write",
    "createwritestream",
    "unlinksync",
    "rmsync",
    "rmdirsync",
    "mkdirsync",
    "renamesync",
    "copyfilesync",
    "chmodsync",
    "truncatesync",
    "bun.write",
    "deno.write",
    "child_process",
    "execsync",
    "spawnsync",
)
_JS_WRITE_TARGET_RE = re.compile(
    r"(?:writeFileSync|writeFile|appendFileSync|appendFile|createWriteStream)\s*\(\s*['\"`]([^'\"`]+)['\"`]|"
    r"(?:path)\s*:\s*['\"`]([^'\"`]+)['\"`]"
)
_JS_STR_CONCAT_RE = re.compile(
    r"""(['"`])([^'"`\r\n\\]{1,128})\1\s*\+\s*(['"`])([^'"`\r\n\\]{1,128})\3"""
)
_JS_BRACKET_ACCESS_RE = re.compile(
    r"""(?:\?\.)?\s*\[\s*(['"`])([A-Za-z_$][A-Za-z0-9_$]*)\1\s*\]"""
)
_JS_DYN_MUT_RE = re.compile(r"\b(?:eval|Function)\s*\(")


def _normalize_js_code_for_scan(code: str) -> str:
    """Collapse JS string concatenation and bracket property access before mutation scanning."""
    text = str(code or "")
    if not text:
        return ""
    if "+" in text:
        for _ in range(4):
            nxt = _JS_STR_CONCAT_RE.sub(lambda m: f"'{m.group(2)}{m.group(4)}'", text)
            if nxt == text:
                break
            text = nxt
    if "[" in text:
        text = _JS_BRACKET_ACCESS_RE.sub(r".\2", text)
    return text
