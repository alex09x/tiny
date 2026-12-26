// Tiny — native prod-code plugin
// Copyright (c) Alexander Panasenko
// Contact: alex@prod.codes
// Author: https://prod.codes/about/
// Project: https://github.com/alex09x/tiny

//! A persistent local worker. The pipe carries operations and events, not JSON-RPC.
mod route;
mod workflow;
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{
    env,
    io::{self, BufRead, Write},
    net::SocketAddr,
    path::Path,
    time::Duration,
};

const TOOLS: &[&str] = &[
    "code_definition",
    "code_references",
    "code_callers",
    "code_callees",
    "code_implementations",
    "code_supertypes",
    "code_symbols",
    "code_outline",
    "code_type_at",
    "code_structural_search",
    "code_slice",
    "code_source",
    "code_search",
    "code_grep",
    "code_validate_edits",
    "code_workflow",
];
const STEPS: &[&str] = &[
    "grep",
    "read",
    "plan_checks",
    "verify_changed",
    "preview",
    "apply",
    "rollback",
    "code_grep",
    "code_search",
    "code_callers",
    "code_callees",
];

fn send(packet: Value) -> Result<()> {
    let mut out = io::stdout().lock();
    serde_json::to_writer(&mut out, &packet)?;
    out.write_all(b"\n")?;
    out.flush()?;
    Ok(())
}

fn check(root: &Path, op: &str, args: &Value) -> Result<()> {
    ensure!(
        TOOLS.contains(&op) && args.is_object(),
        "Unsupported native operation"
    );
    ensure!(
        args.get("workspace").is_none() && args.get("also_in").is_none(),
        "One checkout per session"
    );
    if op == "code_workflow" {
        let steps = args["steps"].as_array().context("Expected a workflow")?;
        ensure!(!steps.is_empty() && steps.len() <= 16, "Invalid step count");
        for step in steps {
            let kind = step["tool"].as_str().context("Missing step kind")?;
            ensure!(STEPS.contains(&kind), "Unsupported workflow step");
            if matches!(kind, "apply" | "rollback" | "verify_changed") {
                ensure!(
                    root.join(".git").is_file() && args["apply"] == true,
                    "Requires a linked worktree"
                );
            }
        }
    }
    Ok(())
}

async fn execute(remote: SocketAddr, root: &Path, id: u64, op: &str, args: Value) -> Result<Value> {
    let pending = engine::execute_tool(remote, root, op, args);
    tokio::pin!(pending);
    let mut ticks = tokio::time::interval(Duration::from_secs(10));
    ticks.tick().await;
    let result = loop {
        tokio::select! {
            value=&mut pending=>break value?,
            _=ticks.tick()=>send(json!({"event":"waiting","id":id}))?,
        }
    };
    let text = if result.structured_content.is_none() || result.is_error {
        result
            .content
            .into_iter()
            .map(|engine::protocol::McpContentItem::Text { text }| text)
            .collect::<Vec<_>>()
            .join("\n")
    } else {
        String::new()
    };
    Ok(
        json!({"event":"result","id":id,"failed":result.is_error,"text":text,"data":result.structured_content}),
    )
}

async fn run(remote: SocketAddr, root: &Path, id: u64, op: &str, mut args: Value) -> Result<Value> {
    check(root, op, &args)?;
    if op == "code_workflow" && workflow::independent(&args) {
        return workflow::reads(remote, root, id, args).await;
    }
    if op == "code_workflow" {
        workflow::limits(&mut args);
    }
    execute(remote, root, id, op, args).await
}

#[tokio::main(worker_threads = 2)]
async fn main() -> Result<()> {
    let root = env::current_dir()?.canonicalize()?;
    let (remote, idle_checks) = match route::select(&root) {
        Ok(selected) => selected,
        Err(error) => {
            send(json!({"event":"unavailable","reason":"placement"}))?;
            return Err(error);
        }
    };
    send(json!({"event":"ready","abi":1,"tools":TOOLS,"idle_checks":idle_checks}))?;
    let mut last = 0;
    for line in io::stdin().lock().lines() {
        let packet: Value = serde_json::from_str(&line?)?;
        let id = packet["id"].as_u64().context("Missing request ID")?;
        ensure!(id > last, "Out of order request");
        last = id;
        let op = packet["op"].as_str().context("Missing operation")?;
        let answer = run(remote, &root, id, op, packet["args"].clone())
            .await
            .unwrap_or_else(|err| {
                json!({
                    "event":"result","id":id,"failed":true,"text":format!("{err:#}")
                })
            });
        send(answer)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_authorized_operations() {
        let root = Path::new("/missing");
        assert!(check(root, "code_search", &json!({"query":"a"})).is_ok());
        for bad in [
            "code_exec",
            "code_report_issue",
            "code_sync",
            "code_test",
            "code_pull",
        ] {
            assert!(check(root, bad, &json!({})).is_err());
            assert!(check(root, "code_workflow", &json!({"steps":[{"tool":bad}]})).is_err());
        }
        assert!(
            check(
                root,
                "code_workflow",
                &json!({"steps":[{"tool":"apply"}],"apply":true})
            )
            .is_err()
        );
        assert!(check(root, "code_definition", &json!({"workspace":"other"})).is_err());
    }
}
