//! Standalone multi-threaded tokio `se-loop` binary.
//!
//! Usage:
//!   se-loop --project /path/to/project [--max-slots 24] [--queue-dir /path]
//!           [--state-dir /path] [--poll-ms 50] [--max-load 32.0] [--exit-when-idle]
//!           [--redis-url redis://127.0.0.1:6379] [--redis-initial-backoff-ms 100]
//!           [--redis-max-backoff-ms 5000] [--redis-max-attempts 10]
//!           [--redis-connect-timeout-ms 1000] [--idle-stop-minutes 0]
//!           [--resident-config /path/to/resident_slots.json]
//!
//! @implements COM-3072
//! @implements COM-3119

use se_loop::{
    LoopConfig, RedisBackoffConfig, ResidentSlotSpec, run_execution_loop_native,
    run_execution_loop_with_config,
};
use std::{fs, path::PathBuf};

/// @implements COM-3072
/// @implements COM-3119
#[tokio::main(flavor = "multi_thread")]
async fn main() {
    let mut project: Option<PathBuf> =
        std::env::var_os("SPEC_EDITOR_PROJECT_PATH").map(PathBuf::from);
    let mut max_slots: usize = 24;
    let mut poll_ms: u64 = 50;
    let mut max_load: Option<f64> = None;
    let mut queue_dir: Option<PathBuf> = None;
    let mut state_dir: Option<PathBuf> = None;
    let mut exit_when_idle = false;
    let mut idle_stop_minutes: u64 = 30;
    let mut redis_url: Option<String> = None;
    let mut redis_initial_backoff_ms: u64 = 100;
    let mut redis_max_backoff_ms: u64 = 5_000;
    let mut redis_max_attempts: usize = 10;
    let mut redis_connect_timeout_ms: u64 = 1_000;
    let mut resident_config_path: Option<PathBuf> = None;
    let mut custom_flags = false;

    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--project" => {
                if let Some(v) = args.next() {
                    project = Some(PathBuf::from(v));
                }
            }
            "--max-slots" => {
                if let Some(v) = args.next()
                    && let Ok(n) = v.parse::<usize>()
                {
                    max_slots = n.max(1);
                }
            }
            "--poll-ms" => {
                if let Some(v) = args.next()
                    && let Ok(ms) = v.parse::<u64>()
                {
                    poll_ms = ms;
                    custom_flags = true;
                }
            }
            "--max-load" => {
                if let Some(v) = args.next()
                    && let Ok(limit) = v.parse::<f64>()
                {
                    max_load = Some(limit);
                    custom_flags = true;
                }
            }
            "--queue-dir" => {
                if let Some(v) = args.next() {
                    queue_dir = Some(PathBuf::from(v));
                    custom_flags = true;
                }
            }
            "--state-dir" => {
                if let Some(v) = args.next() {
                    state_dir = Some(PathBuf::from(v));
                    custom_flags = true;
                }
            }
            "--exit-when-idle" => {
                exit_when_idle = true;
                custom_flags = true;
            }
            "--idle-stop-minutes" => {
                if let Some(v) = args.next()
                    && let Ok(mins) = v.parse::<u64>()
                {
                    idle_stop_minutes = mins;
                    custom_flags = true;
                }
            }
            "--redis-url" => {
                if let Some(v) = args.next() {
                    redis_url = Some(v);
                    custom_flags = true;
                }
            }
            "--redis-initial-backoff-ms" => {
                if let Some(v) = args.next()
                    && let Ok(ms) = v.parse::<u64>()
                {
                    redis_initial_backoff_ms = ms;
                    custom_flags = true;
                }
            }
            "--redis-max-backoff-ms" => {
                if let Some(v) = args.next()
                    && let Ok(ms) = v.parse::<u64>()
                {
                    redis_max_backoff_ms = ms;
                    custom_flags = true;
                }
            }
            "--redis-max-attempts" => {
                if let Some(v) = args.next()
                    && let Ok(n) = v.parse::<usize>()
                {
                    redis_max_attempts = n;
                    custom_flags = true;
                }
            }
            "--redis-connect-timeout-ms" => {
                if let Some(v) = args.next()
                    && let Ok(ms) = v.parse::<u64>()
                {
                    redis_connect_timeout_ms = ms;
                    custom_flags = true;
                }
            }
            "--resident-config" => {
                if let Some(v) = args.next() {
                    resident_config_path = Some(PathBuf::from(v));
                    custom_flags = true;
                }
            }
            _ => {}
        }
    }

    let project = project.unwrap_or_else(|| {
        eprintln!("se-loop: --project <path> is required");
        std::process::exit(2);
    });

    let resident_slots: Vec<ResidentSlotSpec> = match resident_config_path {
        Some(path) => {
            let raw = fs::read_to_string(&path).unwrap_or_else(|e| {
                eprintln!(
                    "se-loop: failed to read resident config {}: {e}",
                    path.display()
                );
                std::process::exit(2);
            });
            serde_json::from_str(&raw).unwrap_or_else(|e| {
                eprintln!("se-loop: invalid resident config {}: {e}", path.display());
                std::process::exit(2);
            })
        }
        None => Vec::new(),
    };

    let result = if !custom_flags {
        run_execution_loop_native(project, max_slots).await
    } else {
        let mut cfg = LoopConfig::new(project, max_slots);
        cfg.poll_interval_ms = poll_ms;
        cfg.max_load_avg = max_load;
        cfg.queue_dir = queue_dir;
        cfg.state_dir = state_dir;
        cfg.exit_when_idle = exit_when_idle;
        cfg.idle_stop_minutes = idle_stop_minutes;
        cfg.redis = redis_url.map(|url| RedisBackoffConfig {
            url,
            initial_backoff_ms: redis_initial_backoff_ms,
            max_backoff_ms: redis_max_backoff_ms,
            max_attempts: redis_max_attempts,
            connect_timeout_ms: redis_connect_timeout_ms,
        });
        cfg.resident_slots = resident_slots;
        run_execution_loop_with_config(cfg).await
    };

    if let Err(err) = result {
        eprintln!("se-loop failed: {err}");
        std::process::exit(1);
    }
}
