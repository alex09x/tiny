// Tiny — native prod-code plugin
// Copyright (c) Alexander Panasenko
// Contact: alex@prod.codes
// Author: https://prod.codes/about/
// Project: https://github.com/alex09x/tiny

//! Follow the installed client's placement and restrict the session to that worker.
use anyhow::{Context, Result, ensure};
use engine::cluster::{self, Endpoint, NodePolicy, PinInputs, PinMode};
use serde_json::Value;
use std::{
    env, fs,
    net::SocketAddr,
    path::{Path, PathBuf},
    process::Command,
};

pub fn select(root: &Path) -> Result<SocketAddr> {
    let cli = env::var_os("TINY_PROD_CODE_CLI").context("Missing host CLI")?;
    ensure!(Path::new(&cli).is_absolute(), "Expected absolute CLI path");
    let status = Command::new(cli)
        .args(["status", "--json"])
        .current_dir(root)
        .output()?;
    ensure!(status.status.success(), "prod-code status failed");
    let state: Value = serde_json::from_slice(&status.stdout)?;
    let remote: SocketAddr = state["remote"]
        .as_str()
        .context("No selected worker")?
        .parse()?;
    ensure!(
        state["healthy"] == true,
        "Selected prod-code worker is unhealthy"
    );
    let mut name = remote.to_string();
    if remote.ip().is_loopback()
        && let Some(home) = env::var_os("HOME")
    {
        let directory = PathBuf::from(home).join(".prod-code/nodes");
        let registry = directory.join("workers.json");
        if registry.exists() {
            let workers: Vec<Value> = serde_json::from_slice(&fs::read(registry)?)?;
            if let Some(worker) = workers.iter().find(|w| w["id"] == remote.port()) {
                name = worker["name"]
                    .as_str()
                    .context("Missing registered worker name")?
                    .to_owned();
                cluster::name_workers(vec![(name.clone(), remote)]);
                cluster::coordinator::register(directory.join("control.sock"))?;
                let socket = directory.join(format!("{}.sock", remote.port()));
                prod_code_protocol::transport::install_worker_routes([(remote, socket)].into());
            }
        }
    }
    let id = engine::sync::workspace_identity(root);
    let policy = NodePolicy {
        mode: PinMode::Strict,
        endpoints: vec![Endpoint {
            name,
            addrs: vec![remote],
        }],
        source: "prod-code status".into(),
    };
    cluster::set_pin_inputs(PinInputs {
        root: Some(root.to_owned()),
        ..Default::default()
    });
    cluster::set_routing_with_policy(vec![remote], id.base.unwrap_or(id.name), policy);
    Ok(remote)
}
