use std::{net::Ipv4Addr, sync::Arc};
use viz_speech::{LocalSpeech, config::ServiceConfig};

#[tokio::main]
async fn main() {
    if let Err(error) = run().await {
        eprintln!("viz-speech: {error}");
        std::process::exit(1);
    }
}

async fn run() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let config =
        match ServiceConfig::parse(std::env::args().skip(1), |key| std::env::var(key).ok())? {
            Some(config) => config,
            None => {
                println!("{}", viz_speech::config::USAGE);
                return Ok(());
            }
        };
    // Register signals before loading the model; a supervising host can stop
    // startup too. The blocking loader finishes before its resources are freed.
    let shutdown = viz_speech::shutdown_signal()?;
    let speech = tokio::task::spawn_blocking(move || LocalSpeech::load(config.model)).await??;
    let speech = Arc::new(speech);
    let listener = tokio::net::TcpListener::bind((Ipv4Addr::LOCALHOST, config.port)).await?;
    let address = listener.local_addr()?;
    let app = axum::Router::new()
        .route(
            "/health",
            axum::routing::get(|| async {
                axum::Json(
                    serde_json::json!({"status":"ok","runtime":"rust","service":"viz-speech"}),
                )
            }),
        )
        .nest("/api/speech", viz_speech::router(speech.clone()));
    println!(
        "{}",
        serde_json::json!({"service":"viz-speech","status":"ready","url":format!("http://{address}")})
    );
    axum::serve(listener, app)
        .with_graceful_shutdown(async move {
            shutdown.await;
            speech.shutdown();
        })
        .await?;
    Ok(())
}
