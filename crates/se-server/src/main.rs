//! Standalone multi-threaded tokio `se-server` binary.
//!
//! Usage:
//!   se-server [--host 127.0.0.1] [--port 8088] [--project /path/to/project] [--upstream http://127.0.0.1:8087]
//!
//! @implements COM-3071

use se_server::{ServerState, serve_mcp_http_with_state};
use std::{net::SocketAddr, path::PathBuf, sync::Arc};

/// @implements COM-3071
#[tokio::main(flavor = "multi_thread")]
async fn main() {
    let mut host = String::from("127.0.0.1");
    let mut port: u16 = std::env::var("SPEC_EDITOR_CONTROL_PORT")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(8088);
    let mut project: Option<PathBuf> =
        std::env::var_os("SPEC_EDITOR_PROJECT_PATH").map(PathBuf::from);
    let mut upstream: Option<String> = std::env::var("SE_SERVER_UPSTREAM_URL")
        .ok()
        .filter(|v| !v.trim().is_empty());

    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--host" => {
                if let Some(v) = args.next() {
                    host = v;
                }
            }
            "--port" => {
                if let Some(v) = args.next()
                    && let Ok(p) = v.parse::<u16>()
                {
                    port = p;
                }
            }
            "--project" => {
                if let Some(v) = args.next() {
                    project = Some(PathBuf::from(v));
                }
            }
            "--upstream" => {
                if let Some(v) = args.next()
                    && !v.trim().is_empty()
                {
                    upstream = Some(v);
                }
            }
            _ => {}
        }
    }

    let addr: SocketAddr = format!("{host}:{port}")
        .parse()
        .unwrap_or_else(|e| panic!("invalid listen address {host}:{port}: {e}"));
    let state = Arc::new(ServerState::new_with_upstream(project, upstream));
    if let Err(err) = serve_mcp_http_with_state(addr, state).await {
        eprintln!("se-server failed: {err}");
        std::process::exit(1);
    }
}
