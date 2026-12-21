// Permanent Gate R6 — CSS Custom Property, FX Layer & Control Visibility Gate
// Fast (<100ms), zero-browser, zero-external-dep static check over desktop-src/src/*.js.
//
// Run: node desktop-src/tests/css_visibility_gate.mjs

import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const SRC = join(HERE, '..', 'src')

const t0 = Date.now()
let passed = 0
let failures = 0

function check(name, cond, detail = '') {
  if (cond) {
    passed += 1
  } else {
    failures += 1
    console.error(`FAIL: ${name}${detail ? ` — ${detail}` : ''}`)
  }
}

function stripJsComments(code) {
  return String(code || '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:\\])\/\/.*$/gm, '$1')
}

function stripCssComments(css) {
  return String(css || '').replace(/\/\*[\s\S]*?\*\//g, '')
}

function extractCssTemplate(stylesSrc) {
  const m = stylesSrc.match(/const\s+CSS\s*=\s*`([\s\S]*?)`/)
  if (!m) return ''
  return stripCssComments(m[1])
}

// Parse CSS into flat rule list with enclosing at-rule stack (handles nested @media/@container/@keyframes/@starting-style)
function parseCssRules(css) {
  const rules = []
  const stack = []
  let buf = ''
  for (let i = 0; i < css.length; i++) {
    const ch = css[i]
    if (ch === '{') {
      const header = buf.trim()
      buf = ''
      stack.push({ header, isAtRule: header.startsWith('@') })
    } else if (ch === '}') {
      const body = buf.trim()
      buf = ''
      const frame = stack.pop()
      if (!frame) continue
      if (!frame.isAtRule) {
        const atRules = stack.filter(s => s.isAtRule).map(s => s.header)
        rules.push({ selector: frame.header, body, atRules })
      }
    } else {
      buf += ch
    }
  }
  return rules
}

const stylesRaw = readFileSync(join(SRC, '12-styles.js'), 'utf8')
const css = extractCssTemplate(stylesRaw)
const rules = parseCssRules(css)

check('R6-00 parsed desktop-src/src/12-styles.js CSS template', css.length > 1000 && rules.length >= 200, `bytes=${css.length}, rules=${rules.length}`)

// ── 1. Every var(--hsw-*) used in desktop-src/src/*.js is defined in 12-styles.js ──
const DYNAMIC_VAR_ALLOWLIST = new Set(['--hsw-dx'])
const definedVars = new Set([...css.matchAll(/(--hsw-[a-zA-Z0-9-]+)\s*:/g)].map(m => m[1]))
const srcFiles = readdirSync(SRC).filter(f => f.endsWith('.js')).sort()
const undefinedRefs = []
const usedVars = new Set()

for (const file of srcFiles) {
  const raw = readFileSync(join(SRC, file), 'utf8')
  const code = file === '12-styles.js' ? stripCssComments(raw) : stripJsComments(raw)
  for (const m of code.matchAll(/var\(\s*(--hsw-[a-zA-Z0-9-]+)/g)) {
    const name = m[1]
    usedVars.add(name)
    if (!definedVars.has(name) && !DYNAMIC_VAR_ALLOWLIST.has(name)) {
      undefinedRefs.push(`${file}:${name}`)
    }
  }
}
check(
  'R6-01 every var(--hsw-*) in desktop-src/src/*.js is defined in 12-styles.js',
  undefinedRefs.length === 0,
  [...new Set(undefinedRefs)].join(', ')
)

const staleAllowlist = [...DYNAMIC_VAR_ALLOWLIST].filter(v => !usedVars.has(v))
check(
  'R6-02 dynamic var(--hsw-*) allowlist has zero stale entries',
  staleAllowlist.length === 0,
  staleAllowlist.join(', ')
)

// ── 2. .hsw-fx-layer belongs to Dark default + explicit Light + prefers-color-scheme: light blocks ──
const REQUIRED_TOKENS = ['--hsw-good-fg', '--hsw-bad-fg', '--hsw-warn-fg', '--hsw-sink-1', '--hsw-fg-on-accent']
const hasCoreTokens = body => REQUIRED_TOKENS.every(tok => body.includes(`${tok}:`))

const darkFxTokenRule = rules.find(
  r =>
    r.atRules.length === 0 &&
    r.selector.includes('.hsw-fx-layer') &&
    r.body.includes('color-scheme:dark') &&
    hasCoreTokens(r.body)
)
const lightExplicitFxTokenRule = rules.find(
  r =>
    r.atRules.length === 0 &&
    r.selector.includes('.hsw-fx-layer') &&
    r.selector.includes('[data-theme="light"]') &&
    r.body.includes('color-scheme:light') &&
    hasCoreTokens(r.body)
)
const lightMediaFxTokenRule = rules.find(
  r =>
    r.atRules.some(a => /prefers-color-scheme\s*:\s*light/i.test(a)) &&
    r.selector.includes('.hsw-fx-layer') &&
    r.body.includes('color-scheme:light') &&
    hasCoreTokens(r.body)
)
check(
  'R6-03 .hsw-fx-layer receives Dark, explicit Light, and prefers-color-scheme Light semantic tokens',
  Boolean(darkFxTokenRule && lightExplicitFxTokenRule && lightMediaFxTokenRule),
  `dark=${Boolean(darkFxTokenRule)}, lightAttr=${Boolean(lightExplicitFxTokenRule)}, lightMedia=${Boolean(lightMediaFxTokenRule)}`
)

// ── 3. Zero unconditional display:none / opacity:0 / visibility:hidden on interactive .hsw-* controls ──
const HIDES_RE = /(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?![.\d]))\s*(?:!important)?\s*(?:;|$)/i

const INTERACTIVE_CONTROL_RE =
  /(?:^|[\s,>+~(])(?:button|a|input|select|textarea|\[role=["'](?:tab|button)["']\]|\.hsw-(?:tab|tabs|btn|head-btn|link-btn|back-btn|band|composer-btn|room-send|pill-btn|triage-pill|action-btn|recover-btn|mascot-studio-btn|error-card-btn|past-fork|matrix-hit|member-card|board-card|tool-card-head|file-chip|settings-btn|resize|root|panel|fx-layer|toolbar))(?=$|[\s,.:>+~\[)])/i

const CONDITIONAL_PART_RE =
  /(?::not\(|\[hidden\]|\[disabled\]|\[aria-hidden=["']true["']\]|\.is-(?:hidden|closed|collapsed|disabled|off)\b|::-webkit-|\[data-hsw-placement=["']sidecar["']\]\s+\.hsw-resize\b|\[data-ms-layer=)/i

const hiddenInteractive = []
for (const rule of rules) {
  // Responsive / animation / starting-style rules are conditional by definition
  if (rule.atRules.length > 0) continue
  if (!HIDES_RE.test(rule.body)) continue
  // Check each comma-separated selector part independently
  for (const part of rule.selector.split(',').map(s => s.trim()).filter(Boolean)) {
    if (CONDITIONAL_PART_RE.test(part)) continue
    if (INTERACTIVE_CONTROL_RE.test(part)) {
      hiddenInteractive.push(part)
    }
  }
}

check(
  'R6-04 zero unconditional display:none/opacity:0/visibility:hidden hides interactive .hsw-* controls',
  hiddenInteractive.length === 0,
  hiddenInteractive.join(', ')
)

const elapsedMs = Date.now() - t0
console.log(
  failures === 0
    ? `ALL CSS VISIBILITY GATE CHECKS PASSED (${passed}/${passed} in ${elapsedMs}ms, ${definedVars.size} vars, ${rules.length} rules)`
    : `CSS VISIBILITY GATE FAILED (${failures} failure(s), ${passed} passed in ${elapsedMs}ms)`
)
process.exit(failures === 0 ? 0 : 1)
