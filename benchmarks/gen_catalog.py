#!/usr/bin/env python3
"""Generate src/ai/catalog.blood from https://models.dev/api.json.

Usage:
    python3 benchmarks/gen_catalog.py            # fetch fresh, write catalog
    python3 benchmarks/gen_catalog.py --file api.json
    python3 benchmarks/gen_catalog.py --file api.json --out out.blood

Deterministic: providers in PROVIDER_ORDER (priority for ambiguous
bare-model lookups), models sorted by id inside each provider. No
timestamp is written into the generated file (put the date in the git
commit message instead).

Flavor mapping (models.dev -> our four flavors deepseek/openai/
anthropic/responses). The npm package is read from the model-level
`provider.npm`, falling back to the provider-level `npm`; the endpoint
URL is read the same way (`provider.api`, then provider `api`):

    @ai-sdk/anthropic            -> anthropic
    @ai-sdk/openai               -> responses
    provider id "deepseek" with
      @ai-sdk/openai-compatible  -> deepseek  (native DeepSeek endpoint only;
                                               the same models via opencode
                                               stay "openai", their reachable
                                               Zen/Go completions flavor)
    /anthropic in the api path   -> anthropic (when npm is absent)
    anything else                -> openai    (includes @ai-sdk/google:
                                               blood has no google flavor yet,
                                               so google models reachable via
                                               opencode fall back to openai
                                               rather than claiming a flavor
                                               blood cannot speak)

Scope: opencode + opencode-go in full (the maintainer's reachable
endpoints) plus anthropic/openai/deepseek native entries, whose flavor
is the trivial provider-level mapping above. Other models.dev
providers are excluded on purpose: ~10k rows would bloat the const
table for data blood cannot route to anyway.
"""

import argparse
import json
import sys
import urllib.request

SOURCE_URL = "https://models.dev/api.json"
PROVIDER_ORDER = ("opencode", "opencode-go", "anthropic", "openai", "deepseek")


def map_flavor(provider_id: str, provider: dict, model: dict) -> str:
    mprov = model.get("provider") if isinstance(model.get("provider"), dict) else {}
    npm = mprov.get("npm") or provider.get("npm") or ""
    api = mprov.get("api") or provider.get("api") or ""
    model_api = model.get("api") if isinstance(model.get("api"), str) else ""
    if npm == "@ai-sdk/anthropic" or "/anthropic" in api or "/anthropic" in model_api:
        return "anthropic"
    if npm == "@ai-sdk/openai":
        return "responses"
    if provider_id == "deepseek" and npm == "@ai-sdk/openai-compatible":
        return "deepseek"
    return "openai"


def collect(data: dict):
    rows = []
    seen = set()
    for provider_id in PROVIDER_ORDER:
        provider = data.get(provider_id)
        if not isinstance(provider, dict):
            raise SystemExit(f"provider missing from models.dev payload: {provider_id}")
        models = provider.get("models") or {}
        for model_id in sorted(models):
            model = models[model_id]
            if not isinstance(model, dict) or not model_id:
                continue
            if "|" in model_id or "\n" in model_id or "|" in provider_id:
                continue
            if "tool_call" in model and model.get("tool_call") is False:
                continue
            key = (provider_id, model_id)
            if key in seen:
                continue
            seen.add(key)
            limit = model.get("limit") if isinstance(model.get("limit"), dict) else {}
            ctx = limit.get("context")
            ctx = int(ctx) if isinstance(ctx, (int, float)) and ctx > 0 else 0
            flavor = map_flavor(provider_id, provider, model)
            rows.append((provider_id, model_id, flavor, ctx))
    return rows


HEADER = '''/// GENERATED FILE. Do not edit by hand.
/// Regenerate: python3 benchmarks/gen_catalog.py
/// (fetches the URL below fresh; `--file <api.json>` reuses a local copy).
/// Source data: https://models.dev/api.json (models.dev catalog snapshot;
/// generation date goes in the git commit message, never in this file,
/// so regenerating from unchanged data produces an empty diff).
///
/// Provider model catalog (docs/SPIKE-providers.md section 4): one
/// "provider|model|flavor|context" row per line in TABLE below, parsed
/// at runtime by catalog.all(). Rows are ordered by provider priority
/// (opencode, opencode-go, anthropic, openai, deepseek) then model id;
/// that order decides bare-model lookups when several providers carry
/// the same model id with different flavors. Flavor mapping rules live
/// in benchmarks/gen_catalog.py (`map_flavor`): model `provider.npm`
/// (else provider `npm`) "@ai-sdk/anthropic" -> anthropic,
/// "@ai-sdk/openai" -> responses, native deepseek provider ->
/// deepseek, everything else -> openai. Context is models.dev
/// `limit.context`, or 0 when absent.
///
/// Precedence (REVIEW-tail F1): this catalog is a FALLBACK only.
/// flavor_when_env_unset returns a flavor solely when both env
/// overrides are unset/empty AND base_url does not contain
/// "deepseek", so the historic base_url heuristic in
/// provider.select_flavor stays ahead of the table (bare
/// deepseek-v4-flash on the default deepseek base_url resolves
/// "deepseek", not the opencode-row "openai" above); only on a
/// non-deepseek base_url (e.g. OpenCode Zen) does the table flavor
/// apply. Full order: explicit env > base_url heuristic > catalog
/// > openai default (provider.blood selection contract).
'''

LOGIC = '''
pub struct catalog.Entry {
    pub provider: str = "",
    pub model: str = "",
    pub flavor: str = "",
    pub context: u64 = 0u64,
}

priv fn parse_context(s: str) -> u64 {
    let v: u64 = 0u64
    for i in 0u64..s.len() {
        let b: u8 = s.byte(i)
        if b < 48u8 || b > 57u8 {
            return 0u64
        }
        v = v * 10u64 + (b - 48u8).to_u64()
    }
    v
}

/// Parse TABLE into entries (provider|model|flavor|context per line).
pub fn catalog.all() -> Vec<catalog.Entry> {
    let out: Vec<catalog.Entry> = Vec.new()
    for line in catalog.TABLE.split("\\n".clone()) {
        if line.trim().len() == 0u64 {
            continue
        }
        let parts: Vec<str> = line.split("|".clone())
        if parts.len() == 4u64 {
            out.push(catalog.Entry {
                provider: parts.get_cloned(0u64) ?? "",
                model: parts.get_cloned(1u64) ?? "",
                flavor: parts.get_cloned(2u64) ?? "",
                context: catalog.parse_context(parts.get_cloned(3u64) ?? ""),
            })
        }
    }
    out
}

priv fn last_segment(model_id: str) -> str {
    let parts: Vec<str> = model_id.split("/".clone())
    if parts.len() == 0u64 {
        return model_id.clone()
    }
    parts.get_cloned(parts.len() - 1u64) ?? model_id.clone()
}

/// Flavor for a model id: exact model match first (table order breaks
/// ties between providers), then a "provider/model" qualified match,
/// then the last "/" segment as a bare model id under any provider.
/// Unknown models (and "") return Option.None.
pub fn catalog.flavor_for_model(model_id: str) -> Option<str> {
    if model_id.len() == 0u64 {
        return Option.None
    }
    let entries: Vec<catalog.Entry> = catalog.all()
    for e in entries.clone() {
        if e.model == model_id {
            return Option.Some { value: e.flavor.clone() }
        }
    }
    let parts: Vec<str> = model_id.split("/".clone())
    if parts.len() >= 2u64 {
        let prov: str = parts.get_cloned(0u64) ?? ""
        let mdl: str = catalog.last_segment(model_id.clone())
        for e in entries.clone() {
            if e.provider == prov && e.model == mdl {
                return Option.Some { value: e.flavor.clone() }
            }
        }
        for e in entries.clone() {
            if e.model == mdl {
                return Option.Some { value: e.flavor.clone() }
            }
        }
    }
    Option.None
}

/// Catalog flavor only when both env overrides are unset/empty AND
/// the base_url heuristic does not fire (base_url without
/// "deepseek"); the caller falls through to provider.select_flavor
/// when this returns Option.None, keeping precedence: explicit env
/// > base_url heuristic > catalog > openai default.
pub fn catalog.flavor_when_env_unset(provider_env: Option<str>, wire_env: Option<str>, base_url: str, model_id: str) -> Option<str> {
    match provider_env.clone() {
        .Some(v) => {
            if v.len() > 0u64 {
                return Option.None
            }
        },
        .None => (),
    }
    match wire_env.clone() {
        .Some(v) => {
            if v.len() > 0u64 {
                return Option.None
            }
        },
        .None => (),
    }
    if base_url.contains("deepseek") {
        return Option.None
    }
    catalog.flavor_for_model(model_id.clone())
}

pub fn catalog.models_for_flavor(flavor: str) -> Vec<catalog.Entry> {
    let out: Vec<catalog.Entry> = Vec.new()
    for e in catalog.all() {
        if e.flavor == flavor {
            out.push(e.clone())
        }
    }
    out
}

/// Unique provider ids in table (priority) order.
pub fn catalog.providers() -> Vec<str> {
    let out: Vec<str> = Vec.new()
    for e in catalog.all() {
        let seen: bool = false
        for p in out.clone() {
            if p == e.provider.clone() {
                seen = true
            }
        }
        if !seen {
            out.push(e.provider.clone())
        }
    }
    out
}

priv fn contains_str(list: Vec<str>, needle: str) -> bool {
    for s in list {
        if s == needle {
            return true
        }
    }
    false
}

test "catalog table parses: >200 entries, known providers present" {
    let all: Vec<catalog.Entry> = catalog.all()
    assert all.len() > 200u64
    let provs: Vec<str> = catalog.providers()
    assert catalog.contains_str(provs.clone(), "opencode")
    assert catalog.contains_str(provs.clone(), "opencode-go")
    assert catalog.contains_str(provs.clone(), "anthropic")
    assert catalog.contains_str(provs.clone(), "openai")
    assert catalog.contains_str(provs.clone(), "deepseek")
    let first: catalog.Entry = all.get_cloned(0u64) ?? catalog.Entry {}
    assert first.provider.len() > 0u64
    assert first.flavor.len() > 0u64
}

test "flavor_for_model: muse-ember-1.1 responses, claude anthropic, gpt responses" {
    assert catalog.flavor_for_model("muse-ember-1.1") == Option.Some { value: "responses" }
    assert catalog.flavor_for_model("claude-opus-4-8") == Option.Some { value: "anthropic" }
    assert catalog.flavor_for_model("gpt-5") == Option.Some { value: "responses" }
    assert catalog.flavor_for_model("deepseek-v4-flash") == Option.Some { value: "openai" }
}

test "flavor_for_model: provider/model suffix match, unknown and empty are None" {
    assert catalog.flavor_for_model("opencode/muse-ember-1.1") == Option.Some { value: "responses" }
    assert catalog.flavor_for_model("anything/claude-opus-4-8") == Option.Some { value: "anthropic" }
    assert catalog.flavor_for_model("no-such-model-xyz-123") is Option.None
    assert catalog.flavor_for_model("") is Option.None
}

test "models_for_flavor filters the table and keeps flavors pure" {
    let resp: Vec<catalog.Entry> = catalog.models_for_flavor("responses")
    assert resp.len() > 0u64
    let found: bool = false
    for e in resp.clone() {
        assert e.flavor == "responses"
        if e.model == "muse-ember-1.1" {
            found = true
        }
    }
    assert found
    let anth: Vec<catalog.Entry> = catalog.models_for_flavor("anthropic")
    assert anth.len() > 0u64
    for e in anth.clone() {
        assert e.flavor == "anthropic"
    }
    assert catalog.models_for_flavor("no-such-flavor").len() == 0u64
}

test "catalog context comes from models.dev limit.context" {
    let all: Vec<catalog.Entry> = catalog.all()
    let found: bool = false
    for e in all.clone() {
        if e.provider == "opencode" && e.model == "muse-ember-1.1" {
            found = true
            assert e.context == 1048576u64
            assert e.flavor == "responses"
        }
    }
    assert found
}

test "env overrides and the deepseek base_url heuristic beat the catalog; empty env counts as unset" {
    assert catalog.flavor_when_env_unset(Option.Some { value: "anthropic" }, Option.None, "https://opencode.ai/inference/openai/v1", "muse-ember-1.1") is Option.None
    assert catalog.flavor_when_env_unset(Option.None, Option.Some { value: "openai" }, "https://opencode.ai/inference/openai/v1", "muse-ember-1.1") is Option.None
    assert catalog.flavor_when_env_unset(Option.Some { value: "" }, Option.None, "https://opencode.ai/inference/openai/v1", "muse-ember-1.1") == Option.Some { value: "responses" }
    assert catalog.flavor_when_env_unset(Option.None, Option.None, "https://opencode.ai/inference/openai/v1", "muse-ember-1.1") == Option.Some { value: "responses" }
    assert catalog.flavor_when_env_unset(Option.None, Option.None, "https://opencode.ai/inference/openai/v1", "no-such-model-xyz-123") is Option.None
    // Deepseek base_url: the heuristic stays ahead of the catalog,
    // so bare deepseek-v4-flash falls through (provider resolves
    // "deepseek"); on a non-deepseek base_url the same model gets
    // the catalog opencode-row flavor (REVIEW-tail F1).
    assert catalog.flavor_when_env_unset(Option.None, Option.None, "https://api.deepseek.com", "deepseek-v4-flash") is Option.None
    assert catalog.flavor_when_env_unset(Option.Some { value: "" }, Option.None, "https://api.deepseek.com", "deepseek-v4-flash") is Option.None
    assert catalog.flavor_when_env_unset(Option.None, Option.None, "https://opencode.ai/inference/openai/v1", "deepseek-v4-flash") == Option.Some { value: "openai" }
}
'''


def blood_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(rows) -> str:
    table = "".join(f"{p}|{m}|{f}|{c}\n" for p, m, f, c in rows)
    return (
        HEADER
        + "namespace catalog\n\npriv const TABLE: str = \""
        + blood_escape(table)
        + "\"\n"
        + LOGIC
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", help="local models.dev api.json instead of fetching")
    ap.add_argument("--out", default="src/ai/catalog.blood", help="output path (default src/ai/catalog.blood)")
    args = ap.parse_args()
    if args.file:
        with open(args.file, encoding="utf-8") as fh:
            data = json.load(fh)
    else:
        req = urllib.request.Request(
            SOURCE_URL,
            headers={"User-Agent": "dsh-blood-gen_catalog/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.load(resp)
    rows = collect(data)
    counts = {}
    for _, _, flavor, _ in rows:
        counts[flavor] = counts.get(flavor, 0) + 1
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render(rows))
    provs = {}
    for p, _, _, _ in rows:
        provs[p] = provs.get(p, 0) + 1
    print(f"wrote {args.out}: {len(rows)} entries")
    for p in PROVIDER_ORDER:
        if p in provs:
            print(f"  provider {p}: {provs[p]}")
    for f in sorted(counts):
        print(f"  flavor {f}: {counts[f]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
