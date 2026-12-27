# Legal notes: porting DeepSeek Harness agent motor to Blood

Status date: 2026-12-26
Audited checkout: `/home/marlon/deepseek-harness` @ `6d4d98f055ea542b5f6825b6c7ae6a83a91cae53`
Blood checkout checked: `/tmp/bloodtest/blood-repo`

> This is an engineering-compliance summary, not legal advice. It records
> license texts found in the audited checkouts and the obligations that
> follow from them. Get counsel before a commercial public release if the
> stakes justify it.

## Verdict

**GO, with conditions.**

Porting the DeepSeek Harness (DSH) agent motor to Blood, including code
translated/ported from DSH sources, is permitted under MIT. Nothing in the
audited licenses blocks a private Blood rewrite, and nothing blocks a
later public release provided the notice, attribution, and naming rules
below are followed. Blood itself is also MIT, so the toolchain introduces
no copyleft conflict.

The conditions are about *notices and names*, not about permission:

1. Preserve the DSH MIT copyright and permission notice in every copy or
   substantial portion derived from DSH, starting now (private phase) so
   the public release does not need a retrofit.
2. Preserve the vendored Cordis-family MIT notices *only for code actually
   copied or translated* from `vendor/`; ideas and contracts reimplemented
   from scratch do not trigger that notice, but provenance must be logged.
3. "dsh-blood" as a private repo name is fine. As a *public product name*
   it needs a disclaimer and must not imply DeepSeek endorsement. MIT
   grants no trademark rights.
4. MIT contains no patent clause. There is no express patent license and
   no patent-retaliation term, from DSH, the vendored packages, or Blood.

## Licenses found

| Codebase | License | Copyright line | Source checked |
|---|---|---|---|
| DeepSeek Harness (root) | MIT | `Copyright (c) 2026 DeepSeek` | `deepseek-harness/LICENSE` |
| Blood | MIT | `Copyright (c) 2026 Anomaly` | `blood-repo/LICENSE` |
| Vendored Cordis family (9 packages) | MIT each | `Copyright (c) 2021-present Shigma` | `vendor/*/LICENSE` and `"license": "MIT"` in every `vendor/*/package.json` |

Vendored packages (all MIT, versions as in the vendored `package.json`
files, upstream commits in `vendor/README.md`):

| Directory | Vendored name | Upstream name |
|---|---|---|
| `cordis/` | `@deepseek-ai/cordis` | `cordis` (cordiverse/cordis) |
| `cosmokit/` | `@deepseek-ai/cosmokit` | `cosmokit` (deepseek-harness/cosmokit) |
| `schemastery/` | `@deepseek-ai/schemastery` | `schemastery` |
| `loader/` | `@deepseek-ai/cordis-plugin-loader` | `@cordisjs/plugin-loader` |
| `include/` | `@deepseek-ai/cordis-plugin-include` | `@cordisjs/plugin-include` |
| `group/` | `@deepseek-ai/cordis-plugin-group` | `@cordisjs/plugin-group` |
| `timer/` | `@deepseek-ai/cordis-plugin-timer` | `@cordisjs/plugin-timer` |
| `hmr/` | `@deepseek-ai/cordis-plugin-hmr` | `@cordisjs/plugin-hmr` |
| `logger-console/` | `@deepseek-ai/cordis-plugin-logger-console` | `@cordisjs/plugin-logger-console` |

Upstream MIT `LICENSE` files are preserved per directory in DSH
(`vendor/README.md`: "Upstream MIT LICENSE files are preserved in each
package directory"). Each vendored `package.json` also declares MIT.

Runtime dependencies listed in DSH `THIRD_PARTY_NOTICES.md` (Apache-2.0,
BSD, ISC, MIT, and the Anthropic Claude Code platform payloads under
custom terms) are obligations of *DSH's distribution*, not of this port.
They matter here only if code from those packages is itself copied into
dsh-blood. Do not copy DSH's `THIRD_PARTY_NOTICES.md` wholesale: it lists
packages this port will not ship (React, `sharp`, Claude Code payloads,
OpenTelemetry, etc.). Write a notices file for what dsh-blood actually
ships. One exception already visible: DSH's first-party native package
`@deepseek-ai/node-addon-landlock-run` is BSD 3-Clause (`THIRD_PARTY_NOTICES.md`
final section). If any of that code is ever ported, its BSD notice comes
along; plan on not porting it in phase 1.

## What MIT requires (all three licenses have the same operative text)

The MIT condition, verbatim in substance:

> The above copyright notice and this permission notice shall be included
> in all copies or substantial portions of the Software.

Consequences for this port:

- A Blood *translation* of a DSH source file is a modified copy of that
  work. "Substantial portions" plainly covers the agent motor being
  ported. The DSH notice must travel with the port.
- A *clean rewrite from behavior* (reading DSH tests/specs and writing
  original Blood code to the same contracts) copies ideas, interfaces,
  and facts, which copyright does not protect. It does not by itself
  trigger the MIT notice condition. In practice the line is fuzzy next
  to a port, so log provenance per file (see checklist) and keep the
  attribution anyway. Attribution is cheap; relitigating "was this a
  translation or a rewrite" is not.
- Tests used as spec: test *expectations* (inputs, outputs, event
  sequences) are facts to implement. Test *code* copied verbatim into
  Blood tests is a substantial-portion copy. Rewrite tests in Blood
  idiom; do not paste-and-translate test files wholesale without the
  DSH notice attached.
- MIT permits use, copy, modify, merge, publish, distribute, sublicense,
  and sell, without restriction beyond the notice condition. No share-
  alike, no copyleft, no requirement to open-source the port. The port
  may be released under any terms, including proprietary, provided the
  preserved notices remain.
- MIT disclaims all warranties ("AS IS"). Upstream owes nothing if the
  ported motor misbehaves. There is no support obligation to inherit.

## (a) Obligations during private development

Private repo, no external distribution: MIT's notice condition is
triggered by distribution ("copies ... furnished to other persons").
Internal development inside this team does not breach anything even
before notices are filed. Still, do these now, while provenance is
fresh; retrofitting after months of porting is where notices get lost:

1. Root `LICENSE` in dsh-blood: MIT (own copyright line) for the port's
   new code. See checklist for its exact role next to the DSH notice.
2. `NOTICE` (or `THIRD_PARTY_NOTICES.md`) at repo root, listing DSH as
   the origin of ported code. Draft text below.
3. The verbatim DSH MIT text in `LICENSES/DeepSeek-Harness-MIT.txt`.
4. Per-file provenance log: for every Blood file, record origin as one
   of: `ported from <dsh path>@6d4d98f`, `translated from vendor/<pkg>`,
   `written from spec/test behavior`, or `original`. This log is what
   later decides whose notices a file needs.
5. If any `vendor/` source (Cordis, cosmokit, schemastery, plugins) is
   translated into Blood: keep that package's MIT text verbatim under
   `LICENSES/` (e.g. `LICENSES/Cordis-MIT.txt`, copyright Shigma) and
   note it in `NOTICE`. Concepts alone (waterfall events, fiber
   lifecycle, service injection shape) reimplemented without copying
   expression do not legally require the Shigma notice; credit is
   still recommended in `NOTICE` as a factual provenance statement.
6. If Blood compiler/runtime/stdlib binaries or sources are ever
   vendored into this repo: preserve `Copyright (c) 2026 Anomaly` MIT
   text under `LICENSES/Blood-MIT.txt`. Merely *using* an installed
   toolchain to build code does not trigger this. If the toolchain is
   only a build tool, say so in `NOTICE`; do not redistribute binaries
   silently.

## (b) Obligations before any public release

1. **Ship the notices.** Root `LICENSE` (own MIT), `NOTICE`, and
   `LICENSES/` containing verbatim:
   - `LICENSES/DeepSeek-Harness-MIT.txt`: DSH root LICENSE, unedited
     (`Copyright (c) 2026 DeepSeek`).
   - `LICENSES/Cordis-MIT.txt` and siblings: only for vendored packages
     whose code was actually copied/translated. One Shigma MIT text
     covers all nine vendored packages (identical text and copyright
     line in each directory checked); list the package names it covers
     in `NOTICE`.
   - `LICENSES/Blood-MIT.txt`: only if Blood code/binaries are shipped.
2. **NOTICE content** (draft; adapt brackets):
   - Statement that dsh-blood is a Blood implementation of an agent
     motor ported from DeepSeek Harness, with names of the upstream
     projects and their copyright holders (DeepSeek; Shigma for any
     Cordis-derived code actually carried over; Anomaly for Blood if
     shipped).
   - The non-endorsement sentence under "Naming" below.
   - Reference to MIT texts in `LICENSES/`.
   - Do *not* claim the port is DeepSeek software, and do not reuse
     DSH's `THIRD_PARTY_NOTICES.md` (it covers DSH's npm/Python closure,
     which this port does not ship).
3. **Naming / trademark.** MIT licenses copyright only. It grants no
   rights in "DeepSeek", "DeepSeek Harness", "DSH", logos, or the
   `@deepseek-ai` scope. Practical rules:
   - Private repo name `dsh-blood`: fine as an internal codename.
   - Public release: use a descriptive, non-confusing presentation.
     Acceptable pattern: "<Name> is an independent Blood implementation
     of an agent motor ported from DeepSeek Harness. Not affiliated
     with or endorsed by DeepSeek." in README, package metadata, and
     any landing page. This is nominative use (naming the thing ported),
     which is the defensible kind; branding that suggests an official
     DeepSeek product is not.
   - Do not use DeepSeek logos, do not publish under `@deepseek-ai` or
     any DeepSeek-controlled scope, do not name the binary/package so
     it passes as `dsh`, and do not use "DeepSeek Harness" as the
     product name itself (as opposed to describing provenance).
   - Recommendation: before going public, pick a distinct product name
     (e.g. a Blood-native name) and keep "dsh-blood" only as the repo
     slug if desired. Cheaper than discovering a confusion problem
     after release. Also avoid presenting the port as "Cordis for
     Blood" as a brand unless Cordis-derived code is actually carried
     over and credited.
4. **Patent.** All audited licenses are MIT: no express patent grant,
   no patent-retaliation clause, no defensive-termination term.
   Copyright permission exists; patent exposure is whatever background
   patent law says, unaddressed by these texts. This matches the
   risk posture of forking any MIT project and needs no action, but it
   should not be described as "patent licensed" in release materials.
   (For contrast, Apache-2.0 dependencies in DSH's closure carry an
   express patent grant; this port ships none of them unless code is
   copied, at which point Apache-2.0 notice/NOTICE duties would apply
   to that code.)
5. **Dependencies of the port itself.** Generate dsh-blood's own
   third-party notices from what it actually ships (Blood stdlib
   modules used, any Blood packages, subprocess tools like `curl` or
   `zstd` if bundled rather than invoked). Invoking an external system
   tool as a subprocess is generally not distribution of that tool;
   bundling its binary is. Keep the distinction explicit in `NOTICE`.
6. **Clean-room claims.** If any part is claimed as a rewrite-from-spec
   to avoid notice duties, the provenance log (item (a).4) is the
   evidence. Without it, treat the file as ported and keep the DSH
   notice for it. Simplest safe posture: keep the DSH attribution for
   the whole motor regardless of per-file purity.

## Concrete checklist (in order)

- [ ] Add root `LICENSE` (MIT, own copyright holder line, e.g.
      `Copyright (c) 2026 Marlon Sena` / project owners; fill at release).
- [ ] Add `LICENSES/DeepSeek-Harness-MIT.txt` with the DSH root LICENSE
      verbatim (21 lines, `Copyright (c) 2026 DeepSeek`).
- [ ] Add root `NOTICE` with the draft text below, completed for
      whichever third-party code is actually carried over.
- [ ] Maintain `docs/PROVENANCE.md` (or the NOTICE appendix): per-file
      origin lines with DSH commit `6d4d98f055ea542b5f6825b6c7ae6a83a91cae53`
      and vendor upstream commits from `vendor/README.md`.
- [ ] For each translated vendored package: add its verbatim MIT text
      under `LICENSES/` (Shigma) and a NOTICE entry.
- [ ] For Blood: use-only is fine silently; if redistributing, add
      `LICENSES/Blood-MIT.txt` (`Copyright (c) 2026 Anomaly`).
- [ ] Tests: rewrite in Blood; do not paste DSH test files verbatim.
      Where a Blood test is a close translation of a DSH test, the
      DSH notice in `LICENSES/` covers it; note it in provenance.
- [ ] Before public release: settle the product name and add the
      non-affiliation/non-endorsement sentence to README + NOTICE;
      no DeepSeek logos, no `@deepseek-ai` scope, no `dsh` binary name.
- [ ] Before public release: regenerate a port-scoped third-party
      notices file from actual shipped dependencies; do not reuse
      DSH `THIRD_PARTY_NOTICES.md`.
- [ ] Do not port `@deepseek-ai/node-addon-landlock-run` (BSD 3-Clause,
      first-party to DSH) or any Apache-2.0/Anthropic-payload code
      without a separate review.

## Draft NOTICE text

```
dsh-blood
Copyright (c) 2026 the dsh-blood contributors

This project is an independent implementation in the Blood language of
an agent motor ported from DeepSeek Harness.

DeepSeek Harness
Copyright (c) 2026 DeepSeek
Licensed under the MIT License. See LICENSES/DeepSeek-Harness-MIT.txt.

Portions of this project are derived from the Cordis framework and its
foundation libraries (cordis, cosmokit, schemastery, and cordis plugins),
Copyright (c) 2021-present Shigma, used under the MIT License.
See LICENSES/Cordis-MIT.txt.
[Include the Cordis paragraph only if code from those packages was
actually copied or translated; otherwise delete it.]

This project is built with the Blood language and toolchain,
Copyright (c) 2026 Anomaly, licensed under the MIT License.
See LICENSES/Blood-MIT.txt.
[Include the Blood paragraph only if Blood code or binaries are
redistributed; toolchain use alone does not require it.]

dsh-blood is not affiliated with, sponsored by, or endorsed by DeepSeek.
"DeepSeek" and "DeepSeek Harness" are trademarks of their respective
owners, referenced here only to identify the upstream project from
which this port derives. This project was not produced by DeepSeek.

The software is provided "AS IS", without warranty of any kind.
```

Note on the root `LICENSE`: the port's own MIT license preserves the
DSH notice condition for derived portions via `LICENSES/` and `NOTICE`;
the root license alone does not satisfy it. Keep all three artifacts.

## Evidence pointers

- DSH root MIT: `deepseek-harness/LICENSE` (21 lines, Copyright 2026 DeepSeek).
- DSH notices file: `deepseek-harness/THIRD_PARTY_NOTICES.md` (vendored
  table at lines 12-27; first-party BSD package noted at line 213).
- Vendor manifest, upstream commits, local-modification log:
  `deepseek-harness/vendor/README.md` lines 9-28 (manifest) and the
  license-preservation statement at line 5.
- Vendored licenses: `deepseek-harness/vendor/*/LICENSE`, all MIT,
  `Copyright (c) 2021-present Shigma`; `"license": "MIT"` confirmed in
  all nine `vendor/*/package.json` files.
- Blood MIT: `/tmp/bloodtest/blood-repo/LICENSE` (Copyright 2026 Anomaly).
- Name "dsh-blood" appears only as this repo's slug; nothing in the
  audited texts grants trademark rights.
