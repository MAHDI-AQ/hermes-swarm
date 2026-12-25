#!/usr/bin/env node
/**
 * Zero-dependency bundler for desktop-src/src/*.js -> desktop/plugin.js.
 *
 * Guarantees:
 *   1. Deterministic lexicographical module ordering (01..07).
 *   2. Single canonical semver version (`^\d+\.\d+\.\d+$`, including `1.0.0`) sourced from plugin.yaml.
 *   3. Strict ESM import allowlist: ONLY `@hermes/plugin-sdk` and `react`.
 *   4. Safe comment & whitespace compaction targeting <= 450 KB raw (< 500 KB hard cap).
 *   5. Static SDK-purity, zero-#hex, CSS-coverage, and bundle-size gates.
 *   6. Real Node syntax verification via `node --check desktop/plugin.js`.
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
const TARGET_RAW_BUNDLE_BYTES = 450 * 1024
const MAX_RAW_BUNDLE_BYTES = 500 * 1024
const ALLOWED_IMPORTS = new Set(['@hermes/plugin-sdk', 'react'])
const SEMVER_RE = /^\d+\.\d+\.\d+$/

function fail(msg) {
  console.error(`[build.mjs] ERROR: ${msg}`)
  process.exit(1)
}

if (!existsSync(SRC_DIR)) fail(`Missing src directory: ${SRC_DIR}`)
if (!existsSync(PLUGIN_YAML_FILE)) fail(`Missing canonical manifest: ${PLUGIN_YAML_FILE}`)

// 1. Read canonical full semver version from root plugin.yaml
const yamlRaw = readFileSync(PLUGIN_YAML_FILE, 'utf8')
const ym = yamlRaw.match(/^version:\s*["']?([^"'\r\n#]+)["']?/m)
const canonicalVersion = ym ? ym[1].trim() : ''
if (!canonicalVersion) fail(`Could not parse version from ${PLUGIN_YAML_FILE}`)
if (!SEMVER_RE.test(canonicalVersion)) {
  fail(`Invalid semver "${canonicalVersion}" in ${PLUGIN_YAML_FILE} (expected X.Y.Z)`)
}

// 2. Deterministic module order
const files = readdirSync(SRC_DIR)
  .filter(f => f.endsWith('.js') || f.endsWith('.mjs'))
  .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))

if (!files.length) fail(`No source modules found in ${SRC_DIR}`)

const IMPORT_LINE_RE = /^import\s+[\s\S]+?\s+from\s+['"]([^'"]+)['"]\s*;?$/
const EXPORT_BLOCK_RE = /^export\s*\{([\s\S]*?)\}\s*;?$/m
const EXPORT_DEFAULT_RE = /^export\s+default\s+(.+?)\s*;?$/m

const importLines = []
const namedExports = []
let defaultExportExpr = ''
const bodyChunks = []

for (const file of files) {
  const raw = readFileSync(join(SRC_DIR, file), 'utf8').replace(/\r\n/g, '\n')
  const lines = []
  let inImportBlock = false
  let importBuf = []
  let inExportBlock = false
  let exportBuf = []

  for (const line of raw.split('\n')) {
    const trimmed = line.trim()
    if (inImportBlock) {
      importBuf.push(trimmed)
      if (/\bfrom\s+['"][^'"]+['"]\s*;?$/.test(trimmed)) {
        inImportBlock = false
        const joined = importBuf.join(' ').replace(/\s+/g, ' ').trim()
        const imp = joined.match(IMPORT_LINE_RE)
        if (!imp) fail(`Malformed multiline import in ${file}: ${joined}`)
        if (!ALLOWED_IMPORTS.has(imp[1])) {
          fail(`Disallowed import "${imp[1]}" in ${file} (allowed: ${[...ALLOWED_IMPORTS].join(', ')})`)
        }
        if (!importLines.includes(joined)) importLines.push(joined)
        importBuf = []
      }
      continue
    }
    if (/^import\b/.test(trimmed)) {
      const imp = trimmed.match(IMPORT_LINE_RE)
      if (imp) {
        if (!ALLOWED_IMPORTS.has(imp[1])) {
          fail(`Disallowed import "${imp[1]}" in ${file} (allowed: ${[...ALLOWED_IMPORTS].join(', ')})`)
        }
        if (!importLines.includes(trimmed)) importLines.push(trimmed)
      } else {
        inImportBlock = true
        importBuf = [trimmed]
      }
      continue
    }
    if (inExportBlock) {
      exportBuf.push(line)
      if (trimmed.includes('}')) {
        inExportBlock = false
        const joined = exportBuf.join('\n')
        const m = joined.match(EXPORT_BLOCK_RE)
        if (m) {
          for (const sym of m[1].split(',').map(s => s.trim()).filter(Boolean)) {
            if (!namedExports.includes(sym)) namedExports.push(sym)
          }
        }
        exportBuf = []
      }
      continue
    }
    if (/^export\s*\{/.test(trimmed)) {
      if (trimmed.includes('}')) {
        const m = trimmed.match(EXPORT_BLOCK_RE)
        if (m) {
          for (const sym of m[1].split(',').map(s => s.trim()).filter(Boolean)) {
            if (!namedExports.includes(sym)) namedExports.push(sym)
          }
        }
      } else {
        inExportBlock = true
        exportBuf = [line]
      }
      continue
    }
    const def = trimmed.match(EXPORT_DEFAULT_RE)
    if (def) {
      defaultExportExpr = def[1]
      continue
    }
    lines.push(line)
  }

  bodyChunks.push(lines.join('\n').trim())
}

if (!importLines.length) fail(`No SDK/React imports found in ${SRC_DIR}`)
if (!defaultExportExpr) fail(`No "export default" found in ${SRC_DIR}`)

const stripComments = src =>
  src.replace(
    /("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)|\/\*[\s\S]*?\*\/|(?<![:\w])\/\/[^\n]*/g,
    (m, str) => str || '\n'.repeat((m.match(/\n/g) || []).length)
  )

// Safe whitespace/comment compactor: strips JS comments, collapses blank lines & indentation
const compactSource = src => {
  const noComments = stripComments(src)
  const compactedLines = []
  let inTemplate = false
  for (const line of noComments.split('\n')) {
    const trimmed = line.trim()
    if (!trimmed) continue
    compactedLines.push(trimmed)
    const backticks = (trimmed.match(/(?<!\\)`/g) || []).length
    if (backticks % 2 === 1) inTemplate = !inTemplate
  }
  return compactedLines.join('\n')
}

const exportTail =
  (namedExports.length ? `export {${namedExports.join(',')}}\n` : '') +
  `export default ${defaultExportExpr}\n`

let bundled =
  `// Auto-generated from desktop-src/src/*.js by desktop-src/build.mjs — do not edit by hand.\n` +
  `${importLines.join('\n')}\n` +
  `${compactSource(bodyChunks.join('\n'))}\n` +
  `${exportTail}`

// 3. Inject canonical version
if (!bundled.includes(VERSION_PLACEHOLDER)) {
  fail(`Version placeholder "${VERSION_PLACEHOLDER}" not found in source`)
}
bundled = bundled.replaceAll(VERSION_PLACEHOLDER, canonicalVersion)
if (!bundled.includes(`PLUGIN_VERSION_FALLBACK = '${canonicalVersion}'`)) {
  fail(`Expected PLUGIN_VERSION_FALLBACK = '${canonicalVersion}' in bundled output`)
}

// 4. Static SDK-purity & hygiene gates (comment-stripped)
const stripped = stripComments(bundled)

const FORBIDDEN = [
  ['eval(', /(?<![\w$.])eval\(/],
  ['new Function(', /\bnew\s+Function\(/],
  ['dynamic import()', /\bimport\s*\(/],
  ['window.localStorage', /\blocalStorage\b/],
  ['EventSource', /\bEventSource\b/],
  ['SdkNs.revealPath', /\bSdkNs\.revealPath\b/],
  ['SdkNs.openPath', /\bSdkNs\.openPath\b/],
  ['SdkNs.$portalShell', /\bSdkNs\.\$portalShell\b/],
  ['window.hermesDesktop', /\bhermesDesktop\b/],
  ['window.__HERMES_GATEWAY_URL__', /__HERMES_GATEWAY_URL__/],
  ['--ui-bg-input', /--ui-bg-input/],
  ['native <select>', /\bcreateElement\(\s*['"]select['"]|<select[\s>]/i],
  ['<script> injection', /createElement\(\s*['"]script['"]\s*\)|<script\b/i],
  ['app DOM reach', /\[data-(?:slot|tour|sidebar|testid|tree-|pane-host|titlebar-cluster)/]
]

for (const [label, regex] of FORBIDDEN) {
  if (regex.test(stripped)) {
    fail(`Forbidden construct "${label}" detected in generated desktop/plugin.js`)
  }
}

// 5. Static .hsw-* CSS class coverage gate
const cssMatch = bundled.match(/const CSS = `([\s\S]*?)`/)
if (!cssMatch) fail('Missing CSS template block in desktop-src/src/06-styles.js')
const cssText = cssMatch[1]
const definedClasses = new Set([...cssText.matchAll(/\.(hsw-[a-z0-9-]+)/g)].map(m => m[1]))
const codeWithoutCss = stripped.replace(cssMatch[0], '')
const usedClasses = new Set(
  [...codeWithoutCss.matchAll(/['"`]([^'"`]*(?<![a-z0-9-])hsw-[a-z0-9-]+[^'"`]*)['"`]/g)]
    .flatMap(m => m[1].match(/(?<![a-z0-9-])hsw-[a-z0-9-]+/g) || [])
    .filter(c => !c.endsWith('-'))
)
const missingCss = [...usedClasses].filter(c => !definedClasses.has(c)).sort()
if (missingCss.length) {
  fail(`Unstyled .hsw-* class(es) missing from 06-styles.js: ${missingCss.join(', ')}`)
}

// 6. Enforce < 500 KB hard bundle budget (target <= 450 KB)
const rawBytes = Buffer.byteLength(bundled, 'utf8')
if (rawBytes >= MAX_RAW_BUNDLE_BYTES) {
  fail(`Bundle size ${rawBytes} B exceeds hard limit ${MAX_RAW_BUNDLE_BYTES} B (< 500 KB)`)
}
if (rawBytes > TARGET_RAW_BUNDLE_BYTES) {
  console.warn(`[build.mjs] WARN: Bundle size ${(rawBytes / 1024).toFixed(1)} KB exceeds 450 KB target`)
}

// 7. Write bundle & syntax-check via node --check
mkdirSync(dirname(OUT_FILE), { recursive: true })
writeFileSync(OUT_FILE, bundled, 'utf8')
const check = spawnSync(process.execPath, ['--check', OUT_FILE], { encoding: 'utf8' })
if (check.status !== 0) {
  fail(`node --check failed on ${OUT_FILE}:\n${(check.stderr || check.stdout || '').trim()}`)
}

const gzipBytes = gzipSync(Buffer.from(bundled)).length
const brotliBytes = brotliCompressSync(Buffer.from(bundled)).length
console.log(
  `Built ${OUT_FILE} v${canonicalVersion} from ${files.length} modules ` +
    `(${rawBytes} B raw / ${(rawBytes / 1024).toFixed(1)} KB, gzip ${gzipBytes} B, brotli ${brotliBytes} B, ` +
    `CSS classes ${definedClasses.size}, node --check OK)`
)
