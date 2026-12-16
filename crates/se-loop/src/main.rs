//! Standalone multi-threaded tokio `se-loop` binary.
//!
//! Usage:
//!   se-loop --project /path/to/project [--max-slots 24] [--queue-dir /path]
//!           [--state-dir /path] [--poll-ms 50] [--max-load 32.0] [--exit-when-idle]
//!
//! @implements COM-3072

use se_loop::{LoopConfig, run_execution_loop_native, run_execution_loop_with_config};
use std::path::PathBuf;

/// @implements COM-3072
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
            _ => {}
        }
    }

    let project = project.unwrap_or_else(|| {
        eprintln!("se-loop: --project <path> is required");
        std::process::exit(2);
    });

    let result = if !custom_flags {
        run_execution_loop_native(project, max_slots).await
    } else {
        let mut cfg = LoopConfig::new(project, max_slots);
        cfg.poll_interval_ms = poll_ms;
        cfg.max_load_avg = max_load;
        cfg.queue_dir = queue_dir;
        cfg.state_dir = state_dir;
        cfg.exit_when_idle = exit_when_idle;
        run_execution_loop_with_config(cfg).await
    };

    if let Err(err) = result {
        eprintln!("se-loop failed: {err}");
        std::process::exit(1);
    }
}
