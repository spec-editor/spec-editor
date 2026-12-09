use std::path::PathBuf;

pub const BASE_MODEL_SHA256: &str =
    "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe";

#[derive(Clone, Debug)]
pub struct ModelConfig {
    pub path: PathBuf,
    pub sha256: String,
}

impl ModelConfig {
    pub fn new(path: PathBuf, sha256: String) -> Result<Self, String> {
        if sha256.len() != 64 || !sha256.bytes().all(|byte| byte.is_ascii_hexdigit()) {
            return Err("--model-sha256 / VIZ_WHISPER_MODEL_SHA256 must contain exactly 64 hexadecimal characters".into());
        }
        Ok(Self {
            path,
            sha256: sha256.to_ascii_lowercase(),
        })
    }

    /// The standalone app permits installing its default model after startup.
    /// A custom model must always supply its own checksum.
    pub fn for_standalone() -> Result<Self, String> {
        let custom_path = std::env::var_os("VIZ_WHISPER_MODEL");
        let sha256 = match std::env::var("VIZ_WHISPER_MODEL_SHA256") {
            Ok(value) => value,
            Err(_) if custom_path.is_none() => BASE_MODEL_SHA256.into(),
            Err(_) => return Err("Set VIZ_WHISPER_MODEL_SHA256 for a custom speech model".into()),
        };
        Self::new(
            custom_path
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from(".local/models/ggml-base.bin")),
            sha256,
        )
    }
}

pub const USAGE: &str = "viz-speech — local CPU Whisper service (no downloads)\n\n\
Usage: viz-speech --model <path> --model-sha256 <hex> [--port <port>]\n\n\
  --model          Model file; environment: VIZ_WHISPER_MODEL\n\
  --model-sha256   Required SHA-256; environment: VIZ_WHISPER_MODEL_SHA256\n\
  --port          Loopback port (0 selects a free port); environment: VIZ_SPEECH_PORT\n\
                  Default: 4318. Always binds 127.0.0.1.\n\
  --help, -h      Print this help\n\n\
Arguments override environment. GET /health, GET /api/speech/status,\n\
POST /api/speech/transcribe?language=en|ru (16 kHz mono 16-bit PCM WAV).\n\
SIGTERM/SIGINT cancel active decoding and shut down cleanly.\n\
A JSON readiness line on stdout reports the actual URL after model loading.";

#[derive(Debug)]
pub struct ServiceConfig {
    pub port: u16,
    pub model: ModelConfig,
}

impl ServiceConfig {
    /// Read environment through a callback so precedence is testable without
    /// mutating process-global environment in concurrent tests.
    pub fn parse(
        args: impl IntoIterator<Item = String>,
        env: impl Fn(&str) -> Option<String>,
    ) -> Result<Option<Self>, String> {
        let args: Vec<_> = args.into_iter().collect();
        if args
            .iter()
            .any(|arg| matches!(arg.as_str(), "--help" | "-h"))
        {
            return Ok(None);
        }
        let mut port = env("VIZ_SPEECH_PORT").unwrap_or_else(|| "4318".into());
        let mut model = env("VIZ_WHISPER_MODEL");
        let mut sha256 = env("VIZ_WHISPER_MODEL_SHA256");
        let mut args = args.into_iter();
        while let Some(flag) = args.next() {
            let target = match flag.as_str() {
                "--port" => &mut port,
                "--model" => model.get_or_insert_default(),
                "--model-sha256" => sha256.get_or_insert_default(),
                _ => return Err(format!("Unknown argument: {flag}. Use --help.")),
            };
            *target = args
                .next()
                .filter(|value| !value.starts_with("--"))
                .ok_or_else(|| format!("Missing value for {flag}"))?;
        }
        let port = port
            .parse::<u16>()
            .map_err(|_| "--port / VIZ_SPEECH_PORT must be an integer from 0 to 65535")?;
        let path = model.filter(|path| !path.is_empty()).ok_or(
            "Model path required: use --model or VIZ_WHISPER_MODEL (the service never downloads models)",
        )?;
        let sha256 = sha256
            .ok_or("Model SHA-256 required: use --model-sha256 or VIZ_WHISPER_MODEL_SHA256")?;
        Ok(Some(Self {
            port,
            model: ModelConfig::new(PathBuf::from(path), sha256)?,
        }))
    }
}
