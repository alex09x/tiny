// Tiny — native prod-code plugin
// Copyright (c) Alexander Panasenko
// Contact: alex@prod.codes
// Author: https://prod.codes/about/
// Project: https://github.com/alex09x/tiny

//! Keep the default placement and the CLI's allowed workers distinct.
use anyhow::{Context, Result, ensure};
use engine::cluster::{self, Endpoint, NodePolicy, PinInputs, PinMode};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    env, fs,
    net::SocketAddr,
    path::{Path, PathBuf},
    process::Command,
};

fn pool(remote: SocketAddr, cluster: &Value) -> Vec<SocketAddr> {
    let Some(nodes) = cluster["nodes"].as_array() else {
        return vec![remote];
    };
    let mut allowed = Vec::new();
    for node in nodes {
        let Some(addr) = node["remote"].as_str().and_then(|a| a.parse().ok()) else {
            return vec![remote];
        };
        if !allowed.contains(&addr) {
            allowed.push(addr);
        }
    }
    // placed_on may describe an earlier cached placement even under an
    // explicit pin. Never add that address or expand an inconsistent list.
    if allowed.contains(&remote) {
        allowed
    } else {
        vec![remote]
    }
}

fn policy(nodes: &[SocketAddr]) -> NodePolicy {
    NodePolicy {
        mode: if nodes.len() == 1 {
            PinMode::Strict
        } else {
            PinMode::Listed
        },
        endpoints: nodes
            .iter()
            .map(|addr| Endpoint {
                name: addr.to_string(),
                addrs: vec![*addr],
            })
            .collect(),
        source: "prod-code cluster".into(),
    }
}

// The selected gateway can lag behind the installed CLI during a rollout.
// A check moved to an older worker can also report idle-timeout-unsupported.
fn supports_idle(state: &Value) -> bool {
    let Some(version) = state["version"].as_str() else {
        return false;
    };
    let mut parts = version.split('.').map(str::parse::<u32>);
    match (parts.next(), parts.next(), parts.next(), parts.next()) {
        (Some(Ok(major)), Some(Ok(minor)), Some(Ok(_)), None) => (major, minor) >= (0, 8),
        _ => false,
    }
}

pub fn select(root: &Path) -> Result<(SocketAddr, bool)> {
    let cli = env::var_os("TINY_PROD_CODE_CLI").context("Missing host CLI")?;
    ensure!(Path::new(&cli).is_absolute(), "Expected absolute CLI path");
    let status = Command::new(&cli)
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
    let advertised = Command::new(&cli)
        .args(["cluster", "--json"])
        .current_dir(root)
        .output()
        .ok()
        .filter(|out| out.status.success())
        .and_then(|out| serde_json::from_slice(&out.stdout).ok())
        .unwrap_or(Value::Null);
    let nodes = pool(remote, &advertised);
    if nodes.iter().any(|addr| addr.ip().is_loopback())
        && let Some(home) = env::var_os("HOME")
    {
        let directory = PathBuf::from(home).join(".prod-code/nodes");
        let registry = directory.join("workers.json");
        if registry.exists() {
            let workers: Vec<Value> = serde_json::from_slice(&fs::read(registry)?)?;
            let mut names = Vec::new();
            let mut routes = BTreeMap::new();
            for addr in &nodes {
                if addr.ip() != std::net::Ipv4Addr::LOCALHOST {
                    continue;
                }
                if let Some(worker) = workers.iter().find(|w| w["id"] == addr.port()) {
                    let name = worker["name"]
                        .as_str()
                        .context("Missing registered worker name")?;
                    names.push((name.to_owned(), *addr));
                    routes.insert(*addr, directory.join(format!("{}.sock", addr.port())));
                }
            }
            if !routes.is_empty() {
                cluster::name_workers(names);
                cluster::coordinator::register(directory.join("control.sock"))?;
                prod_code_protocol::transport::install_worker_routes(routes);
            }
        }
    }
    let id = engine::sync::workspace_identity(root);
    let policy = policy(&nodes);
    cluster::set_pin_inputs(PinInputs {
        root: Some(root.to_owned()),
        listed: Some(nodes.clone()),
        ..Default::default()
    });
    cluster::set_routing_with_policy(nodes, id.base.unwrap_or(id.name), policy);
    Ok((remote, supports_idle(&state)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn use_the_selected_gateway_version_for_idle_checks() {
        for version in ["0.8.0", "0.8.1", "0.10.0", "1.0.0"] {
            assert!(supports_idle(&json!({"version": version})));
        }
        for version in ["0.7.4", "0.7.5", "", "unknown", "0.8", "0.8.0-rc1"] {
            assert!(!supports_idle(&json!({"version": version})));
        }
        assert!(!supports_idle(&json!({"client_version": "0.8.0"})));
    }

    #[test]
    fn a_default_can_use_a_different_language_worker() {
        let a = SocketAddr::from(([127, 0, 0, 1], 101));
        let b = SocketAddr::from(([127, 0, 0, 1], 102));
        let nodes = pool(
            a,
            &json!({"nodes":[{"remote":a},{"remote":b},{"remote":a}]}),
        );
        assert_eq!(nodes, vec![a, b]);
        assert_eq!(policy(&nodes).mode, PinMode::Listed);
        assert_eq!(policy(&nodes).alternatives(a), vec![b]);
        assert!(!policy(&nodes).allows(SocketAddr::from(([127, 0, 0, 1], 103))));
    }
    #[test]
    fn an_explicit_worker_cannot_be_overridden_by_cached_placement() {
        let a = SocketAddr::from(([127, 0, 0, 1], 101));
        let b = SocketAddr::from(([127, 0, 0, 1], 102));
        for view in [
            json!({"nodes":[{"remote":a}],"placed_on":b}),
            json!({"nodes":[{"remote":b}]}),
            Value::Null,
            json!({"nodes":[{"remote":a},{"remote":"bad"}]}),
        ] {
            let nodes = pool(a, &view);
            assert_eq!(nodes, vec![a]);
            assert_eq!(policy(&nodes).mode, PinMode::Strict);
            assert!(!policy(&nodes).allows(b));
        }
    }
}
