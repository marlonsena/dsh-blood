#!/usr/bin/env node
// Verify the chosen reasoning replay-metadata record shape against the
// installed official DSH v4 reader (JsonlSessionPersistence).
//
// Chosen shape (probe outcome, 2026-12-27): flavor metadata rides on the
// v4 reasoning CONTENT block of assistant/message data:
//   anthropic: {"type":"reasoning","text":...,"signature":"..."}
//   responses: {"type":"reasoning","text":...,"id":"rs_...","encrypted_content":"..."}
// Stream records (reasoning-chunks) stay byte-identical: the reader's
// expandAssistantStream exact-keys them to type,time0,index,dt,texts
// (asserted below as evidence), while list/stat/read accept and preserve
// the content-block fields (asserted here via create/append/reopen/read).
//
// Env:
//   DSH_PKG_DIR   installed @deepseek-ai/dsh package dir
//                 (default: `npm root -g`/@deepseek-ai/dsh)
// Exit non-zero on any mismatch.

import { execSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

function fail(message) {
  console.error(`FAIL: ${message}`)
  process.exit(1)
}

let pkgDir = process.env.DSH_PKG_DIR
if (!pkgDir) {
  let globalRoot = ''
  try { globalRoot = execSync('npm root -g', { encoding: 'utf8' }).trim() } catch { /* fall through */ }
  pkgDir = join(globalRoot, '@deepseek-ai', 'dsh')
}
const url = (p) => pathToFileURL(join(pkgDir, 'node_modules', p)).href
let JsonlSessionPersistence, Context, SESSION_FORMAT_VERSION
try {
  ;({ JsonlSessionPersistence } = await import(url('@deepseek-ai/dsh-session-persistence-jsonl/lib/index.js')))
  ;({ Context } = await import(url('@deepseek-ai/cordis/lib/index.js')))
  ;({ SESSION_FORMAT_VERSION } = await import(url('@deepseek-ai/dsh-session/lib/index.js')))
} catch (e) {
  fail(`could not import official reader from ${pkgDir}: ${e?.message ?? e}`)
}
console.log(`reader: ${pkgDir} (session format v${SESSION_FORMAT_VERSION})`)

// Evidence for the rejected alternative: stream-record signature.
try {
  const { expandAssistantStream } = await import(url('@deepseek-ai/dsh-llm/lib/index.js'))
  try {
    expandAssistantStream([{ type: 'reasoning-chunks', time0: 0, index: 0, dt: [], texts: ['x'], signature: 'sig' }])
    console.log('evidence: expandAssistantStream ACCEPTED stream+signature (unexpected)')
  } catch (e) {
    console.log(`evidence: expandAssistantStream rejects stream+signature: ${e.message}`)
  }
} catch (e) {
  console.log(`evidence: expandAssistantStream unavailable (${e?.message ?? e})`)
}

const SIG = 'EqoBCkYICxgCIkDzaWduYXR1cmUtdGVzdA=='
const RID = 'rs_1a2b3c'
const ENC = 'gAAAAABtest-encrypted-content'

function oneTurnLog(content) {
  return [
    { type: 'turn/start', seq: 0, time: 1, data: { turn: 1 } },
    { type: 'user/message', seq: 1, time: 2, surfaceOp: 'append', data: { id: 'msg-user-1', role: 'user', content: [{ type: 'text', text: 'hello' }], source: { kind: 'user' } } },
    { type: 'step/start', seq: 2, time: 3, data: { turn: 1, step: 1 } },
    { type: 'assistant/message', seq: 3, time: 4, surfaceOp: 'append', data: { turn: 1, step: 1, message: { id: 'msg-asst-1', role: 'assistant', content, source: { kind: 'model', provider: 'anthropic', model: 'claude-x' } }, stream: [
      { type: 'reasoning-chunks', time0: 0, index: 0, dt: [0], texts: ['why not'] },
      { type: 'text-chunks', time0: 0, index: 1, dt: [0], texts: ['hi'] },
    ] } },
    { type: 'step/end', seq: 4, time: 5, data: { turn: 1, step: 1 } },
    { type: 'turn/end', seq: 5, time: 6, data: { turn: 1, reason: { kind: 'completed' } } },
  ]
}

const candidates = [
  ['baseline content (no metadata)', [{ type: 'reasoning', text: 'why not' }, { type: 'text', text: 'hi' }], {}],
  ['anthropic signature on content block', [{ type: 'reasoning', text: 'why not', signature: SIG }, { type: 'text', text: 'hi' }], { signature: SIG }],
  ['responses id+encrypted_content on content block', [{ type: 'reasoning', text: 'why not', id: RID, encrypted_content: ENC }, { type: 'text', text: 'hi' }], { id: RID, encrypted_content: ENC }],
]

for (const [name, content, expected] of candidates) {
  const root = mkdtempSync(join(tmpdir(), 'dsh-blood-reasoning-shape-'))
  const id = 'reasoning-shape-1'
  try {
    const writer = new JsonlSessionPersistence(new Context(), { root, compression: 'zstd' })
    const handle = await writer.create({ version: SESSION_FORMAT_VERSION, id, createdAt: 1000, isSeeded: false, cwd: '/tmp/reasoning-shape-cwd' })
    await handle.append(oneTurnLog(content))
    await handle.flush()
    await handle.close()

    // Reopen with a fresh instance, as another process would.
    const reader = new JsonlSessionPersistence(new Context(), { root, compression: 'zstd' })
    const list = await reader.list()
    if (!Array.isArray(list) || list.length !== 1) fail(`${name}: list() expected 1 session, got ${JSON.stringify(list)?.slice(0, 300)}`)
    const stat = await reader.stat(id)
    if ((stat?.formatStatus ?? stat?.format_status) !== 'current') fail(`${name}: stat formatStatus not current: ${JSON.stringify(stat)?.slice(0, 300)}`)
    const rh = await reader.open(id, 'read')
    let events
    try { events = typeof rh.read === 'function' ? (await rh.read())?.events : rh } finally { await rh.close?.() }
    const asst = events?.find((e) => e.type === 'assistant/message')
    if (!asst) fail(`${name}: no assistant/message event on read`)
    const block = asst.data.message.content[0]
    for (const [k, v] of Object.entries(expected)) {
      if (block?.[k] !== v) fail(`${name}: content block ${k} expected ${JSON.stringify(v)}, got ${JSON.stringify(block)}`)
    }
    const rec = asst.data.stream[0]
    if (Object.keys(rec).join(',') !== 'type,time0,index,dt,texts') fail(`${name}: stream record keys drifted: ${Object.keys(rec).join(',')}`)
    console.log(`OK: ${name} (stat=current, fields preserved, stream record plain)`)
  } catch (e) {
    if (String(e?.message ?? e).startsWith('FAIL')) throw e
    fail(`${name}: ${e?.message ?? e}`)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
}

console.log('PASS: reasoning signature/id/encrypted_content content-block shape round-trips through the official v4 reader')
