#!/usr/bin/env node
/**
 * Token guardrail for AIOrg UI.
 *
 * oxlint has no Tailwind plugin, so this lightweight scanner enforces the one
 * rule that keeps agent-written UI on-system: color and size come from tokens,
 * never from literals. It fails CI/`npm run lint` on:
 *
 *   1. Raw hex colors            e.g. #0a84ff, #fff
 *   2. Arbitrary Tailwind VALUES e.g. bg-[#fff], text-[10px], w-[137px]
 *
 * Allowed on purpose: arbitrary variant selectors (has-[...], [&_svg]:...),
 * var() token refs (w-[var(--x)]), and everything under components/ui/
 * (vendored shadcn primitives). Comments are ignored.
 *
 * To add a color or size, add a token in src/index.css, not a literal here.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = join(fileURLToPath(new URL('.', import.meta.url)), '..')
const SRC = join(ROOT, 'src')
const SCAN_EXT = /\.(tsx?|css)$/
const SKIP_DIRS = new Set(['components/ui'])

// Raw hex color literal.
const HEX = /#[0-9a-fA-F]{3,8}\b/
// Arbitrary Tailwind value whose contents start with a hex or a digit
// (a hardcoded color or size). Variant selectors ([&...], data-[state=…]) and
// var() refs don't match because their first char after `[` is not #/digit.
const ARBITRARY_VALUE = /-\[(#|\d)/

/** Strip // line, /* *\/ block, and {/* *\/} JSX comments so they're ignored. */
function stripComments(text) {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/[^\n]*/g, '$1')
}

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name)
    const rel = relative(SRC, full)
    if (SKIP_DIRS.has(rel)) continue
    const st = statSync(full)
    if (st.isDirectory()) walk(full, out)
    else if (SCAN_EXT.test(name)) out.push(full)
  }
  return out
}

const violations = []
for (const file of walk(SRC)) {
  const stripped = stripComments(readFileSync(file, 'utf8'))
  stripped.split('\n').forEach((line, i) => {
    for (const [rule, re] of [['raw hex color', HEX], ['arbitrary value', ARBITRARY_VALUE]]) {
      const m = line.match(re)
      if (m) {
        violations.push({ file: relative(ROOT, file), line: i + 1, rule, text: m[0] })
      }
    }
  })
}

if (violations.length > 0) {
  console.error(`\n✖ token lint: ${violations.length} violation(s)\n`)
  for (const v of violations) {
    console.error(`  ${v.file}:${v.line}  ${v.rule}: ${v.text}`)
  }
  console.error('\nUse a design token from src/index.css instead of a literal.')
  console.error('See docs/architecture/ui_framework.md.\n')
  process.exit(1)
}

console.log('✓ token lint: no raw colors or arbitrary values')
