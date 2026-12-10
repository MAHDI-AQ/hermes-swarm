#!/usr/bin/env node
/**
 * Hardened zero-dependency bundler for packages/desktop/src/*.js -> packages/desktop/plugin.js.
 *
 * Guarantees:
 *   1. Deterministic lexicographical module ordering (01, 02, 03a/03b/03c, ..., 14).
 *   2. Single canonical version sourced from packages/desktop/.hermes-package.json,
 *      cross-checked against packages/plugin/plugin.yaml, injected into PLUGIN_VERSION_FALLBACK.
 *   3. Fast static hygiene gates:
 *      - zero duplicate top-level const/let/var/function/class declarations across src/*.js;
 *      - zero forbidden patterns (--ui-bg-input, native <select> in JSX/createElement,
 *        legacy '/canvas', unauthorized #hex in CSS).
 *   4. Real JS syntax check via `node --check plugin.js`.
 */
import { spawnSync } from 'node:child_process'
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const SRC_DIR = join(HERE, 'src')
const OUT_FILE = join(HERE, 'plugin.js')
const PKG_FILE = join(HERE, '.hermes-package.json')
const PLUGIN_YAML_FILE = join(HERE, '..', 'plugin', 'plugin.yaml')
const VERSION_PLACEHOLDER = '__HERMES_SWARM_PLUGIN_VERSION__'
const ALLOWED_CSS_HEX = new Set(['#0b0b0c', '#d9a441'])

function fail(msg) {
  console.error(`[build.mjs] ERROR: ${msg}`)
  process.exit(1)
}

if (!existsSync(SRC_DIR)) fail(`Missing src directory: ${SRC_DIR}`)
if (!existsSync(PKG_FILE)) fail(`Missing package manifest: ${PKG_FILE}`)

// 1. Read canonical version and cross-check against packages/plugin/plugin.yaml
let pkgJson
try {
  pkgJson = JSON.parse(readFileSync(PKG_FILE, 'utf8'))
} catch (err) {
  fail(`Invalid JSON in ${PKG_FILE}: ${err.message}`)
}
const canonicalVersion = String(pkgJson?.version || '').trim()
if (!canonicalVersion) fail(`Missing "version" in ${PKG_FILE}`)

if (existsSync(PLUGIN_YAML_FILE)) {
  const yamlRaw = readFileSync(PLUGIN_YAML_FILE, 'utf8')
  const ym = yamlRaw.match(/^version:\s*["']?([^"'\r\n#]+)["']?/m)
  const yamlVersion = ym ? ym[1].trim() : ''
  if (!yamlVersion) fail(`Could not parse version from ${PLUGIN_YAML_FILE}`)
  if (yamlVersion !== canonicalVersion) {
    fail(
      `Version mismatch: .hermes-package.json has "${canonicalVersion}" but plugin.yaml has "${yamlVersion}"`
    )
  }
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

  const recordBindingNames = declLine => {
    skipWsAndComments()
    if (i >= n) return
    const ch = code[i]
    if (isIdStart(ch)) {
      decls.push({ name: readIdent(), line: declLine })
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
            decls.push({ name: target, line: declLine })
          }
        }
      } else {
        const items = inner.split(',')
        for (const rawItem of items) {
          const t = rawItem.replace(/^\.\.\./, '').split('=')[0].trim()
          if (/^[A-Za-z_$][A-Za-z0-9_$]*$/.test(t)) {
            decls.push({ name: t, line: declLine })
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
          recordBindingNames(startLine)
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

// 3. Read modules, check duplicate top-level declarations, and concatenate
const seenTopDecls = new Map()
const collisions = []
const chunks = []
const strippedChunks = []

for (const name of files) {
  const raw = readFileSync(join(SRC_DIR, name), 'utf8').replace(/\r\n/g, '\n')
  const { decls, stripped } = scanModule(raw)
  for (const { name: sym, line } of decls) {
    const prev = seenTopDecls.get(sym)
    if (prev) {
      collisions.push(`Duplicate top-level symbol "${sym}": ${prev.file}:${prev.line} and ${name}:${line}`)
    } else {
      seenTopDecls.set(sym, { file: name, line })
    }
  }
  chunks.push(raw.endsWith('\n') ? raw : `${raw}\n`)
  strippedChunks.push(stripped.endsWith('\n') ? stripped : `${stripped}\n`)
}

if (collisions.length) {
  fail(`Cross-file top-level symbol collisions detected:\n  - ${collisions.join('\n  - ')}`)
}

let bundled = chunks.join('')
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
if (codeNoComments.includes('--ui-bg-input')) {
  fail('Forbidden CSS variable "--ui-bg-input" found in generated plugin.js')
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
writeFileSync(OUT_FILE, bundled, 'utf8')
const checkRes = spawnSync(process.execPath, ['--check', OUT_FILE], { encoding: 'utf8' })
if (checkRes.status !== 0) {
  const details = (checkRes.stderr || checkRes.stdout || 'unknown syntax error').trim()
  fail(`node --check failed on ${OUT_FILE}:\n${details}`)
}

const lineCount = bundled.split('\n').length - 1
console.log(
  `Built ${OUT_FILE} v${canonicalVersion} from ${files.length} modules (${lineCount} lines, ${bundled.length} bytes, ${seenTopDecls.size} top-level symbols, node --check OK)`
)
