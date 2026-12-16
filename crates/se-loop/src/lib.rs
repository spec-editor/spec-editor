//! Native multi-threaded tokio execution loop (`se-loop`) owning queue polling,
//! slot and host-load permit governance, duplicate-loop prevention, git worktree/snapshot
//! prep, done-gate orchestration, and child process supervision (`agy`, `claude`, `codex`,
//! `pytest`, `git`).
//!
//! Prompt construction, methodology rules, and high-level LLM/coordinator plugins remain
//! in thin stateless Python invoked on demand as short-lived subprocesses.
//!
//! @implements COM-3072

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
use tokio::{io::AsyncWriteExt, process::Command, sync::Semaphore, task::JoinSet};

pub type Result<T> = std::result::Result<T, String>;

/// Supported supervised worker process kinds.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkerKind {
    Agy,
    Claude,
    Codex,
    Pytest,
    Git,
    PythonHook,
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

impl Default for WorkerKind {
    fn default() -> Self {
        Self::Custom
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

fn drain_requested(project: &Path) -> bool {
    project.join("runtime").join("drain.json").is_file()
}

/// Native multi-threaded tokio execution loop entry point matching the COM-3072 contract.
///
/// @implements COM-3072
pub async fn run_execution_loop_native(project: PathBuf, max_slots: usize) -> Result<()> {
    run_execution_loop_with_config(LoopConfig::new(project, max_slots)).await
}

/// Configurable native tokio execution loop with queue polling, slot and host-load
/// permit governance, duplicate-loop prevention, git worktree prep, done-gate
/// orchestration, and graceful drain.
///
/// @implements COM-3072
pub async fn run_execution_loop_with_config(config: LoopConfig) -> Result<()> {
    let project = fs::canonicalize(&config.project).unwrap_or_else(|_| config.project.clone());
    let max_slots = config.max_slots.max(1);
    let queue_dir = config.resolved_queue_dir();
    let state_dir = config.resolved_state_dir();

    ensure_queue_dirs(&queue_dir)?;
    let lock = ProjectLoopLock::acquire(&project, &state_dir, max_slots)?;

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

        if should_drain
            || (config.exit_when_idle
                && list_pending_files(&queue_dir.join("pending")).is_empty()
                && join_set.is_empty())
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

    // Graceful drain: wait for all active worker slots to finish before releasing the lock.
    while join_set.join_next().await.is_some() {}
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
}
