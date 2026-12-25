// Tiny — native prod-code plugin
// Copyright (c) Alexander Panasenko
// Contact: alex@prod.codes
// Author: https://prod.codes/about/
// Project: https://github.com/alex09x/tiny

//! Stream independent read steps. A transaction, verification or dependency
//! graph belongs to the engine as a unit and must never be split or replayed.
use super::*;
use std::time::Instant;

pub fn limits(args: &mut Value) {
    let mut limit = if args["apply"] == true {
        120_000
    } else {
        60_000
    };
    if let Some(steps) = args["steps"].as_array_mut() {
        for step in steps {
            if step["tool"] == "verify_changed" {
                limit = 600_000;
                step["args"]["timeout_secs"] = json!(540);
            }
        }
    }
    args["timeout_ms"] = json!(limit);
}

pub fn independent(args: &Value) -> bool {
    if args.get("apply").is_some() || args["structured"] != true {
        return false;
    }
    let (Some(steps), Some(outputs)) = (args["steps"].as_array(), args["outputs"].as_array())
    else {
        return false;
    };
    steps.len() > 1
        && outputs.len() == steps.len()
        && steps.iter().zip(outputs).all(|(s, out)| {
            s["on_error"] == "continue"
                && s["id"] == *out
                && s.get("when").is_none()
                && s.get("for_each").is_none()
                && matches!(
                    s["tool"].as_str(),
                    Some(
                        "code_search"
                            | "code_grep"
                            | "code_callers"
                            | "code_callees"
                            | "grep"
                            | "read"
                            | "plan_checks"
                    )
                )
                && (s["args"].as_object().is_some_and(|a| {
                    a.values().all(|v| {
                        !v.is_object()
                            && v.as_array()
                                .is_none_or(|items| items.iter().all(Value::is_string))
                    })
                }) || s["tool"] == "read" && s["args"].get("range").is_some()
                    || s["tool"] == "plan_checks"
                        && s["args"]["files"] == json!([{"$ref":"body#/path"}]))
        })
}

pub async fn reads(remote: SocketAddr, root: &Path, id: u64, args: Value) -> Result<Value> {
    let steps = args["steps"].as_array().context("Missing steps")?;
    let mut rows = vec![];
    let mut path = None;
    let mut partial = false;
    let mut remaining = args["max_bytes"].as_u64().unwrap_or(65536).min(1 << 20);
    for (n, original) in steps.iter().enumerate() {
        let mut step = original.clone();
        let key = &original["id"];
        let op = &original["tool"];
        let start = Instant::now();
        let needs_file =
            op == "plan_checks" && step["args"]["files"] == json!([{"$ref":"body#/path"}]);
        let mut row = json!({"id":key,"status":"skipped"});
        if !needs_file || path.is_some() {
            if needs_file {
                step["args"]["files"] = json!([path]);
            }
            let one = json!({"structured":true,"steps":[step],"outputs":[key],"max_bytes":65536,"timeout_ms":60000});
            let result = execute(remote, root, id, "code_workflow", one).await;
            row = match result {
                Ok(answer) if answer["data"]["steps"][0].is_object() => {
                    answer["data"]["steps"][0].clone()
                }
                _ => json!({"id":key,"status":"error","error":"Read step unavailable"}),
            };
            let size = row.to_string().len() as u64;
            if size > remaining {
                row = json!({"id":key,"status":"error","error":"Output limit reached"});
            } else {
                remaining -= size;
            }
        }
        if key == "body" && row["status"] == "ok" {
            path = row["value"]["path"].as_str().map(str::to_owned);
        }
        partial |= row["status"] != "ok";
        send(
            json!({"event":"step","id":id,"step":op,"done":n+1,"total":steps.len(),
                    "status":row["status"],"ms":start.elapsed().as_millis()}),
        )?;
        rows.push(row);
    }
    Ok(json!({"event":"result","id":id,"failed":false,"data":{
        "steps":rows, "status":if partial {"partial"} else {"complete"}, "truncated":false
    }}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn command_limit_is_independent_of_pipe_wait() {
        let mut plan = json!({"steps":[{"tool":"verify_changed","args":{"timeout_secs":140}}],"timeout_ms":3500});
        limits(&mut plan);
        assert_eq!(plan["timeout_ms"], 600_000);
        assert_eq!(plan["steps"][0]["args"]["timeout_secs"], 540);
    }
    #[test]
    fn never_split_edits_or_unknown_dependencies() {
        let read = json!({"tool":"read","id":"a","args":{"path":"a"},"on_error":"continue"});
        let mut second = read.clone();
        second["id"] = json!("b");
        let mut args = json!({"steps":[read,second],"structured":true,"outputs":["a","b"]});
        assert!(independent(&args));
        args["steps"][1]["args"]["path"] = json!({"$ref":"a#/path"});
        assert!(!independent(&args));
        args["steps"][1]["tool"] = json!("apply");
        args["apply"] = json!(true);
        assert!(!independent(&args));
    }
}
