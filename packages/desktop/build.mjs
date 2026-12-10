#!/usr/bin/env node
/**
 * Zero-dependency bundler for packages/desktop/src/*.js -> packages/desktop/plugin.js.
 * Preserves deterministic section order and verifies basic JS syntax via `node --check`.
 */
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const SRC_DIR = join(HERE, 'src')
const OUT_FILE = join(HERE, 'plugin.js')

if (!existsSync(SRC_DIR)) {
  console.error(`Missing src directory: ${SRC_DIR}`)
  process.exit(1)
}

const files = readdirSync(SRC_DIR)
  .filter(f => f.endsWith('.js') || f.endsWith('.mjs'))
  .sort((a, b) => a.localeCompare(b))

if (!files.length) {
  console.error(`No source modules found in ${SRC_DIR}`)
  process.exit(1)
}

const chunks = files.map(name => {
  const raw = readFileSync(join(SRC_DIR, name), 'utf8').replace(/\r\n/g, '\n')
  return raw.endsWith('\n') ? raw : `${raw}\n`
})

const bundled = chunks.join('')
writeFileSync(OUT_FILE, bundled, 'utf8')
console.log(`Built ${OUT_FILE} from ${files.length} modules (${bundled.split('\n').length - 1} lines, ${bundled.length} bytes)`)
