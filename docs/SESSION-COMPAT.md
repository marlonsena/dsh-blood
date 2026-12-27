# SESSION-COMPAT: DSH session format vs Blood port (spike)

Scope: validate the physical session format in checkout `/home/marlon/deepseek-harness` (read-only) against `docs/SPEC-motor.md` §4, real artifacts, and Blood's `std.compress.zstd`. No `src/` changes. Paths below are relative to that checkout unless absolute.

Physical layout (both citations agree):

```
<root>/<projectKey(cwd)>/<encodeSegment(sessionId)>/session.v2.jsonl[.zstd]
```

`session-persistence-jsonl/src/format.ts:283-308` (`generationLogPath`, `logPath`); suffix `.zstd` only for zstd, plain otherwise (`logSuffix`/`compressionSuffix`, format.ts:37-43). Generation basename rules (`session-format/src/filename.ts:5,14-32`): v0 is `session.jsonl`, vN≥1 is `session.vN.jsonl`; with zstd the file is `session.v2.jsonl.zstd` (not `.zst`). `SESSION_FORMAT_VERSION = 2` (`packages/core/session/src/types.ts:86`); header version must equal filename version on read (`session-persistence-jsonl/src/index.ts:790-795`).

## 1. Header key set and event envelope

### 1.1 Header line (line 1, one JSON object)

Exact key set, enforced by `isHeaderLine` (format.ts:91-93,162-189). Unknown keys are refused; retired `sandboxMode`/`approvalPolicy` are refused explicitly (`assertNoRetiredHeaderFields`, format.ts:100-105).

Required (always present, writer emits all six, format.ts:125-136):

| Key | Type / rule |
|---|---|
| `type` | literal `'session'` |
| `version` | number, `2` (current writers); filename version must match |
| `id` | session id string (non-empty; path identity check below) |
| `createdAt` | non-negative safe integer, epoch ms, not `-0` |
| `isSeeded` | boolean |
| `delegationDepth` | non-negative safe integer, not `-0`; in-memory absent means 0 but the writer always writes it (`?? 0`) |

Optional (omitted when absent, never `null`): `cwd` (string, must be absolute when present), `parentSession` (string), `origin` (only the literal `'subagent'`), `agentPreset` (string). Validation details: format.ts:168-187. `delegationDepth` happens to be required *in the physical line* even though `SessionHeader.delegationDepth` is optional in memory (types.ts:115-120).

Lineage rule: `isSeeded: true` requires exactly the `session/end-seed` marker rule and vice versa. The last `session/end-seed` event with `data.inherited === true` defines the cut (its `seq`); a seeded header without one, or an unseeded header with one, is corrupt (format.ts:358-371). A fresh Blood session is unseeded and must never emit that marker.

Path identity: the stored path must equal the path derived from header `id`+`cwd`+version+compression, or the same physical file (case-alias tolerance). Mismatch is corrupt (index.ts:1186-1213). So `projectKey`/`encodeSegment` (format.ts:202-272) must be byte-exact, including `~XXXX` escapes per UTF-16 code unit and the 251-char slug cap.

### 1.2 Event lines (one JSON object per line, after the header)

Envelope (`SessionEvent`, types.ts:447-476): `type`, `seq`, `time`, `data` always; `ignorable` and surface fields conditionally.

| Field | Rule |
|---|---|
| `type` | event type string from the known v2 vocabulary (53 types, `packages/core/session/src/known-event-types.ts`; core set in SPEC-motor §2.1). Unknown type without `ignorable: true` makes the reader refuse the whole log. |
| `seq` | non-negative safe integer, contiguous from 0 across the whole log; the scanner rejects any gap in the committed region (`SessionLogScanner.consumeEventLine`, format.ts:498-529) |
| `time` | epoch ms (number) |
| `data` | type-specific payload (JSON-serializable; `Session.append` validates `isJsonValue`) |
| `ignorable` | optional, only value ever written is `true`; marks an event a reader may skip if it does not know `type`. Absent = required-on-read. |
| `surfaceOp` | required on surface events (`user/message`, `assistant/message`, `tool/result` in v2; types.ts:387-390): `'append'` or `{op:'replace', start, end}`. Forbidden on log-only events (compiler-enforced at official append sites). |
| `sourceEventSeqs` | surface events only, except v2 `assistant/message` which must NOT carry it (it embeds its stream). Storage form may compress runs of ≥3 consecutive seqs into `[start,end]` pairs (`encodeSeqRanges`, `packages/core/session/src/seq-ranges.ts:18-29`); readers must accept both verbatim and paired forms (`decodeSeqRanges`, format.ts:339-349). A Blood *writer* may always emit verbatim numbers. |

Per-type notes that affect byte compatibility (SPEC-motor §2.1, types.ts:260-376): `assistant/message` data is `{turn, step, message, stream, usage?, interrupted?}` with `stream` the compact `AssistantStreamRecord[]`; `tool/call` carries raw `arguments` JSON string; `tool/result` cites its `tool/call` seq in `sourceEventSeqs` and may carry `error?{name,code}` and JSON `meta`.

JSON serialization is `JSON.stringify` per record, lines joined with `\n`, writer adds trailing `\n` per batch (format.ts:316-318; index.ts:962-976).

### 1.3 Real artifacts observed (keys and type names only)

`~/.dsh/sessions/<project>/<session>/` on this machine: 1122 `session.v4.jsonl.zstd`, 128 `session.jsonl.zstd` (v0), 39 `session.v2.jsonl.zstd`, 1159 `session.lock`. No plain `.jsonl` artifacts (normalized readOnly root would be compressed anyway).

- v2 sample headers: keys ⊆ {`type,version,id,createdAt,cwd,parentSession,isSeeded,origin,delegationDepth,agentPreset`}; `version: 2` always. Largest v2 file (5,034,455 bytes, 7,285 lines) shows envelope keys exactly: log-only `{type,seq,time,data}`, `user/message`/`assistant/message` `{…,surfaceOp}`, `tool/result` `{…,sourceEventSeqs,surfaceOp}`. Matches §1.1/1.2 exactly.
- v4 is what the *installed* DSH on this machine writes (`SESSION_FORMAT_VERSION = 4` in `/home/marlon/.nvm/versions/node/v26.15.1/lib/node_modules/@deepseek-ai/dsh/node_modules/@deepseek-ai/dsh-session/src/types.ts:92`). Its header required/optional key lists are byte-identical to the checkout (installed `dsh-session-persistence-jsonl/src/format.ts:97-98`), but v4 adds surface types `system/message` and `developer/message` (installed types.ts:439-444). See risks.

## 2. Compression reality

### 2.1 Framing: concatenated, checksummed, one frame per batch, header alone

Default encoding is `zstd` (`DEFAULT_COMPRESSION`, index.ts:64,80-83,180); `compression: 'none'` is the only alternative (`JsonlCompression = 'zstd' | 'none'`, format.ts:30).

Writer (index.ts:956-977):

- Materialization: header line (`JSON + '\n'`) is compressed as its **own frame**; the first event batch is a second frame. With zero events, the file is exactly one header frame.
- Every later durable append batch is **one frame** (`encodeEventBatch`).
- Plain mode: identical bytes uncompressed, suffix `.jsonl` instead of `.jsonl.zstd`.

Each frame is produced by Node `node:zlib` `zstdCompress` with `ZSTD_c_checksumFlag = 1` (zstd.ts:8-20,111-113): standard RFC 8878 frame, magic `0xFD2FB528`, 4-byte xxHash64 content checksum appended (low 32 bits), no dictionary. Frames are simply concatenated in file order; there is no container header, index, or footer.

Reader (index.ts:645-729, zstd.ts:48-156):

- `scanZstdFrames` walks frame structure without decompressing: rejects bad magic and reserved header/block bits, records complete frame ranges, and returns `tornStart` if EOF interrupts the final frame (zstd.ts:52-104).
- First frame plaintext must be **exactly one header line** (single trailing `\n`, nothing else): `assertZstdHeaderFrame` (index.ts:72-77, called at 666-671). A header sharing a frame with events, or a frame with two lines, is corrupt on decode.
- Remaining frames decode in order into the line scanner. A complete frame containing a torn (newline-less) JSONL record is corrupt (index.ts:685-688) — torn tolerance applies only to the *final incomplete frame*, whose complete records are recovered and later rewritten by the write path (`tornTruncateTo`/`recoveredTail`, index.ts:699-721). Plain mode: an unterminated final line is a torn tail and is ignored (format.ts:484-496).

Real artifacts confirm this: small v2/v4/v0 samples each start with a tiny first frame (148-208 bytes compressed) followed by event frames, every frame checksummed (`has_checksum` bit set, dictionary flag 0), zero torn tail bytes; the largest sampled v4 file has 40 frames in 126,411 bytes.

So the physical contract is: **concatenated independent zstd frames, header frame separate, one frame per append batch, checksum on every frame**. A single streaming zstd frame for the whole file (checksum only at EOF) also decodes, but breaks the header-frame assertion and the append/torn-frame recovery model; do not do that.

### 2.2 Plain artifact in a zstd root is rejected (before body decode)

Yes, hard rejection, by filename suffix, in three independent paths:

1. Per-session resolution: `resolveGenerationInDirectory` collects generations matching the *configured* suffix and separately detects the opposite suffix; any opposite generation throws `encodingMismatch` (index.ts:1132-1144).
2. Root-wide listing: `checkRootEncoding` scans every project/session directory and throws on the first opposite-encoding generation (index.ts:1278-1291), invoked from `listArtifacts` via `ensureRootEncoding` (index.ts:731-734). One plain file anywhere poisons listing of the whole root.
3. Create path: `acquireWriteLease` calls `rejectOppositeArtifact` before the lock's `mkdir` publishes the session directory (index.ts:638-643,1308-1329).

Error text (index.ts:1335-1341): `session artifact "<path>" uses .jsonl, but this backend is configured for compression "zstd"; use a separate root or select the matching compression mode` (mirror image for the reverse). This is a *filename* check (`parseGenerationLogFilename`, format.ts:65-72): the bytes are never read. Symmetrically, a zstd-configured backend never looks at `.jsonl.zstd` files when configured `none`, and vice versa.

Consequence: Blood writing plain `session.v2.jsonl` into the default root makes official DSH error on that session (open/list), even though the JSONL content is perfect. Interop requires either real zstd frames in the default root, or a dedicated root whose official profile sets `compression: none`.

## 3. Decision matrix (phase 1)

| | (a) Dedicated root, `compression: none` | (b) Emit real zstd frames | (c) Defer compat, new format |
|---|---|---|---|
| Official DSH reads Blood session | Yes, only with a profile pointing at that root **and** `compression: none` | Yes, with the default profile/root | No |
| Blood writer work | JSONL lines only; no compressor | Frame-boundary discipline + zstd encoder calls (API exists, §4) | Own format, free design |
| Same-root coexistence with official sessions | No: separate root by construction; root-wide check (index.ts:1284) forbids mixing | Yes: identical layout, suffix, framing | No |
| Operator friction | Needs a second profile/root forever; easy to point the wrong profile at it and get the §2.2 error | Zero: default root works | Total: no official resume/readback |
| Acceptance test (SPEC-motor §4.5/Phase 1) | Passes only under the `none` profile | Passes under default profile | Fails the stated phase-1 goal |
| Main risk | Profile/config drift; sessions invisible in the main UI | Encoder interop unproven until compiled and opened officially (§5) | Migration debt if compat is wanted later; header/envelope work thrown away |
| Reversibility | Easy to migrate files later (decompress/recompress is lossless per frame) | None needed if it works; fallback is (a) | Expensive: a converter must be written anyway |

Recommendation: **(b) is the phase-1 target; (a) is the fallback and the bring-up harness.** Blood's encoder already produces checksummed frames with `push`/`flush`/`finish`/`reset` (§4), so (b) is a thin writer discipline (header frame alone, one frame per batch), not new compression code. Prove it with one compiled sample (header+2 events, 2-3 frames) decoded by `zstd -t` and opened by official DSH. If that proof fails or slips, ship the acceptance test under (a) with a dedicated root and keep (b) as the immediate follow-up. (c) only if the phase-1 goal is explicitly renegotiated; it contradicts SPEC-motor §4.5.

## 4. Streaming API sketch for option (b) (pseudo-Blood, ~10 lines)

Real API (from `/tmp/bloodtest/blood-repo/std/compress/zstd/encode.blood` and `zstd.blood`): `EncodeOptions` defaults `checksum: true`, `window_log: 17`, `content_size: .None` (zstd.blood:47-54); `Encoder.new()` / `Encoder.with_options(opts)`; `enc.push(chunk, mut out)` emits full blocks eagerly (encode.blood:478-500); `enc.flush(mut out)` closes the current block as non-last (503-513); `enc.finish(mut out)` / `finish_reuse` writes last block + 4-byte checksum (520-539); `enc.reset()` starts a fresh frame reusing buffers (548-565). One-shot `compress(input)`/`compress_into(input, mut out)` also exist (250-273).

```blood
// one encoder per artifact; reset() starts each new frame
let enc = zstd.Encoder.with_options(zstd.EncodeOptions { checksum: true })
let out: Vec<u8> = []

enc.push(header_line.bytes + "\n", mut out)   // frame 1: header ONLY
enc.finish(mut out)?                           // last block + xxh64 checksum
file.append(out); file.sync()                  // fsync, like index.ts:1010-1011

for batch in durable_batches {                 // one frame per append batch
    out.truncate(0)
    enc.reset()                                // fresh frame, same buffers
    enc.push(event_lines(batch).bytes + "\n", mut out)
    enc.finish(mut out)?
    file.append(out); file.sync()
}
```

Rules this encodes: never `flush` across a batch boundary instead of `finish` (flush leaves the frame open; the header-frame assertion needs a *complete* first frame); keep `content_size: .None` unless the batch length is known up front (a wrong declared size makes the frame read as corrupt); do not use a dictionary (reader expects Dictionary_ID 0 frames only in practice); `push` in chunks is fine inside one batch.

## 5. Open risks

1. **Version skew v2 (checkout) vs v4 (installed/live).** This checkout is v2 and refuses any other header version with "upgrade the harness" before body decode (format.ts:380-387). The DSH installed on this machine is v4 and wrote 1122 of the 1289 sampled artifacts; it presumably migrates v2 via the adjacent chain, but that is unverified in this spike. Header key sets are identical between v2 and v4; v4 adds `system/message`/`developer/message` surface types. Decide which build is the acceptance oracle before writing the Blood writer; writing v2 into a v4 root worked historically (39 v2 artifacts sit in the live root), which suggests migration-on-read, but the reverse (v2 reader, v4 file) hard-refuses.
2. **Blood encoder interop unproven by execution.** No Blood compiler binary was available in this spike, so no Blood-produced frame was decoded by `zstd` CLI or Node. The API and its test suite (`zstd_tests.blood`: streaming encode, `finish_reuse`, checksummed multi-block frames, cross-frame reuse cases) are strong evidence, but the first compiled sample is still a gate. Watch: window descriptor presence (streaming encoder is non-compact, no `Frame_Content_Size` by default — the DSH structural scanner accepts both, zstd.ts:67-77), and Node's private/public zstd decoder both validating the checksum.
3. **Torn-tail ownership.** A crash mid-append leaves a torn final frame. The official reader recovers complete records from it and truncates/rewrites on write-open (index.ts:699-721). A Blood reader must implement the same frame scan + truncation, or refuse-and-repair explicitly; silently appending after torn bytes corrupts seq contiguity. The official writer also rolls back partial appends to the prior file size and retries (index.ts:1007-1034) — Blood needs an equivalent or a defined dup-seq policy.
4. **Frame-boundary discipline is load-bearing.** Header sharing a frame with events = corrupt (index.ts:73-76). A batch frame ending mid-line (no trailing `\n`) = corrupt, not torn (index.ts:686-688). Only the final *incomplete* frame gets torn tolerance.
5. **fsync semantics.** Official writer syncs file per batch and the directory on creation (index.ts:979-990,1011). Skipping dir-sync loses the directory entry on power loss even with file-sync; skipping file-sync risks acknowledged-but-lost events.
6. **Lease collision.** One writer per session dir via `session.lock` flock (SPEC-motor §4.4). If Blood and official DSH both open the same session for writing, the second gets already-owned. Reading is lock-free. Blood must take (or at least respect) the same lock if concurrent-open is in scope.
7. **Path encoding byte-exactness.** `encodeSegment`/`projectKey` operate on UTF-16 code units with `~XXXX` escapes (format.ts:202-248). Blood strings are Unicode scalar sequences; ids/cwds containing lone surrogates or astral characters may encode differently and fail the path-identity check (index.ts:1197-1211). Test with a non-BMP cwd early.
8. **seq-range provenance.** Writer may emit verbatim `sourceEventSeqs` (simpler, slightly larger). Any Blood *reader* must decode `[start,end]` pairs and enforce strictly-increasing (seq-ranges.ts:37-67). A malformed range makes the official reader throw `TypeError` for the whole record (format.ts:339-349).
9. **Unknown types are fatal by default.** Anything outside the 53-type v2 vocabulary needs `ignorable: true`; forgetting it bricks the session for official readers (types.ts:455-465). Phase-1 minimal set (SPEC-motor §2.1 starred types + `llm/retry`, `llm/retry-started`) is safe.
10. **Seeded lineage.** Fork/resume support (later phase) must reproduce the `session/end-seed` cut rule exactly (format.ts:358-371); an off-by-one silently reclassifies live events as inherited seed.
11. **Root poisoning is all-or-nothing.** One opposite-suffix file anywhere in the root breaks `listArtifacts` for every session (index.ts:1284-1291). Tooling that exports/copies sessions between roots must convert encoding, not just copy files (frame bytes differ; payload identical).

## Spike result, 2026-12-26 (post-decision validation)

Option (b) validated end to end in /tmp/bloodtest/zstd-spike (not shipped
code): a Blood program using std.compress.zstd (checksum:true,
content_size:.None, push/finish_reuse/reset per batch) emitted 3 frames
(header own frame, then one frame per batch). System zstd verified the
frames (`zstd -t`, checksums, byte-identical decompression).

Acceptance beyond zstd itself: the installed official DSH reader
(0.3.0-rc.4, session format v4) opened a Blood-written v4 artifact in a
temp root — list() found the session, stat() reported formatStatus
"current" with exact size, and open().read() returned all 6 events in
order. Remaining Phase 3 work is event *shapes* per format version
(v4: 1-based turn/step, populated UserMessage, model source on
assistant messages, request/header announcing tools), not framing.

Open oracle decision stands: checkout audited is session format v2,
installed build writes v4. Phase 3 targets v4 (installed) unless the
maintainer picks v2.
