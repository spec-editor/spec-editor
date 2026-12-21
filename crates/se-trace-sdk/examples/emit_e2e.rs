//! Minimal E2E helper binary for `se-trace-sdk` live integration tests.
//!
//! @implements COM-3163
//! @implements COM-3163.emit_multilang_runtime_trace

use se_trace_sdk::Tracer;
use std::env;

se_trace_sdk::implements_module!("COM-3163");

fn main() {
    let element_id = env::var("SPEC_EDITOR_E2E_ELEMENT").unwrap_or_else(|_| "MOD-004".to_owned());
    let operation =
        env::var("SPEC_EDITOR_E2E_OP").unwrap_or_else(|_| "rust_sdk_op".to_owned());
    let mode = env::var("SPEC_EDITOR_E2E_MODE").unwrap_or_default();

    if mode == "attached_and_noop" {
        let noop = Tracer::noop();
        assert!(noop.is_noop(), "expected Tracer::noop() to be unattached");
        let noop_res = noop.trace_op(&element_id, "rust_noop_op", || "rust-noop");
        assert_eq!(noop_res, "rust-noop");
        assert_eq!(noop.delivered_events(), 0);
        noop.shutdown();

        let tracer = Tracer::from_env();
        assert!(
            !tracer.is_noop(),
            "expected se-trace-sdk to discover a live receiver endpoint"
        );
        let result = tracer.trace_op(&element_id, "rust_outer_op", || {
            let mut inner = tracer.span(&element_id, &operation);
            inner.set_payload(serde_json::json!({ "step": "attached" }));
            inner.finish();
            "rust-ok"
        });
        assert_eq!(result, "rust-ok");
        tracer.shutdown();
        assert!(
            tracer.delivered_events() >= 2,
            "expected at least 2 delivered Rust SDK events, got {}",
            tracer.delivered_events()
        );
        return;
    }

    let tracer = Tracer::from_env();
    assert!(
        !tracer.is_noop(),
        "expected se-trace-sdk to discover a live receiver endpoint"
    );
    let result = tracer.trace_op(&element_id, &operation, || "rust-ok");
    assert_eq!(result, "rust-ok");
    tracer.shutdown();
}
