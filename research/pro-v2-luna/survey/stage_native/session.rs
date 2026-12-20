// SPDX-License-Identifier: Apache-2.0
// Compiled in the same module as the frozen stage05.rs host by session_build.py.
// One serial process per episode. No API credentials, grade or model access.
struct Episode {
    id: Option<String>,
    sequence: u64,
    algorithm: Arc<dyn Algorithm>,
    runtime: Arc<RuntimeModels>,
    history: Vec<Value>,
}

impl Episode {
    fn new() -> Result<Self> {
        let mut config = StageRouterConfig::new(PickerMode::EfficientFirst, 0.5);
        config.pool = Some(TargetPool::new(LEVELS.map(ModelId::from).to_vec(), vec![])?);
        Ok(Self {
            id: None,
            sequence: 0,
            algorithm: Arc::new(StageRouter::new(config)?),
            runtime: models(),
            history: Vec::new(),
        })
    }

    // Only accept one real decision boundary. A format correction is part of the
    // next delta and must never independently consume an upstream hold turn.
    fn check_delta(&self, mut delta: &[Value]) -> Result<()> {
        if self.id.is_none() {
            if let [system, user] = delta
                && system["role"] == "system"
                && user["role"] == "user"
                && user["extra"]["interrupt_type"].is_null()
            {
                return Ok(());
            }
            return Err("expected the original mini opening".into());
        }
        while let Some(m) = delta.first()
            && m["role"] == "user"
            && m["extra"]["interrupt_type"] == "FormatError"
        {
            delta = &delta[1..];
        }
        let (assistant, results) = delta.split_first().ok_or("no invocation")?;
        let calls = assistant["tool_calls"].as_array().ok_or("missing tool calls")?;
        if assistant["role"] != "assistant" || results.is_empty() || results.len() != calls.len() {
            return Err("not exactly one complete tool batch".into());
        }
        let mut ids = std::collections::HashSet::new();
        for (call, result) in calls.iter().zip(results) {
            let id = call["id"].as_str().ok_or("missing call id")?;
            if id.is_empty() || !ids.insert(id) || result["role"] != "tool" || result["tool_call_id"] != id {
                return Err("duplicate or mismatched tool call".into());
            }
        }
        Ok(())
    }

    async fn next(&mut self, frame: &Value) -> Result<Value> {
        let id = frame["session"].as_str().ok_or("missing session id")?;
        if id.len() != 32 || !id.bytes().all(|c| c.is_ascii_hexdigit())
            || self.id.as_ref().is_some_and(|previous| id != previous)
            || frame["sequence"].as_u64() != Some(self.sequence)
        {
            return Err("session or sequence mismatch".into());
        }
        let delta = frame["append"].as_array().ok_or("missing message delta")?;
        self.check_delta(delta)?;
        self.history.extend(normalize(delta));
        let req = request(&self.history)?;
        let signals = ToolSignals::from_request(&req, None);
        let dims = dimensions_from_signal(&signals);
        let outcome = drive(self.algorithm.clone(), req, self.runtime.clone(), |_| async {
            Err(invalid("Stage unexpectedly attempted a model call"))
        }).await?;
        let metadata = outcome.metadata.as_ref().ok_or("missing Stage metadata")?;
        let evidence = metadata.evidence.as_ref().ok_or("missing Stage evidence")?;
        self.id = Some(id.to_owned());
        self.sequence += 1;
        Ok(json!({
            "session": id, "drives": self.sequence, "messages": self.history.len(),
            "decision": {
                "effort": outcome.selected_model_id()?.as_str(),
                "reason": evidence["source"].as_str().ok_or("missing Stage decision source")?,
                "upstream": evidence,
                "diagnostics": {
                    "signed_score": score_signal(&signals).score, "severity": signals.severity,
                    "repeated": signals.repeated_failure, "depth": signals.turn_depth,
                    "compacted": signals.compacted, "results": signals.tool_result_count,
                    "spinning": dims.spinning, "exploring": dims.exploring,
                    "production": dims.production_intensity,
                }
            }
        }))
    }
}

#[tokio::main(flavor = "current_thread")]
pub async fn serve() -> Result<()> {
    let mut episode = Episode::new()?;
    while let Some(line) = read()? {
        let frame: Value = serde_json::from_str(&line)?;
        match episode.next(&frame).await {
            Ok(value) => send(&value)?,
            Err(_) => {
                // Returning after the first invalid batch guarantees that this
                // process cannot be reused with partially applied history.
                send(&json!({"error":"invalid Stage session frame"}))?;
                break;
            }
        }
    }
    Ok(())
}
