//! Isolated JSON adapter. Upstream pure functions are included verbatim from prepare.py.
#![allow(dead_code)]

use std::collections::BTreeMap;
use std::io::{self, BufRead};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json, value::RawValue};

include!("upstream.rs");

type RuntimeUsageRecord = ();
type RuntimeUsageDropRecord = ();
#[derive(Debug, Clone, PartialEq, Eq)]
enum AutoRouterFailure { InvalidAnswer }
#[derive(Debug, Clone, PartialEq, Eq)]
enum AutoRouteHeuristicReason { LowConfidence }

#[derive(Debug, Clone, PartialEq, Eq)]
struct ProviderIdentity { key: String }
struct Aliases {
    tui_wire_tag: &'static str,
    selector_aliases: &'static [&'static str],
}
impl ProviderIdentity {
    fn compatibility(&self) -> Option<Aliases> { None }
}

struct Readiness;
impl Readiness { fn can_attempt(&self) -> bool { true } }
struct ModelRouteCandidate {
    identity: ProviderIdentity,
    readiness: Readiness,
    provider_tag: String,
    provider_name: String,
    provider_display_name: String,
    model: String,
    user_declared: bool,
    context_window: u32,
    context_window_unverified: bool,
    max_output: Option<u32>,
    thinking_supported: bool,
    cache_telemetry_supported: bool,
    default_for_provider: bool,
    tags: Vec<&'static str>,
}
struct ModelInventory {
    active_identity: ProviderIdentity,
    candidates: Vec<ModelRouteCandidate>,
    cross_provider_auto: bool,
    router_min_confidence_bp: u16,
}

fn inventory() -> ModelInventory {
    let provider = ProviderIdentity { key: "openai".into() };
    let luna = ModelRouteCandidate {
        identity: provider.clone(), readiness: Readiness,
        provider_tag: provider.key.clone(), provider_name: provider.key.clone(),
        provider_display_name: "OpenAI".into(), model: "gpt-6-luna".into(),
        user_declared: true, context_window: 0, context_window_unverified: true,
        max_output: Some(16384), thinking_supported: true, cache_telemetry_supported: true,
        default_for_provider: true, tags: vec![],
    };
    ModelInventory {
        active_identity: provider, candidates: vec![luna], cross_provider_auto: false,
        router_min_confidence_bp: probability_bp(DEFAULT_AUTO_ROUTER_MIN_CONFIDENCE),
    }
}

// This process receives only the experiment's bounded agent state. No upstream keys,
// provider session or host environment are included in the inventory or the request.
struct CodewhaleClient;
impl CodewhaleClient {
    fn redact_model_bound_text(&self, text: &str) -> String { text.to_string() }
}
mod superfast {
    pub fn gate_questions() -> serde_json::Map<String,serde_json::Value> {
        unreachable!("shadow gate is disabled")
    }
}
fn runnable_active_pair(_: &ModelInventory) -> Option<ActiveTierPair> {
    unreachable!("only the unmodified default catalog prompt is in this arm")
}

fn route(request: &Value) -> Result<Value, &'static str> {
    let inv = inventory();
    let current = request["latest_request"].as_str().unwrap_or("");
    let recent = request["recent_context"].as_str().unwrap_or("");
    match request["op"].as_str() {
        Some("request") => Ok(decision_request_body(
            &CodewhaleClient, "Open-Jev-2B", current, recent, "agent", "auto", false,
        )),
        Some("catalog") => Ok(json!([
            {"role":"system","content":inventory_auto_router_system_prompt(&inv, false)},
            {"role":"user","content":classifier_prompt(
                &CodewhaleClient, current, recent, "agent", "auto", "auto",
            )}
        ])),
        Some("parse") => {
            let raw = request["text"].as_str().ok_or("Expected text")?;
            let parsed = parse_inventory_auto_route_recommendation(raw, &inv)
                .ok_or("Unknown inventory selection")?;
            Ok(json!({"provider":parsed.provider.key,"model":parsed.model,
                      "thinking":parsed.reasoning_effort.map(|e|e.as_setting())}))
        }
        Some("select") => {
            let saving = request["saving"].as_bool().ok_or("Missing saving flag")?;
            let pair = ActiveTierPair { provider: inv.active_identity.clone(),
                fast: "fast".into(), strong: "strong".into() };
            let response: SystemOneResponse = serde_json::from_str(&request["response"].to_string())
                .map_err(|_|"Invalid System One envelope")?;
            let attempt = decision_attempt_from_response(saving, &inv, &pair, None, &response, 0);
            if attempt.failure.is_some() { return Err("Rejected System One tier"); }
            let decision = attempt.decision.ok_or("Missing decision evidence")?;
            let thinking = validated_choice(response.answers.get("thinking"), &DECISION_THINKING_OPTIONS);
            let observed = thinking.map(|c| json!({
                "choice":c.choice,"confidence_bp":c.confidence_bp,"probabilities_bp":c.probabilities_bp
            }));
            Ok(json!({
                "decision": decision,
                "tier": attempt.recommendation.map(|r|r.model),
                "default_thinking": auto_reasoning::select().as_setting(),
                "threshold":COST_SAVING_STRONG_MIN_BP,
                "observed_thinking": observed
            }))
        }
        _ => Err("Unrecognized operation"),
    }
}

fn main() {
    for line in io::stdin().lock().lines().map_while(Result::ok) {
        let result = serde_json::from_str(&line)
            .map_err(|_|"Invalid CLI envelope")
            .and_then(|request| route(&request));
        let reply = match result {
            Ok(data) => json!({"result":data}),
            Err(error) => json!({"error":error}),
        };
        println!("{reply}");
    }
}
