#!/usr/bin/env node
/**
 * Hardened zero-dependency bundler for desktop-src/src/*.js -> desktop/plugin.js.
 *
 * Guarantees:
 *   1. Deterministic lexicographical module ordering (01, 02, 03a/03b/03c, ..., 14).
 *   2. Single canonical version sourced directly from root plugin.yaml,
 *      injected into PLUGIN_VERSION_FALLBACK.
 *   3. SIMP-07 module closures: each module is emitted as its own IIFE scope that exposes only the
 *      bindings another module references, so private helper names may repeat across files. `import`
 *      lines hoist to the prologue; `export const/function` and `export default` are re-exported.
 *   4. Fast static hygiene gates:
 *      - zero duplicate *shared* const/let/var/function/class declarations across src/*.js;
 *      - zero forbidden patterns (--ui-bg-input, native <select> in JSX/createElement,
 *        legacy '/canvas', unauthorized #hex in CSS).
 *   5. Real JS syntax check via `node --check plugin.js`.
 */
import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { brotliCompressSync, gzipSync } from 'node:zlib'

const HERE = dirname(fileURLToPath(import.meta.url))
const SRC_DIR = join(HERE, 'src')
const OUT_FILE = join(HERE, '..', 'desktop', 'plugin.js')
const PLUGIN_YAML_FILE = join(HERE, '..', 'plugin.yaml')
const VERSION_PLACEHOLDER = '__HERMES_SWARM_PLUGIN_VERSION__'
const ALLOWED_CSS_HEX = new Set(['#0b0b0c', '#d9a441'])
/** Bundle sanity cap (raw bytes). The Marketplace <500 KB cap was explicitly relaxed for the full cockpit. */
const BUNDLE_SANITY_CAP_BYTES = 2500 * 1024
const ALLOWED_IMPORT_SOURCES = new Set(['@hermes/plugin-sdk', 'react'])

function fail(msg) {
  console.error(`[build.mjs] ERROR: ${msg}`)
  process.exit(1)
}

if (!existsSync(SRC_DIR)) fail(`Missing src directory: ${SRC_DIR}`)
if (!existsSync(PLUGIN_YAML_FILE)) fail(`Missing canonical manifest: ${PLUGIN_YAML_FILE}`)

// 1. Read canonical version directly from root plugin.yaml
const yamlRaw = readFileSync(PLUGIN_YAML_FILE, 'utf8')
const ym = yamlRaw.match(/^version:\s*["']?([^"'\r\n#]+)["']?/m)
const canonicalVersion = ym ? ym[1].trim() : ''
if (!canonicalVersion) fail(`Could not parse version from ${PLUGIN_YAML_FILE}`)
if (!/^\d+\.\d+\.\d+$/.test(canonicalVersion)) {
  fail(`Invalid semver "${canonicalVersion}" in ${PLUGIN_YAML_FILE} (expected X.Y.Z)`)
}

// 2. Deterministic code-point lexicographical module ordering
const files = readdirSync(SRC_DIR)
  .filter(f => f.endsWith('.js') || f.endsWith('.mjs'))
  .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))

if (!files.length) fail(`No source modules found in ${SRC_DIR}`)

/**
 * Single regex-aware lexical pass per source module:
 *  - extracts top-level const/let/var/function/class declaration identifiers;
 *  - produces comment-stripped source for forbidden-pattern hygiene gates.
 */
function scanModule(code) {
  const decls = []
  let stripped = ''
  const n = code.length
  let i = 0
  let line = 1
  let depth = 0
  let parenDepth = 0
  let bracketDepth = 0
  let lastSig = ''
  const tplStack = []

  const isIdStart = ch => (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || ch === '_' || ch === '$'
  const isIdPart = ch => isIdStart(ch) || (ch >= '0' && ch <= '9')
  const regexPrevKeywords = new Set([
    'return', 'case', 'throw', 'in', 'instanceof', 'typeof', 'void', 'delete', 'new', 'of', 'yield', 'await', 'else', 'do'
  ])
  const regexPrevPunct = new Set(['', '(', '[', '{', ',', ';', ':', '=', '!', '?', '&', '|', '^', '~', '+', '-', '*', '%', '<', '>'])

  const readIdent = () => {
    const start = i
    while (i < n && isIdPart(code[i])) i++
    const word = code.slice(start, i)
    stripped += word
    return word
  }

  const skipWsAndComments = () => {
    while (i < n) {
      const ch = code[i]
      if (ch === '\n') {
        line++
        stripped += ch
        i++
      } else if (ch === ' ' || ch === '\t' || ch === '\r') {
        stripped += ch
        i++
      } else if (ch === '/' && code[i + 1] === '/') {
        i += 2
        while (i < n && code[i] !== '\n') i++
      } else if (ch === '/' && code[i + 1] === '*') {
        i += 2
        while (i < n && !(code[i] === '*' && code[i + 1] === '/')) {
          if (code[i] === '\n') {
            line++
            stripped += '\n'
          }
          i++
        }
        i += 2
      } else {
        break
      }
    }
  }

  const recordBindingNames = (declLine, kind) => {
    skipWsAndComments()
    if (i >= n) return
    const ch = code[i]
    if (isIdStart(ch)) {
      decls.push({ name: readIdent(), line: declLine, kind })
      return
    }
    if (ch === '{' || ch === '[') {
      const open = ch
      const close = ch === '{' ? '}' : ']'
      let d = 1
      let pos = i + 1
      let curLine = line
      while (pos < n && d > 0) {
        const c = code[pos]
        if (c === '\n') curLine++
        if (c === open) d++
        else if (c === close) d--
        pos++
      }
      const rawSlice = code.slice(i, pos)
      stripped += rawSlice
      const inner = code.slice(i + 1, pos - 1)
      if (open === '{') {
        let subDepth = 0
        let token = ''
        const parts = []
        for (let k = 0; k < inner.length; k++) {
          const c = inner[k]
          if (c === '{' || c === '[' || c === '(') subDepth++
          else if (c === '}' || c === ']' || c === ')') subDepth--
          else if (c === ',' && subDepth === 0) {
            parts.push(token)
            token = ''
            continue
          }
          token += c
        }
        if (token.trim()) parts.push(token)
        for (const rawPart of parts) {
          const cleaned = rawPart.replace(/\/\/[^\n]*/g, '').replace(/\/\*[\s\S]*?\*\//g, '').trim()
          if (!cleaned) continue
          const noRest = cleaned.replace(/^\.\.\./, '').trim()
          const beforeEq = noRest.split('=')[0].trim()
          const colonIdx = beforeEq.indexOf(':')
          const target = colonIdx >= 0 ? beforeEq.slice(colonIdx + 1).trim() : beforeEq
          if (/^[A-Za-z_$][A-Za-z0-9_$]*$/.test(target)) {
            decls.push({ name: target, line: declLine, kind })
          }
        }
      } else {
        const items = inner.split(',')
        for (const rawItem of items) {
          const t = rawItem.replace(/^\.\.\./, '').split('=')[0].trim()
          if (/^[A-Za-z_$][A-Za-z0-9_$]*$/.test(t)) {
            decls.push({ name: t, line: declLine, kind })
          }
        }
      }
      i = pos
      line = curLine
    }
  }

  while (i < n) {
    const ch = code[i]
    if (ch === '\n') {
      line++
      stripped += ch
      i++
      continue
    }
    if (ch === ' ' || ch === '\t' || ch === '\r') {
      stripped += ch
      i++
      continue
    }
    if (ch === '/' && code[i + 1] === '/') {
      i += 2
      while (i < n && code[i] !== '\n') i++
      continue
    }
    if (ch === '/' && code[i + 1] === '*') {
      i += 2
      while (i < n && !(code[i] === '*' && code[i + 1] === '/')) {
        if (code[i] === '\n') {
          line++
          stripped += '\n'
        }
        i++
      }
      i += 2
      continue
    }
    if (ch === "'" || ch === '"') {
      const q = ch
      const start = i
      i++
      while (i < n && code[i] !== q) {
        if (code[i] === '\\') i++
        else if (code[i] === '\n') line++
        i++
      }
      i++
      stripped += code.slice(start, i)
      lastSig = 'str'
      continue
    }
    if (ch === '`') {
      const start = i
      i++
      while (i < n) {
        const c = code[i]
        if (c === '\\') {
          if (code[i + 1] === '\n') line++
          i += 2
          continue
        }
        if (c === '`') {
          i++
          break
        }
        if (c === '$' && code[i + 1] === '{') {
          tplStack.push(depth)
          depth++
          i += 2
          lastSig = '{'
          break
        }
        if (c === '\n') line++
        i++
      }
      stripped += code.slice(start, i)
      if (lastSig !== '{') lastSig = 'str'
      continue
    }
    if (ch === '/' && (regexPrevPunct.has(lastSig) || regexPrevKeywords.has(lastSig))) {
      const start = i
      i++
      let inClass = false
      while (i < n) {
        const c = code[i]
        if (c === '\\') {
          i += 2
          continue
        }
        if (c === '[') inClass = true
        else if (c === ']') inClass = false
        else if (c === '/' && !inClass) {
          i++
          while (i < n && isIdStart(code[i])) i++
          break
        } else if (c === '\n') {
          line++
          break
        }
        i++
      }
      stripped += code.slice(start, i)
      lastSig = 're'
      continue
    }
    if (ch === '{') {
      depth++
      stripped += ch
      i++
      lastSig = '{'
      continue
    }
    if (ch === '}') {
      depth = Math.max(0, depth - 1)
      stripped += ch
      i++
      if (tplStack.length && tplStack[tplStack.length - 1] === depth) {
        tplStack.pop()
        const start = i
        while (i < n) {
          const c = code[i]
          if (c === '\\') {
            if (code[i + 1] === '\n') line++
            i += 2
            continue
          }
          if (c === '`') {
            i++
            lastSig = 'str'
            break
          }
          if (c === '$' && code[i + 1] === '{') {
            tplStack.push(depth)
            depth++
            i += 2
            lastSig = '{'
            break
          }
          if (c === '\n') line++
          i++
        }
        stripped += code.slice(start, i)
        continue
      }
      lastSig = '}'
      continue
    }
    if (ch === '(') {
      parenDepth++
      stripped += ch
      i++
      lastSig = '('
      continue
    }
    if (ch === ')') {
      parenDepth = Math.max(0, parenDepth - 1)
      stripped += ch
      i++
      lastSig = ')'
      continue
    }
    if (ch === '[') {
      bracketDepth++
      stripped += ch
      i++
      lastSig = '['
      continue
    }
    if (ch === ']') {
      bracketDepth = Math.max(0, bracketDepth - 1)
      stripped += ch
      i++
      lastSig = ']'
      continue
    }
    if (isIdStart(ch)) {
      const startLine = line
      const word = readIdent()
      if (depth === 0 && parenDepth === 0 && bracketDepth === 0) {
        if (word === 'const' || word === 'let' || word === 'var') {
          recordBindingNames(startLine, word)
          lastSig = 'id'
          continue
        }
        if (word === 'function' || word === 'class') {
          skipWsAndComments()
          if (code[i] === '*') {
            stripped += '*'
            i++
            skipWsAndComments()
          }
          if (i < n && isIdStart(code[i])) {
            decls.push({ name: readIdent(), line: startLine })
          }
          lastSig = 'id'
          continue
        }
      }
      lastSig = word
      continue
    }
    stripped += ch
    lastSig = ch
    i++
  }

  return { decls, stripped }
}

// 3. SIMP-07 module closures: every src module becomes its own IIFE scope.
//
// The concatenated bundle used to be ONE flat scope, so two modules could never declare the same
// helper name and every private helper was a bundle-global. Each module is now compiled into
//
//   const __HSW_MODULE_<n> = (() => { <module body>; return { <shared bindings> } })()
//   const { <shared bindings> } = __HSW_MODULE_<n>
//
// which keeps a module's private helpers, constants and classes inside its own closure (two files
// may reuse a helper name with zero collision) while still exposing exactly the bindings another
// module actually references. `import` lines are hoisted to the bundle prologue, named exports are
// re-exported from the flattened bindings, and `export default` becomes a shared binding the
// prologue re-exports — so the bundle stays one valid ESM module.
const DEFAULT_EXPORT_NAME = '__HSW_DEFAULT_EXPORT__'
const IMPORT_RE = /^import\s/
const EXPORT_NAMED_RE = /^export\s+(const|let|var|function\*?|class|async\s+function\*?)\s+([A-Za-z_$][A-Za-z0-9_$]*)/
const EXPORT_DEFAULT_RE = /^export\s+default\s+/

const declaredKind = new Map()

const modules = files.map(name => {
  const raw = readFileSync(join(SRC_DIR, name), 'utf8').replace(/\r\n/g, '\n')
  const { decls, stripped } = scanModule(raw)
  const imports = []
  const exported = []
  let defaultExported = false
  const bodyLines = []
  for (const line of raw.split('\n')) {
    if (IMPORT_RE.test(line)) {
      imports.push(line.trim())
      continue
    }
    const named = line.match(EXPORT_NAMED_RE)
    if (named) {
      exported.push(named[2])
      bodyLines.push(line.replace(/^export\s+/, ''))
      continue
    }
    if (EXPORT_DEFAULT_RE.test(line)) {
      defaultExported = true
      bodyLines.push(line.replace(EXPORT_DEFAULT_RE, `const ${DEFAULT_EXPORT_NAME} = `))
      continue
    }
    bodyLines.push(line)
  }
  if (defaultExported) exported.push(DEFAULT_EXPORT_NAME)
  for (const d of decls) {
    if (d.kind) declaredKind.set(`${name}\u0000${d.name}`, d.kind)
  }
  return { body: bodyLines.join('\n'), decls, exported, imports, name, raw, stripped }
})

if (!modules.some(m => m.exported.includes(DEFAULT_EXPORT_NAME))) {
  fail(`No "export default" plugin object found in ${SRC_DIR}`)
}

// Every identifier token a module mentions. Deliberately over-approximate (property names and
// words inside strings count too): the only cost of a false "referenced elsewhere" is one extra
// binding in the shared object, while the reverse would drop a binding the bundle needs.
const tokensOf = text => new Set(text.match(/[A-Za-z_$][A-Za-z0-9_$]*/g) || [])
for (const m of modules) m.tokens = tokensOf(m.body)

const sharedBy = new Map()
for (let i = 0; i < modules.length; i++) {
  const m = modules[i]
  const exportedSet = new Set(m.exported)
  const seen = new Set()
  for (const { name: sym } of m.decls) {
    if (seen.has(sym)) continue
    seen.add(sym)
    const usedElsewhere = modules.some((other, j) => j !== i && other.tokens.has(sym))
    if (usedElsewhere || exportedSet.has(sym) || sym === DEFAULT_EXPORT_NAME) {
      if (!sharedBy.has(sym)) sharedBy.set(sym, [])
      sharedBy.get(sym).push(m.name)
    }
  }
}

// A shared binding must be a live `const`/function/class. A shared `let`/`var` is hoisted to the
// bundle prologue and its declaration becomes a plain assignment, so mutations stay live across
// module closures instead of freezing at a destructured snapshot.
const hoisted = []
const collisions = []
for (const [sym, owners] of sharedBy) {
  if (owners.length > 1) {
    collisions.push(`Shared symbol "${sym}" is declared in ${owners.join(', ')}`)
    continue
  }
  const kind = declaredKind.get(`${owners[0]}\u0000${sym}`)
  if (kind === 'let' || kind === 'var') hoisted.push({ kind, name: sym, owner: owners[0] })
}
if (collisions.length) {
  fail(`Cross-file public symbol collisions detected:\n  - ${collisions.join('\n  - ')}`)
}

const hoistedNames = new Set(hoisted.map(h => h.name))
for (const h of hoisted) {
  const m = modules.find(x => x.name === h.owner)
  const declRe = new RegExp(`^(\\t*)${h.kind}\\s+${h.name.replace(/\$/g, '\\$')}\\b`, 'm')
  if (!declRe.test(m.body)) fail(`Cannot hoist shared ${h.kind} "${h.name}" in ${h.owner}`)
  m.body = m.body.replace(declRe, `$1${h.name}`)
}

const chunks = []
const strippedChunks = []
const moduleStats = []
for (let i = 0; i < modules.length; i++) {
  const m = modules[i]
  const returned = []
  const seen = new Set()
  for (const { name: sym } of m.decls) {
    if (seen.has(sym)) continue
    seen.add(sym)
    if (hoistedNames.has(sym)) continue
    if (sharedBy.has(sym)) returned.push(sym)
  }
  // `export default` is rewritten into a const the scanner cannot see as a declaration.
  if (m.exported.includes(DEFAULT_EXPORT_NAME) && !returned.includes(DEFAULT_EXPORT_NAME)) {
    returned.push(DEFAULT_EXPORT_NAME)
  }
  const wrapper = `__HSW_MODULE_${String(i + 1).padStart(2, '0')}`
  const body = m.body.endsWith('\n') ? m.body : `${m.body}\n`
  chunks.push(
    `// ── module ${m.name} ──────────────────────────────────────────────────────\n` +
      `const ${wrapper} = (() => {\n${body}return { ${returned.join(', ')} }\n})()\n` +
      (returned.length ? `const { ${returned.join(', ')} } = ${wrapper}\n` : '')
  )
  strippedChunks.push(m.stripped.endsWith('\n') ? m.stripped : `${m.stripped}\n`)
  moduleStats.push({
    bytes: Buffer.byteLength(m.body),
    name: m.name,
    privateCount: Math.max(0, m.decls.length - returned.length),
    sharedCount: returned.length
  })
}

const importLines = []
for (const m of modules) for (const line of m.imports) if (!importLines.includes(line)) importLines.push(line)
if (!importLines.length) fail(`No SDK imports found in ${SRC_DIR}`)
for (const line of importLines) {
  const src = line.match(/from\s+['"]([^'"]+)['"]/) || line.match(/^import\s+['"]([^'"]+)['"]/)
  if (!src || !(ALLOWED_IMPORT_SOURCES.has(src[1]) || src[1] === 'react/jsx-runtime')) {
    fail(`Import not in allowlist (@hermes/plugin-sdk, react): ${line}`)
  }
}

const exportNames = []
for (const m of modules) for (const sym of m.exported) if (!exportNames.includes(sym) && sym !== DEFAULT_EXPORT_NAME) exportNames.push(sym)
const exportTail =
  (exportNames.length ? `export { ${exportNames.join(', ')} }\n` : '') +
  `export default ${DEFAULT_EXPORT_NAME}\n`

let bundled =
  `${importLines.join('\n')}\n\n` +
  (hoisted.length ? `${hoisted.map(h => `${h.kind} ${h.name}`).join('\n')}\n\n` : '') +
  chunks.join('\n') +
  `\n// ── exports ──────────────────────────────────────────────────────────────\n${exportTail}`
let codeNoComments = strippedChunks.join('')

// 4. Inject canonical version dynamically
if (!bundled.includes(VERSION_PLACEHOLDER)) {
  fail(`Version placeholder "${VERSION_PLACEHOLDER}" not found in bundled source`)
}
bundled = bundled.replaceAll(VERSION_PLACEHOLDER, canonicalVersion)
codeNoComments = codeNoComments.replaceAll(VERSION_PLACEHOLDER, canonicalVersion)
if (bundled.includes(VERSION_PLACEHOLDER)) {
  fail(`Failed to replace version placeholder "${VERSION_PLACEHOLDER}"`)
}
if (!bundled.includes(`PLUGIN_VERSION_FALLBACK = '${canonicalVersion}'`)) {
  fail(`Expected PLUGIN_VERSION_FALLBACK = '${canonicalVersion}' in bundled output`)
}

// 5. Forbidden pattern hygiene gates on generated plugin.js
const FORBIDDEN_PATTERNS = [
  ['--ui-bg-input', /--ui-bg-input/],
  ['EventSource', /\bEventSource\b/],
  ['eval(', /\beval\s*\(/],
  ['new Function', /\bnew\s+Function\b/],
  ['dynamic import()', /(^|[^.\w$])import\s*\(/],
  ['localStorage', /\blocalStorage\b/],
  ['hermesDesktop', /\bhermesDesktop\b/],
  ['<script', /<script\b/i],
  ['app [data-slot|tour|sidebar|testid] selector', /\[data-(slot|tour|sidebar|testid)\b/]
]
for (const [label, re] of FORBIDDEN_PATTERNS) {
  if (re.test(codeNoComments)) fail(`Forbidden pattern "${label}" found in generated plugin.js`)
}
if (/\.hsw-dot\s*\{[^}]*background/.test(codeNoComments)) {
  fail('Unlayered .hsw-dot background override found (breaks StatusDot tones)')
}
if (
  /\bjsx[s]?\(\s*['"]select['"]/.test(codeNoComments) ||
  /\bcreateElement\(\s*['"]select['"]/.test(codeNoComments) ||
  /<select[\s>]/i.test(codeNoComments)
) {
  fail('Forbidden native HTML <select> element found in generated plugin.js')
}
if (codeNoComments.includes("'/canvas'") || codeNoComments.includes('"/canvas"')) {
  fail('Forbidden legacy "/canvas" reference found in generated plugin.js')
}
const cssStart = bundled.indexOf('const CSS = `')
const styleIdIdx = bundled.indexOf('const STYLE_ID')
if (cssStart >= 0 && styleIdIdx > cssStart) {
  const cssBlock = bundled.slice(cssStart, styleIdIdx)
  const badHex = [...cssBlock.matchAll(/#[0-9a-fA-F]{3,8}\b/g)]
    .map(m => m[0])
    .filter(h => !ALLOWED_CSS_HEX.has(h.toLowerCase()))
  if (badHex.length) {
    fail(`Unauthorized #hex literal(s) in CSS: ${[...new Set(badHex)].join(', ')}`)
  }
}

// 6. Write output and run real Node syntax verification (`node --check`)
mkdirSync(dirname(OUT_FILE), { recursive: true })
writeFileSync(OUT_FILE, bundled, 'utf8')
const checkRes = spawnSync(process.execPath, ['--check', OUT_FILE], { encoding: 'utf8' })
if (checkRes.status !== 0) {
  const details = (checkRes.stderr || checkRes.stdout || 'unknown syntax error').trim()
  fail(`node --check failed on ${OUT_FILE}:\n${details}`)
}

const lineCount = bundled.split('\n').length - 1
const privateSymbols = moduleStats.reduce((sum, m) => sum + m.privateCount, 0)
const sharedSymbols = sharedBy.size
const widest = moduleStats.reduce((a, b) => (b.bytes > a.bytes ? b : a), moduleStats[0])
const rawBytes = Buffer.byteLength(bundled)
const gzipBytes = gzipSync(Buffer.from(bundled)).length
const brotliBytes = brotliCompressSync(Buffer.from(bundled)).length
if (rawBytes > BUNDLE_SANITY_CAP_BYTES) {
  fail(`Bundle sanity cap exceeded: ${rawBytes} B > ${BUNDLE_SANITY_CAP_BYTES} B`)
}
console.log(
  `Built ${OUT_FILE} v${canonicalVersion} from ${files.length} modules ` +
    `(${lineCount} lines, ${rawBytes} bytes, ${sharedSymbols} shared + ` +
    `${privateSymbols} private symbols, ${hoisted.length} hoisted live bindings, ` +
    `largest ${widest.name} ${widest.bytes} B, node --check OK)`
)
console.log(
  `Bundle size: raw ${rawBytes} B, gzip ${gzipBytes} B, brotli ${brotliBytes} B ` +
    `(sanity cap ${BUNDLE_SANITY_CAP_BYTES} B)`
)
for (const m of moduleStats) {
  console.log(`  ${m.name.padEnd(28)} ${String(m.bytes).padStart(7)} B  shared ${String(m.sharedCount).padStart(3)}  private ${String(m.privateCount).padStart(3)}`)
}
