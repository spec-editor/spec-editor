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

    #[cfg(target_os = "macos")]
    fn record_path_change(&mut self, path: &Path) {
        let key = path.to_string_lossy().into_owned();
        if path.exists() {
            self.deleted.remove(&key);
            self.changed.insert(key);
        } else {
            self.changed.remove(&key);
            self.deleted.insert(key);
        }
    }

    #[cfg(target_os = "macos")]
    fn record_path_delete(&mut self, path: &Path) {
        let key = path.to_string_lossy().into_owned();
        self.changed.remove(&key);
        self.deleted.insert(key);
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

#[cfg(target_os = "macos")]
mod macos_kq {
    use super::WatcherState;
    use std::{
        collections::{BTreeSet, HashMap, HashSet},
        ffi::CString,
        os::unix::ffi::OsStrExt,
        path::{Path, PathBuf},
    };

    /// Maximum number of `O_EVTONLY` vnode descriptors held by one watcher's
    /// synchronous kqueue supplement. Large trees (> 128 entries) stay on
    /// FSEvents alone so we never approach `ulimit -n`.
    const MAX_VNODE_FDS: usize = 128;

    struct WatchedNode {
        path: PathBuf,
        is_dir: bool,
        children: BTreeSet<PathBuf>,
    }

    /// Synchronous macOS `EVFILT_VNODE` supplement paired with `FSEvents`.
    ///
    /// macOS `FSEvents` delivers asynchronously via `fseventsd` (~30–50ms lag),
    /// so immediate `drain()` right after a write returns empty. For small
    /// trees (<= 128 entries), `kqueue` delivers create/write/utime/delete
    /// synchronously at `t=0ms` with `O_EVTONLY` descriptors.
    pub(super) struct MacosKqueueSupplement {
        kq: libc::c_int,
        nodes: HashMap<libc::c_int, WatchedNode>,
        paths: HashSet<PathBuf>,
        capped: bool,
    }

    impl MacosKqueueSupplement {
        pub(super) fn new(roots: &[PathBuf]) -> Option<Self> {
            let kq = unsafe { libc::kqueue() };
            if kq < 0 {
                return None;
            }
            unsafe {
                libc::fcntl(kq, libc::F_SETFD, libc::FD_CLOEXEC);
            }
            let mut sup = Self {
                kq,
                nodes: HashMap::new(),
                paths: HashSet::new(),
                capped: false,
            };
            for root in roots {
                sup.watch_tree(root);
                if sup.capped {
                    sup.clear_watches();
                    return None;
                }
            }
            Some(sup)
        }

        pub(super) fn watch_root(&mut self, root: &Path) {
            if self.capped {
                return;
            }
            self.watch_tree(root);
            if self.capped {
                self.clear_watches();
            }
        }

        fn clear_watches(&mut self) {
            for fd in self.nodes.keys() {
                unsafe {
                    libc::close(*fd);
                }
            }
            self.nodes.clear();
            self.paths.clear();
        }

        fn read_dir_children(dir: &Path) -> BTreeSet<PathBuf> {
            let mut set = BTreeSet::new();
            if let Ok(entries) = std::fs::read_dir(dir) {
                for entry in entries.flatten() {
                    set.insert(entry.path());
                }
            }
            set
        }

        fn watch_tree(&mut self, root: &Path) {
            let mut stack = vec![root.to_path_buf()];
            while let Some(path) = stack.pop() {
                if self.nodes.len() >= MAX_VNODE_FDS {
                    self.capped = true;
                    return;
                }
                if self.paths.contains(&path) {
                    continue;
                }
                let Ok(meta) = std::fs::symlink_metadata(&path) else {
                    continue;
                };
                if meta.file_type().is_symlink() {
                    continue;
                }
                let is_dir = meta.is_dir();
                let children = if is_dir {
                    Self::read_dir_children(&path)
                } else {
                    BTreeSet::new()
                };
                if is_dir {
                    for child in &children {
                        stack.push(child.clone());
                    }
                }
                self.register_path(path, is_dir, children);
            }
        }

        fn register_path(&mut self, path: PathBuf, is_dir: bool, children: BTreeSet<PathBuf>) {
            if self.nodes.len() >= MAX_VNODE_FDS {
                self.capped = true;
                return;
            }
            if self.paths.contains(&path) {
                return;
            }
            let Ok(cstr) = CString::new(path.as_os_str().as_bytes()) else {
                return;
            };
            let fd = unsafe { libc::open(cstr.as_ptr(), libc::O_EVTONLY | libc::O_CLOEXEC) };
            if fd < 0 {
                return;
            }
            let fflags = libc::NOTE_WRITE
                | libc::NOTE_EXTEND
                | libc::NOTE_ATTRIB
                | libc::NOTE_DELETE
                | libc::NOTE_RENAME
                | libc::NOTE_REVOKE;
            let kev = libc::kevent {
                ident: fd as libc::uintptr_t,
                filter: libc::EVFILT_VNODE,
                flags: libc::EV_ADD | libc::EV_CLEAR,
                fflags,
                data: 0,
                udata: std::ptr::null_mut(),
            };
            let rc = unsafe {
                libc::kevent(self.kq, &kev, 1, std::ptr::null_mut(), 0, std::ptr::null())
            };
            if rc < 0 {
                unsafe {
                    libc::close(fd);
                }
                return;
            }
            self.paths.insert(path.clone());
            self.nodes.insert(
                fd,
                WatchedNode {
                    path,
                    is_dir,
                    children,
                },
            );
        }

        pub(super) fn poll_into(&mut self, state: &mut WatcherState) {
            if self.capped || self.nodes.is_empty() {
                return;
            }
            let timeout = libc::timespec {
                tv_sec: 0,
                tv_nsec: 0,
            };
            let mut events: [libc::kevent; 64] = unsafe { std::mem::zeroed() };
            let mut to_remove_fds: Vec<libc::c_int> = Vec::new();
            let mut newly_added: Vec<PathBuf> = Vec::new();

            loop {
                let n = unsafe {
                    libc::kevent(
                        self.kq,
                        std::ptr::null(),
                        0,
                        events.as_mut_ptr(),
                        events.len() as libc::c_int,
                        &timeout,
                    )
                };
                if n <= 0 {
                    break;
                }
                for ev in &events[..n as usize] {
                    let fd = ev.ident as libc::c_int;
                    let fflags = ev.fflags;
                    let Some(node) = self.nodes.get_mut(&fd) else {
                        continue;
                    };
                    let removed =
                        (fflags & (libc::NOTE_DELETE | libc::NOTE_RENAME | libc::NOTE_REVOKE)) != 0;
                    if node.is_dir {
                        let current = Self::read_dir_children(&node.path);
                        for added in current.difference(&node.children) {
                            state.record_path_change(added);
                            newly_added.push(added.clone());
                        }
                        for gone in node.children.difference(&current) {
                            state.record_path_delete(gone);
                        }
                        node.children = current;
                        if removed && !node.path.exists() {
                            state.record_path_delete(&node.path);
                            to_remove_fds.push(fd);
                        }
                    } else {
                        if removed {
                            if node.path.exists() {
                                state.record_path_change(&node.path);
                                // Re-register on atomic rename-over so future edits keep firing.
                                newly_added.push(node.path.clone());
                            } else {
                                state.record_path_delete(&node.path);
                            }
                            to_remove_fds.push(fd);
                        } else {
                            state.record_path_change(&node.path);
                        }
                    }
                }
                if (n as usize) < events.len() {
                    break;
                }
            }

            for fd in to_remove_fds {
                if let Some(node) = self.nodes.remove(&fd) {
                    self.paths.remove(&node.path);
                    unsafe {
                        libc::close(fd);
                    }
                }
            }
            for path in newly_added {
                if !self.capped && path.exists() {
                    self.watch_tree(&path);
                }
            }
        }
    }

    impl Drop for MacosKqueueSupplement {
        fn drop(&mut self) {
            self.clear_watches();
            if self.kq >= 0 {
                unsafe {
                    libc::close(self.kq);
                }
                self.kq = -1;
            }
        }
    }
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
    #[cfg(target_os = "macos")]
    kq_supplement: Mutex<Option<macos_kq::MacosKqueueSupplement>>,
    shared: Arc<(Mutex<WatcherState>, Condvar)>,
    roots: Mutex<Vec<PathBuf>>,
}

impl PyProjectWatcher {
    #[cfg(target_os = "macos")]
    fn poll_macos_supplement(&self, state: &mut WatcherState) {
        if let Ok(mut guard) = self.kq_supplement.lock()
            && let Some(sup) = guard.as_mut()
        {
            sup.poll_into(state);
        }
    }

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

        #[cfg(target_os = "macos")]
        let kq_supplement = Mutex::new(macos_kq::MacosKqueueSupplement::new(&watched));

        Ok(Self {
            watcher: Mutex::new(Some(watcher)),
            #[cfg(target_os = "macos")]
            kq_supplement,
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
            #[cfg(target_os = "macos")]
            if let Ok(mut kq_guard) = self.kq_supplement.lock()
                && let Some(sup) = kq_guard.as_mut()
            {
                sup.watch_root(&target);
            }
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
                #[cfg(target_os = "macos")]
                self.poll_macos_supplement(&mut state);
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
                #[cfg(target_os = "macos")]
                self.poll_macos_supplement(&mut state);
                if !state.has_pending() && !state.closed && timeout_ms > 0 {
                    #[cfg_attr(not(target_os = "macos"), allow(unused_mut))]
                    let (mut guard, _) = cvar
                        .wait_timeout(state, Duration::from_millis(timeout_ms))
                        .map_err(|e| e.to_string())?;
                    #[cfg(target_os = "macos")]
                    self.poll_macos_supplement(&mut guard);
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
            #[cfg(target_os = "macos")]
            if let Ok(mut kq_guard) = self.kq_supplement.lock() {
                *kq_guard = None;
            }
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

#[cfg(all(test, target_os = "macos"))]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(1);

    fn temp_dir(label: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "se-watcher-test-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        canonical_or_owned(&dir)
    }

    #[test]
    fn macos_kqueue_supplement_delivers_create_modify_delete_synchronously() {
        let root = temp_dir("kq-sync");
        let sub = root.join("modules");
        std::fs::create_dir_all(&sub).unwrap();
        let existing = sub.join("MOD-001.md");
        std::fs::write(&existing, "v1").unwrap();

        let mut sup =
            macos_kq::MacosKqueueSupplement::new(std::slice::from_ref(&root)).expect("kq init");
        let mut state = WatcherState::default();

        // 1. Create a new file and poll immediately at t=0ms.
        let created = sub.join("MOD-002.md");
        std::fs::write(&created, "v2").unwrap();
        sup.poll_into(&mut state);
        let (changed, deleted, _) = state.take();
        assert!(
            changed.contains(&created.to_string_lossy().into_owned()),
            "expected {created:?} in {changed:?}"
        );
        assert!(deleted.is_empty());

        // 2. Modify an existing file in place and poll immediately at t=0ms.
        std::fs::write(&existing, "v1-updated").unwrap();
        sup.poll_into(&mut state);
        let (changed, _, _) = state.take();
        assert!(
            changed.contains(&existing.to_string_lossy().into_owned()),
            "expected {existing:?} in {changed:?}"
        );

        // 3. Delete the newly created file and poll immediately at t=0ms.
        std::fs::remove_file(&created).unwrap();
        sup.poll_into(&mut state);
        let (_, deleted, _) = state.take();
        assert!(
            deleted.contains(&created.to_string_lossy().into_owned()),
            "expected {created:?} in {deleted:?}"
        );

        drop(sup);
        let _ = std::fs::remove_dir_all(&root);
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
