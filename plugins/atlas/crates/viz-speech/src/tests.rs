use super::*;
use axum::{body::Body, http::Request};
use tower::ServiceExt;

fn wav(spec: hound::WavSpec, count: usize, amplitude: i16) -> Vec<u8> {
    let mut cursor = Cursor::new(Vec::new());
    {
        let mut writer = hound::WavWriter::new(&mut cursor, spec).unwrap();
        for index in 0..count {
            if spec.sample_format == hound::SampleFormat::Float {
                writer.write_sample(0.1f32).unwrap();
            } else {
                writer
                    .write_sample(if index % 2 == 0 {
                        amplitude
                    } else {
                        -amplitude
                    })
                    .unwrap();
            }
        }
        writer.finalize().unwrap();
    }
    cursor.into_inner()
}

fn pcm() -> hound::WavSpec {
    hound::WavSpec {
        channels: 1,
        sample_rate: 16_000,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    }
}

fn engine() -> Arc<LocalSpeech> {
    Arc::new(LocalSpeech::lazy(
        ModelConfig::new(
            std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("Cargo.toml"),
            "0".repeat(64),
        )
        .unwrap(),
    ))
}

async fn json(response: Response) -> serde_json::Value {
    serde_json::from_slice(&to_bytes(response.into_body(), MAX_BYTES).await.unwrap()).unwrap()
}

fn request(language: &str, body: impl Into<Body>) -> Request<Body> {
    Request::builder()
        .method("POST")
        .uri(format!("/transcribe?language={language}"))
        .header("Content-Type", "audio/wav")
        .body(body.into())
        .unwrap()
}

#[test]
fn audio_format_and_exact_duration_and_size_bounds() {
    for count in [3200, 480_000] {
        assert_eq!(decode_wav(&wav(pcm(), count, 1000)).unwrap().len(), count);
    }
    for count in [3199, 480_001] {
        assert!(
            decode_wav(&wav(pcm(), count, 1000))
                .unwrap_err()
                .contains("0.2 and 30")
        );
    }
    let mut spec = pcm();
    spec.sample_rate = 48_000;
    assert!(
        decode_wav(&wav(spec, 48_000, 1000))
            .unwrap_err()
            .contains("16 kHz")
    );
    spec = pcm();
    spec.channels = 2;
    assert!(
        decode_wav(&wav(spec, 6400, 1000))
            .unwrap_err()
            .contains("mono")
    );
    spec = pcm();
    spec.bits_per_sample = 8;
    assert!(
        decode_wav(&wav(spec, 3200, 10))
            .unwrap_err()
            .contains("16-bit")
    );
    spec = pcm();
    spec.sample_format = hound::SampleFormat::Float;
    spec.bits_per_sample = 32;
    assert!(decode_wav(&wav(spec, 3200, 1000)).is_err());
    assert!(
        decode_wav(&wav(pcm(), 3200, 0))
            .unwrap_err()
            .contains("No audible")
    );
    assert!(decode_wav(b"not a WAV").is_err());
    assert!(
        decode_wav(&vec![0; MAX_BYTES + 1])
            .unwrap_err()
            .contains("limit")
    );
    let mut truncated = wav(pcm(), 3200, 1000);
    truncated.truncate(truncated.len() - 100);
    assert!(decode_wav(&truncated).is_err());
}

#[test]
fn cancellation_shutdown_and_decoder_deadline_reach_native_callback() {
    let cancelled = Arc::new(AtomicBool::new(false));
    let stopping = Arc::new(AtomicBool::new(false));
    let mut state = AbortState {
        cancelled: cancelled.clone(),
        stopping: stopping.clone(),
        started: Instant::now(),
    };
    let pointer = (&mut state as *mut AbortState).cast();
    assert!(!unsafe { abort_decode(pointer) });
    drop(CancelOnDrop(cancelled.clone()));
    assert!(unsafe { abort_decode(pointer) });
    cancelled.store(false, Ordering::Relaxed);
    stopping.store(true, Ordering::Relaxed);
    assert!(unsafe { abort_decode(pointer) });
    stopping.store(false, Ordering::Relaxed);
    state.started = Instant::now() - DECODE_DEADLINE;
    assert!(unsafe { abort_decode(pointer) });
    assert_eq!(MAX_THREADS, 4);
}

#[tokio::test]
async fn status_and_transcript_keep_existing_camel_case_contract() {
    let response = router(engine())
        .oneshot(
            Request::builder()
                .uri("/status")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(
        json(response).await,
        serde_json::json!({
            "engine": ENGINE, "ready": true, "model":"Cargo.toml", "maxSeconds":30
        })
    );
    let transcript = SpeechTranscript {
        transcript: "Show priorities".into(),
        language: "en".into(),
        engine: ENGINE.into(),
        processing_ms: 12.5,
    };
    assert_eq!(
        json(Json(transcript).into_response()).await,
        serde_json::json!({
            "transcript":"Show priorities", "language":"en", "engine":ENGINE, "processingMs":12.5
        })
    );
}

#[tokio::test]
async fn errors_are_json_and_audio_is_bounded_before_decoding() {
    let app = router(engine());
    for (language, body, status) in [
        ("fr", Vec::new(), StatusCode::UNPROCESSABLE_ENTITY),
        (
            "en",
            b"not audio".to_vec(),
            StatusCode::UNPROCESSABLE_ENTITY,
        ),
        ("ru", wav(pcm(), 3200, 0), StatusCode::UNPROCESSABLE_ENTITY),
        ("en", vec![0; MAX_BYTES + 1], StatusCode::PAYLOAD_TOO_LARGE),
    ] {
        let response = app.clone().oneshot(request(language, body)).await.unwrap();
        assert_eq!(response.status(), status);
        assert!(json(response).await["error"].as_str().is_some());
    }
}

#[tokio::test]
async fn only_one_recording_is_admitted_before_reading_body_and_shutdown_stops_admission() {
    let speech = engine();
    let admitted = speech.admit().unwrap();
    let app = router(speech.clone());
    let response = app
        .clone()
        .oneshot(request("en", vec![0; MAX_BYTES + 1]))
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::TOO_MANY_REQUESTS);
    assert!(
        json(response).await["error"]
            .as_str()
            .unwrap()
            .contains("busy")
    );
    drop(admitted);
    assert!(speech.admit().is_ok());
    speech.shutdown();
    assert!(!speech.status().ready);
    let response = app.oneshot(request("en", Vec::new())).await.unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
}

#[tokio::test]
async fn lazy_standalone_missing_model_is_unavailable() {
    let speech = Arc::new(LocalSpeech::lazy(
        ModelConfig::new(
            std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("absent-model.bin"),
            "0".repeat(64),
        )
        .unwrap(),
    ));
    assert!(!speech.status().ready);
    let response = router(speech)
        .oneshot(request("en", Vec::new()))
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert!(
        json(response).await["error"]
            .as_str()
            .unwrap()
            .contains("missing")
    );
}

#[test]
fn cli_precedence_defaults_and_model_hash_normalization() {
    let args = ["--model", "local.bin", "--model-sha256", &"A".repeat(64)];
    let config = config::ServiceConfig::parse(args.map(str::to_owned), |_| None)
        .unwrap()
        .unwrap();
    assert_eq!(config.port, 4318);
    assert_eq!(config.model.sha256, "a".repeat(64));
    let args = [
        "--port",
        "0",
        "--model",
        "cli.bin",
        "--model-sha256",
        config::BASE_MODEL_SHA256,
    ];
    let config =
        config::ServiceConfig::parse(args.map(str::to_owned), |_| Some("invalid-env".into()))
            .unwrap()
            .unwrap();
    assert_eq!(config.port, 0);
    assert_eq!(config.model.path, std::path::PathBuf::from("cli.bin"));
}
