// SPDX-License-Identifier: Apache-2.0
//! Local stdio transport for upstream Switchyard. No HTTP or completion client.
use std::collections::BTreeMap;
use std::io::{self, Write};
use std::sync::Arc;

use serde_json::{Value, json};
use switchyard_libsy::{
    Algorithm, Call, ClassifyTrigger, DirectClassifierConfig, LibsyError, LlmClassifierConfig,
    LlmTaskClassifier, PickerMode, RuntimeModels, StageRouter, StageRouterConfig, TargetPool,
    ToolSignals, dimensions_from_signal, drive, score_signal,
};
use switchyard_protocol::{
    Category, DecisionAnswer, DecisionKind, DecisionRequest, DecisionResponse, DecisionValue,
    Metadata, ModelId, Request, WireFormat,
};
use switchyard_translation::decode_request;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const LEVELS: [&str; 3] = ["low", "medium", "high"];

fn models() -> Arc<RuntimeModels> {
    let mut groups = std::collections::HashMap::from([
        (Category::Judge, vec![ModelId::from("open-jev-2b")]),
        (Category::Efficient, vec![ModelId::from("low")]),
        (Category::Capable, vec![ModelId::from("high")]),
        (Category::Any, LEVELS.map(ModelId::from).to_vec()),
    ]);
    for level in LEVELS {
        groups.insert(Category::Named(level.into()), vec![ModelId::from(level)]);
    }
    Arc::new(RuntimeModels::new(groups))
}

fn read() -> io::Result<Option<String>> {
    let mut line = String::new();
    Ok((io::stdin().read_line(&mut line)? != 0).then_some(line))
}

fn send(value: &Value) -> io::Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{value}")?;
    out.flush()
}

// Only move fields visible to mini or explicitly included in the protocol.
// Use a recognized execution-status header for mini's returncode. Retrieval
// results stay attached to their original tool_call_id for libsy filtering.
fn normalize(messages: &[Value]) -> Vec<Value> {
    messages.iter().map(|m| {
        let mut item = json!({"role": m["role"], "content": m["content"]});
        for field in ["tool_calls", "tool_call_id", "is_error"] {
            if let Some(v) = m.get(field) {
                item[field] = v.clone();
            }
        }
        if m["role"] == "tool" {
            let parsed = m["content"].as_str().and_then(|s| serde_json::from_str::<Value>(s).ok());
            let doc = parsed.as_ref().unwrap_or(&m["content"]);
            let code = doc["returncode"].as_i64().or_else(|| m["extra"]["returncode"].as_i64());
            if let Some(status) = code {
                let text = if let Some(output) = doc["output"].as_str() {
                    output.to_owned()
                } else if doc.get("output_head").is_some() || doc.get("output_tail").is_some() {
                    format!("{}\n{}\n", doc["output_head"].as_str().unwrap_or_default(),
                                        doc["output_tail"].as_str().unwrap_or_default())
                } else {
                    m["content"].as_str().unwrap_or_default().to_owned()
                };
                item["content"] = json!(format!("Process exited with code {status}\nOutput:\n{text}"));
            }
        }
        item
    }).collect()
}

fn request(messages: &[Value]) -> Result<Request> {
    let body = json!({"model": "auto", "messages": messages});
    Ok(Request {
        llm_request: decode_request(WireFormat::OpenAiChat, &body)?,
        raw_request: None,
        metadata: Some(Metadata {
            wire_format: Some(WireFormat::OpenAiChat),
            session_id: Some("one-prefix".to_owned()),
            ..Default::default()
        }),
    })
}

fn invalid(message: &str) -> LibsyError {
    LibsyError::InvalidRequest { message: message.to_owned() }
}

// A new StageRouter per input line. Hold state survives the prefix replay only.
async fn stage(input: &[Value]) -> Result<Value> {
    let messages = normalize(input);
    let mut config = StageRouterConfig::new(PickerMode::EfficientFirst, 0.5);
    config.pool = Some(TargetPool::new(LEVELS.map(ModelId::from).to_vec(), vec![])?);
    let algorithm: Arc<dyn Algorithm> = Arc::new(StageRouter::new(config)?);
    let runtime = models();
    let mut decision = None;
    for (index, msg) in messages.iter().enumerate() {
        let opening = decision.is_none() && msg["role"] == "user";
        let after_batch = msg["role"] == "tool"
            && !messages.get(index + 1).is_some_and(|next| next["role"] == "tool");
        if !(opening || after_batch) {
            continue;
        }
        let req = request(&messages[..=index])?;
        let outcome = drive(algorithm.clone(), req, runtime.clone(), |_| async {
            Err(invalid("Stage unexpectedly attempted a model call"))
        }).await?;
        let metadata = outcome.metadata.as_ref().ok_or("missing Stage metadata")?;
        let evidence = metadata.evidence.as_ref().ok_or("missing Stage evidence")?;
        decision = Some(json!({
            "effort": outcome.selected_model_id()?.as_str(),
            "reason": evidence["source"].as_str().ok_or("missing Stage decision source")?,
            "upstream": evidence,
        }));
    }
    let mut result = decision.ok_or("no opening or tool results")?;
    if input.last().is_some_and(|m| m["extra"]["interrupt_type"] == "FormatError") {
        result["reason"] = json!("format_retry");
    }
    // Diagnostics only; a held turn may skip scoring. The selected effort always
    // comes from RoutingOutcome, never a reimplementation of the decision rule.
    let signals = ToolSignals::from_request(&request(&messages)?, None);
    let dims = dimensions_from_signal(&signals);
    result["diagnostics"] = json!({
        "signed_score": score_signal(&signals).score, "severity": signals.severity,
        "repeated": signals.repeated_failure, "depth": signals.turn_depth,
        "compacted": signals.compacted, "results": signals.tool_result_count,
        "spinning": dims.spinning, "exploring": dims.exploring,
        "production": dims.production_intensity,
    });
    Ok(result)
}

// Transport the *actual* Switchyard decision question to an Open-Jev host.
// Nothing in the question, classifier state or answer is appended to mini.
fn prompt(query: &DecisionRequest) -> switchyard_libsy::Result<Value> {
    let q = query.questions.get("route").ok_or_else(|| invalid("missing route question"))?;
    let DecisionKind::Choice { options } = &q.kind else {
        return Err(invalid("expected a choice question"));
    };
    let mut criteria = json!({});
    for option in options {
        criteria[&option.id] = json!(option.description);
    }
    Ok(json!({
        "input": query.input,
        "questions": {"route": {"type": "choice", "instructions": q.instructions, "criteria": criteria}},
    }))
}

fn consult(query: &DecisionRequest) -> switchyard_libsy::Result<String> {
    let body = prompt(query)?;
    send(&body).map_err(|e| LibsyError::external("send Jev question", e))?;
    let line = read().map_err(|e| LibsyError::external("read Jev selection", e))?
        .ok_or_else(|| invalid("missing Jev answer"))?;
    let reply: Value = serde_json::from_str(&line).map_err(|e| LibsyError::external("decode Jev selection", e))?;
    reply["target"].as_str().map(str::to_owned).ok_or_else(|| invalid("missing target"))
}

async fn classifier(messages: &[Value], supplied: Option<String>) -> Result<Value> {
    let config = DirectClassifierConfig {
        options: LEVELS.map(|name| Category::Named(name.into())).to_vec(),
        fail_open: false,
        classify_trigger: ClassifyTrigger::EveryRequest,
        message_hash_fallback: false,
        recent_turn_window: None,
    };
    let algorithm: Arc<dyn Algorithm> = Arc::new(LlmTaskClassifier::new(LlmClassifierConfig::Direct {
        default_target: Category::Named("medium".into()),
        config,
    })?);
    let req = request(&normalize(messages))?;
    let outcome = drive(algorithm, req, models(), |call| {
        let target = supplied.clone();
        async move {
            let Call::Decision(call) = call else {
                return Err(invalid("unexpected completion call"));
            };
            let selected = match target {
                Some(s) => s,
                None => consult(&call.request)?,
            };
            let response = DecisionResponse {
                id: None, model: Some(call.model.clone()),
                answers: BTreeMap::from([("route".into(), DecisionAnswer {
                    value: DecisionValue::Choice { selected, probabilities: None },
                    provider_confidence: None,
                })]),
                usage: Default::default(),
            };
            call.respond(std::future::ready(Ok(response))).await
        }
    }).await?;
    let metadata = outcome.metadata.as_ref().ok_or("missing classifier metadata")?;
    let evidence = metadata.evidence.as_ref().ok_or("missing classifier evidence")?;
    Ok(json!({
        "effort": outcome.selected_model_id()?.as_str(),
        "reason": evidence["source"].as_str().ok_or("missing classifier source")?,
        "upstream": evidence,
    }))
}

async fn run(mode: &str, line: &str) -> Result<Value> {
    let input: Value = serde_json::from_str(line)?;
    let messages = input.as_array().or_else(|| input["messages"].as_array()).ok_or("expected messages array")?;
    match mode {
        "stage" => stage(messages).await,
        "classifier" => classifier(messages, input.get("target").and_then(Value::as_str).map(str::to_owned)).await,
        _ => Err("specify stage or classifier".into()),
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let mode = std::env::args().nth(1).unwrap_or_else(|| "stage".into());
    while let Some(line) = read()? {
        match run(&mode, &line).await {
            Ok(value) => send(&value)?,
            Err(e) => send(&json!({"error":e.to_string()}))?,
        }
    }
    Ok(())
}
