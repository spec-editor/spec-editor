//! Native multi-threaded tokio execution loop (`se-loop`) owning queue polling,
//! slot and host-load permit governance, duplicate-loop prevention, git worktree/snapshot
//! prep, done-gate orchestration, and child process supervision (`agy`, `claude`, `codex`,
//! `pytest`, `git`).
//!
//! Prompt construction, methodology rules, and high-level LLM/coordinator plugins remain
//! in thin stateless Python invoked on demand as short-lived subprocesses.
//!
//! @implements COM-3072
//! @implements COM-3119

use chrono::Utc;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, VecDeque},
    fs::{self, File, OpenOptions},
    io::Write,
    os::fd::AsRawFd,
    path::{Path, PathBuf},
    process::{ExitStatus, Stdio},
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
    process::Command,
    sync::{Semaphore, watch},
    task::JoinSet,
};

pub type Result<T> = std::result::Result<T, String>;

/// Supported supervised worker process kinds.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum WorkerKind {
    Agy,
    Claude,
    Codex,
    Pytest,
    Git,
    PythonHook,
    #[default]
    Custom,
}

impl WorkerKind {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Agy => "agy",
            Self::Claude => "claude",
            Self::Codex => "codex",
            Self::Pytest => "pytest",
            Self::Git => "git",
            Self::PythonHook => "python_hook",
            Self::Custom => "custom",
        }
    }
}

/// Specification of a child process supervised inside a worker slot.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct WorkerCommand {
    pub program: String,
    #[serde(default)]
    pub args: Vec<String>,
    #[serde(default)]
    pub cwd: Option<PathBuf>,
    #[serde(default)]
    pub env: BTreeMap<String, String>,
    #[serde(default)]
    pub kind: WorkerKind,
    #[serde(default)]
    pub timeout_secs: Option<u64>,
}

/// Request sent to a thin, stateless Python subprocess invoked on demand for
/// prompt construction, methodology rules, coordinator plugins, or done-gate hooks.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct PythonHookRequest {
    /// Logical boundary layer: `"prompt"`, `"methodology"`, `"coordinator"`, or `"done_gate"`.
    pub layer: String,
    /// Callable target in `"module.path:function_name"` format.
    pub entrypoint: String,
    #[serde(default)]
    pub payload: Value,
    #[serde(default)]
    pub python_bin: Option<String>,
    #[serde(default)]
    pub cwd: Option<PathBuf>,
    #[serde(default)]
    pub env: BTreeMap<String, String>,
    #[serde(default)]
    pub timeout_secs: Option<u64>,
}

/// Response returned by an on-demand stateless Python boundary invocation.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct PythonHookResponse {
    pub layer: String,
    pub ok: bool,
    #[serde(default)]
    pub result: Value,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub pid: Option<u32>,
}

/// Optional isolated git worktree/snapshot preparation for a queued task.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct WorktreeSpec {
    pub repo_root: PathBuf,
    #[serde(default)]
    pub git_ref: Option<String>,
    #[serde(default = "default_true")]
    pub cleanup: bool,
}

fn default_true() -> bool {
    true
}

/// Done-gate check run after the supervised worker exits 0.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum DoneGateSpec {
    Command { command: WorkerCommand },
    PythonHook { hook: PythonHookRequest },
}

/// Unit of work polled from `<queue_dir>/pending/*.json`.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct QueuedTask {
    pub id: String,
    pub command: WorkerCommand,
    #[serde(default)]
    pub worktree: Option<WorktreeSpec>,
    #[serde(default)]
    pub pre_hooks: Vec<PythonHookRequest>,
    #[serde(default)]
    pub done_gate: Option<DoneGateSpec>,
}

/// Completion receipt written atomically to `<queue_dir>/done/<id>.json` or `failed/<id>.json`.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct TaskReceipt {
    pub task_id: String,
    pub slot_id: usize,
    pub worker_kind: WorkerKind,
    pub status: String,
    pub exit_code: Option<i32>,
    pub done_gate_passed: bool,
    pub done_gate_error: Option<String>,
    pub pre_hook_results: Vec<PythonHookResponse>,
    pub worktree_path: Option<String>,
    pub started_at: String,
    pub finished_at: String,
}

/// Execution-loop worker roles eligible for resident auto-respawn when `idle_stop_minutes == 0`.
pub const RESIDENT_WORKER_ROLES: [&str; 4] = ["coding", "tester", "devops", "reengineer"];

/// Return whether `role` is one of the execution-loop resident worker roles.
pub fn is_resident_worker_role(role: &str) -> bool {
    RESIDENT_WORKER_ROLES.contains(&role)
}

fn default_one() -> usize {
    1
}

fn default_redis_initial_backoff_ms() -> u64 {
    100
}

fn default_redis_max_backoff_ms() -> u64 {
    5_000
}

fn default_redis_max_attempts() -> usize {
    10
}

fn default_redis_connect_timeout_ms() -> u64 {
    1_000
}

fn default_respawn_backoff_ms() -> u64 {
    100
}

/// Startup Redis connection and exponential reconnect backoff configuration.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct RedisBackoffConfig {
    pub url: String,
    #[serde(default = "default_redis_initial_backoff_ms")]
    pub initial_backoff_ms: u64,
    #[serde(default = "default_redis_max_backoff_ms")]
    pub max_backoff_ms: u64,
    #[serde(default = "default_redis_max_attempts")]
    pub max_attempts: usize,
    #[serde(default = "default_redis_connect_timeout_ms")]
    pub connect_timeout_ms: u64,
}

impl RedisBackoffConfig {
    pub fn new(url: impl Into<String>) -> Self {
        Self {
            url: url.into(),
            initial_backoff_ms: default_redis_initial_backoff_ms(),
            max_backoff_ms: default_redis_max_backoff_ms(),
            max_attempts: default_redis_max_attempts(),
            connect_timeout_ms: default_redis_connect_timeout_ms(),
        }
    }
}

/// Telemetry from startup Redis reconnect backoff.
#[derive(Clone, Debug, Serialize, Deserialize, Default)]
pub struct RedisConnectReport {
    pub url: String,
    pub connected: bool,
    pub attempts: usize,
    pub backoff_delays_ms: Vec<u64>,
    pub last_error: Option<String>,
}

/// Configuration for a pool of resident worker slots for one execution-loop role.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ResidentSlotSpec {
    /// Worker role: `"coding"`, `"tester"`, `"devops"`, or `"reengineer"`.
    pub role: String,
    /// Number of slots to supervise for this role.
    #[serde(default = "default_one")]
    pub count: usize,
    /// Command executed inside each supervised slot.
    pub command: WorkerCommand,
    /// Optional per-role override of `idle_stop_minutes` (`0` = resident auto-respawn).
    #[serde(default)]
    pub idle_stop_minutes: Option<u64>,
    /// Delay in milliseconds before respawning a crashed resident slot.
    #[serde(default = "default_respawn_backoff_ms")]
    pub respawn_backoff_ms: u64,
    /// Optional maximum respawn count per slot (`None` = unlimited until drain/shutdown).
    #[serde(default)]
    pub max_respawns: Option<usize>,
}

/// Runtime counters for one supervised resident worker slot.
#[derive(Clone, Debug, Serialize, Deserialize, Default)]
pub struct ResidentSlotStats {
    pub role: String,
    pub slot_id: usize,
    pub role_slot: usize,
    pub resident: bool,
    pub launches: usize,
    pub respawns: usize,
    pub crashes: usize,
    pub last_exit_code: Option<i32>,
    pub last_error: Option<String>,
}

/// Aggregated report written by `supervise_resilient_resident_slots`.
#[derive(Clone, Debug, Serialize, Deserialize, Default)]
pub struct ResidentSupervisionReport {
    pub redis: Option<RedisConnectReport>,
    pub slots: Vec<ResidentSlotStats>,
}

/// Runtime configuration for `run_execution_loop_with_config`.
#[derive(Clone, Debug)]
pub struct LoopConfig {
    pub project: PathBuf,
    pub max_slots: usize,
    pub poll_interval_ms: u64,
    pub max_load_avg: Option<f64>,
    pub queue_dir: Option<PathBuf>,
    pub state_dir: Option<PathBuf>,
    pub exit_when_idle: bool,
    pub idle_stop_minutes: u64,
    pub redis: Option<RedisBackoffConfig>,
    pub resident_slots: Vec<ResidentSlotSpec>,
}

impl LoopConfig {
    pub fn new(project: PathBuf, max_slots: usize) -> Self {
        Self {
            project,
            max_slots: max_slots.max(1),
            poll_interval_ms: 50,
            max_load_avg: None,
            queue_dir: None,
            state_dir: None,
            exit_when_idle: false,
            idle_stop_minutes: 30,
            redis: None,
            resident_slots: Vec::new(),
        }
    }

    pub fn resolved_queue_dir(&self) -> PathBuf {
        self.queue_dir
            .clone()
            .unwrap_or_else(|| self.project.join("runtime").join("queue"))
    }

    pub fn resolved_state_dir(&self) -> PathBuf {
        if let Some(dir) = &self.state_dir {
            return dir.clone();
        }
        if let Ok(env_dir) = std::env::var("SPEC_EDITOR_LOOP_STATE_DIR")
            && !env_dir.trim().is_empty()
        {
            return PathBuf::from(env_dir);
        }
        self.project.join("runtime").join("loop_state")
    }
}

/// Exclusive per-project lock guard preventing duplicate execution loops for the same project.
struct ProjectLoopLock {
    _file: File,
    lock_path: PathBuf,
    heartbeat_path: PathBuf,
}

impl ProjectLoopLock {
    fn acquire(project: &Path, state_dir: &Path, max_slots: usize) -> Result<Self> {
        fs::create_dir_all(state_dir)
            .map_err(|e| format!("create loop state dir {}: {e}", state_dir.display()))?;
        let key = project_lock_key(project);
        let lock_path = state_dir.join(format!("se-loop-{key}.lock"));
        let heartbeat_path = state_dir.join(format!("se-loop-{key}.heartbeat.json"));

        let mut file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .truncate(false)
            .open(&lock_path)
            .map_err(|e| format!("open loop lock {}: {e}", lock_path.display()))?;

        // Non-blocking exclusive flock prevents two se-loop instances for the same project.
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            let holder = fs::read_to_string(&lock_path).unwrap_or_default();
            return Err(format!(
                "execution_loop_already_running: project={} holder={}",
                project.display(),
                holder.trim()
            ));
        }

        let record = json!({
            "pid": std::process::id(),
            "project": project.to_string_lossy(),
            "max_slots": max_slots,
            "started_at": Utc::now().to_rfc3339(),
        });
        file.set_len(0)
            .map_err(|e| format!("truncate lock file: {e}"))?;
        file.write_all(record.to_string().as_bytes())
            .map_err(|e| format!("write lock file: {e}"))?;
        let _ = file.flush();

        let guard = Self {
            _file: file,
            lock_path,
            heartbeat_path,
        };
        guard.touch_heartbeat(project, max_slots, 0);
        Ok(guard)
    }

    fn touch_heartbeat(&self, project: &Path, max_slots: usize, active_slots: usize) {
        let payload = json!({
            "pid": std::process::id(),
            "project": project.to_string_lossy(),
            "max_slots": max_slots,
            "active_slots": active_slots,
            "load_avg_1m": host_load_avg_1m(),
            "ts": Utc::now().to_rfc3339(),
        });
        let tmp = self.heartbeat_path.with_extension("json.tmp");
        if fs::write(&tmp, payload.to_string()).is_ok() {
            let _ = fs::rename(&tmp, &self.heartbeat_path);
        }
    }
}

impl Drop for ProjectLoopLock {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.heartbeat_path);
        let _ = fs::remove_file(&self.lock_path);
    }
}

fn project_lock_key(project: &Path) -> String {
    let canonical = fs::canonicalize(project).unwrap_or_else(|_| project.to_path_buf());
    let mut hash: u64 = 0xcbf29ce484222325;
    for byte in canonical.to_string_lossy().as_bytes() {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x100000001b3);
    }
    format!("{hash:016x}")
}

/// Read the 1-minute host load average for host-load permit governance.
pub fn host_load_avg_1m() -> Option<f64> {
    let mut avg = [0.0_f64; 3];
    let n = unsafe { libc::getloadavg(avg.as_mut_ptr(), 3) };
    if n >= 1 { Some(avg[0]) } else { None }
}

/// Check whether host load permits admitting another worker slot.
pub fn host_load_permits(max_load_avg: Option<f64>) -> bool {
    let Some(limit) = max_load_avg else {
        return true;
    };
    match host_load_avg_1m() {
        Some(current) => current <= limit,
        None => true,
    }
}

/// Supervise a single child process inside a worker slot (`agy`, `claude`, `codex`,
/// `pytest`, `git`, or thin Python boundary hook).
///
/// @implements COM-3072
/// @implements COM-3119
pub async fn supervise_worker_slot(slot_id: usize, cmd: WorkerCommand) -> Result<ExitStatus> {
    if cmd.program.trim().is_empty() {
        return Err("WorkerCommand.program must not be empty".into());
    }
    let mut process = Command::new(&cmd.program);
    process
        .args(&cmd.args)
        .env("SE_LOOP_SLOT_ID", slot_id.to_string())
        .env("SE_LOOP_WORKER_KIND", cmd.kind.as_str())
        .stdin(Stdio::null())
        .kill_on_drop(true);

    if let Some(cwd) = &cmd.cwd {
        process.current_dir(cwd);
    }
    for (k, v) in &cmd.env {
        process.env(k, v);
    }

    let mut child = process
        .spawn()
        .map_err(|e| format!("slot {slot_id} spawn '{}' failed: {e}", cmd.program))?;

    if let Some(secs) = cmd.timeout_secs {
        match tokio::time::timeout(Duration::from_secs(secs), child.wait()).await {
            Ok(Ok(status)) => Ok(status),
            Ok(Err(e)) => Err(format!("slot {slot_id} wait failed: {e}")),
            Err(_) => {
                let _ = child.kill().await;
                let _ = child.wait().await;
                Err(format!(
                    "slot {slot_id} command '{}' timed out after {secs}s",
                    cmd.program
                ))
            }
        }
    } else {
        child
            .wait()
            .await
            .map_err(|e| format!("slot {slot_id} wait failed: {e}"))
    }
}

/// Thin stateless Python bridge executed on demand in a short-lived subprocess.
/// Prompt construction, methodology rules, and high-level LLM/coordinator plugins
/// live exclusively in Python and are invoked through this JSON stdin/stdout bridge.
const PYTHON_BOUNDARY_BRIDGE: &str = r#"
import importlib, json, os, sys
req = json.loads(sys.stdin.read() or "{}")
entry = req.get("entrypoint", "")
mod_name, _, attr = entry.partition(":")
if not mod_name or not attr:
    print(json.dumps({"ok": False, "error": f"invalid entrypoint: {entry!r}", "pid": os.getpid()}))
    sys.exit(0)
try:
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, attr)
    out = fn(req.get("payload"))
    print(json.dumps({"ok": True, "result": out, "pid": os.getpid()}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}", "pid": os.getpid()}))
"#;

/// Invoke a thin stateless Python boundary entrypoint on demand (JSON stdin -> JSON stdout).
///
/// @implements COM-3072
pub async fn invoke_python_boundary(req: &PythonHookRequest) -> Result<PythonHookResponse> {
    let python_bin = req
        .python_bin
        .clone()
        .or_else(|| std::env::var("SE_LOOP_PYTHON").ok())
        .unwrap_or_else(|| "python3".to_string());

    let mut cmd = Command::new(&python_bin);
    cmd.arg("-c")
        .arg(PYTHON_BOUNDARY_BRIDGE)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .env("SE_LOOP_PYTHON_BOUNDARY_LAYER", &req.layer)
        .kill_on_drop(true);

    if let Some(cwd) = &req.cwd {
        cmd.current_dir(cwd);
    }
    for (k, v) in &req.env {
        cmd.env(k, v);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("spawn python boundary '{python_bin}' failed: {e}"))?;

    let input = serde_json::to_vec(&json!({
        "layer": req.layer,
        "entrypoint": req.entrypoint,
        "payload": req.payload,
    }))
    .map_err(|e| format!("serialize python boundary request: {e}"))?;

    if let Some(mut stdin) = child.stdin.take() {
        stdin
            .write_all(&input)
            .await
            .map_err(|e| format!("write python boundary stdin: {e}"))?;
        let _ = stdin.shutdown().await;
    }

    let output = if let Some(secs) = req.timeout_secs {
        tokio::time::timeout(Duration::from_secs(secs), child.wait_with_output())
            .await
            .map_err(|_| {
                format!(
                    "python boundary '{}' timed out after {secs}s",
                    req.entrypoint
                )
            })?
            .map_err(|e| format!("wait python boundary: {e}"))?
    } else {
        child
            .wait_with_output()
            .await
            .map_err(|e| format!("wait python boundary: {e}"))?
    };

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Ok(PythonHookResponse {
            layer: req.layer.clone(),
            ok: false,
            result: Value::Null,
            error: Some(format!(
                "python boundary exited {:?}: {}",
                output.status.code(),
                stderr.trim()
            )),
            pid: None,
        });
    }

    let stdout = String::from_utf8_lossy(&output.stdout);
    let last_line = stdout
        .lines()
        .rev()
        .find(|line| !line.trim().is_empty())
        .unwrap_or("");
    let parsed: Value = serde_json::from_str(last_line).map_err(|e| {
        format!(
            "parse python boundary JSON from '{}': {e} (stdout={})",
            req.entrypoint,
            stdout.trim()
        )
    })?;

    Ok(PythonHookResponse {
        layer: req.layer.clone(),
        ok: parsed.get("ok").and_then(Value::as_bool).unwrap_or(false),
        result: parsed.get("result").cloned().unwrap_or(Value::Null),
        error: parsed
            .get("error")
            .and_then(Value::as_str)
            .map(ToString::to_string),
        pid: parsed.get("pid").and_then(Value::as_u64).map(|p| p as u32),
    })
}

/// Prepare a detached git worktree for an isolated worker slot using `supervise_worker_slot`.
async fn prepare_git_worktree(
    slot_id: usize,
    project: &Path,
    task_id: &str,
    spec: &WorktreeSpec,
) -> Result<PathBuf> {
    let worktrees_root = project.join("runtime").join("worktrees");
    fs::create_dir_all(&worktrees_root)
        .map_err(|e| format!("create worktrees root {}: {e}", worktrees_root.display()))?;
    let safe_id: String = task_id
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .collect();
    let wt_path = worktrees_root.join(format!("slot-{slot_id}-{safe_id}"));
    if wt_path.exists() {
        let _ = fs::remove_dir_all(&wt_path);
    }

    let git_ref = spec.git_ref.clone().unwrap_or_else(|| "HEAD".to_string());
    let status = supervise_worker_slot(
        slot_id,
        WorkerCommand {
            program: "git".into(),
            args: vec![
                "-C".into(),
                spec.repo_root.to_string_lossy().into_owned(),
                "worktree".into(),
                "add".into(),
                "--detach".into(),
                wt_path.to_string_lossy().into_owned(),
                git_ref,
            ],
            cwd: None,
            env: BTreeMap::new(),
            kind: WorkerKind::Git,
            timeout_secs: Some(60),
        },
    )
    .await?;

    if !status.success() {
        return Err(format!(
            "git worktree add failed with exit code {:?}",
            status.code()
        ));
    }
    Ok(wt_path)
}

async fn cleanup_git_worktree(slot_id: usize, spec: &WorktreeSpec, wt_path: &Path) {
    let _ = supervise_worker_slot(
        slot_id,
        WorkerCommand {
            program: "git".into(),
            args: vec![
                "-C".into(),
                spec.repo_root.to_string_lossy().into_owned(),
                "worktree".into(),
                "remove".into(),
                "--force".into(),
                wt_path.to_string_lossy().into_owned(),
            ],
            cwd: None,
            env: BTreeMap::new(),
            kind: WorkerKind::Git,
            timeout_secs: Some(30),
        },
    )
    .await;
}

/// Execute a single claimed task: pre-hooks (stateless Python on demand), optional git worktree,
/// supervised worker process, done-gate orchestration, and atomic receipt output.
async fn execute_claimed_task(
    project: PathBuf,
    queue_dir: PathBuf,
    slot_id: usize,
    claimed_path: PathBuf,
    task: QueuedTask,
) {
    let started_at = Utc::now().to_rfc3339();
    let mut pre_hook_results = Vec::new();
    let mut cmd = task.command.clone();
    let mut failed_reason: Option<String> = None;

    // 1. Thin stateless Python pre-hooks (prompt, methodology, coordinator) invoked on demand.
    for hook in &task.pre_hooks {
        match invoke_python_boundary(hook).await {
            Ok(resp) => {
                if !resp.ok {
                    failed_reason = Some(
                        resp.error
                            .clone()
                            .unwrap_or_else(|| format!("python hook '{}' failed", hook.layer)),
                    );
                    pre_hook_results.push(resp);
                    break;
                }
                if let Some(env_map) = resp.result.get("env").and_then(Value::as_object) {
                    for (k, v) in env_map {
                        if let Some(s) = v.as_str() {
                            cmd.env.insert(k.clone(), s.to_string());
                        }
                    }
                }
                pre_hook_results.push(resp);
            }
            Err(err) => {
                failed_reason = Some(err.clone());
                pre_hook_results.push(PythonHookResponse {
                    layer: hook.layer.clone(),
                    ok: false,
                    result: Value::Null,
                    error: Some(err),
                    pid: None,
                });
                break;
            }
        }
    }

    // 2. Optional git worktree / snapshot prep.
    let mut created_worktree: Option<PathBuf> = None;
    if failed_reason.is_none()
        && let Some(wt_spec) = &task.worktree
    {
        match prepare_git_worktree(slot_id, &project, &task.id, wt_spec).await {
            Ok(wt_path) => {
                cmd.cwd = Some(wt_path.clone());
                created_worktree = Some(wt_path);
            }
            Err(err) => {
                failed_reason = Some(err);
            }
        }
    }

    // 3. Supervise the worker child process.
    let mut exit_code: Option<i32> = None;
    let mut worker_ok = false;
    if failed_reason.is_none() {
        match supervise_worker_slot(slot_id, cmd).await {
            Ok(status) => {
                exit_code = status.code();
                worker_ok = status.success();
                if !worker_ok {
                    failed_reason = Some(format!("worker exited with code {:?}", exit_code));
                }
            }
            Err(err) => {
                failed_reason = Some(err);
            }
        }
    }

    // 4. Done-gate orchestration (external command or on-demand stateless Python hook).
    let mut done_gate_passed = worker_ok;
    let mut done_gate_error = failed_reason.clone();
    if worker_ok && let Some(gate) = &task.done_gate {
        match gate {
            DoneGateSpec::Command { command } => {
                let mut gate_cmd = command.clone();
                if gate_cmd.cwd.is_none() {
                    gate_cmd.cwd = created_worktree.clone();
                }
                match supervise_worker_slot(slot_id, gate_cmd).await {
                    Ok(status) if status.success() => {
                        done_gate_passed = true;
                        done_gate_error = None;
                    }
                    Ok(status) => {
                        done_gate_passed = false;
                        done_gate_error = Some(format!(
                            "done_gate command failed with exit code {:?}",
                            status.code()
                        ));
                    }
                    Err(err) => {
                        done_gate_passed = false;
                        done_gate_error = Some(err);
                    }
                }
            }
            DoneGateSpec::PythonHook { hook } => match invoke_python_boundary(hook).await {
                Ok(resp) if resp.ok => {
                    let rejection = resp
                        .result
                        .as_str()
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                        .map(ToString::to_string)
                        .or_else(|| {
                            resp.result
                                .get("rejection")
                                .and_then(Value::as_str)
                                .map(str::trim)
                                .filter(|s| !s.is_empty())
                                .map(ToString::to_string)
                        });
                    if let Some(reason) = rejection {
                        done_gate_passed = false;
                        done_gate_error = Some(reason);
                    } else {
                        done_gate_passed = true;
                        done_gate_error = None;
                    }
                }
                Ok(resp) => {
                    done_gate_passed = false;
                    done_gate_error = resp
                        .error
                        .or_else(|| Some("python done_gate hook failed".into()));
                }
                Err(err) => {
                    done_gate_passed = false;
                    done_gate_error = Some(err);
                }
            },
        }
    }

    // 5. Worktree cleanup if configured.
    if let (Some(wt_spec), Some(wt_path)) = (&task.worktree, &created_worktree)
        && wt_spec.cleanup
    {
        cleanup_git_worktree(slot_id, wt_spec, wt_path).await;
    }

    let finished_at = Utc::now().to_rfc3339();
    let status_label = if worker_ok && done_gate_passed {
        "done"
    } else {
        "failed"
    };
    let receipt = TaskReceipt {
        task_id: task.id.clone(),
        slot_id,
        worker_kind: task.command.kind.clone(),
        status: status_label.into(),
        exit_code,
        done_gate_passed,
        done_gate_error,
        pre_hook_results,
        worktree_path: created_worktree.map(|p| p.to_string_lossy().into_owned()),
        started_at,
        finished_at,
    };

    let dest_dir = queue_dir.join(status_label);
    let _ = fs::create_dir_all(&dest_dir);
    let dest_path = dest_dir.join(format!("{}.json", task.id));
    let tmp_path = dest_dir.join(format!(".{}.json.tmp", task.id));
    if let Ok(bytes) = serde_json::to_vec_pretty(&receipt)
        && fs::write(&tmp_path, bytes).is_ok()
    {
        let _ = fs::rename(&tmp_path, &dest_path);
    }
    let _ = fs::remove_file(&claimed_path);
}

fn ensure_queue_dirs(queue_dir: &Path) -> Result<()> {
    for sub in ["pending", "claimed", "done", "failed"] {
        fs::create_dir_all(queue_dir.join(sub))
            .map_err(|e| format!("create queue subdir {sub}: {e}"))?;
    }
    Ok(())
}

fn list_pending_files(pending_dir: &Path) -> Vec<PathBuf> {
    let mut files: Vec<PathBuf> = fs::read_dir(pending_dir)
        .into_iter()
        .flatten()
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| path.extension().and_then(|e| e.to_str()) == Some("json"))
        .collect();
    files.sort();
    files
}

fn drain_file_matches_pid(path: &Path, my_pid: u64) -> bool {
    if !path.is_file() {
        return false;
    }
    let Ok(raw) = fs::read_to_string(path) else {
        return true;
    };
    let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return true;
    };
    match val.get("pid").and_then(|v| v.as_u64()) {
        Some(target_pid) => target_pid == my_pid,
        None => true,
    }
}

fn drain_requested(project: &Path) -> bool {
    let my_pid = u64::from(std::process::id());
    drain_file_matches_pid(&project.join(".spec-editor").join("drain.json"), my_pid)
        || drain_file_matches_pid(&project.join("runtime").join("drain.json"), my_pid)
}

/// Native multi-threaded tokio execution loop entry point matching the COM-3072 contract.
///
/// @implements COM-3072
pub async fn run_execution_loop_native(project: PathBuf, max_slots: usize) -> Result<()> {
    run_execution_loop_with_config(LoopConfig::new(project, max_slots)).await
}

fn parse_redis_endpoint(url: &str) -> Result<(String, Option<String>)> {
    let trimmed = url.trim();
    if trimmed.is_empty() {
        return Err("redis url must not be empty".into());
    }
    let rest = trimmed
        .strip_prefix("redis://")
        .or_else(|| trimmed.strip_prefix("rediss://"))
        .unwrap_or(trimmed);
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let (auth_part, host_port_raw) = match authority.rsplit_once('@') {
        Some((auth, hp)) => (Some(auth), hp),
        None => (None, authority),
    };
    let password = auth_part.and_then(|auth| {
        let pass = match auth.split_once(':') {
            Some((_, p)) => p,
            None => auth,
        };
        if pass.is_empty() {
            None
        } else {
            Some(pass.to_string())
        }
    });
    if host_port_raw.is_empty() {
        return Err(format!("invalid redis url '{url}': missing host"));
    }
    let addr = if host_port_raw.starts_with('[') {
        if host_port_raw.contains("]:") {
            host_port_raw.to_string()
        } else {
            format!("{host_port_raw}:6379")
        }
    } else if host_port_raw.contains(':') {
        host_port_raw.to_string()
    } else {
        format!("{host_port_raw}:6379")
    };
    Ok((addr, password))
}

async fn probe_redis_once(addr: &str, password: Option<&str>, timeout: Duration) -> Result<()> {
    let mut stream = tokio::time::timeout(timeout, TcpStream::connect(addr))
        .await
        .map_err(|_| format!("redis connect to {addr} timed out"))?
        .map_err(|e| format!("redis connect to {addr} failed: {e}"))?;

    let mut buf = [0u8; 128];
    if let Some(pass) = password {
        let auth_cmd = format!("*2\r\n$4\r\nAUTH\r\n${}\r\n{}\r\n", pass.len(), pass);
        tokio::time::timeout(timeout, stream.write_all(auth_cmd.as_bytes()))
            .await
            .map_err(|_| "redis AUTH write timed out".to_string())?
            .map_err(|e| format!("redis AUTH write failed: {e}"))?;
        let n = tokio::time::timeout(timeout, stream.read(&mut buf))
            .await
            .map_err(|_| "redis AUTH read timed out".to_string())?
            .map_err(|e| format!("redis AUTH read failed: {e}"))?;
        let reply = String::from_utf8_lossy(&buf[..n]);
        if !reply.starts_with("+OK") {
            return Err(format!("redis AUTH rejected: {}", reply.trim()));
        }
    }

    tokio::time::timeout(timeout, stream.write_all(b"*1\r\n$4\r\nPING\r\n"))
        .await
        .map_err(|_| "redis PING write timed out".to_string())?
        .map_err(|e| format!("redis PING write failed: {e}"))?;
    let n = tokio::time::timeout(timeout, stream.read(&mut buf))
        .await
        .map_err(|_| "redis PING read timed out".to_string())?
        .map_err(|e| format!("redis PING read failed: {e}"))?;
    let reply = String::from_utf8_lossy(&buf[..n]);
    if reply.starts_with("+PONG") {
        Ok(())
    } else {
        Err(format!("unexpected redis PING reply: {}", reply.trim()))
    }
}

fn write_resident_report(path: &Path, report: &ResidentSupervisionReport) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = path.with_extension("json.tmp");
    if let Ok(bytes) = serde_json::to_vec_pretty(report)
        && fs::write(&tmp, bytes).is_ok()
    {
        let _ = fs::rename(&tmp, path);
    }
}

/// Connect to the startup Redis queue endpoint with exponential reconnect backoff.
///
/// Retries failed connection or `PING` probes using exponential backoff capped at
/// `cfg.max_backoff_ms` until connected, `cfg.max_attempts` is exhausted, or
/// shutdown/drain is requested.
///
/// @implements COM-3119
pub async fn connect_redis_with_backoff(
    cfg: &RedisBackoffConfig,
    project: Option<&Path>,
    mut shutdown: watch::Receiver<bool>,
) -> Result<RedisConnectReport> {
    let (addr, password) = parse_redis_endpoint(&cfg.url)?;
    let initial_ms = cfg.initial_backoff_ms.max(1);
    let max_ms = cfg.max_backoff_ms.max(initial_ms);
    let timeout = Duration::from_millis(cfg.connect_timeout_ms.max(50));

    let mut report = RedisConnectReport {
        url: cfg.url.clone(),
        connected: false,
        attempts: 0,
        backoff_delays_ms: Vec::new(),
        last_error: None,
    };

    loop {
        if *shutdown.borrow() || project.is_some_and(drain_requested) {
            return Err(format!(
                "redis_startup_aborted: shutdown requested after {} attempts (last_error={:?})",
                report.attempts, report.last_error
            ));
        }

        report.attempts += 1;
        match probe_redis_once(&addr, password.as_deref(), timeout).await {
            Ok(()) => {
                report.connected = true;
                return Ok(report);
            }
            Err(err) => {
                report.last_error = Some(err.clone());
                if cfg.max_attempts > 0 && report.attempts >= cfg.max_attempts {
                    return Err(format!(
                        "redis_startup_connect_failed: attempts={} url={} last_error={err}",
                        report.attempts, cfg.url
                    ));
                }
                let shift = (report.attempts.saturating_sub(1)).min(62) as u32;
                let delay_ms = initial_ms
                    .saturating_mul(1u64.checked_shl(shift).unwrap_or(u64::MAX))
                    .min(max_ms);
                report.backoff_delays_ms.push(delay_ms);

                tokio::select! {
                    _ = tokio::time::sleep(Duration::from_millis(delay_ms)) => {}
                    _ = shutdown.changed() => {
                        if *shutdown.borrow() {
                            return Err(format!(
                                "redis_startup_aborted: shutdown during backoff after {} attempts",
                                report.attempts
                            ));
                        }
                    }
                }
            }
        }
    }
}

/// Supervise resilient resident worker slots (`coding`, `tester`, `devops`, `reengineer`)
/// with startup Redis reconnect backoff and automatic respawn of crashed resident slots
/// when `idle_stop_minutes == 0`.
///
/// @implements COM-3119
/// @implements COM-3119.supervise_resilient_resident_slots
pub async fn supervise_resilient_resident_slots(
    project: PathBuf,
    specs: Vec<ResidentSlotSpec>,
    default_idle_stop_minutes: u64,
    redis: Option<RedisBackoffConfig>,
    shutdown: watch::Receiver<bool>,
    state_path: Option<PathBuf>,
) -> Result<ResidentSupervisionReport> {
    let redis_report = if let Some(redis_cfg) = redis {
        Some(connect_redis_with_backoff(&redis_cfg, Some(&project), shutdown.clone()).await?)
    } else {
        None
    };

    Ok(supervise_resident_slots_inner(
        project,
        specs,
        default_idle_stop_minutes,
        redis_report,
        shutdown,
        state_path,
    )
    .await)
}

async fn supervise_resident_slots_inner(
    project: PathBuf,
    specs: Vec<ResidentSlotSpec>,
    default_idle_stop_minutes: u64,
    redis_report: Option<RedisConnectReport>,
    shutdown: watch::Receiver<bool>,
    state_path: Option<PathBuf>,
) -> ResidentSupervisionReport {
    let mut initial_slots = Vec::new();
    let mut slot_defs = Vec::new();
    let mut next_slot_id: usize = 0;

    for spec in specs {
        let count = spec.count.max(1);
        let effective_idle = spec.idle_stop_minutes.unwrap_or(default_idle_stop_minutes);
        let resident = effective_idle == 0 && is_resident_worker_role(&spec.role);
        for role_slot in 0..count {
            let slot_id = next_slot_id;
            next_slot_id += 1;
            let idx = initial_slots.len();
            initial_slots.push(ResidentSlotStats {
                role: spec.role.clone(),
                slot_id,
                role_slot,
                resident,
                launches: 0,
                respawns: 0,
                crashes: 0,
                last_exit_code: None,
                last_error: None,
            });
            slot_defs.push((
                idx,
                slot_id,
                role_slot,
                effective_idle,
                resident,
                spec.clone(),
            ));
        }
    }

    let shared_report = Arc::new(Mutex::new(ResidentSupervisionReport {
        redis: redis_report,
        slots: initial_slots,
    }));

    if let Some(ref path) = state_path
        && let Ok(guard) = shared_report.lock()
    {
        write_resident_report(path, &guard);
    }

    let mut join_set: JoinSet<()> = JoinSet::new();
    for (idx, slot_id, role_slot, effective_idle, resident, spec) in slot_defs {
        let project_clone = project.clone();
        let mut slot_shutdown = shutdown.clone();
        let report_ref = shared_report.clone();
        let state_path_clone = state_path.clone();

        join_set.spawn(async move {
            let mut respawn_count: usize = 0;
            loop {
                if *slot_shutdown.borrow() || drain_requested(&project_clone) {
                    break;
                }

                let mut cmd = spec.command.clone();
                cmd.env.insert("SE_LOOP_ROLE".into(), spec.role.clone());
                cmd.env
                    .insert("SE_LOOP_ROLE_SLOT".into(), role_slot.to_string());
                cmd.env
                    .insert("SE_LOOP_RESPAWN_COUNT".into(), respawn_count.to_string());
                cmd.env.insert(
                    "SE_LOOP_IDLE_STOP_MINUTES".into(),
                    effective_idle.to_string(),
                );

                if let Ok(mut guard) = report_ref.lock() {
                    guard.slots[idx].launches += 1;
                    if let Some(ref path) = state_path_clone {
                        write_resident_report(path, &guard);
                    }
                }

                let outcome = tokio::select! {
                    res = supervise_worker_slot(slot_id, cmd) => Some(res),
                    _ = slot_shutdown.changed() => None
                };

                let Some(res) = outcome else {
                    break;
                };

                let crashed = match &res {
                    Ok(status) => !status.success(),
                    Err(_) => true,
                };

                if let Ok(mut guard) = report_ref.lock() {
                    let slot_stat = &mut guard.slots[idx];
                    match res {
                        Ok(status) => {
                            slot_stat.last_exit_code = status.code();
                            if !status.success() {
                                slot_stat.crashes += 1;
                                slot_stat.last_error = Some(format!(
                                    "resident role '{}' slot {} exited with code {:?}",
                                    spec.role,
                                    role_slot,
                                    status.code()
                                ));
                            } else {
                                slot_stat.last_error = None;
                            }
                        }
                        Err(err) => {
                            slot_stat.crashes += 1;
                            slot_stat.last_exit_code = None;
                            slot_stat.last_error = Some(err);
                        }
                    }
                    if let Some(ref path) = state_path_clone {
                        write_resident_report(path, &guard);
                    }
                }

                if *slot_shutdown.borrow() || drain_requested(&project_clone) {
                    break;
                }

                let under_cap = spec.max_respawns.is_none_or(|cap| respawn_count < cap);
                // When idle_stop_minutes == 0 for a resident role, automatically respawn crashed
                // slots until recovery, shutdown/drain, or configured cap.
                if !resident || !crashed || !under_cap {
                    break;
                }

                respawn_count += 1;
                if let Ok(mut guard) = report_ref.lock() {
                    guard.slots[idx].respawns = respawn_count;
                    if let Some(ref path) = state_path_clone {
                        write_resident_report(path, &guard);
                    }
                }

                let backoff = Duration::from_millis(spec.respawn_backoff_ms.max(10));
                tokio::select! {
                    _ = tokio::time::sleep(backoff) => {}
                    _ = slot_shutdown.changed() => {
                        if *slot_shutdown.borrow() {
                            break;
                        }
                    }
                }
            }
        });
    }

    while join_set.join_next().await.is_some() {}

    let final_report = shared_report.lock().map(|g| g.clone()).unwrap_or_default();
    if let Some(ref path) = state_path {
        write_resident_report(path, &final_report);
    }
    final_report
}

/// Configurable native tokio execution loop with queue polling, slot and host-load
/// permit governance, duplicate-loop prevention, git worktree prep, done-gate
/// orchestration, startup Redis reconnect backoff, resident slot respawn, and graceful drain.
///
fn read_revision_marker(marker: &Path) -> Option<String> {
    let raw = fs::read_to_string(marker).ok()?;
    let parsed = serde_json::from_str::<Value>(&raw).ok()?;
    let rev = parsed.get("revision").and_then(Value::as_str)?.trim();
    (!rev.is_empty()).then(|| rev.to_owned())
}

fn resolve_startup_build_revision(project: &Path) -> String {
    if let Ok(rev) = std::env::var("SPEC_EDITOR_BUILD_REVISION") {
        let trimmed = rev.trim();
        if !trimmed.is_empty() {
            return trimmed.to_owned();
        }
    }
    if let Ok(blue_root) = std::env::var("SPEC_EDITOR_BLUE_ROOT") {
        let trimmed = blue_root.trim();
        if !trimmed.is_empty()
            && let Some(rev) = read_revision_marker(&Path::new(trimmed).join(".blue-revision.json"))
        {
            return rev;
        }
    }
    if let (Ok(home), Some(name)) = (std::env::var("HOME"), project.file_name()) {
        let marker = Path::new(&home)
            .join(".spec-editor")
            .join("builds")
            .join(name)
            .join("current")
            .join(".blue-revision.json");
        if let Some(rev) = read_revision_marker(&marker) {
            return rev;
        }
    }
    if let Some(rev) = read_revision_marker(&project.join(".blue").join(".blue-revision.json")) {
        return rev;
    }
    String::new()
}

/// Emit one `loop/*` lifecycle event (`loop/started`, `loop/heartbeat`, `loop/stopped`)
/// into `se-server` via `<project>/runtime/mcp-http.json`. Best-effort with short
/// timeouts so queue polling and shutdown never hang when the MCP server is restarting.
async fn emit_loop_journal_event(
    project: &Path,
    kind: &str,
    pid: u32,
    revision: &str,
) -> Result<()> {
    let record_path = project.join("runtime").join("mcp-http.json");
    let Ok(raw) = fs::read_to_string(&record_path) else {
        return Ok(());
    };
    let parsed: Value = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    let Some(port) = parsed
        .get("port")
        .and_then(Value::as_u64)
        .and_then(|p| u16::try_from(p).ok())
    else {
        return Ok(());
    };
    let mut payload = json!({ "pid": pid });
    if !revision.is_empty() {
        payload["revision"] = Value::String(revision.to_owned());
    }
    let body = serde_json::to_vec(&json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "spec_editor_system",
            "arguments": {
                "command": "append_journal",
                "project_path": project.to_string_lossy(),
                "args": {
                    "ts": Utc::now().to_rfc3339(),
                    "kind": kind,
                    "elements": ["COM-941"],
                    "payload": payload,
                }
            }
        }
    }))
    .map_err(|e| e.to_string())?;
    let mut stream = tokio::time::timeout(
        Duration::from_millis(800),
        TcpStream::connect(("127.0.0.1", port)),
    )
    .await
    .map_err(|_| "connect timeout".to_owned())?
    .map_err(|e| e.to_string())?;
    let req = format!(
        "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    tokio::time::timeout(Duration::from_millis(800), async {
        stream.write_all(req.as_bytes()).await?;
        stream.write_all(&body).await?;
        stream.flush().await?;
        let mut sink = [0u8; 512];
        let _ = stream.read(&mut sink).await;
        Ok::<(), std::io::Error>(())
    })
    .await
    .map_err(|_| "write timeout".to_owned())?
    .map_err(|e| e.to_string())
}

/// @implements COM-3072
/// @implements COM-3119
pub async fn run_execution_loop_with_config(config: LoopConfig) -> Result<()> {
    let project = fs::canonicalize(&config.project).unwrap_or_else(|_| config.project.clone());
    let max_slots = config.max_slots.max(1);
    let queue_dir = config.resolved_queue_dir();
    let state_dir = config.resolved_state_dir();

    ensure_queue_dirs(&queue_dir)?;
    let lock = ProjectLoopLock::acquire(&project, &state_dir, max_slots)?;
    let loop_pid = std::process::id();
    let startup_revision = resolve_startup_build_revision(&project);
    let _ = emit_loop_journal_event(&project, "loop/started", loop_pid, &startup_revision).await;
    let mut last_journal_beat = std::time::Instant::now();

    let (shutdown_tx, shutdown_rx) = watch::channel(false);
    let resident_state_path = state_dir.join(format!(
        "se-loop-{}.resident.json",
        project_lock_key(&project)
    ));

    // Resilient startup Redis reconnect backoff before entering queue/slot supervision.
    let redis_report = if let Some(ref redis_cfg) = config.redis {
        let report =
            connect_redis_with_backoff(redis_cfg, Some(&project), shutdown_rx.clone()).await?;
        write_resident_report(
            &resident_state_path,
            &ResidentSupervisionReport {
                redis: Some(report.clone()),
                slots: Vec::new(),
            },
        );
        Some(report)
    } else {
        None
    };

    // Supervise resident worker slots (coding, tester, devops, reengineer) when configured.
    let resident_handle = if !config.resident_slots.is_empty() {
        let project_res = project.clone();
        let specs = config.resident_slots.clone();
        let idle_stop = config.idle_stop_minutes;
        let rx = shutdown_rx.clone();
        let state_path = resident_state_path.clone();
        let startup_redis = redis_report.clone();
        Some(tokio::spawn(async move {
            supervise_resident_slots_inner(
                project_res,
                specs,
                idle_stop,
                startup_redis,
                rx,
                Some(state_path),
            )
            .await
        }))
    } else {
        None
    };

    let semaphore = Arc::new(Semaphore::new(max_slots));
    let free_slots = Arc::new(Mutex::new((0..max_slots).collect::<VecDeque<usize>>()));
    let mut join_set: JoinSet<()> = JoinSet::new();

    let poll_interval = Duration::from_millis(config.poll_interval_ms.max(5));
    let mut sigterm =
        tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).ok();

    loop {
        // Reap any completed worker tasks without blocking.
        while join_set.try_join_next().is_some() {}

        let active_slots = max_slots.saturating_sub(semaphore.available_permits());
        lock.touch_heartbeat(&project, max_slots, active_slots);
        if last_journal_beat.elapsed() >= Duration::from_secs(30) {
            last_journal_beat = std::time::Instant::now();
            let proj_hb = project.clone();
            let rev_hb = startup_revision.clone();
            tokio::spawn(async move {
                let _ =
                    emit_loop_journal_event(&proj_hb, "loop/heartbeat", loop_pid, &rev_hb).await;
            });
        }

        let should_drain = drain_requested(&project);
        let pending = list_pending_files(&queue_dir.join("pending"));

        if !should_drain && !pending.is_empty() && host_load_permits(config.max_load_avg) {
            for pending_path in pending {
                if !host_load_permits(config.max_load_avg) {
                    break;
                }
                let Ok(permit) = semaphore.clone().try_acquire_owned() else {
                    break;
                };
                let Some(file_name) = pending_path.file_name().map(ToOwned::to_owned) else {
                    drop(permit);
                    continue;
                };
                let claimed_path = queue_dir.join("claimed").join(&file_name);
                if fs::rename(&pending_path, &claimed_path).is_err() {
                    drop(permit);
                    continue;
                }

                let raw = match fs::read_to_string(&claimed_path) {
                    Ok(text) => text,
                    Err(_) => {
                        let _ = fs::remove_file(&claimed_path);
                        drop(permit);
                        continue;
                    }
                };
                let task: QueuedTask = match serde_json::from_str(&raw) {
                    Ok(t) => t,
                    Err(_) => {
                        let _ =
                            fs::rename(&claimed_path, queue_dir.join("failed").join(&file_name));
                        drop(permit);
                        continue;
                    }
                };

                let slot_id = {
                    let mut slots = free_slots.lock().expect("slot pool poisoned");
                    slots.pop_front().unwrap_or(0)
                };
                let slots_return = free_slots.clone();
                let project_clone = project.clone();
                let queue_clone = queue_dir.clone();

                join_set.spawn(async move {
                    execute_claimed_task(project_clone, queue_clone, slot_id, claimed_path, task)
                        .await;
                    if let Ok(mut slots) = slots_return.lock() {
                        slots.push_back(slot_id);
                    }
                    drop(permit);
                });
            }
        }

        let resident_idle = resident_handle
            .as_ref()
            .is_none_or(|handle| handle.is_finished());

        if should_drain
            || (config.exit_when_idle
                && list_pending_files(&queue_dir.join("pending")).is_empty()
                && join_set.is_empty()
                && resident_idle)
        {
            break;
        }

        tokio::select! {
            _ = tokio::time::sleep(poll_interval) => {}
            _ = tokio::signal::ctrl_c() => {
                break;
            }
            _ = async {
                if let Some(sig) = sigterm.as_mut() {
                    sig.recv().await;
                } else {
                    std::future::pending::<()>().await;
                }
            } => {
                break;
            }
        }
    }

    // Signal resident slots to stop and drain all active worker slots before releasing the lock.
    let _ = shutdown_tx.send(true);
    if let Some(handle) = resident_handle {
        let _ = handle.await;
    }
    while join_set.join_next().await.is_some() {}
    let _ = emit_loop_journal_event(&project, "loop/stopped", loop_pid, &startup_revision).await;
    drop(lock);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir =
            std::env::temp_dir().join(format!("se-loop-test-{label}-{}-{id}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[tokio::test]
    async fn supervise_worker_slot_runs_and_sets_slot_env() {
        let status = supervise_worker_slot(
            7,
            WorkerCommand {
                program: "/bin/sh".into(),
                args: vec![
                    "-c".into(),
                    "test \"$SE_LOOP_SLOT_ID\" = \"7\" && test \"$SE_LOOP_WORKER_KIND\" = \"pytest\"".into(),
                ],
                cwd: None,
                env: BTreeMap::new(),
                kind: WorkerKind::Pytest,
                timeout_secs: Some(5),
            },
        )
        .await
        .expect("supervise worker");
        assert!(status.success());
    }

    #[tokio::test]
    async fn duplicate_loop_lock_refuses_second_instance() {
        let project = temp_dir("dup");
        let state_dir = project.join("state");
        let _first = ProjectLoopLock::acquire(&project, &state_dir, 4).expect("first lock");
        let err = ProjectLoopLock::acquire(&project, &state_dir, 4)
            .err()
            .expect("second lock must fail");
        assert!(err.contains("execution_loop_already_running"), "{err}");
        let _ = fs::remove_dir_all(&project);
    }

    #[tokio::test]
    async fn loop_executes_parallel_slots_and_done_gate() {
        let project = temp_dir("parallel");
        let queue_dir = project.join("runtime").join("queue");
        ensure_queue_dirs(&queue_dir).expect("queue dirs");

        for i in 0..8 {
            let task = QueuedTask {
                id: format!("task-{i:02}"),
                command: WorkerCommand {
                    program: "/bin/sh".into(),
                    args: vec!["-c".into(), "true".into()],
                    cwd: None,
                    env: BTreeMap::new(),
                    kind: WorkerKind::Agy,
                    timeout_secs: Some(5),
                },
                worktree: None,
                pre_hooks: Vec::new(),
                done_gate: Some(DoneGateSpec::Command {
                    command: WorkerCommand {
                        program: "/bin/sh".into(),
                        args: vec!["-c".into(), "true".into()],
                        cwd: None,
                        env: BTreeMap::new(),
                        kind: WorkerKind::Pytest,
                        timeout_secs: Some(5),
                    },
                }),
            };
            fs::write(
                queue_dir.join("pending").join(format!("task-{i:02}.json")),
                serde_json::to_vec(&task).unwrap(),
            )
            .unwrap();
        }

        let mut cfg = LoopConfig::new(project.clone(), 4);
        cfg.exit_when_idle = true;
        cfg.poll_interval_ms = 10;
        run_execution_loop_with_config(cfg).await.expect("loop run");

        for i in 0..8 {
            let receipt_path = queue_dir.join("done").join(format!("task-{i:02}.json"));
            assert!(receipt_path.is_file(), "missing receipt {i}");
            let receipt: TaskReceipt =
                serde_json::from_str(&fs::read_to_string(&receipt_path).unwrap()).unwrap();
            assert_eq!(receipt.status, "done");
            assert!(receipt.done_gate_passed);
        }
        let _ = fs::remove_dir_all(&project);
    }

    #[tokio::test]
    async fn redis_startup_reconnect_backoff_succeeds_after_transient_failures() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind mock redis");
        let addr = listener.local_addr().expect("local addr");

        let server = tokio::spawn(async move {
            for attempt in 1..=3 {
                let (mut sock, _) = listener.accept().await.expect("accept");
                if attempt < 3 {
                    // Simulate transient startup failure by dropping connection before PONG.
                    drop(sock);
                    continue;
                }
                let mut buf = [0u8; 64];
                let _ = sock.read(&mut buf).await;
                let _ = sock.write_all(b"+PONG\r\n").await;
            }
        });

        let (_tx, rx) = watch::channel(false);
        let cfg = RedisBackoffConfig {
            url: format!("redis://{addr}/0"),
            initial_backoff_ms: 15,
            max_backoff_ms: 60,
            max_attempts: 5,
            connect_timeout_ms: 500,
        };
        let report = connect_redis_with_backoff(&cfg, None, rx)
            .await
            .expect("redis should connect on attempt 3");
        server.await.expect("mock redis task");

        assert!(report.connected);
        assert_eq!(report.attempts, 3);
        assert_eq!(report.backoff_delays_ms, vec![15, 30]);
    }

    #[tokio::test]
    async fn redis_startup_reconnect_backoff_exhausts_max_attempts() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind failing mock redis");
        let addr = listener.local_addr().expect("local addr");

        let server = tokio::spawn(async move {
            for _ in 0..3 {
                if let Ok((sock, _)) = listener.accept().await {
                    drop(sock);
                }
            }
        });

        let (_tx, rx) = watch::channel(false);
        let cfg = RedisBackoffConfig {
            url: format!("redis://{addr}"),
            initial_backoff_ms: 10,
            max_backoff_ms: 25,
            max_attempts: 3,
            connect_timeout_ms: 500,
        };
        let err = connect_redis_with_backoff(&cfg, None, rx)
            .await
            .expect_err("must fail after max_attempts");
        server.await.expect("mock redis task");

        assert!(err.contains("redis_startup_connect_failed"), "{err}");
        assert!(err.contains("attempts=3"), "{err}");
    }

    #[tokio::test]
    async fn supervise_resilient_resident_slots_respawns_crashed_resident_roles() {
        let project = temp_dir("resident-respawn");
        let state_path = project.join("runtime").join("resident.json");

        let crash_once_cmd = WorkerCommand {
            program: "/bin/sh".into(),
            args: vec![
                "-c".into(),
                "if [ \"$SE_LOOP_RESPAWN_COUNT\" = \"0\" ]; then exit 1; fi; exit 0".into(),
            ],
            cwd: None,
            env: BTreeMap::new(),
            kind: WorkerKind::Custom,
            timeout_secs: Some(5),
        };

        let mut specs: Vec<ResidentSlotSpec> = RESIDENT_WORKER_ROLES
            .iter()
            .map(|role| ResidentSlotSpec {
                role: (*role).to_string(),
                count: 1,
                command: crash_once_cmd.clone(),
                idle_stop_minutes: Some(0),
                respawn_backoff_ms: 10,
                max_respawns: Some(3),
            })
            .collect();

        // Non-resident slot (idle_stop_minutes > 0) must NOT respawn after crashing.
        specs.push(ResidentSlotSpec {
            role: "coding".into(),
            count: 1,
            command: crash_once_cmd,
            idle_stop_minutes: Some(30),
            respawn_backoff_ms: 10,
            max_respawns: Some(3),
        });

        let (_tx, rx) = watch::channel(false);
        let report = supervise_resilient_resident_slots(
            project.clone(),
            specs,
            0,
            None,
            rx,
            Some(state_path.clone()),
        )
        .await
        .expect("supervise resident slots");

        assert_eq!(report.slots.len(), 5);
        for (i, role) in RESIDENT_WORKER_ROLES.iter().enumerate() {
            let slot = &report.slots[i];
            assert_eq!(slot.role, *role);
            assert!(slot.resident, "role {role} must be resident");
            assert_eq!(slot.crashes, 1, "role {role} should crash once");
            assert_eq!(slot.respawns, 1, "role {role} should respawn once");
            assert_eq!(slot.launches, 2, "role {role} should launch twice");
            assert_eq!(slot.last_exit_code, Some(0));
        }

        let non_resident = &report.slots[4];
        assert!(!non_resident.resident);
        assert_eq!(non_resident.crashes, 1);
        assert_eq!(non_resident.respawns, 0);
        assert_eq!(non_resident.launches, 1);
        assert!(state_path.is_file());

        let _ = fs::remove_dir_all(&project);
    }

    #[tokio::test]
    async fn run_execution_loop_with_config_runs_redis_backoff_and_resident_respawn() {
        let project = temp_dir("loop-resident-redis");
        let state_dir = project.join("runtime").join("loop_state");

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind mock redis");
        let addr = listener.local_addr().expect("local addr");
        let server = tokio::spawn(async move {
            for attempt in 1..=3 {
                let (mut sock, _) = listener.accept().await.expect("accept");
                if attempt < 3 {
                    drop(sock);
                    continue;
                }
                let mut buf = [0u8; 64];
                let _ = sock.read(&mut buf).await;
                let _ = sock.write_all(b"+PONG\r\n").await;
            }
        });

        let mut cfg = LoopConfig::new(project.clone(), 4);
        cfg.state_dir = Some(state_dir.clone());
        cfg.poll_interval_ms = 10;
        cfg.exit_when_idle = true;
        cfg.idle_stop_minutes = 0;
        cfg.redis = Some(RedisBackoffConfig {
            url: format!("redis://{addr}"),
            initial_backoff_ms: 10,
            max_backoff_ms: 40,
            max_attempts: 5,
            connect_timeout_ms: 500,
        });
        cfg.resident_slots = RESIDENT_WORKER_ROLES
            .iter()
            .map(|role| ResidentSlotSpec {
                role: (*role).to_string(),
                count: 1,
                command: WorkerCommand {
                    program: "/bin/sh".into(),
                    args: vec![
                        "-c".into(),
                        "if [ \"$SE_LOOP_RESPAWN_COUNT\" = \"0\" ]; then exit 2; fi; exit 0".into(),
                    ],
                    cwd: None,
                    env: BTreeMap::new(),
                    kind: WorkerKind::Custom,
                    timeout_secs: Some(5),
                },
                idle_stop_minutes: None,
                respawn_backoff_ms: 10,
                max_respawns: Some(2),
            })
            .collect();

        run_execution_loop_with_config(cfg).await.expect("loop run");
        server.await.expect("mock redis");

        let canonical = fs::canonicalize(&project).unwrap_or_else(|_| project.clone());
        let resident_path = state_dir.join(format!(
            "se-loop-{}.resident.json",
            project_lock_key(&canonical)
        ));
        assert!(resident_path.is_file(), "resident state file missing");
        let report: ResidentSupervisionReport =
            serde_json::from_str(&fs::read_to_string(&resident_path).unwrap()).unwrap();
        let redis = report.redis.expect("redis report");
        assert!(redis.connected);
        assert_eq!(redis.attempts, 3);
        assert_eq!(redis.backoff_delays_ms, vec![10, 20]);
        assert_eq!(report.slots.len(), 4);
        for slot in &report.slots {
            assert!(slot.resident);
            assert_eq!(slot.crashes, 1);
            assert_eq!(slot.respawns, 1);
            assert_eq!(slot.launches, 2);
            assert_eq!(slot.last_exit_code, Some(0));
        }

        let _ = fs::remove_dir_all(&project);
    }

    #[test]
    fn test_parse_redis_endpoint_strips_query_and_fragment() {
        assert_eq!(
            parse_redis_endpoint("redis://localhost:6379?prefix=se"),
            Ok(("localhost:6379".to_string(), None))
        );
        assert_eq!(
            parse_redis_endpoint("redis://:secret@127.0.0.1:6379/0?prefix=se"),
            Ok(("127.0.0.1:6379".to_string(), Some("secret".to_string())))
        );
        assert_eq!(
            parse_redis_endpoint("redis://localhost?prefix=se"),
            Ok(("localhost:6379".to_string(), None))
        );
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn emit_loop_journal_event_posts_append_journal_rpc() {
        let project = temp_dir("hb");
        let rt_dir = project.join("runtime");
        fs::create_dir_all(&rt_dir).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        fs::write(rt_dir.join("mcp-http.json"), format!("{{\"port\":{port}}}")).unwrap();

        let srv = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut raw = Vec::new();
            let mut buf = [0u8; 4096];
            let mut expected_total: Option<usize> = None;
            loop {
                let n = sock.read(&mut buf).await.unwrap();
                if n == 0 {
                    break;
                }
                raw.extend_from_slice(&buf[..n]);
                if expected_total.is_none()
                    && let Some(hdr_end) = raw.windows(4).position(|w| w == b"\r\n\r\n")
                {
                    let headers = String::from_utf8_lossy(&raw[..hdr_end]);
                    let content_len = headers
                        .lines()
                        .find_map(|line| {
                            let (k, v) = line.split_once(':')?;
                            k.trim()
                                .eq_ignore_ascii_case("content-length")
                                .then(|| v.trim().parse::<usize>().ok())
                                .flatten()
                        })
                        .unwrap_or(0);
                    expected_total = Some(hdr_end + 4 + content_len);
                }
                if let Some(total) = expected_total
                    && raw.len() >= total
                {
                    break;
                }
            }
            let req = String::from_utf8_lossy(&raw).into_owned();
            let _ = sock
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
                .await;
            req
        });

        emit_loop_journal_event(&project, "loop/started", 98765, "rev-abc123")
            .await
            .expect("emit loop event");
        let received = srv.await.unwrap();
        assert!(
            received.contains("\"command\":\"append_journal\""),
            "{received}"
        );
        assert!(received.contains("\"kind\":\"loop/started\""), "{received}");
        assert!(received.contains("\"pid\":98765"), "{received}");
        assert!(
            received.contains("\"revision\":\"rev-abc123\""),
            "{received}"
        );

        // Also verify resolve_startup_build_revision reads .blue/.blue-revision.json.
        let blue_dir = project.join(".blue");
        fs::create_dir_all(&blue_dir).unwrap();
        fs::write(
            blue_dir.join(".blue-revision.json"),
            r#"{"revision":"deadbeef42"}"#,
        )
        .unwrap();
        if std::env::var("SPEC_EDITOR_BUILD_REVISION")
            .unwrap_or_default()
            .is_empty()
        {
            assert_eq!(resolve_startup_build_revision(&project), "deadbeef42");
        }

        let _ = fs::remove_dir_all(&project);
    }

    #[test]
    fn drain_requested_checks_spec_editor_and_runtime_paths_with_pid_guard() {
        let project = temp_dir("drain-paths");
        let spec_dir = project.join(".spec-editor");
        let runtime_dir = project.join("runtime");
        fs::create_dir_all(&spec_dir).unwrap();
        fs::create_dir_all(&runtime_dir).unwrap();

        assert!(!drain_requested(&project));

        // Stale drain file for a different PID must be ignored.
        let other_pid = u64::from(std::process::id()) + 999_999;
        fs::write(
            spec_dir.join("drain.json"),
            format!(r#"{{"pid":{other_pid},"requested_at":1.0,"timeout":600.0}}"#),
        )
        .unwrap();
        assert!(!drain_requested(&project));

        // Drain file matching our PID in .spec-editor/drain.json triggers drain.
        let my_pid = u64::from(std::process::id());
        fs::write(
            spec_dir.join("drain.json"),
            format!(r#"{{"pid":{my_pid},"requested_at":1.0,"timeout":600.0}}"#),
        )
        .unwrap();
        assert!(drain_requested(&project));
        fs::remove_file(spec_dir.join("drain.json")).unwrap();

        // Legacy runtime/drain.json without a pid field still triggers drain.
        fs::write(runtime_dir.join("drain.json"), "{}").unwrap();
        assert!(drain_requested(&project));

        let _ = fs::remove_dir_all(&project);
    }
}
