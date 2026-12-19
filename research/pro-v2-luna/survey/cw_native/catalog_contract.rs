// An offline harness around the pinned CodeWhale call chain. Extracted source
// ranges are supplied by test_catalog_contract.py. There is no network client.
use std::future::Future;
use std::task::{Context, Poll, Waker};

#[derive(Debug)]
struct NoTransport;
impl NoTransport { fn is<T>(&self) -> bool { false } }
type Result<T, E=NoTransport> = std::result::Result<T, E>;
mod classifier_admission { pub struct ClassifierCredentialRefused; }
mod cost_status { pub type NativeUsageSource = (); }
type EffectiveRouteEnvelope = ();
struct Config { key: bool }
impl Config {
    fn default_model(&self) -> String { "fallback-model".into() }
    fn auto_cost_saving(&self) -> bool { false }
}
#[derive(Clone, Copy)]
enum AutoRouterKind { Chat, Decision }
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum AutoRouteDataPath { LocalHeuristic, Chat }
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum AutoRouteSource { FlashRouter, Heuristic }
enum AutoRouteScope { ActiveProvider, RunnableProviders, ResolvedProvider }
#[derive(Clone, Debug, PartialEq, Eq)]
struct AutoRouteReceipt {
    reason: AutoRouteReason,
    decision: Option<AutoRouteDecisionEvidence>,
    router_failure: Option<AutoRouterFailure>,
    data_path: AutoRouteDataPath,
}
fn auto_route_receipt(_: &ModelInventory, _: &ProviderIdentity, _: &str, _: AutoRouteScope,
                      data_path: AutoRouteDataPath, reason: AutoRouteReason) -> AutoRouteReceipt {
    AutoRouteReceipt { reason, data_path, router_failure: None, decision: None }
}
fn router_data_path(_: &ModelInventory) -> AutoRouteDataPath { AutoRouteDataPath::Chat }
struct DecisionRoute;
impl DecisionRoute { fn has_key(self, config: &Config) -> bool { config.key } }
fn has_api_key_for(config: &Config, _: &ProviderIdentity) -> bool { config.key }

struct MessageRequest {
    model: String, messages: Vec<Message>, max_tokens: u32, system: Option<SystemPrompt>,
    tools: Option<()>, tool_choice: Option<()>, metadata: Option<()>, thinking: Option<()>,
    reasoning_effort: Option<String>, stream: Option<bool>, temperature: Option<()>, top_p: Option<()>,
    safety_check: Option<()>, title: Option<()>,
}
enum Role { User }
enum SystemPrompt { Text(String) }
struct Message { role: Role, content: Vec<ContentBlock> }
enum ContentBlock {
    Text { text: String, cache_control: Option<()> }, ToolResult { content: String },
    Thinking { thinking: String }, ToolUse { name: String }, Other,
}
struct MessageResponse { content: Vec<ContentBlock>, stop_reason: Option<String> }
impl CodewhaleClient {
    fn effective_max_output_tokens(&self, _: &str) -> u32 { 1709 } // arbitrary sentinel
}
fn response(raw: &str, stop: &str) -> MessageResponse {
    MessageResponse {
        content: vec![ContentBlock::Text { text: raw.into(), cache_control: None }],
        stop_reason: Some(stop.into()),
    }
}
async fn auto_route_inventory_recommendation(
    _: &Config, inv: &ModelInventory, raw: &str, finish: &str, _: &str, _: &str, _: &str,
    _: bool, _: Option<()>,
) -> Result<InventoryAutoRouteAttempt> {
    // One synthetic provider response and exactly one synthetic usage record.
    Ok(auto_route_attempt_from_response((), &response(raw, finish), inv, ()))
}
async fn auto_route_decision_recommendation(
    _: &Config, _: &ModelInventory, _: &ActiveTierPair, _: &str, _: &str, _: &str, _: &str,
    _: Option<()>,
) -> Result<InventoryAutoRouteAttempt> {
    panic!("unexpected decision call in a one-target inventory");
}
fn select_once(kind: AutoRouterKind, text: &str, stop: &str) -> AutoRouteSelection {
    let mut inv = inventory();
    inv.router_kind = kind;
    assert_eq!(inv.candidates.len(), 1);
    let cfg = Config { key: true };
    let mut f = std::pin::pin!(auto_route_via_router(
        &cfg, &inv, text, stop, "agent", "auto", "auto", true, None,
    ));
    match f.as_mut().poll(&mut Context::from_waker(Waker::noop())) {
        Poll::Ready(Ok(v)) => v,
        _ => panic!("offline response should be immediate"),
    }
}

const BASE: &str = r#"{"provider":"openai","model":"gpt-6-luna"}"#;
const WITH_MAX: &str = r#"{"provider":"openai","model":"gpt-6-luna","thinking":"max"}"#;

#[test]
fn one_candidate_chat_attempts_decision_does_not() {
    assert!(!available(false, true));
    assert!(!available(true, false));
    assert!(available(true, true));
    let chat = select_once(AutoRouterKind::Chat, WITH_MAX, "stop");
    assert_eq!(chat.source, AutoRouteSource::FlashRouter);
    assert_eq!(chat.routed_usage.len(), 1);
    assert_eq!(chat.reasoning_effort, Some(ReasoningEffort::Max));
    assert_eq!(chat.receipt.unwrap().reason, AutoRouteReason::ClassifierRecommendation);
    let decision = select_once(AutoRouterKind::Decision, WITH_MAX, "stop");
    assert_eq!(decision.routed_usage.len(), 0);
    assert_eq!(decision.source, AutoRouteSource::Heuristic);
    assert_eq!(decision.receipt.unwrap().reason, AutoRouteReason::LocalFallback(
        AutoRouteHeuristicReason::NoFastSibling));
}

#[test]
fn malformed_or_unlisted_falls_back_and_keeps_spend() {
    for raw in ["bad JSON", "{}", r#"{"provider":"openai","model":"other","thinking":"max"}"#] {
        let choice = select_once(AutoRouterKind::Chat, raw, "stop");
        assert_eq!(choice.routed_usage.len(), 1);
        assert_eq!(choice.model, "gpt-6-luna");
        assert_eq!(choice.source, AutoRouteSource::Heuristic);
        assert_eq!(choice.reasoning_effort, Some(ReasoningEffort::High));
        let r = choice.receipt.unwrap();
        assert_eq!(r.reason, AutoRouteReason::ClassifierFallback(AutoRouteHeuristicReason::DeclaredDefault));
        assert_eq!(r.router_failure, Some(AutoRouterFailure::InvalidAnswer));
    }
}

#[test]
fn missing_or_unrecognized_thinking_preserves_model() {
    for raw in [BASE.to_string(), WITH_MAX.replace("max","unknown"),
                WITH_MAX.replace("\"max\"","null"), WITH_MAX.replace("\"max\"","7")] {
        let choice = select_once(AutoRouterKind::Chat, &raw, "stop");
        assert_eq!(choice.source, AutoRouteSource::FlashRouter);
        assert_eq!(choice.model, "gpt-6-luna");
        assert_eq!(choice.receipt.as_ref().unwrap().router_failure, None);
        assert_eq!(choice.reasoning_effort, None);
        assert_eq!(tui_effort(Some(&choice)), Some(ReasoningEffort::High));
        assert_eq!(resolve_auto_model_reasoning(None, choice.reasoning_effort), (None, true));
        assert_eq!(resolve_auto_model_reasoning(Some(ReasoningEffort::Low), choice.reasoning_effort),
                   (Some(ReasoningEffort::Low), false));
    }
}

#[test]
fn incomplete_blocks_structurally_valid_answer() {
    for stop in ["length", "max_output_tokens", "content_filter", "refusal", "incomplete:other", "aborted"] {
        let choice = select_once(AutoRouterKind::Chat, WITH_MAX, stop);
        assert_eq!(choice.routed_usage.len(), 1);
        assert_eq!(choice.source, AutoRouteSource::Heuristic);
        assert_eq!(choice.receipt.unwrap().router_failure, Some(AutoRouterFailure::InvalidAnswer));
        assert_eq!(choice.reasoning_effort, Some(ReasoningEffort::High));
    }
}

#[test]
fn default_off_is_a_request_and_can_be_overridden() {
    let mut inv = inventory();
    let request = classifier_input(&inv);
    assert_eq!(request.reasoning_effort.as_deref(), Some("off"));
    assert!(request.thinking.is_none() && request.tools.is_none() && request.tool_choice.is_none());
    assert_eq!(request.stream, Some(false));
    assert_eq!(request.max_tokens, 1709);
    assert_eq!(request.messages.len(), 1);
    assert_eq!(openai_compatible_reasoning_effort("off", true, false), Some("none"));
    assert_eq!(compatible_responses_reasoning_effort("off"), Some("low"));
    inv.router_thinking = Some("medium".into());
    assert_eq!(classifier_input(&inv).reasoning_effort.as_deref(), Some("medium"));
}

#[test]
fn target_mapping_is_distinct_from_unknown_thinking() {
    // Upstream recognizes aliases and canonical levels outside the three offered strings.
    for (key, step) in [("mid", ReasoningEffort::Medium), ("xhigh", ReasoningEffort::XHigh),
                        ("none", ReasoningEffort::Off), ("minimal", ReasoningEffort::Minimal)] {
        let choice = select_once(AutoRouterKind::Chat, &WITH_MAX.replace("max", key), "stop");
        assert_eq!(choice.reasoning_effort, Some(step));
        assert_eq!(choice.receipt.unwrap().router_failure, None);
    }
    // Use the actual pinned Luna values, plus a hypothetical restricted target.
    assert_eq!(clamp_openai_reasoning_effort(ProviderKind::Openai,"gpt-6-luna","minimal"), "low");
    assert_eq!(clamp_openai_reasoning_effort(ProviderKind::Openai,"gpt-6-luna","none"), "none");
    assert_eq!(clamp_openai_reasoning_effort(ProviderKind::Openai,"only-low-high","medium"), "high");
    assert_eq!(clamp_openai_reasoning_effort(ProviderKind::Openai,"only-low-high","max"), "high");
}
