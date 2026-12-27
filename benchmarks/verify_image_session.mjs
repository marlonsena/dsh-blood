#!/usr/bin/env node
// Verify the v1 image session shape against the installed official DSH
// session reader (same pattern as verify-session-compat.mjs, which stays
// unchanged): run the Blood image-fixture test with
// DSH_BLOOD_IMAGE_COMPAT_OUT=<root>, then open the root with the official
// reader and assert the user/message image block, the sidecar file and
// its 0600 mode.
//
// Shape chosen from probe evidence (see verify run output in PR notes):
// upstream durable ref {type:"image", attachment:{attachmentId:
// "sha256:<hex>", mediaType, bytes, width, height}} — accepted by the
// installed reader and valid under the strict payload shape (exact keys,
// positive dims, allowlisted media type).
//
// Env:
//   IMAGE_COMPAT_ROOT  fixture root (default: fresh dir under /tmp)
//   DSH_PKG_DIR        installed @deepseek-ai/dsh package dir
// Exit non-zero on any mismatch.

import { spawnSync, execSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..')
const SESSION_ID = 'image-fixture-1'
const CWD = '/tmp/dsh-blood-compat-cwd'

function fail(message) {
  console.error(`FAIL: ${message}`)
  process.exit(1)
}

function projectKey(cwd) {
  const slug = cwd.replace(/\//g, '-').replace(/^-+/, '').replace(/-+$/, '').replace(/-{2,}/g, '-')
  return `--${slug}--`
}

const root = process.env.IMAGE_COMPAT_ROOT || mkdtempSync(join(tmpdir(), 'dsh-blood-image-compat-'))
const sessionDir = join(root, projectKey(CWD), SESSION_ID)
const fixturePath = join(sessionDir, 'session.v4.jsonl.zstd')

const env = { ...process.env, DSH_BLOOD_IMAGE_COMPAT_OUT: root }
if (!env.BLOOD_CC && existsSync('/tmp/bloodtest/clang')) env.BLOOD_CC = '/tmp/bloodtest/clang'
if (!env.LD_LIBRARY_PATH && existsSync('/tmp/bloodtest/llvm/usr/lib/llvm-18/lib')) {
  env.LD_LIBRARY_PATH = '/tmp/bloodtest/llvm/usr/lib/llvm-18/lib'
}
const extraPath = ['/tmp/bloodtest/llvm/usr/lib/llvm-18/bin', join(process.env.HOME || '', '.blood/bin')]
env.PATH = [...extraPath.filter((p) => existsSync(p)), env.PATH || ''].join(':')

console.log(`image compat root: ${root}`)
console.log(`running blood fixture test (DSH_BLOOD_IMAGE_COMPAT_OUT=${root}) ...`)
const testRun = spawnSync('blood', ['test', '.', '-k', 'image fixture'], {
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
const stat = await persistence.stat(SESSION_ID)
const formatStatus = stat?.formatStatus ?? stat?.format_status
if (formatStatus !== 'current') {
  fail(`stat().formatStatus expected "current", got ${JSON.stringify(stat)?.slice(0, 600)}`)
}
const handle = await persistence.open(SESSION_ID, 'read')
let result
try {
  result = typeof handle.read === 'function' ? await handle.read() : handle
} finally {
  if (typeof handle.close === 'function') await handle.close()
}
const events = result?.events ?? result?.history ?? result
if (!Array.isArray(events)) fail(`read() returned no events array: ${JSON.stringify(result)?.slice(0, 600)}`)
const user = events.find((e) => e.type === 'user/message')?.data
const content = user?.content
if (!Array.isArray(content)) fail(`user/message content missing: ${JSON.stringify(user)?.slice(0, 400)}`)
const textBlock = content.find((b) => b.type === 'text')
const imageBlock = content.find((b) => b.type === 'image')
if (!textBlock || !textBlock.text.includes('[image: attachments/')) {
  fail(`user text placeholder missing: ${JSON.stringify(content)?.slice(0, 400)}`)
}
const att = imageBlock?.attachment
if (!att || !/^sha256:[0-9a-f]{64}$/.test(att.attachmentId ?? '') || att.mediaType !== 'image/png'
  || att.bytes !== 29 || att.width !== 1 || att.height !== 1) {
  fail(`user image block shape mismatch: ${JSON.stringify(imageBlock)?.slice(0, 400)}`)
}
console.log(`image block: attachmentId=${att.attachmentId.slice(0, 19)}... mediaType=${att.mediaType} bytes=${att.bytes} ${att.width}x${att.height}`)

// Sidecar: <session_dir>/attachments/<hash>.png, 0600, exact bytes.
const hash = att.attachmentId.slice('sha256:'.length)
const sidecar = join(sessionDir, 'attachments', `${hash}.png`)
if (!existsSync(sidecar)) fail(`sidecar missing at ${sidecar}`)
const mode = statSync(sidecar).mode & 0o777
if (mode !== 0o600) fail(`sidecar mode expected 0o600, got 0o${mode.toString(8)}`)
const bytes = readFileSync(sidecar)
if (bytes.length !== att.bytes) fail(`sidecar length ${bytes.length} != attachment bytes ${att.bytes}`)
console.log(`sidecar: attachments/${hash.slice(0, 12)}....png mode=0o600 bytes=${bytes.length}`)

console.log(`PASS: Blood image v4 zstd session opened by official DSH reader (root=${root})`)
