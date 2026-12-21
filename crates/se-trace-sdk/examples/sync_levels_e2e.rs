//! E2E helper binary exercising `se-trace-sdk` trace-level sync from `se-server`,
//! short local TTL caching, level-based filtering in `Tracer::emit`, and non-blocking
//! fallback when unattached.
//!
//! @implements COM-3195
//! @implements COM-3195.sync_rust_trace_levels

use se_trace_sdk::{TraceEvent, Tracer, TracerConfig};
use std::{
    env, fs,
    path::PathBuf,
    thread,
    time::{Duration, Instant},
};

se_trace_sdk::implements_module!("COM-3195");

fn main() {
    let el_a = env::var("SPEC_EDITOR_E2E_ELEMENT_A").unwrap_or_else(|_| "MOD-004".to_owned());
    let el_b = env::var("SPEC_EDITOR_E2E_ELEMENT_B").unwrap_or_else(|_| "MOD-005".to_owned());
    let unattached_dir = PathBuf::from(
        env::var("SPEC_EDITOR_E2E_UNATTACHED_DIR")
            .expect("SPEC_EDITOR_E2E_UNATTACHED_DIR is required"),
    );
    let phase1_done = PathBuf::from(
        env::var("SPEC_EDITOR_E2E_PHASE1_DONE").expect("SPEC_EDITOR_E2E_PHASE1_DONE is required"),
    );
    let phase2_ready = PathBuf::from(
        env::var("SPEC_EDITOR_E2E_PHASE2_READY").expect("SPEC_EDITOR_E2E_PHASE2_READY is required"),
    );

    // 1. Unattached / no-op fallback must never block or perform network I/O.
    let unattached_started = Instant::now();
    let noop_tracer = Tracer::noop();
    assert!(noop_tracer.is_noop());
    assert_eq!(noop_tracer.sync_rust_trace_levels().unwrap(), 0);
    noop_tracer.maybe_sync_trace_levels();
    assert!(!noop_tracer.emit(TraceEvent::new(&el_a, "noop_op", "op/finished")));

    let unattached_project_tracer = Tracer::new(TracerConfig::from_project(&unattached_dir));
    assert!(unattached_project_tracer.is_noop());
    assert_eq!(
        unattached_project_tracer.sync_rust_trace_levels().unwrap(),
        0
    );
    unattached_project_tracer.maybe_sync_trace_levels();
    assert!(!unattached_project_tracer.emit(TraceEvent::new(
        &el_a,
        "unattached_project_op",
        "op/finished"
    )));
    assert!(
        unattached_started.elapsed() < Duration::from_millis(500),
        "unattached tracer blocked unexpectedly"
    );

    // 2. Attached discovery via SPEC_EDITOR_PROJECT (receiver.json) + short local TTL cache.
    let cache_ttl = Duration::from_millis(600);
    let cfg = TracerConfig {
        level_cache_ttl: cache_ttl,
        flush_interval: Duration::from_millis(30),
        ..Default::default()
    };
    let tracer = Tracer::new(cfg);
    assert!(
        !tracer.is_noop(),
        "expected se-trace-sdk to attach to running se-server"
    );

    let synced_count = tracer
        .sync_rust_trace_levels()
        .expect("initial sync_rust_trace_levels from se-server");
    assert!(
        synced_count >= 2,
        "expected at least 2 synced overrides, got {synced_count}"
    );
    assert_eq!(tracer.get_trace_level(&el_a), "debug");
    assert_eq!(tracer.get_trace_level(&el_b), "error");

    // Phase 1 emissions filtered by synced levels (el_a=debug, el_b=error).
    assert!(
        tracer.emit(
            TraceEvent::new(&el_a, "rust_p1_a_debug_allowed", "op/finished")
                .with_level("debug")
                .with_outcome("ok")
        )
    );
    assert!(
        !tracer.emit(
            TraceEvent::new(&el_a, "rust_p1_a_trace_suppressed", "op/finished")
                .with_level("trace")
                .with_outcome("ok")
        )
    );
    assert!(
        !tracer.emit(
            TraceEvent::new(&el_b, "rust_p1_b_info_suppressed", "op/finished")
                .with_level("info")
                .with_outcome("ok")
        )
    );
    assert!(
        tracer.emit(
            TraceEvent::new(&el_b, "rust_p1_b_error_allowed", "op/failed")
                .with_level("error")
                .with_outcome("error")
        )
    );
    assert!(tracer.flush(Duration::from_secs(5)));

    // Refresh cache timestamp right before signaling Python to mutate set_trace on se-server.
    assert!(tracer.sync_rust_trace_levels().unwrap() >= 2);
    let sync_clock = Instant::now();
    fs::write(&phase1_done, b"ok").expect("write phase1_done");

    let wait_deadline = Instant::now() + Duration::from_secs(10);
    while !phase2_ready.is_file() {
        assert!(
            Instant::now() < wait_deadline,
            "timed out waiting for phase2_ready"
        );
        thread::sleep(Duration::from_millis(10));
    }

    // While still well inside the 600ms local cache TTL, maybe_sync_trace_levels
    // must serve cached levels without a round-trip.
    if sync_clock.elapsed() < Duration::from_millis(450) {
        tracer.maybe_sync_trace_levels();
        assert_eq!(tracer.get_trace_level(&el_a), "debug");
        assert_eq!(tracer.get_trace_level(&el_b), "error");
    }

    // Wait until local TTL has expired, then trigger TTL-gated refresh.
    let target_wait = cache_ttl + Duration::from_millis(80);
    if let Some(rem) = target_wait.checked_sub(sync_clock.elapsed()) {
        thread::sleep(rem);
    }
    tracer.maybe_sync_trace_levels();

    assert_eq!(tracer.get_trace_level(&el_a), "warn");
    assert_eq!(tracer.get_trace_level(&el_b), "debug");

    // Phase 2 emissions filtered by updated live overrides (el_a=warn, el_b=debug).
    assert!(
        !tracer.emit(
            TraceEvent::new(&el_a, "rust_p2_a_debug_suppressed", "op/finished")
                .with_level("debug")
                .with_outcome("ok")
        )
    );
    assert!(
        !tracer.emit(
            TraceEvent::new(&el_a, "rust_p2_a_info_suppressed", "op/finished")
                .with_level("info")
                .with_outcome("ok")
        )
    );
    assert!(
        tracer.emit(
            TraceEvent::new(&el_a, "rust_p2_a_warn_allowed", "op/finished")
                .with_level("warn")
                .with_outcome("ok")
        )
    );
    assert!(
        tracer.emit(
            TraceEvent::new(&el_b, "rust_p2_b_debug_allowed", "op/finished")
                .with_level("debug")
                .with_outcome("ok")
        )
    );
    assert!(tracer.suppressed_events() >= 4);
    assert!(tracer.flush(Duration::from_secs(5)));
    tracer.shutdown();
}
