#!/usr/bin/env node
// Verify a Blood-written v4 zstd session against the installed official
// DSH session reader (JsonlSessionPersistence, session format v4).
//
// Flow: run the Blood compat-fixture test with DSH_BLOOD_COMPAT_OUT=<root>
// (it writes <root>/--tmp-dsh-blood-compat-cwd--/compat-fixture-1/
// session.v4.jsonl.zstd through the real session writer + agent payload
// builders), then open that root with the official reader and assert
// list/stat/read behavior and the exact event type order.
//
// Env:
//   COMPAT_ROOT   fixture root (default: fresh dir under /tmp)
//   DSH_PKG_DIR   installed @deepseek-ai/dsh package dir
//                 (default: `npm root -g`/@deepseek-ai/dsh)
// Exit non-zero on any mismatch.

import { spawnSync, execSync } from 'node:child_process'
import { existsSync, mkdtempSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..')
const SESSION_ID = 'compat-fixture-1'
const CWD = '/tmp/dsh-blood-compat-cwd'
const EXPECTED_TYPES = [
  'turn/start',
  'step/start',
  'system/message',
  'user/message',
  'request/header',
  'assistant/message',
  'tool/call',
  'tool/result',
  'step/end',
  'turn/end',
]

function fail(message) {
  console.error(`FAIL: ${message}`)
  process.exit(1)
}

// Minimal projectKey for this known ASCII cwd (mirrors the format rule:
// separators collapse to '-', wrapped in '--...--').
function projectKey(cwd) {
  const slug = cwd.replace(/\//g, '-').replace(/^-+/, '').replace(/-+$/, '').replace(/-{2,}/g, '-')
  return `--${slug}--`
}

const root = process.env.COMPAT_ROOT || mkdtempSync(join(tmpdir(), 'dsh-blood-compat-'))
const fixturePath = join(root, projectKey(CWD), SESSION_ID, 'session.v4.jsonl.zstd')

const env = { ...process.env, DSH_BLOOD_COMPAT_OUT: root }
if (!env.BLOOD_CC && existsSync('/tmp/bloodtest/clang')) env.BLOOD_CC = '/tmp/bloodtest/clang'
if (!env.LD_LIBRARY_PATH && existsSync('/tmp/bloodtest/llvm/usr/lib/llvm-18/lib')) {
  env.LD_LIBRARY_PATH = '/tmp/bloodtest/llvm/usr/lib/llvm-18/lib'
}
const extraPath = ['/tmp/bloodtest/llvm/usr/lib/llvm-18/bin', join(process.env.HOME || '', '.blood/bin')]
env.PATH = [...extraPath.filter((p) => existsSync(p)), env.PATH || ''].join(':')

console.log(`compat root: ${root}`)
console.log(`running blood fixture test (DSH_BLOOD_COMPAT_OUT=${root}) ...`)
const testRun = spawnSync('blood', ['test', '.', '-k', 'compat fixture'], {
  cwd: repoRoot, env, stdio: 'inherit',
})
if (testRun.error) fail(`could not spawn blood: ${testRun.error.message}`)
if (testRun.status !== 0) fail(`blood test exited ${testRun.status}`)
if (!existsSync(fixturePath)) fail(`fixture session not written at ${fixturePath}`)
console.log(`fixture: ${fixturePath} (${statSync(fixturePath).size} bytes)`)

// Resolve the installed official DSH package.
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
if (typeof JsonlSessionPersistence !== 'function' || typeof Context !== 'function') {
  fail(`official reader exports missing (JsonlSessionPersistence=${typeof JsonlSessionPersistence}, Context=${typeof Context})`)
}

const persistence = new JsonlSessionPersistence(new Context(), { root, compression: 'zstd' })

const list = await persistence.list()
if (!Array.isArray(list) || list.length !== 1) {
  fail(`list() expected exactly 1 session, got ${JSON.stringify(list)?.slice(0, 600)}`)
}
console.log(`list: 1 session (${SESSION_ID})`)

const stat = await persistence.stat(SESSION_ID)
const formatStatus = stat?.formatStatus ?? stat?.format_status
if (formatStatus !== 'current') {
  fail(`stat().formatStatus expected "current", got ${JSON.stringify(stat)?.slice(0, 600)}`)
}
console.log(`stat: formatStatus=current size=${stat.size ?? stat.byteLength ?? '?'}`)

const handle = await persistence.open(SESSION_ID, 'read')
let result
try {
  result = typeof handle.read === 'function' ? await handle.read() : handle
} finally {
  if (typeof handle.close === 'function') await handle.close()
}
const events = result?.events ?? result?.history ?? result
if (!Array.isArray(events)) fail(`read() returned no events array: ${JSON.stringify(result)?.slice(0, 600)}`)

const types = events.map((e) => e.type)
if (JSON.stringify(types) !== JSON.stringify(EXPECTED_TYPES)) {
  fail(`event types mismatch:\n  got      ${types.join(',')}\n  expected ${EXPECTED_TYPES.join(',')}`)
}
events.forEach((e, i) => {
  if (e.seq !== i) fail(`event ${i} (${e.type}) seq=${e.seq}, expected contiguous ${i}`)
})
console.log(`read: ${events.length} events in order, seq 0..${events.length - 1}`)

const byType = Object.fromEntries(events.map((e) => [e.type, e]))
const user = byType['user/message']?.data
if (user?.role !== 'user' || user?.source?.kind !== 'user' || user?.content?.[0]?.type !== 'text' || !user?.id) {
  fail(`user/message shape mismatch: ${JSON.stringify(user)?.slice(0, 400)}`)
}
const assistant = byType['assistant/message']
if (assistant?.sourceEventSeqs !== undefined) {
  fail(`assistant/message must not carry sourceEventSeqs (v4 embeds its stream)`)
}
const asstMsg = assistant?.data?.message
if (asstMsg?.role !== 'assistant' || asstMsg?.source?.kind !== 'model' || !asstMsg?.source?.provider || !asstMsg?.source?.model) {
  fail(`assistant/message source mismatch: ${JSON.stringify(asstMsg?.source)?.slice(0, 400)}`)
}
if (assistant?.data?.turn !== 1 || assistant?.data?.step !== 1) {
  fail(`assistant/message turn/step must be 1-based, got turn=${assistant?.data?.turn} step=${assistant?.data?.step}`)
}
if (!Array.isArray(assistant?.data?.stream) || assistant.data.stream.length === 0) {
  fail(`assistant/message stream missing/empty: ${JSON.stringify(assistant?.data?.stream)?.slice(0, 300)}`)
}
const headerTools = byType['request/header']?.data?.header?.tools
if (!Array.isArray(headerTools) || headerTools.length === 0 || !headerTools.some((t) => t.name === 'read')) {
  fail(`request/header does not announce tools: ${JSON.stringify(byType['request/header']?.data)?.slice(0, 400)}`)
}
const toolResult = byType['tool/result']
if (toolResult?.data?.message?.role !== 'tool' || toolResult?.data?.message?.source?.kind !== 'tool') {
  fail(`tool/result message shape mismatch: ${JSON.stringify(toolResult?.data?.message)?.slice(0, 400)}`)
}
if (!Array.isArray(toolResult?.sourceEventSeqs) || toolResult.sourceEventSeqs.length === 0) {
  fail(`tool/result must cite its tool/call in sourceEventSeqs: ${JSON.stringify(toolResult)?.slice(0, 400)}`)
}
console.log('shapes: user/assistant/tool messages, request/header tools, sourceEventSeqs all match v4')

console.log(`PASS: Blood v4 zstd session opened by official DSH reader (root=${root})`)
