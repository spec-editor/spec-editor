//! OS-native file watcher (FSEvents on macOS, inotify on Linux) via `notify`.
//! Streams changed and deleted file paths to Python without walking directory trees.
//!
//! @implements COM-3101
//! @implements COM-3101.watch_project_changes_native

use super::error;
use notify::{Config, Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList},
};
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
    sync::{Arc, Condvar, Mutex},
    time::Duration,
};

#[derive(Default)]
struct WatcherState {
    changed: BTreeSet<String>,
    deleted: BTreeSet<String>,
    overflow: bool,
    closed: bool,
}

impl WatcherState {
    fn record_event(&mut self, event: Event) {
        if event.need_rescan() {
            self.overflow = true;
        }
        for path in event.paths {
            let key = path.to_string_lossy().into_owned();
            match event.kind {
                EventKind::Remove(_) => {
                    self.changed.remove(&key);
                    self.deleted.insert(key);
                }
                EventKind::Create(_) | EventKind::Modify(_) | EventKind::Any | EventKind::Other => {
                    if path.exists() {
                        self.deleted.remove(&key);
                        self.changed.insert(key);
                    } else {
                        self.changed.remove(&key);
                        self.deleted.insert(key);
                    }
                }
                EventKind::Access(_) => {}
            }
        }
    }

    fn has_pending(&self) -> bool {
        !self.changed.is_empty() || !self.deleted.is_empty() || self.overflow
    }

    fn take(&mut self) -> (Vec<String>, Vec<String>, bool) {
        let changed = std::mem::take(&mut self.changed).into_iter().collect();
        let deleted = std::mem::take(&mut self.deleted).into_iter().collect();
        let overflow = std::mem::take(&mut self.overflow);
        (changed, deleted, overflow)
    }
}

fn canonical_or_owned(path: &Path) -> PathBuf {
    std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf())
}

fn batch_to_py<'py>(
    py: Python<'py>,
    changed: Vec<String>,
    deleted: Vec<String>,
    overflow: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("changed", PyList::new(py, changed)?)?;
    dict.set_item("deleted", PyList::new(py, deleted)?)?;
    dict.set_item("overflow", overflow)?;
    Ok(dict)
}

/// Rust `notify`-crate file watcher (FSEvents / inotify) streaming changed and
/// deleted file paths for a project's code roots and `aspects/` directory.
///
/// @implements COM-3101
/// @implements COM-3101.watch_project_changes_native
#[pyclass(name = "ProjectWatcher", module = "spec_editor_core")]
pub(crate) struct PyProjectWatcher {
    watcher: Mutex<Option<RecommendedWatcher>>,
    shared: Arc<(Mutex<WatcherState>, Condvar)>,
    roots: Mutex<Vec<PathBuf>>,
}

impl PyProjectWatcher {
    pub(crate) fn open(roots: Vec<String>) -> Result<Self, String> {
        let shared = Arc::new((Mutex::new(WatcherState::default()), Condvar::new()));
        let cb_shared = Arc::clone(&shared);
        let mut watcher = RecommendedWatcher::new(
            move |res: notify::Result<Event>| {
                let (lock, cvar) = &*cb_shared;
                let Ok(mut state) = lock.lock() else {
                    return;
                };
                match res {
                    Ok(event) => state.record_event(event),
                    Err(_) => state.overflow = true,
                }
                cvar.notify_all();
            },
            Config::default(),
        )
        .map_err(|e| format!("Failed to initialize native file watcher: {e}"))?;

        let mut watched = Vec::new();
        for raw in roots {
            let path = canonical_or_owned(Path::new(&raw));
            if !path.exists() {
                continue;
            }
            if watched.contains(&path) {
                continue;
            }
            watcher
                .watch(&path, RecursiveMode::Recursive)
                .map_err(|e| format!("Failed to watch {}: {e}", path.display()))?;
            watched.push(path);
        }

        Ok(Self {
            watcher: Mutex::new(Some(watcher)),
            shared,
            roots: Mutex::new(watched),
        })
    }
}

#[pymethods]
impl PyProjectWatcher {
    #[new]
    #[pyo3(signature=(roots))]
    fn new(py: Python<'_>, roots: Vec<String>) -> PyResult<Self> {
        py.detach(|| Self::open(roots)).map_err(error)
    }

    fn watch(&self, py: Python<'_>, path: String) -> PyResult<()> {
        py.detach(|| {
            let target = canonical_or_owned(Path::new(&path));
            if !target.exists() {
                return Err(format!("Path does not exist: {}", target.display()));
            }
            let mut roots = self.roots.lock().map_err(|e| e.to_string())?;
            if roots.contains(&target) {
                return Ok(());
            }
            let mut guard = self.watcher.lock().map_err(|e| e.to_string())?;
            let watcher = guard
                .as_mut()
                .ok_or_else(|| "ProjectWatcher is closed".to_string())?;
            watcher
                .watch(&target, RecursiveMode::Recursive)
                .map_err(|e| format!("Failed to watch {}: {e}", target.display()))?;
            roots.push(target);
            Ok::<_, String>(())
        })
        .map_err(error)
    }

    fn drain<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (changed, deleted, overflow) = py
            .detach(|| {
                let (lock, _) = &*self.shared;
                let mut state = lock.lock().map_err(|e| e.to_string())?;
                Ok::<_, String>(state.take())
            })
            .map_err(error)?;
        batch_to_py(py, changed, deleted, overflow)
    }

    #[pyo3(signature=(timeout_ms=100))]
    fn wait<'py>(&self, py: Python<'py>, timeout_ms: u64) -> PyResult<Bound<'py, PyDict>> {
        let (changed, deleted, overflow) = py
            .detach(|| {
                let (lock, cvar) = &*self.shared;
                let mut state = lock.lock().map_err(|e| e.to_string())?;
                if !state.has_pending() && !state.closed && timeout_ms > 0 {
                    let (guard, _) = cvar
                        .wait_timeout(state, Duration::from_millis(timeout_ms))
                        .map_err(|e| e.to_string())?;
                    state = guard;
                }
                Ok::<_, String>(state.take())
            })
            .map_err(error)?;
        batch_to_py(py, changed, deleted, overflow)
    }

    fn roots(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        py.detach(|| {
            let roots = self.roots.lock().map_err(|e| e.to_string())?;
            Ok::<_, String>(
                roots
                    .iter()
                    .map(|p| p.to_string_lossy().into_owned())
                    .collect(),
            )
        })
        .map_err(error)
    }

    fn is_active(&self, py: Python<'_>) -> PyResult<bool> {
        py.detach(|| {
            let guard = self.watcher.lock().map_err(|e| e.to_string())?;
            Ok::<_, String>(guard.is_some())
        })
        .map_err(error)
    }

    fn close(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            let mut guard = self.watcher.lock().map_err(|e| e.to_string())?;
            *guard = None;
            let (lock, cvar) = &*self.shared;
            if let Ok(mut state) = lock.lock() {
                state.closed = true;
                cvar.notify_all();
            }
            Ok::<_, String>(())
        })
        .map_err(error)
    }
}

/// Start a native `notify`-crate file watcher for the given project roots.
///
/// @implements COM-3101
/// @implements COM-3101.watch_project_changes_native
#[pyfunction(name = "watch_project_changes_native")]
#[pyo3(signature=(roots))]
pub(crate) fn watch_project_changes_native(
    py: Python<'_>,
    roots: Vec<String>,
) -> PyResult<PyProjectWatcher> {
    py.detach(|| PyProjectWatcher::open(roots)).map_err(error)
}
