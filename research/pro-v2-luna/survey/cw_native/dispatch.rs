// Test transport. The fixture receives an answer, never a repository, tool or grade.
use std::cell::{Cell, RefCell};
thread_local! {
    static SAVING: Cell<bool> = const { Cell::new(false) };
    static REPLY: RefCell<Option<SystemOneResponse>> = const { RefCell::new(None) };
}
async fn auto_route_decision_recommendation(
    config: &Config, inv: &ModelInventory, pair: &ActiveTierPair, _: &str, _: &str,
    _: &str, _: &str, _: Option<()>,
) -> Result<InventoryAutoRouteAttempt> {
    let answer = REPLY.take().expect("unexpected or repeated provider request");
    Ok(decision_attempt_from_response(config.auto_cost_saving(), inv, pair, None, &answer, 0))
}

// Names only. These are the two OpenAI family identifiers recognized by the
// frozen catalog_family_candidates; no request to either model is possible.
const BIG: &str = "gpt-5.6";
const SMALL: &str = "gpt-5.6-luna";
const TARGET: &str = "gpt-6-luna";

fn run(names: &[&str], saving: bool, response: Option<Value>) -> Value {
    let mut inv = inventory();
    inv.router_kind = AutoRouterKind::Decision;
    inv.router_decision_route = Some(());
    inv.candidates.clear();
    for (ix, name) in names.iter().enumerate() {
        let mut entry = inventory().candidates.pop().unwrap();
        entry.model = (*name).into();
        entry.default_for_provider = ix == 0;
        inv.candidates.push(entry);
    }
    let cfg = Config { key: true };
    SAVING.set(saving);
    let expected_call = response.is_some();
    let reply = response.map(|v| serde_json::from_value::<SystemOneResponse>(v).unwrap());
    let thinking = reply.as_ref().and_then(|r|
        validated_choice(r.answers.get("thinking"), &DECISION_THINKING_OPTIONS));
    let qualifies = thinking.as_ref().is_some_and(|t|
        !t.abstained && t.confidence_bp >= inv.router_min_confidence_bp);
    assert!(REPLY.replace(reply).is_none());
    let mut f = std::pin::pin!(auto_route_via_router(
        &cfg, &inv, "fixture", "", "agent", "auto", "auto", false, None));
    let choice = match f.as_mut().poll(&mut Context::from_waker(Waker::noop())) {
        Poll::Ready(Ok(v)) => v,
        _ => panic!("no async I/O expected"),
    };
    assert!(REPLY.take().is_none(), "unused reply");
    let thought = tui_effort(Some(&choice)).unwrap().as_setting();
    let receipt = choice.receipt.unwrap();
    assert!(receipt.router_failure.is_none());
    let why = match receipt.reason {
        AutoRouteReason::ClassifierRecommendation => "accepted",
        AutoRouteReason::ClassifierFallback(AutoRouteHeuristicReason::LowConfidence) => "fallback",
        AutoRouteReason::LocalFallback(AutoRouteHeuristicReason::NoFastSibling) => "unpaired",
        reason => panic!("unexpected result: {:?}",reason),
    };
    assert_eq!(receipt.decision.is_some(), expected_call);
    assert_eq!(choice.source==AutoRouteSource::FlashRouter, why=="accepted");
    let tier = match choice.model.as_str() {
        BIG => "strong", SMALL => "fast", TARGET => "luna",
        _ => panic!("unlisted target"),
    };
    let accepted = receipt.decision.as_ref().is_some_and(|d| d.thinking.is_some());
    assert_eq!(accepted, qualifies && why=="accepted");
    json!({"tier":tier,"thinking":thought,"reason":why,
           "qualified":qualifies,"used":accepted,
           "gate":receipt.decision.is_some_and(|d|d.cost_saving_kept_fast)})
}

fn main() {
    for names in [&[TARGET][..], &[TARGET, "luna-low", "luna-medium", "luna-high"][..], &[BIG][..]] {
        for saving in [false,true] {
            let result = run(names,saving,None);
            assert_eq!(result["reason"], "unpaired");
            assert_eq!(result["thinking"], "high");
            assert_eq!(result["tier"], if names[0]==BIG {"strong"} else {"luna"});
        }
    }
    println!("{}",json!({"unpaired":6}));
    for input in io::stdin().lock().lines() {
        let obj: Value = serde_json::from_str(&input.unwrap()).unwrap();
        let pair = &[BIG,SMALL];
        let response = json!({"answers":obj["answers"]});
        let plain = run(pair,false,Some(response.clone()));
        let saving = run(pair,true,Some(response));
        println!("{}",json!({"id":obj["id"], "dual":plain, "saving":saving}));
    }
}
