"""JavaScript / Node.js mutation indicators and bracket/concat normalizer for intent_guard."""

from __future__ import annotations

import re


_JS_MUTATION_INDICATORS: tuple[str, ...] = (
    "writefilesync",
    "appendfilesync",
    "fs.write",
    "fs.writefile",
    "fs.appendfile",
    "fs.rm",
    "fs.unlink",
    "fs.rename",
    "fs.copyfile",
    "fs.mkdir",
    "fs.chmod",
    "fs.truncate",
    "fs.promises.write",
    "fs.promises.appendfile",
    "fs.promises.rm",
    "fs.promises.unlink",
    "fs.promises.rename",
    "fs.promises.copyfile",
    "fs.promises.mkdir",
    "fs.promises.chmod",
    "fs.promises.truncate",
    "fspromises.write",
    "fspromises.appendfile",
    "fspromises.rm",
    "fspromises.unlink",
    "fspromises.rename",
    "fspromises.copyfile",
    "fspromises.mkdir",
    "fspromises.chmod",
    "fspromises.truncate",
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
_JS_MUT_FUNC_NAMES: tuple[str, ...] = (
    "writeFileSync",
    "writeFile",
    "appendFileSync",
    "appendFile",
    "createWriteStream",
    "rmSync",
    "rm",
    "rmdirSync",
    "rmdir",
    "unlinkSync",
    "unlink",
    "renameSync",
    "rename",
    "copyFileSync",
    "copyFile",
    "mkdirSync",
    "mkdir",
    "chmodSync",
    "chmod",
    "truncateSync",
    "truncate",
)
_JS_MUT_FUNC_SET: frozenset[str] = frozenset(_JS_MUT_FUNC_NAMES)
_JS_FS_IMPORT_RE = re.compile(
    r"""(?:from\s+['"](?:node:)?fs(?:/promises)?['"]|"""
    r"""require\s*\(\s*['"](?:node:)?fs(?:/promises)?['"]\s*\)|"""
    r"""import\s*\(\s*['"](?:node:)?fs(?:/promises)?['"]\s*\))""",
    re.IGNORECASE,
)
_JS_FS_NAMED_IMPORT_RE = re.compile(
    r"""\{([^{}]{1,512})\}\s*(?:from\s+['"](?:node:)?fs(?:/promises)?['"]|"""
    r"""=\s*(?:await\s+)?(?:require|import)\s*\(\s*['"](?:node:)?fs(?:/promises)?['"]\s*\))""",
    re.IGNORECASE,
)
_JS_FS_NS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:\*\s+as\s+)?([A-Za-z_$][A-Za-z0-9_$]*)\s+from\s+['"](?:node:)?fs(?:/promises)?['"]|"""
    r"""(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:await\s+)?(?:require|import)\s*\(\s*['"](?:node:)?fs(?:/promises)?['"]\s*\))""",
    re.IGNORECASE,
)
_JS_BARE_FS_MUT_RE = re.compile(
    r"(?<![A-Za-z0-9_$.])(" + "|".join(_JS_MUT_FUNC_NAMES) + r")\s*\("
)
_JS_WRITE_TARGET_RE = re.compile(
    r"(?:writeFileSync|writeFile|appendFileSync|appendFile|createWriteStream|"
    r"rmSync|rmdirSync|unlinkSync|mkdirSync|chmodSync|truncateSync|"
    r"(?:fs\.(?:promises\.)?|fspromises\.)(?:rm|rmdir|unlink|mkdir|chmod|truncate))\s*\(\s*['\"`]([^'\"`]+)['\"`]|"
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
    if _JS_FS_IMPORT_RE.search(text):
        alias_map: dict[str, str] = {}
        for nm in _JS_FS_NAMED_IMPORT_RE.finditer(text):
            for part in nm.group(1).split(","):
                tok = part.strip()
                if not tok:
                    continue
                m_as = re.match(r"^([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:as|:)\s*([A-Za-z_$][A-Za-z0-9_$]*)$", tok)
                if m_as and m_as.group(1) in _JS_MUT_FUNC_SET:
                    alias_map[m_as.group(2)] = m_as.group(1)
        ns_names: set[str] = set()
        for nsm in _JS_FS_NS_IMPORT_RE.finditer(text):
            ns = nsm.group(1) or nsm.group(2)
            if ns and ns not in ("fs", "fsPromises"):
                ns_names.add(ns)
        for ns in ns_names:
            text = re.sub(
                r"(?<![A-Za-z0-9_$.])" + re.escape(ns) + r"\.(" + "|".join(_JS_MUT_FUNC_NAMES) + r")\s*\(",
                r"fs.\1(",
                text,
            )
        if alias_map:
            alias_pat = re.compile(
                r"(?<![A-Za-z0-9_$.])(" + "|".join(re.escape(k) for k in sorted(alias_map, key=len, reverse=True)) + r")\s*\("
            )
            text = alias_pat.sub(lambda m: f"fs.{alias_map[m.group(1)]}(", text)
        text = _JS_BARE_FS_MUT_RE.sub(r"fs.\1(", text)
    return text
