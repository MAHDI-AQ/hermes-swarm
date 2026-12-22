// Permanent Slop Radar #7 — Cockpit Copy, i18n Parity, CSS Token & IME Guard Gate
// Fast (<200ms), zero-browser, zero-external-dep static + dynamic parity check.
//
// Run: node desktop-src/tests/copy_parity.test.mjs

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

function stripComments(code) {
  return String(code || '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:\\])\/\/.*$/gm, '$1')
}

function flatten(obj, prefix = '', out = {}) {
  for (const [k, v] of Object.entries(obj || {})) {
    const p = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === 'object' && !Array.isArray(v)) flatten(v, p, out)
    else out[p] = v
  }
  return out
}

// ── 1. EN <-> AR Bundle Parity & Localization Hygiene (13-i18n.js) ──────────
const i18nSrc = readFileSync(join(SRC, '13-i18n.js'), 'utf8')
const evalBody =
  i18nSrc.replace(/export\s+function\s+lookupSwarmCopy/, 'function lookupSwarmCopy') +
  '\nreturn { EN, AR, lookupSwarmCopy }'
const { EN, AR, lookupSwarmCopy } = new Function('cleanHandle', 'PLUGIN_VERSION_FALLBACK', evalBody)(
  s => String(s || '').replace(/^@/, ''),
  '0.0.0-radar'
)

const enFlat = flatten(EN)
const arFlat = flatten(AR)
const enKeys = Object.keys(enFlat)
const arKeys = Object.keys(arFlat)

const missingInAr = enKeys.filter(k => !(k in arFlat))
const missingInEn = arKeys.filter(k => !(k in enFlat))
check(
  'R7-01 EN/AR exact leaf key parity',
  enKeys.length >= 905 && arKeys.length === enKeys.length && missingInAr.length === 0 && missingInEn.length === 0,
  `en=${enKeys.length}, ar=${arKeys.length}, missingInAr=${missingInAr.join(',')}, missingInEn=${missingInEn.join(',')}`
)

const typeOrArityMismatch = enKeys.filter(k => {
  if (!(k in arFlat)) return false
  if (typeof enFlat[k] !== typeof arFlat[k]) return true
  if (typeof enFlat[k] === 'function' && enFlat[k].length !== arFlat[k].length) return true
  return false
})
check(
  'R7-02 EN/AR leaf type and function arity parity',
  typeOrArityMismatch.length === 0,
  typeOrArityMismatch.join(',')
)

const emptyLeaves = [
  ...enKeys.filter(k => typeof enFlat[k] === 'string' && !enFlat[k].trim()).map(k => `en:${k}`),
  ...arKeys.filter(k => typeof arFlat[k] === 'string' && !arFlat[k].trim()).map(k => `ar:${k}`)
]
check('R7-03 zero empty EN/AR string leaves', emptyLeaves.length === 0, emptyLeaves.join(','))

const UNTRANSLATED_ALLOWLIST = new Set(['transport.ws', 'transport.sse', 'boardRoom.targetAll'])
const sameUntranslated = enKeys.filter(
  k => !UNTRANSLATED_ALLOWLIST.has(k) && typeof enFlat[k] === 'string' && typeof arFlat[k] === 'string' && enFlat[k] === arFlat[k]
)
const arMissingArabicScript = enKeys.filter(
  k => !UNTRANSLATED_ALLOWLIST.has(k) && typeof arFlat[k] === 'string' && !/[\u0600-\u06FF]/.test(arFlat[k])
)
check(
  'R7-04 zero untranslated AR values outside allowlist',
  sameUntranslated.length === 0 && arMissingArabicScript.length === 0,
  `same=${sameUntranslated.join(',')}, noArabic=${arMissingArabicScript.join(',')}`
)
check(
  'R7-05 AR.transport.poll is localized (never "poll")',
  typeof AR.transport.poll === 'string' && AR.transport.poll !== 'poll' && /[\u0600-\u06FF]/.test(AR.transport.poll),
  String(AR.transport.poll)
)
check(
  'R7-06 lookupSwarmCopy resolves EN and AR keys cleanly',
  lookupSwarmCopy('en', 'transport.poll') === 'poll' &&
    lookupSwarmCopy('ar', 'transport.poll') === AR.transport.poll &&
    lookupSwarmCopy('en', 'overview.pauseReasons.paused_user') === 'Paused by you' &&
    /[\u0600-\u06FF]/.test(lookupSwarmCopy('ar', 'overview.pauseReasons.paused_user') || '')
)

// ── 2. Settings Full EN/AR Localization & Zero Kernel Jargon ────────────────
const settingsSrc = readFileSync(join(SRC, '13b-settings.js'), 'utf8')
const quickKeysMatch = settingsSrc.match(/export const SWARM_QUICK_SETTING_KEYS\s*=\s*\[([^\]]+)\]/)
const quickKeys = quickKeysMatch ? [...quickKeysMatch[1].matchAll(/'([a-z0-9_]+)'/g)].map(m => m[1]) : []
const limitBlockMatch = settingsSrc.match(/export const SWARM_CONTROL_LIMIT_FALLBACK\s*=\s*\[([\s\S]*?)\n\]/)
const limitKeys = limitBlockMatch ? [...limitBlockMatch[1].matchAll(/\bkey:\s*'([a-z0-9_]+)'/g)].map(m => m[1]) : []
const allSettingKeys = [...new Set([...quickKeys, ...limitKeys])]

const missingSettingCopy = allSettingKeys.filter(
  k =>
    !(`settings.fields.${k}.label` in enFlat) ||
    !(`settings.fields.${k}.desc` in enFlat) ||
    !(`settings.fields.${k}.label` in arFlat) ||
    !(`settings.fields.${k}.desc` in arFlat)
)
check(
  'R7-07 all 14 Settings quick + limit keys localized in EN and AR',
  quickKeys.length === 4 && limitKeys.length === 10 && missingSettingCopy.length === 0,
  `quick=${quickKeys.length}, limit=${limitKeys.length}, missing=${missingSettingCopy.join(',')}`
)

const KERNEL_JARGON_RE = /\b(semaphore|leaf slots|delegation\.backends|slash_only|pause_workers|concierge|seat)\b/i
const jargonHits = allSettingKeys.flatMap(k => {
  const hits = []
  for (const [lang, tbl] of [
    ['en', enFlat],
    ['ar', arFlat]
  ]) {
    for (const part of ['label', 'desc']) {
      const txt = String(tbl[`settings.fields.${k}.${part}`] || '')
      if (KERNEL_JARGON_RE.test(txt)) hits.push(`${lang}:${k}.${part}`)
    }
  }
  return hits
})
for (const k of Object.keys(enFlat).filter(x => x.startsWith('settings.delegation') || x.startsWith('settings.validation'))) {
  if (typeof enFlat[k] === 'string' && KERNEL_JARGON_RE.test(enFlat[k])) jargonHits.push(`en:${k}`)
  if (typeof arFlat[k] === 'string' && KERNEL_JARGON_RE.test(arFlat[k])) jargonHits.push(`ar:${k}`)
}
check('R7-08 zero kernel jargon in localized Settings strings', jargonHits.length === 0, jargonHits.join(','))

// ── 3. Pause Reason Map (Zero Raw Enum Display) ─────────────────────────────
const REQUIRED_PAUSE_CODES = [
  'paused_user',
  'user_pause',
  'user_stop',
  'paused_provider',
  'provider_outage',
  'transient_interrupt',
  'interrupted_during_api_call',
  'budget_exhausted',
  'budget_freeze',
  'paused_budget',
  'workspace_missing',
  'paused_workspace_missing',
  'watchdog_pause',
  'system_pause',
  'nudge_exhausted',
  'stalled',
  'paused_stalled',
  'suspended',
  'cancelled',
  'closed',
  'unknown'
]
const missingPauseReasons = REQUIRED_PAUSE_CODES.filter(
  c => !(`overview.pauseReasons.${c}` in enFlat) || !(`overview.pauseReasons.${c}` in arFlat)
)
check(
  'R7-09 overview.pauseReasons covers all 21 backend pause codes in EN and AR',
  missingPauseReasons.length === 0,
  missingPauseReasons.join(',')
)

const revSrc = stripComments(readFileSync(join(SRC, '07f-reversibility.js'), 'utf8'))
check(
  'R7-10 07f-reversibility.js maps pause reasons via overview.pauseReasons.* (zero raw replace(/_/g) enum leak)',
  revSrc.includes('overview.pauseReasons.') &&
    !/\.replace\(\s*\/\^paused_\/i\s*,/.test(revSrc) &&
    !/suspendReason[\s\S]{0,80}\.replace\(\s*\/_\/g\s*,/.test(revSrc)
)

// ── 4. CSS Token & Dark-Fallback Hygiene ────────────────────────────────────
const stylesLines = readFileSync(join(SRC, '12-styles.js'), 'utf8').split(/\r?\n/)
const standaloneRgbaHits = []
for (let i = 64; i < stylesLines.length; i++) {
  const ln = stylesLines[i]
  if (/shadow/i.test(ln)) continue
  const withoutVarFallbacks = ln.replace(/var\(--[a-z0-9-]+,\s*rgba?\([^)]+\)\)/gi, 'var(--tok)')
  const matches = withoutVarFallbacks.match(/rgba?\([^)]+\)/gi)
  if (!matches) continue
  for (const m of matches) {
    const nums = m.match(/\d+/g)
    if (!nums || nums.length < 3) continue
    const [r, g, b] = nums.slice(0, 3).map(Number)
    if (!(r === g && g === b)) standaloneRgbaHits.push(`L${i + 1}:${m}`)
  }
}
check(
  'R7-11 STANDALONE_RGBA_LEFT == 0 outside 12-styles.js:1-64',
  standaloneRgbaHits.length === 0,
  standaloneRgbaHits.slice(0, 10).join(', ')
)

const absorbSrc = stripComments(readFileSync(join(SRC, '05b-telemetry-absorb.js'), 'utf8'))
const chipBgFallbacks = (absorbSrc.match(/#0b0b0c/gi) || []).length
check(
  'R7-12 CHIP_BG_FALLBACK_LEFT == 0 in 05b-telemetry-absorb.js',
  chipBgFallbacks === 0,
  `found=${chipBgFallbacks}`
)

// ── 5. IME Composition Guards on All 5 Text Input Enter Handlers ────────────
const IME_REQUIRED_FILES = [
  { file: '07b-overview-workstreams.js', minGuards: 2 },
  { file: '07c-overview-panels.js', minGuards: 1 },
  { file: '07f-reversibility.js', minGuards: 1 },
  { file: '08-board.js', minGuards: 1 }
]
const imeFailures = []
for (const { file, minGuards } of IME_REQUIRED_FILES) {
  const code = stripComments(readFileSync(join(SRC, file), 'utf8'))
  const count = (code.match(/isImeComposing\s*\(/g) || []).length
  if (count < minGuards) imeFailures.push(`${file}:${count}<${minGuards}`)
}
check('R7-13 all 5 Enter handlers guarded by isImeComposing()', imeFailures.length === 0, imeFailures.join(', '))

// ── 6. StatusBar Cache Label & Zero Bare % Regression ───────────────────────
const placementSrc = stripComments(readFileSync(join(SRC, '13a-placement.js'), 'utf8'))
const sessionSrc = stripComments(readFileSync(join(SRC, '06b-cockpit-session.js'), 'utf8'))
const statusBarCode = placementSrc + '\n' + sessionSrc
check(
  'R7-14 StatusBar labels cachePct with statusBar.cachePct (never bare %)',
  statusBarCode.includes("t('statusBar.cachePct'") && !/parts\.push\(\s*`\$\{entry\.cachePct\}%`\s*\)/.test(statusBarCode)
)

// ── 7. All t('...') Static String Keys Exist in EN & AR ─────────────────────
const srcFiles = readdirSync(SRC).filter(f => f.endsWith('.js') && f !== '13-i18n.js' && f !== '12-styles.js')
const DYNAMIC_OK_KEYS = new Set(['files.diffViewMode', 'timeline.position'])
const missingCalls = []
for (const file of srcFiles) {
  const code = stripComments(readFileSync(join(SRC, file), 'utf8'))
  for (const m of code.matchAll(/\bt\(\s*'([a-zA-Z0-9_]+\.[a-zA-Z0-9_.]+)'/g)) {
    const key = m[1]
    if (key.endsWith('.')) continue
    if (DYNAMIC_OK_KEYS.has(key)) continue
    if (!(key in enFlat) || !(key in arFlat)) missingCalls.push(`${file}:${key}`)
  }
}
check('R7-15 every static t(...) call resolves in both EN and AR', missingCalls.length === 0, [...new Set(missingCalls)].join(', '))

// R7-16: Static scope check — every top-level component/function calling t(...) must declare or receive `t`
const unboundTCells = []
for (const file of srcFiles) {
  const raw = readFileSync(join(SRC, file), 'utf8')
  const lines = raw.split(/\r?\n/)
  const starts = []
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i]
    const m =
      ln.match(/^(?:export\s+)?(?:async\s+)?function\s+(\w+)\s*\(/) ||
      ln.match(/^(?:export\s+)?const\s+(\w+)\s*=\s*(?:React\.)?(?:memo|forwardRef)\s*\(/) ||
      ln.match(/^(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s+)?(?:\(|function\b|\w+\s*=>)/)
    if (m) starts.push({ name: m[1], start: i })
  }
  for (let s = 0; s < starts.length; s++) {
    const cur = starts[s]
    const end = s + 1 < starts.length ? starts[s + 1].start : lines.length
    const block = lines.slice(cur.start, end).join('\n')
    const usesT = []
    for (let i = cur.start; i < end; i++) {
      const ln = lines[i].replace(/\/\/.*$/, '')
      if (/(?<![.\w$])t\s*\(\s*['"`]/.test(ln)) usesT.push(i + 1)
    }
    if (!usesT.length) continue
    const header = lines.slice(cur.start, Math.min(end, cur.start + 45)).join('\n')
    const hasT =
      /(?:^|[\s{,(])t(?:\s*=\s*[^,})]+)?(?:\s*[,})])/m.test(header) ||
      /\b(?:const|let|var)\s+t\s*=/.test(block) ||
      /\bconst\s*\{[^}]*\bt\b[^}]*\}\s*=/.test(block)
    if (!hasT) unboundTCells.push(`${file}:${cur.start + 1}:${cur.name}`)
  }
}
check('R7-16 every component/function calling t(...) declares or receives t in scope', unboundTCells.length === 0, unboundTCells.join(', '))

// ── 8. No Hardcoded English in SeatOverheadHud & Members Triage Pills ───────
const telemetryHudSrc = stripComments(readFileSync(join(SRC, '05a-telemetry-hud.js'), 'utf8'))
const seatHudStart = telemetryHudSrc.indexOf('const SeatOverheadHud =')
const seatHudBlock = seatHudStart >= 0 ? telemetryHudSrc.slice(seatHudStart) : ''
const seatHudIssues = []
const seatHudMasked = seatHudBlock.replace(
  /\btl\(\s*'([a-zA-Z0-9_]+\.[a-zA-Z0-9_.]+)'\s*,\s*(['"`])[^'"`]*\2/g,
  (_, key) => {
    if (!(key in enFlat) || !(key in arFlat)) seatHudIssues.push(`missing i18n key ${key}`)
    return `tl('${key}', ''`
  }
)
if (!seatHudBlock) {
  seatHudIssues.push('SeatOverheadHud not found')
} else {
  const requiredSeatKeys = [
    'finops.seatOverheadTitle',
    'finops.domainLabel',
    'finops.protocolLabel',
    'finops.rejectedLabel',
    'finops.activeLabel',
    'finops.idleLabel',
    'finops.reportedUsd',
    'finops.apiEquivUsd',
    'finops.overheadLabel'
  ]
  for (const k of requiredSeatKeys) {
    if (!seatHudBlock.includes(`'${k}'`)) seatHudIssues.push(`unused key ${k}`)
    else if (!(k in enFlat) || !(k in arFlat)) seatHudIssues.push(`missing EN/AR ${k}`)
  }
  const seatPatterns = [
    ['title', /['"`]Seat\s*&\s*Protocol-Overhead['"`]/i],
    ['domain', /`domain\s+\$\{/i],
    ['protocol', /protocol\s+\$\{/i],
    ['rejected', /`rejected\s+\$\{/i],
    ['active', /`active\s+\$\{/i],
    ['idle', /`idle\s+\$\{/i],
    ['reported', /`reported\s+\$\{/i],
    ['api-equiv', /`api-equiv\s+est\s+\$\{/i],
    ['overhead-pct', /% overhead`/i],
    ['overhead-title', /['"`](?:orchestration overhead ratio|Overhead ratio appears)/i]
  ]
  for (const [label, re] of seatPatterns) {
    if (re.test(seatHudMasked)) seatHudIssues.push(`hardcoded ${label}`)
  }
}
check(
  'R7-17 SeatOverheadHud localizes all labels via EN/AR finops.* keys (zero unguarded hardcoded English)',
  seatHudIssues.length === 0,
  [...new Set(seatHudIssues)].join(', ')
)

const membersGridSrc = stripComments(readFileSync(join(SRC, '09c-members-grid.js'), 'utf8'))
const triageIdx = membersGridSrc.indexOf('hsw-triage-bar')
const triageBlock = triageIdx >= 0 ? membersGridSrc.slice(triageIdx, triageIdx + 2400) : ''
const triageHardcoded = []
if (!triageBlock) {
  triageHardcoded.push('hsw-triage-bar not found')
} else {
  for (const m of triageBlock.matchAll(/label\s*:\s*(['"`])([^'"`]+)\1/g)) {
    triageHardcoded.push(m[2])
  }
}
check(
  'R7-18 Members triage pills localize All/Done/Cancelled via t(...) (zero hardcoded label strings)',
  triageHardcoded.length === 0 &&
    triageBlock.includes("t('members.triageAll'") &&
    triageBlock.includes("t('members.triageDone'") &&
    triageBlock.includes("t('members.triageCancelled'"),
  triageHardcoded.length
    ? `hardcoded: ${triageHardcoded.join(', ')}`
    : 'missing t("members.triageAll|triageDone|triageCancelled")'
)

const elapsedMs = Date.now() - t0
console.log(
  failures === 0
    ? `ALL COPY PARITY RADAR CHECKS PASSED (${passed}/${passed} in ${elapsedMs}ms, ${enKeys.length} EN / ${arKeys.length} AR keys)`
    : `COPY PARITY RADAR FAILED (${failures} failure(s), ${passed} passed in ${elapsedMs}ms)`
)
process.exit(failures === 0 ? 0 : 1)
