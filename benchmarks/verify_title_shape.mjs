#!/usr/bin/env node
// Verify the LLM session-title persistence shape against the installed
// official DSH v4 reader (JsonlSessionPersistence), following the
// pattern of verify-session-compat.mjs.
//
// Probe findings this script pins (2026-12-27):
//   A. session/title {title, messageSeqs:[userSeq],
//      source:{kind:"provider",provider,model}} with NO surfaceOp is
//      ACCEPTED by the official reader and the title is preserved.
//      This is the shape agent.blood appends after turn 1.
//   B. The gateway's legacy session/rename {title} WITH surfaceOp
//      "append" is REJECTED (unknown event type, not ignorable).
//      gateway.blood now appends session/title with a user source.
//
// Flow: run the Blood compat-fixture test into a fresh root, splice
// the candidate event in before turn/end (seq renumbered), recompress
// with the reader-required framing (header line in its own first
// zstd frame, body in a second frame), then open with the official
// reader and assert list/stat/read behavior.
//
// Env:
//   DSH_PKG_DIR   installed @deepseek-ai/dsh package dir
//                 (default: `npm root -g`/@deepseek-ai/dsh)
// Exit non-zero on any mismatch (phase B expects rejection).

import { spawnSync, execSync } from 'node:child_process'
import { existsSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..')
const SESSION_ID = 'compat-fixture-1'
const CWD = '/tmp/dsh-blood-compat-cwd'
const TITLE = 'Fix login bug'

function fail(message) {
  console.error(`FAIL: ${message}`)
  process.exit(1)
}
function projectKey(cwd) {
  const slug = cwd.replace(/\//g, '-').replace(/^-+/, '').replace(/-+$/, '').replace(/-{2,}/g, '-')
  return `--${slug}--`
}

const env = { ...process.env }
if (!env.BLOOD_CC && existsSync('/tmp/bloodtest/clang')) env.BLOOD_CC = '/tmp/bloodtest/clang'
if (!env.LD_LIBRARY_PATH && existsSync('/tmp/bloodtest/llvm/usr/lib/llvm-18/lib')) {
  env.LD_LIBRARY_PATH = '/tmp/bloodtest/llvm/usr/lib/llvm-18/lib'
}
const extraPath = ['/tmp/bloodtest/llvm/usr/lib/llvm-18/bin', join(process.env.HOME || '', '.blood/bin')]
env.PATH = [...extraPath.filter((p) => existsSync(p)), env.PATH || ''].join(':')

const fixtureRoot = mkdtempSync(join(tmpdir(), 'dsh-blood-title-fixture-'))
env.DSH_BLOOD_COMPAT_OUT = fixtureRoot
console.log(`running blood fixture test (DSH_BLOOD_COMPAT_OUT=${fixtureRoot}) ...`)
const testRun = spawnSync('blood', ['test', '.', '-k', 'compat fixture'], {
  cwd: repoRoot, env, stdio: 'inherit',
})
if (testRun.error) fail(`could not spawn blood: ${testRun.error.message}`)
if (testRun.status !== 0) fail(`blood test exited ${testRun.status}`)
const fixturePath = join(fixtureRoot, projectKey(CWD), SESSION_ID, 'session.v4.jsonl.zstd')
if (!existsSync(fixturePath)) fail(`fixture session not written at ${fixturePath}`)

const plain = execSync(`zstd -dc ${JSON.stringify(fixturePath)}`, { maxBuffer: 1 << 24 }).toString()
const baseLines = plain.trimEnd().split('\n')
const userSeq = baseLines.map((l) => JSON.parse(l)).find((e) => e.type === 'user/message')?.seq
if (userSeq === undefined) fail('fixture has no user/message event')

function buildCandidateRoot(event) {
  const root = mkdtempSync(join(tmpdir(), 'dsh-blood-title-candidate-'))
  const dir = join(root, projectKey(CWD), SESSION_ID)
  mkdirSync(dir, { recursive: true })
  const lines = [...baseLines]
  const last = JSON.parse(lines[lines.length - 1])
  last.seq += 1
  lines[lines.length - 1] = JSON.stringify(last)
  lines.splice(lines.length - 1, 0, JSON.stringify(event))
  const dest = join(dir, 'session.v4.jsonl.zstd')
  const headPath = join(root, 'head.jsonl')
  const bodyPath = join(root, 'body.jsonl')
  writeFileSync(headPath, lines[0] + '\n')
  writeFileSync(bodyPath, lines.slice(1).join('\n') + '\n')
  execSync(
    `zstd -q -f ${JSON.stringify(headPath)} -o ${JSON.stringify(join(root, 'head.zst'))} && ` +
    `zstd -q -f ${JSON.stringify(bodyPath)} -o ${JSON.stringify(join(root, 'body.zst'))} && ` +
    `cat ${JSON.stringify(join(root, 'head.zst'))} ${JSON.stringify(join(root, 'body.zst'))} > ${JSON.stringify(dest)}`,
  )
  return root
}

let pkgDir = process.env.DSH_PKG_DIR
if (!pkgDir) {
  let globalRoot = ''
  try { globalRoot = execSync('npm root -g', { encoding: 'utf8' }).trim() } catch { /* fall through */ }
  pkgDir = join(globalRoot, '@deepseek-ai', 'dsh')
}
const persistenceUrl = pathToFileURL(join(pkgDir, 'node_modules/@deepseek-ai/dsh-session-persistence-jsonl/lib/index.js')).href
const cordisUrl = pathToFileURL(join(pkgDir, 'node_modules/@deepseek-ai/cordis/lib/index.js')).href
let JsonlSessionPersistence, Context
try {
  ;({ JsonlSessionPersistence } = await import(persistenceUrl))
  ;({ Context } = await import(cordisUrl))
} catch (e) {
  fail(`could not import official reader from ${pkgDir}: ${e?.message ?? e}`)
}

async function readWithOfficial(root) {
  const persistence = new JsonlSessionPersistence(new Context(), { root, compression: 'zstd' })
  const list = await persistence.list()
  if (!Array.isArray(list) || list.length !== 1) fail(`list() expected 1 session, got ${JSON.stringify(list)?.slice(0, 400)}`)
  const stat = await persistence.stat(SESSION_ID)
  if ((stat?.formatStatus ?? stat?.format_status) !== 'current') fail(`stat().formatStatus expected "current", got ${JSON.stringify(stat)?.slice(0, 400)}`)
  const handle = await persistence.open(SESSION_ID, 'read')
  let result
  try {
    result = typeof handle.read === 'function' ? await handle.read() : handle
  } finally {
    if (typeof handle.close === 'function') await handle.close()
  }
  return result?.events ?? result?.history ?? result
}

// Phase A: official session/title shape (what agent.blood appends).
const titleEvent = {
  type: 'session/title',
  seq: 9,
  time: 1700000000011,
  data: {
    title: TITLE,
    messageSeqs: [userSeq],
    source: { kind: 'provider', provider: 'deepseek', model: 'deepseek-v4-flash' },
  },
}
const rootA = buildCandidateRoot(titleEvent)
const eventsA = await readWithOfficial(rootA)
const typesA = eventsA.map((e) => e.type)
const expectedA = ['turn/start', 'step/start', 'system/message', 'user/message', 'request/header', 'assistant/message', 'tool/call', 'tool/result', 'step/end', 'session/title', 'turn/end']
if (JSON.stringify(typesA) !== JSON.stringify(expectedA)) {
  fail(`phase A event types mismatch:\n  got      ${typesA.join(',')}\n  expected ${expectedA.join(',')}`)
}
eventsA.forEach((e, i) => {
  if (e.seq !== i) fail(`phase A event ${i} (${e.type}) seq=${e.seq}, expected ${i}`)
})
const titleStored = eventsA.find((e) => e.type === 'session/title')
if (titleStored?.data?.title !== TITLE) fail(`phase A title not preserved: ${JSON.stringify(titleStored)?.slice(0, 400)}`)
if (JSON.stringify(titleStored?.data?.messageSeqs) !== JSON.stringify([userSeq])) fail(`phase A messageSeqs mismatch: ${JSON.stringify(titleStored?.data)}`)
console.log(`phase A PASS: official reader accepts session/title (messageSeqs=[${userSeq}]), title preserved`)

// Phase B: legacy gateway rename shape must be rejected.
const renameEvent = { type: 'session/rename', seq: 9, time: 1700000000011, data: { title: TITLE }, surfaceOp: 'append' }
const rootB = buildCandidateRoot(renameEvent)
let rejected = false
try {
  await readWithOfficial(rootB)
} catch (e) {
  rejected = true
  console.log(`phase B: legacy session/rename rejected as expected: ${String(e?.message ?? e).slice(0, 220)}`)
}
if (!rejected) fail('phase B: official reader unexpectedly accepted legacy session/rename shape')
console.log('phase B PASS: legacy session/rename + surfaceOp rejected by official reader')

rmSync(fixtureRoot, { recursive: true, force: true })
rmSync(rootA, { recursive: true, force: true })
rmSync(rootB, { recursive: true, force: true })
console.log('PASS: session/title shape verified against the installed official DSH v4 reader')
