// Tiny — native prod-code plugin
// Copyright (c) Alexander Panasenko
// Contact: alex@prod.codes
// Author: https://prod.codes/about/
// Project: https://github.com/alex09x/tiny

use std::process::{Command, Stdio};

#[test]
fn refuses_to_guess_a_worker_or_spawn_a_server() {
    let output = Command::new(env!("CARGO_BIN_EXE_tiny-prod-code"))
        .env_remove("TINY_PROD_CODE_CLI")
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert_eq!(
        serde_json::from_slice::<serde_json::Value>(&output.stdout).unwrap()["event"],
        "unavailable"
    );
    assert!(String::from_utf8_lossy(&output.stderr).contains("Missing host CLI"));
}
