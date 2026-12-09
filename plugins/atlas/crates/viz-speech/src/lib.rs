//! Shared, local-only CPU speech engine and bounded HTTP transport.
//! Audio stays in memory. Model provisioning belongs to the supervising host.
pub mod config;
#[cfg(test)]
mod tests;

use axum::{
    Json, Router,
    body::{Bytes, to_bytes},
    extract::{Query, Request, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
};
use config::ModelConfig;
use sha2::{Digest, Sha256};
use std::{
    io::{Cursor, Read},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use viz_core::voice::{SpeechStatus, SpeechTranscript};
use whisper_rs::{FullParams, SamplingStrategy, WhisperContext, WhisperContextParameters};

pub const MAX_SECONDS: u32 = 30;
pub const MAX_BYTES: usize = 1_000_000;
pub const MAX_THREADS: usize = 4;
pub const DECODE_DEADLINE: Duration = Duration::from_secs(25);
pub const BODY_DEADLINE: Duration = Duration::from_secs(5);
const ENGINE: &str = "whisper.cpp · local CPU";

pub struct LocalSpeech {
    model: ModelConfig,
    context: Mutex<Option<WhisperContext>>,
    permit: Arc<Semaphore>,
    stopping: Arc<AtomicBool>,
}

fn error(status: StatusCode, message: impl ToString) -> Response {
    (
        status,
        Json(serde_json::json!({"error":message.to_string()})),
    )
        .into_response()
}

struct CancelOnDrop(Arc<AtomicBool>);
impl Drop for CancelOnDrop {
    fn drop(&mut self) {
        self.0.store(true, Ordering::Relaxed);
    }
}

struct AbortState {
    cancelled: Arc<AtomicBool>,
    stopping: Arc<AtomicBool>,
    started: Instant,
}
impl AbortState {
    fn aborted(&self) -> bool {
        self.cancelled.load(Ordering::Relaxed)
            || self.stopping.load(Ordering::Relaxed)
            || self.started.elapsed() >= DECODE_DEADLINE
    }
}
unsafe extern "C" fn abort_decode(data: *mut std::ffi::c_void) -> bool {
    // The blocking decoder owns this state for the entire full() call. Only
    // immutable fields and atomics are read by native decoder threads.
    unsafe { &*data.cast::<AbortState>() }.aborted()
}

fn verified_context(model: &ModelConfig) -> Result<WhisperContext, String> {
    let metadata = std::fs::metadata(&model.path)
        .map_err(|error| format!("Cannot read model {}: {error}", model.path.display()))?;
    if !metadata.is_file() {
        return Err(format!(
            "Model is not a regular file: {}",
            model.path.display()
        ));
    }
    let mut file = std::fs::File::open(&model.path)
        .map_err(|error| format!("Cannot open model {}: {error}", model.path.display()))?;
    let mut hash = Sha256::new();
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let count = file
            .read(&mut buffer)
            .map_err(|error| format!("Cannot read model {}: {error}", model.path.display()))?;
        if count == 0 {
            break;
        }
        hash.update(&buffer[..count]);
    }
    let actual: String = hash
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    if actual != model.sha256 {
        return Err(format!(
            "Model SHA-256 checksum mismatch for {}: expected {}, got {actual}",
            model.path.display(),
            model.sha256
        ));
    }
    let mut options = WhisperContextParameters::default();
    options.use_gpu(false);
    WhisperContext::new_with_params(
        model.path.to_str().ok_or("Invalid model path encoding")?,
        options,
    )
    .map_err(|error| format!("Cannot load speech model {}: {error}", model.path.display()))
}

impl LocalSpeech {
    /// Optional lazy engine for viz-host; a missing model does not disable the
    /// graph application. Verification occurs before its first decode.
    pub fn lazy(model: ModelConfig) -> Self {
        Self {
            model,
            context: Mutex::new(None),
            permit: Arc::new(Semaphore::new(1)),
            stopping: Arc::new(AtomicBool::new(false)),
        }
    }

    /// Strict service startup: verify checksum and load before binding a port.
    pub fn load(model: ModelConfig) -> Result<Self, String> {
        let context = verified_context(&model)?;
        let speech = Self::lazy(model);
        *speech
            .context
            .lock()
            .map_err(|_| "Speech engine must be restarted")? = Some(context);
        Ok(speech)
    }

    pub fn status(&self) -> SpeechStatus {
        SpeechStatus {
            engine: ENGINE.into(),
            ready: !self.stopping.load(Ordering::Relaxed) && self.model.path.is_file(),
            model: self
                .model
                .path
                .file_name()
                .map(|name| name.to_string_lossy().into_owned()),
            max_seconds: MAX_SECONDS,
        }
    }

    pub fn shutdown(&self) {
        self.stopping.store(true, Ordering::Relaxed);
        self.permit.close();
    }

    fn admit(&self) -> Result<OwnedSemaphorePermit, (StatusCode, &'static str)> {
        if self.stopping.load(Ordering::Relaxed) {
            return Err((
                StatusCode::SERVICE_UNAVAILABLE,
                "Local speech engine is stopping",
            ));
        }
        self.permit.clone().try_acquire_owned().map_err(|_| {
            (
                StatusCode::TOO_MANY_REQUESTS,
                "Local speech engine is busy. Try again shortly.",
            )
        })
    }

    async fn transcribe(
        self: Arc<Self>,
        bytes: Bytes,
        language: String,
        permit: OwnedSemaphorePermit,
    ) -> Response {
        let cancelled = Arc::new(AtomicBool::new(false));
        let _guard = CancelOnDrop(cancelled.clone());
        let job = tokio::task::spawn_blocking(move || -> Result<SpeechTranscript, String> {
            // The admission lives in the worker, including after an HTTP future
            // is cancelled, until native resources are no longer in use.
            let _permit = permit;
            let samples = decode_wav(&bytes)?;
            let start = Instant::now();
            let mut context = self
                .context
                .lock()
                .map_err(|_| "Speech engine must be restarted")?;
            if context.is_none() {
                *context = Some(verified_context(&self.model)?);
            }
            let mut abort = Box::new(AbortState {
                cancelled,
                stopping: self.stopping.clone(),
                started: Instant::now(),
            });
            if abort.aborted() {
                return Err("Speech request cancelled".into());
            }
            let mut state = context
                .as_ref()
                .unwrap()
                .create_state()
                .map_err(|error| error.to_string())?;
            let mut params = FullParams::new(SamplingStrategy::Greedy { best_of: 1 });
            params.set_n_threads(
                std::thread::available_parallelism().map_or(2, |count| count.get().min(MAX_THREADS))
                    as i32,
            );
            params.set_language(Some(&language));
            params.set_translate(false);
            params.set_print_special(false);
            params.set_print_progress(false);
            params.set_print_realtime(false);
            params.set_print_timestamps(false);
            params.set_no_speech_thold(0.6);
            // Keep an explicitly owned, correctly typed callback context alive
            // across full(); the 0.16 safe wrapper erases a closure pointer type.
            unsafe {
                params.set_abort_callback(Some(abort_decode));
                params.set_abort_callback_user_data((&mut *abort as *mut AbortState).cast());
            }
            state
                .full(params, &samples)
                .map_err(|_| "Speech decoding stopped. Try a shorter recording.".to_string())?;
            if abort.aborted() {
                return Err("Speech decoding stopped. Try a shorter recording.".into());
            }
            let transcript = state
                .as_iter()
                .map(|segment| {
                    segment
                        .to_str()
                        .map(str::to_owned)
                        .map_err(|error| error.to_string())
                })
                .collect::<Result<Vec<_>, _>>()?
                .join(" ")
                .trim()
                .to_owned();
            if transcript.is_empty() {
                return Err("No speech recognized. Try again or type your command.".into());
            }
            Ok(SpeechTranscript {
                transcript,
                language,
                engine: ENGINE.into(),
                processing_ms: start.elapsed().as_secs_f64() * 1000.0,
            })
        })
        .await;
        match job {
            Ok(Ok(transcript)) => Json(transcript).into_response(),
            Ok(Err(message)) => error(StatusCode::UNPROCESSABLE_ENTITY, message),
            Err(_) => error(
                StatusCode::INTERNAL_SERVER_ERROR,
                "Speech worker failed. Restart the local host.",
            ),
        }
    }
}

/// Mount under /api/speech in both native applications. No CORS is installed:
/// the embedding page uses HostSpeechPort; only its backend contacts this port.
pub fn router(speech: Arc<LocalSpeech>) -> Router {
    Router::new()
        .route(
            "/status",
            get(|State(speech): State<Arc<LocalSpeech>>| async move { Json(speech.status()) }),
        )
        .route("/transcribe", post(transcribe))
        .with_state(speech)
}

async fn transcribe(
    State(speech): State<Arc<LocalSpeech>>,
    Query(query): Query<std::collections::BTreeMap<String, String>>,
    request: Request,
) -> Response {
    let language = query
        .get("language")
        .cloned()
        .unwrap_or_else(|| "en".into());
    if !matches!(language.as_str(), "en" | "ru") {
        return error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Choose English or Russian",
        );
    }
    if !speech.model.path.is_file() {
        return error(
            StatusCode::SERVICE_UNAVAILABLE,
            "Local speech model missing. Provision the model and its SHA-256 on this computer.",
        );
    }
    let permit = match speech.admit() {
        Ok(permit) => permit,
        Err((status, message)) => return error(status, message),
    };
    let bytes =
        match tokio::time::timeout(BODY_DEADLINE, to_bytes(request.into_body(), MAX_BYTES)).await {
            Ok(Ok(bytes)) => bytes,
            Ok(Err(cause)) => {
                let too_large = std::error::Error::source(&cause)
                    .is_some_and(|source| source.is::<http_body_util::LengthLimitError>());
                return if too_large {
                    error(
                        StatusCode::PAYLOAD_TOO_LARGE,
                        "Recording exceeds the audio limit",
                    )
                } else {
                    error(StatusCode::BAD_REQUEST, "Cannot read audio body")
                };
            }
            Err(_) => return error(StatusCode::REQUEST_TIMEOUT, "Audio body read timed out"),
        };
    speech.transcribe(bytes, language, permit).await
}

fn decode_wav(bytes: &[u8]) -> Result<Vec<f32>, String> {
    if bytes.len() > MAX_BYTES {
        return Err("Recording exceeds the audio limit".into());
    }
    let mut reader =
        hound::WavReader::new(Cursor::new(bytes)).map_err(|_| "Invalid WAV recording")?;
    let spec = reader.spec();
    if spec.channels != 1
        || spec.sample_rate != 16_000
        || spec.bits_per_sample != 16
        || spec.sample_format != hound::SampleFormat::Int
    {
        return Err("Expected mono 16 kHz, 16-bit PCM WAV".into());
    }
    let declared = reader.duration();
    if !(3200..=16_000 * MAX_SECONDS).contains(&declared) {
        return Err("Record between 0.2 and 30 seconds".into());
    }
    let samples = reader
        .samples::<i16>()
        .map(|sample| {
            sample
                .map(|value| value as f32 / 32768.0)
                .map_err(|_| "Invalid PCM data".to_owned())
        })
        .collect::<Result<Vec<_>, _>>()?;
    if samples.len() != declared as usize {
        return Err("Truncated PCM data".into());
    }
    let energy = samples.iter().map(|sample| sample * sample).sum::<f32>() / samples.len() as f32;
    if energy < 0.000004 {
        return Err("No audible speech. Check the microphone or type a command.".into());
    }
    Ok(samples)
}

/// Register before model initialization so startup signals are retained.
pub fn shutdown_signal() -> std::io::Result<impl std::future::Future<Output = ()>> {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{SignalKind, signal};
        let mut terminate = signal(SignalKind::terminate())?;
        let mut interrupt = signal(SignalKind::interrupt())?;
        Ok(async move {
            tokio::select! {
                _ = terminate.recv() => {},
                _ = interrupt.recv() => {},
            }
        })
    }
    #[cfg(not(unix))]
    Ok(async {
        let _ = tokio::signal::ctrl_c().await;
    })
}
