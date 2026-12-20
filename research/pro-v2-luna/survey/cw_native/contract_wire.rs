// Included after the experiment's main.rs prelude and pinned System One checks.
// Decoding, full envelope validation and choice validation all use upstream code.
mod model_routing {
    pub use super::validated_choice;
}

fn inspect(body: &Value, received: &Value) -> Value {
    let reply: SystemOneResponse = serde_json::from_str(&received.to_string()).expect("response");
    let full = valid_decision_response(body, &reply);
    let mut checks = serde_json::Map::new();
    for (name, question) in body["questions"].as_object().unwrap() {
        if question["type"] != "choice" {
            continue;
        }
        let options: Vec<_> = question["criteria"].as_object().unwrap()
            .keys().map(String::as_str).collect();
        let checked = validated_choice(reply.answers.get(name), &options);
        checks.insert(name.clone(), checked.map_or(Value::Null, |v| json!({
            "choice": v.choice, "bp": v.probabilities_bp,
            "confidence": v.confidence_bp, "abstained": v.abstained
        })));
    }
    json!({
        "full": full,
        "answers_count": reply.answers.len(),
        "identity_rejected": reply.answers_validated == Some(false),
        "model_present": received.get("model").is_some(),
        "usage_present": received.get("usage").is_some(),
        "usage_complete": reply.usage.is_some_and(|u| u.complete),
        "checks": checks,
    })
}

fn main() {
    let mut rows = io::stdin().lock().lines();
    // A historical reply can also be checked when only its question set survives.
    let header: Value = serde_json::from_str(&rows.next().unwrap().unwrap()).unwrap();
    for line in rows {
        let row: Value = serde_json::from_str(&line.unwrap()).unwrap();
        let result = if header["mode"] == "protocol" {
            // Caller supplies both objects. Never synthesize the response identity or billing.
            let body = &row["request"];
            let valid = valid_decision_request(body)
                && serde_json::to_vec(body).unwrap().len() <= DECISION_REQUEST_MAX_BYTES;
            let response = if valid && row["response"].is_object() {
                inspect(body, &row["response"])
            } else {
                Value::Null
            };
            json!({"request_valid": valid, "response": response})
        } else if header["mode"] == "requests" {
            assert_eq!(row["op"], "request");
            let body = route(&row).expect("original Rust request");
            assert!(serde_json::to_vec(&body).unwrap().len() <= DECISION_REQUEST_MAX_BYTES);
            json!({"valid": valid_decision_request(&body), "body": body})
        } else {
            assert_eq!(header["mode"], "replies");
            let questions = row.get("native").unwrap_or(&header["contract"]);
            assert_eq!(questions["questions"], header["contract"]["questions"]);
            json!({
                "id": row["judge"]["id"],
                "judge": inspect(questions, &row["judge"]),
                "policy": inspect(questions, &row["policy"]),
                "local_request": row.get("local").map(valid_decision_request),
            })
        };
        println!("{result}");
    }
}
