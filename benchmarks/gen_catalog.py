#!/usr/bin/env python3
"""Generate src/ai/catalog.blood from https://models.dev/api.json (v2).

Usage:
    python3 benchmarks/gen_catalog.py            # fetch fresh, write catalog
    python3 benchmarks/gen_catalog.py --file api.json
    python3 benchmarks/gen_catalog.py --file api.json --out out.blood

Coverage: ALL providers in the models.dev payload. Deterministic:
PROVIDER_ORDER providers first (priority for ambiguous bare-model
lookups), then every remaining provider alphabetically, models sorted
by id inside each provider, skip/flavor counts printed sorted. No
timestamp is written into the generated file (put the date in the git
commit message instead), so regenerating from unchanged data produces
an empty diff.

Flavor mapping (models.dev -> our four flavors deepseek/openai/
anthropic/responses). The effective npm is the model-level
`provider.npm`, falling back to the provider-level `npm`; the
effective api URL likewise (`provider.api`, then provider `api`),
with a top-level model `api` string also consulted for the anthropic
path check. Rules are checked IN THIS ORDER (first match wins);
`map_flavor` returns (flavor, None) or (None, skip_reason):

    1. anthropic: npm == "@ai-sdk/anthropic", or npm ends with
       "/anthropic" (e.g. "@ai-sdk/google-vertex/anthropic"), or
       "/anthropic" appears in the effective api / model api.
    2. bedrock UNSUPPORTED: "amazon-bedrock" in npm (including the
       "/mantle" sub-package) -> skip, reason "unsupported-bedrock".
       Blood has no AWS SigV4/Bedrock wire; even mantle models that
       advertise an /openai path need AWS credentials, not a bearer
       key, so guessing a flavor would be wrong.
    3. azure: "azure" in npm -> "responses" if "openai" also appears
       in npm (e.g. an azure-openai package), else skip with reason
       "unsupported-azure". Plain "@ai-sdk/azure" carries no single
       flavor in the data (its models.dev sub-models that do declare
       anthropic/openai-compatible npm are caught by rules 1/6).
    4. responses: npm == "@ai-sdk/openai".
    5. native deepseek: provider id "deepseek" -> deepseek (ahead of
       the generic compatible rule; the same models via opencode
       stay "openai", their reachable Zen/Go completions flavor).
    6. openai: npm == "@ai-sdk/openai-compatible".
    7. google fallback: npm == "@ai-sdk/google" -> openai. Blood has
       no google flavor yet, so google models fall back to openai
       rather than claiming a flavor blood cannot speak.
    8. anything else -> openai ONLY with endpoint evidence: the
       effective api URL is non-empty. "/openai" in the api path is
       the clearest such evidence, but any listed base URL counts
       (gateway providers such as OpenRouter list their
       OpenAI-compatible chat-completions base; npm-absent
       providers with an api URL land here too). With no api URL
       there is no evidence blood can speak to the endpoint, so the
       model is skipped: reason "unsupported-npm-no-api" (npm
       present) or "no-evidence" (npm and api both absent). The
       catalog is only a fallback flavor hint (explicit env and the
       base_url heuristic stay ahead of it), so a gateway row mapped
       to openai can never override a configured endpoint.

Non-flavor skips, counted the same way: models with
`tool_call: false` ("no-tool-call"; blood is an agent loop, a model
that cannot call tools is unusable) and malformed rows (non-dict
model, empty id, "|" or newline in provider/model id, which would
corrupt the TABLE encoding) under "invalid-model".
"""

import argparse
import collections
import json
import sys
import urllib.request

SOURCE_URL = "https://models.dev/api.json"
PROVIDER_ORDER = ("opencode", "opencode-go", "anthropic", "openai", "deepseek")


def map_flavor(provider_id: str, provider: dict, model: dict):
    """Return (flavor, None) to keep the row, or (None, skip_reason)."""
    mprov = model.get("provider") if isinstance(model.get("provider"), dict) else {}
    npm = mprov.get("npm") or provider.get("npm") or ""
    api = mprov.get("api") or provider.get("api") or ""
    model_api = model.get("api") if isinstance(model.get("api"), str) else ""
    # 1. anthropic (package, /anthropic-suffixed package, or api path)
    if (
        npm == "@ai-sdk/anthropic"
        or npm.endswith("/anthropic")
        or "/anthropic" in api
        or "/anthropic" in model_api
    ):
        return "anthropic", None
    # 2. bedrock: no AWS wire in blood, skip rather than guess
    if "amazon-bedrock" in npm:
        return None, "unsupported-bedrock"
    # 3. azure: responses only when the package itself says openai
    if "azure" in npm:
        if "openai" in npm:
            return "responses", None
        return None, "unsupported-azure"
    # 4. OpenAI Responses wire
    if npm == "@ai-sdk/openai":
        return "responses", None
    # 5. native deepseek provider only (opencode-carried stay openai)
    if provider_id == "deepseek":
        return "deepseek", None
    # 6. generic OpenAI-compatible completions
    if npm == "@ai-sdk/openai-compatible":
        return "openai", None
    # 7. google: documented fallback, blood has no google flavor yet
    if npm == "@ai-sdk/google":
        return "openai", None
    # 8. anything else: openai only with a listed endpoint URL
    if api:
        return "openai", None
    if npm:
        return None, "unsupported-npm-no-api"
    return None, "no-evidence"


def ordered_providers(data: dict):
    rest = sorted(p for p in data if p not in PROVIDER_ORDER)
    return list(PROVIDER_ORDER) + rest


def collect(data: dict):
    """Return (rows, skipped_counter_by_reason)."""
    rows = []
    seen = set()
    skipped = collections.Counter()
    for provider_id in ordered_providers(data):
        provider = data.get(provider_id)
        if not isinstance(provider, dict):
            raise SystemExit(f"provider missing from models.dev payload: {provider_id}")
        models = provider.get("models") or {}
        if not isinstance(models, dict):
            skipped["invalid-model"] += 1
            continue
        for model_id in sorted(models):
            model = models[model_id]
            if not isinstance(model, dict) or not model_id or "|" in model_id or "\n" in model_id or "|" in provider_id:
                skipped["invalid-model"] += 1
                continue
            if "tool_call" in model and model.get("tool_call") is False:
                skipped["no-tool-call"] += 1
                continue
            key = (provider_id, model_id)
            if key in seen:
                continue
            seen.add(key)
            limit = model.get("limit") if isinstance(model.get("limit"), dict) else {}
            ctx = limit.get("context")
            ctx = int(ctx) if isinstance(ctx, (int, float)) and ctx > 0 else 0
            flavor, skip_reason = map_flavor(provider_id, provider, model)
            if flavor is None:
                skipped[skip_reason] += 1
                continue
            rows.append((provider_id, model_id, flavor, ctx))
    return rows, skipped


HEADER = '''/// GENERATED FILE. Do not edit by hand.
/// Regenerate: python3 benchmarks/gen_catalog.py
/// (fetches the URL below fresh; `--file <api.json>` reuses a local copy).
/// Source data: https://models.dev/api.json (models.dev catalog snapshot;
/// generation date goes in the git commit message, never in this file,
/// so regenerating from unchanged data produces an empty diff).
///
/// Provider model catalog (docs/SPIKE-providers.md section 4): one
/// "provider|model|flavor|context" row per line in TABLE below, parsed
/// at runtime by catalog.all(). Full models.dev coverage (generator
/// v2): every provider in the payload, ordered by provider priority
/// (opencode, opencode-go, anthropic, openai, deepseek), then the
/// remaining providers alphabetically, models sorted by id inside
/// each provider; that order decides bare-model lookups when several
/// providers carry the same model id with different flavors. Flavor
/// mapping rules live in benchmarks/gen_catalog.py (`map_flavor`,
/// rules checked in order): anthropic npm / "/anthropic" in api ->
/// anthropic; amazon-bedrock npm -> skipped (unsupported, no AWS
/// wire); azure npm -> responses only if npm also says openai, else
/// skipped; "@ai-sdk/openai" -> responses; native deepseek provider
/// -> deepseek; "@ai-sdk/openai-compatible" -> openai; "@ai-sdk/google"
/// -> openai (documented fallback, blood has no google flavor yet);
/// anything else -> openai only with a listed api URL, else skipped.
/// Models with tool_call=false are skipped. Context is models.dev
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

test "catalog table parses: >2000 entries (full models.dev coverage), known providers present, bedrock absent" {
    let all: Vec<catalog.Entry> = catalog.all()
    assert all.len() > 2000u64
    let provs: Vec<str> = catalog.providers()
    assert catalog.contains_str(provs.clone(), "opencode")
    assert catalog.contains_str(provs.clone(), "opencode-go")
    assert catalog.contains_str(provs.clone(), "anthropic")
    assert catalog.contains_str(provs.clone(), "openai")
    assert catalog.contains_str(provs.clone(), "deepseek")
    assert catalog.contains_str(provs.clone(), "google")
    let has_bedrock: bool = false
    for p in provs.clone() {
        if p == "amazon-bedrock" {
            has_bedrock = true
        }
    }
    assert !has_bedrock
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

test "full coverage spot checks: gemini google fallback openai, llama openai, bedrock model absent" {
    // google/Gemini via the documented fallback (blood has no google
    // flavor yet): the native google row maps to openai.
    assert catalog.flavor_for_model("google/gemini-2.5-flash") == Option.Some { value: "openai" }
    assert catalog.flavor_for_model("gemini-2.5-flash") == Option.Some { value: "openai" }
    // llama from an openai-compatible provider -> openai.
    assert catalog.flavor_for_model("llama-3.3-70b-instruct") == Option.Some { value: "openai" }
    assert catalog.flavor_for_model("cortecs/llama-3.3-70b-instruct") == Option.Some { value: "openai" }
    // bedrock is UNSUPPORTED (skipped by the generator): a
    // bedrock-only model id resolves to None, bare or qualified.
    assert catalog.flavor_for_model("meta.llama3-1-8b-instruct-v1:0") is Option.None
    assert catalog.flavor_for_model("amazon-bedrock/meta.llama3-1-8b-instruct-v1:0") is Option.None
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
    rows, skipped = collect(data)
    counts = {}
    for _, _, flavor, _ in rows:
        counts[flavor] = counts.get(flavor, 0) + 1
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render(rows))
    provs = {}
    for p, _, _, _ in rows:
        provs[p] = provs.get(p, 0) + 1
    print(f"wrote {args.out}: {len(rows)} entries")
    for p in ordered_providers(data):
        if p in provs:
            print(f"  provider {p}: {provs[p]}")
    for f in sorted(counts):
        print(f"  flavor {f}: {counts[f]}")
    total_skipped = sum(skipped.values())
    print(f"  skipped total: {total_skipped}")
    for reason in sorted(skipped):
        print(f"    skipped[{reason}]: {skipped[reason]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
