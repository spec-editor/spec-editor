//! Startup checks use a tiny invalid model and never download or load a real one.
//! Real decoder and SIGTERM checks live in tools/check-local-speech.mjs.
use std::{
    ffi::OsStr,
    fs::{self, OpenOptions},
    io::Write,
    net::TcpListener,
    path::{Path, PathBuf},
    process::{Command, Output},
    sync::atomic::{AtomicU64, Ordering},
};

const ABC_SHA256: &str = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
const WRONG_SHA256: &str = "0000000000000000000000000000000000000000000000000000000000000000";
const CONFIG_ENV: [&str; 3] = [
    "VIZ_SPEECH_PORT",
    "VIZ_WHISPER_MODEL",
    "VIZ_WHISPER_MODEL_SHA256",
];
static NEXT_FILE: AtomicU64 = AtomicU64::new(0);

struct FakeModel(PathBuf);

impl FakeModel {
    fn new() -> Self {
        let path = unique_path("fake-model");
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
            .unwrap();
        file.write_all(b"abc").unwrap();
        Self(path)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for FakeModel {
    fn drop(&mut self) {
        // Only this test's exclusively created three-byte artifact is removed.
        let _ = fs::remove_file(&self.0);
    }
}

fn unique_path(label: &str) -> PathBuf {
    std::env::temp_dir().join(format!(
        "viz-speech-test-{}-{}-{label}",
        std::process::id(),
        NEXT_FILE.fetch_add(1, Ordering::Relaxed)
    ))
}

fn command() -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_viz-speech"));
    for variable in CONFIG_ENV {
        command.env_remove(variable);
    }
    command
}

fn failure(mut command: Command) -> String {
    let output = command.output().expect("run viz-speech binary");
    assert_failed(&output)
}

fn assert_failed(output: &Output) -> String {
    let stderr = String::from_utf8_lossy(&output.stderr).into_owned();
    assert!(!output.status.success(), "unexpected success: {output:?}");
    assert!(
        stderr.contains("viz-speech:"),
        "startup diagnostic should identify the service: {stderr}"
    );
    assert!(
        output.stdout.is_empty(),
        "failed startup must not publish a readiness message: {output:?}"
    );
    stderr
}

fn model_args(command: &mut Command, model: &Path, sha256: impl AsRef<OsStr>) {
    command.arg("--model").arg(model);
    command.arg("--model-sha256").arg(sha256);
}

#[test]
fn help_does_not_require_or_validate_configuration() {
    let mut command = command();
    for variable in CONFIG_ENV {
        command.env(variable, "invalid");
    }
    let output = command.arg("--help").output().unwrap();
    assert!(output.status.success(), "{output:?}");
    let stdout = String::from_utf8_lossy(&output.stdout);
    for option in ["--port", "--model", "--model-sha256"] {
        assert!(stdout.contains(option), "missing {option}: {stdout}");
    }
    assert!(stdout.contains("127.0.0.1"), "{stdout}");
}

#[test]
fn missing_model_argument_fails_with_an_actionable_message() {
    let mut command = command();
    command.args(["--model-sha256", ABC_SHA256]);
    let stderr = failure(command);
    assert!(stderr.contains("--model"), "{stderr}");
}

#[test]
fn missing_checksum_argument_fails_with_an_actionable_message() {
    let model = FakeModel::new();
    let mut command = command();
    command.arg("--model").arg(model.path());
    let stderr = failure(command);
    assert!(stderr.contains("--model-sha256"), "{stderr}");
}

#[test]
fn missing_model_file_fails_without_creating_it() {
    let model = unique_path("missing-model");
    assert!(!model.exists());
    let mut command = command();
    model_args(&mut command, &model, ABC_SHA256);
    let stderr = failure(command);
    assert!(stderr.contains(&*model.to_string_lossy()), "{stderr}");
    assert!(stderr.to_lowercase().contains("model"), "{stderr}");
    assert!(!model.exists(), "the service must not download a model");
}

#[test]
fn checksum_mismatch_is_reported_before_loading_or_binding() {
    let model = FakeModel::new();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let occupied_port = listener.local_addr().unwrap().port();
    let mut command = command();
    model_args(&mut command, model.path(), WRONG_SHA256);
    command.args(["--port", &occupied_port.to_string()]);
    let stderr = failure(command).to_lowercase();
    assert!(
        stderr.contains("checksum") || stderr.contains("sha-256"),
        "{stderr}"
    );
    assert!(
        stderr.contains("mismatch") || stderr.contains("does not match"),
        "{stderr}"
    );
    assert!(
        !stderr.contains("address already in use"),
        "checksum must be checked before binding: {stderr}"
    );
}

#[test]
fn malformed_checksums_are_rejected_before_model_loading() {
    let model = FakeModel::new();
    for checksum in ["", "abc", &"g".repeat(64), &"a".repeat(65)] {
        let mut command = command();
        model_args(&mut command, model.path(), checksum);
        let stderr = failure(command);
        assert!(stderr.contains("--model-sha256"), "{stderr}");
        assert!(
            stderr.contains("64") && stderr.to_lowercase().contains("hex"),
            "{stderr}"
        );
    }
}

#[test]
fn invalid_ports_are_rejected_before_model_loading() {
    let model = FakeModel::new();
    for port in ["65536", "-1", "not-a-port"] {
        let mut command = command();
        model_args(&mut command, model.path(), ABC_SHA256);
        command.args(["--port", port]);
        let stderr = failure(command);
        assert!(stderr.contains("--port"), "{stderr}");
    }
}

#[test]
fn cli_model_and_port_override_invalid_environment_configuration() {
    let missing_cli_model = unique_path("cli-model");
    let missing_env_model = unique_path("environment-model");
    let mut command = command();
    command.env("VIZ_SPEECH_PORT", "not-a-port");
    command.env("VIZ_WHISPER_MODEL", &missing_env_model);
    command.env("VIZ_WHISPER_MODEL_SHA256", "malformed");
    model_args(&mut command, &missing_cli_model, ABC_SHA256);
    command.args(["--port", "0"]);
    let stderr = failure(command);
    assert!(
        stderr.contains(&*missing_cli_model.to_string_lossy()),
        "{stderr}"
    );
    assert!(
        !stderr.contains(&*missing_env_model.to_string_lossy()),
        "CLI model should replace environment model: {stderr}"
    );
    assert!(
        !stderr.contains("not-a-port") && !stderr.contains("malformed"),
        "CLI values should replace invalid environment values: {stderr}"
    );
}

#[test]
fn correct_uppercase_cli_checksum_overrides_wrong_environment_checksum() {
    let model = FakeModel::new();
    let mut command = command();
    command.env("VIZ_WHISPER_MODEL_SHA256", WRONG_SHA256);
    model_args(&mut command, model.path(), ABC_SHA256.to_uppercase());
    command.args(["--port", "0"]);
    let stderr = failure(command).to_lowercase();
    assert!(
        stderr.contains("load") && stderr.contains("model"),
        "valid checksum should reach model loading: {stderr}"
    );
    assert!(!stderr.contains("mismatch"), "{stderr}");
}

#[test]
fn environment_supplies_the_same_model_checksum_and_port_contract() {
    let model = FakeModel::new();
    let mut command = command();
    command.env("VIZ_WHISPER_MODEL", model.path());
    command.env("VIZ_WHISPER_MODEL_SHA256", ABC_SHA256);
    command.env("VIZ_SPEECH_PORT", "0");
    let stderr = failure(command).to_lowercase();
    assert!(
        stderr.contains("load") && stderr.contains("model"),
        "valid environment configuration should reach model loading: {stderr}"
    );
}

#[test]
fn environment_configuration_is_validated_when_no_cli_override_exists() {
    let model = FakeModel::new();
    for (variable, invalid, marker) in [
        ("VIZ_SPEECH_PORT", "65536", "--port"),
        ("VIZ_WHISPER_MODEL_SHA256", "bad-sha", "--model-sha256"),
    ] {
        let mut command = command();
        command.env("VIZ_WHISPER_MODEL", model.path());
        command.env("VIZ_WHISPER_MODEL_SHA256", ABC_SHA256);
        command.env("VIZ_SPEECH_PORT", "0");
        command.env(variable, invalid);
        let stderr = failure(command);
        assert!(stderr.contains(marker), "{stderr}");
    }
}

#[test]
fn service_does_not_accept_an_external_bind_address() {
    let model = FakeModel::new();
    let mut command = command();
    model_args(&mut command, model.path(), ABC_SHA256);
    command.args(["--host", "0.0.0.0"]);
    let stderr = failure(command);
    assert!(stderr.contains("--host"), "{stderr}");
}
