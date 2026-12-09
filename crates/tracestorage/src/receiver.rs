//! One owning writer, bounded admission, coalesced commits and post-commit ACKs.
use crate::{
    Result,
    journal_backend::{Append, JournalBackend},
};
use serde_json::Value;
use std::{
    sync::{
        Arc, Mutex,
        mpsc::{self, Receiver, SyncSender, TrySendError},
    },
    thread::{self, JoinHandle},
    time::Duration,
};

struct Job {
    request: Append,
    reply: SyncSender<Result<Ack>>,
    accepted: std::time::Instant,
    operations: Option<Vec<Value>>,
}
struct Admission {
    sender: Mutex<Option<SyncSender<Job>>>,
}
#[derive(Clone)]
pub struct Client {
    admission: Arc<Admission>,
}
pub struct Pending {
    reply: Receiver<Result<Ack>>,
}
#[derive(Debug, serde::Serialize, serde::Deserialize)]
pub struct Ack {
    pub value: Value,
    pub queue_ms: f64,
    pub transaction_ms: f64,
}
fn ack(value: Value, accepted: std::time::Instant, started: std::time::Instant) -> Ack {
    Ack {
        value,
        queue_ms: started.duration_since(accepted).as_secs_f64() * 1000.,
        transaction_ms: started.elapsed().as_secs_f64() * 1000.,
    }
}
impl Pending {
    /// Dropping a pending ACK does not cancel an accepted write. Retry with the
    /// same request ID to resolve an uncertain transport outcome without duplicates.
    pub fn wait(self) -> Result<Value> {
        self.wait_profiled().map(|ack| ack.value)
    }
    pub fn wait_profiled(self) -> Result<Ack> {
        self.reply
            .recv()
            .map_err(|_| "writer stopped before ACK; retry the same request ID")?
    }
}
impl Client {
    pub fn try_append(&self, request: Append) -> Result<Pending> {
        if request.request_id.as_ref().is_none_or(String::is_empty) {
            return Err("receiver requires a stable request ID".into());
        }
        let (reply, rx) = mpsc::sync_channel(1);
        let admission = self.admission.sender.lock().map_err(|e| e.to_string())?;
        let sender = admission.as_ref().ok_or("writer is shut down")?;
        match sender.try_send(Job {
            request,
            reply,
            accepted: std::time::Instant::now(),
            operations: None,
        }) {
            Ok(()) => Ok(Pending { reply: rx }),
            Err(TrySendError::Full(_)) => {
                Err("writer back-pressure: queue full; request not accepted".into())
            }
            Err(TrySendError::Disconnected(_)) => {
                Err("writer unavailable; request not accepted".into())
            }
        }
    }
    pub fn append(&self, request: Append) -> Result<Value> {
        self.try_append(request)?.wait()
    }
    pub fn try_operations(&self, request_id: String, events: Vec<Value>) -> Result<Pending> {
        if request_id.is_empty()
            || request_id.len() > 128
            || events.is_empty()
            || events.len() > 256
        {
            return Err("operation request needs a stable ID and 1..256 events".into());
        }
        let (reply, rx) = mpsc::sync_channel(1);
        let admission = self.admission.sender.lock().map_err(|e| e.to_string())?;
        let sender = admission.as_ref().ok_or("writer is shut down")?;
        sender
            .try_send(Job {
                request: Append {
                    owner: None,
                    event: Value::Null,
                    request_id: Some(request_id),
                },
                reply,
                accepted: std::time::Instant::now(),
                operations: Some(events),
            })
            .map_err(|_| "writer back-pressure/unavailable: operation request not accepted")?;
        Ok(Pending { reply: rx })
    }
}
pub struct Writer {
    client: Client,
    worker: Option<JoinHandle<()>>,
}
impl Writer {
    pub fn start<B: JournalBackend + 'static>(
        backend: B,
        capacity: usize,
        batch: usize,
        coalesce: Duration,
    ) -> Result<Self> {
        if !(1..=4096).contains(&capacity)
            || !(1..=256).contains(&batch)
            || coalesce > Duration::from_millis(2)
        {
            return Err("receiver bounds: capacity 1..4096, batch 1..256, coalesce <=2ms".into());
        }
        let (sender, receiver) = mpsc::sync_channel::<Job>(capacity);
        let client = Client {
            admission: Arc::new(Admission {
                sender: Mutex::new(Some(sender)),
            }),
        };
        let worker = thread::Builder::new()
            .name("tracestorage-writer".into())
            .spawn(move || {
                while let Ok(first) = receiver.recv() {
                    let mut jobs = vec![first];
                    // One bounded coalescing window per transaction, not per row.
                    let until = std::time::Instant::now() + coalesce;
                    while jobs.len() < batch {
                        let remaining = until.saturating_duration_since(std::time::Instant::now());
                        match receiver.recv_timeout(remaining) {
                            Ok(job) => jobs.push(job),
                            Err(_) => break,
                        }
                    }
                    let started = std::time::Instant::now();
                    if jobs.iter().any(|job| job.operations.is_some()) {
                        for job in jobs {
                            let started = std::time::Instant::now();
                            let result = if let Some(events) = job.operations {
                                backend
                                    .append_operations(
                                        job.request.request_id.as_deref().unwrap(),
                                        events,
                                    )
                                    .map(Value::Array)
                            } else {
                                backend
                                    .append_batch(vec![job.request])
                                    .and_then(|mut values| {
                                        if values.len() == 1 {
                                            Ok(values.remove(0))
                                        } else {
                                            Err("backend violated response cardinality".into())
                                        }
                                    })
                            };
                            let _ = job
                                .reply
                                .send(result.map(|value| ack(value, job.accepted, started)));
                        }
                        continue;
                    }
                    let requests = jobs.iter().map(|job| job.request.clone()).collect();
                    match backend.append_batch(requests) {
                        Ok(values) if values.len() == jobs.len() => {
                            for (job, value) in jobs.into_iter().zip(values) {
                                let _ = job.reply.send(Ok(ack(value, job.accepted, started)));
                            }
                        }
                        Ok(_) => {
                            for job in jobs {
                                let _ = job.reply.send(Err(
                                    "backend violated batch response cardinality".into(),
                                ));
                            }
                        }
                        Err(_) if jobs.len() > 1 => {
                            // Independent callers do not share failure policy. A
                            // refused row must not poison unrelated valid requests.
                            for job in jobs {
                                let started = std::time::Instant::now();
                                let result = backend.append_batch(vec![job.request]).and_then(
                                    |mut values| {
                                        if values.len() == 1 {
                                            Ok(ack(values.remove(0), job.accepted, started))
                                        } else {
                                            Err("backend violated response cardinality".into())
                                        }
                                    },
                                );
                                let _ = job.reply.send(result);
                            }
                        }
                        Err(error) => {
                            let _ = jobs.remove(0).reply.send(Err(error));
                        }
                    }
                }
            })
            .map_err(|e| e.to_string())?;
        Ok(Self {
            client,
            worker: Some(worker),
        })
    }
    pub fn client(&self) -> Client {
        self.client.clone()
    }
    pub fn shutdown(&mut self) -> Result<()> {
        // Closing admission and releasing the sole sender are serialized with
        // try_append. All already accepted requests drain before thread exit.
        self.client
            .admission
            .sender
            .lock()
            .map_err(|e| e.to_string())?
            .take();
        if let Some(worker) = self.worker.take() {
            worker
                .join()
                .map_err(|_| "writer thread panicked; retry uncertain ACKs with the same IDs")?;
        }
        Ok(())
    }
}
impl Drop for Writer {
    fn drop(&mut self) {
        let _ = self.shutdown();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        Query,
        journal_backend::{Snapshot, SqliteJournal},
        storage::Store,
    };
    use serde_json::json;
    fn request(id: &str, owner: &str) -> Append {
        Append {
            owner: Some(owner.into()),
            request_id: Some(id.into()),
            event: json!({"kind":"test/receiver","ts":"2026-10-19T00:00:00Z","payload":{"id":id}}),
        }
    }
    #[test]
    fn dropped_ack_retry_independent_failure_drain_and_pinned_snapshot() {
        let root = std::env::temp_dir().join(format!(
            "receiver-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut s = Store::create(&root).unwrap();
        s.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        s.finish_migration().unwrap();
        drop(s);
        let reader = SqliteJournal::open(&root).unwrap();
        let mut old = reader
            .snapshot(
                Query {
                    archive: true,
                    ..Default::default()
                },
                "2026-10-01T00:00:00.000Z".into(),
            )
            .unwrap();
        let mut writer = Writer::start(
            SqliteJournal::open(&root).unwrap(),
            8,
            8,
            Duration::from_millis(1),
        )
        .unwrap();
        let client = writer.client();
        drop(client.try_append(request("uncertain", "E")).unwrap());
        let bad = client.try_append(request("bad", "retired")).unwrap();
        let valid = client.try_append(request("second", "E")).unwrap();
        assert!(bad.wait().is_err());
        assert_eq!(valid.wait().unwrap()["seq"], 2);
        assert_eq!(client.append(request("uncertain", "E")).unwrap()["seq"], 1);
        assert_eq!(old.watermark(), 0);
        assert!(old.read_page(512).unwrap().is_empty());
        let last = client.try_append(request("last", "E")).unwrap();
        writer.shutdown().unwrap();
        assert_eq!(last.wait().unwrap()["seq"], 3);
        assert!(client.try_append(request("after-shutdown", "E")).is_err());
        let mut snapshot = reader
            .snapshot(
                Query {
                    archive: true,
                    ..Default::default()
                },
                "2026-10-01T00:00:00.000Z".into(),
            )
            .unwrap();
        assert_eq!(snapshot.watermark(), 3);
        assert_eq!(snapshot.read_page(512).unwrap().len(), 3);
        drop(old);
        drop(snapshot);
        drop(reader);
        std::fs::remove_dir_all(root).unwrap();
    }
    struct Blocked {
        entered: SyncSender<()>,
        release: Mutex<Receiver<()>>,
    }
    impl JournalBackend for Blocked {
        fn append_batch(&self, rows: Vec<Append>) -> Result<Vec<Value>> {
            self.entered.send(()).unwrap();
            self.release.lock().unwrap().recv().unwrap();
            Ok(rows.into_iter().map(|r| r.event).collect())
        }
        fn snapshot(&self, _: Query, _: String) -> Result<Box<dyn Snapshot>> {
            Err("not used".into())
        }
    }
    #[test]
    fn full_queue_refuses_before_acceptance() {
        let (entered, rx) = mpsc::sync_channel(3);
        let (release, unblock) = mpsc::sync_channel(3);
        let mut writer = Writer::start(
            Blocked {
                entered,
                release: Mutex::new(unblock),
            },
            1,
            1,
            Duration::ZERO,
        )
        .unwrap();
        let client = writer.client();
        let first = client.try_append(request("first", "E")).unwrap();
        rx.recv().unwrap();
        let second = client.try_append(request("second", "E")).unwrap();
        assert!(
            client
                .try_append(request("refused", "E"))
                .err()
                .unwrap()
                .contains("not accepted")
        );
        release.send(()).unwrap();
        first.wait().unwrap();
        rx.recv().unwrap();
        release.send(()).unwrap();
        second.wait().unwrap();
        writer.shutdown().unwrap();
    }
}
