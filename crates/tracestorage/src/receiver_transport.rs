//! Bounded loopback transport for the owning receiver. Source supplies lifecycle,
//! writer-identity policy and discovery; no project files are changed here.
use crate::{
    Result,
    journal_backend::JournalBackend,
    receiver::{Ack, Writer},
};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use std::{
    collections::HashMap,
    io::{Read, Write},
    net::{Shutdown, TcpListener, TcpStream},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    thread::{self, JoinHandle},
    time::Duration,
};

pub const MAX_FRAME: usize = 8 * 1024 * 1024;
/// Maximum number of runtime trace events accepted in a single ingest batch.
///
/// @implements COM-3160
pub const MAX_BATCH_EVENTS: usize = 256;
/// Current schema version of the language-agnostic local trace-ingest contract.
///
/// @implements COM-3160
pub const TRACE_INGEST_SCHEMA_VERSION: u32 = 1;
/// Supported schema versions for the language-agnostic local trace-ingest contract.
///
/// @implements COM-3160
pub const TRACE_INGEST_SUPPORTED_SCHEMA_VERSIONS: &[u32] = &[TRACE_INGEST_SCHEMA_VERSION];
/// Canonical HTTP endpoint path for language-agnostic runtime trace ingest.
///
/// @implements COM-3160
pub const HTTP_INGEST_PATH: &str = "/api/traces/ingest";
/// Short HTTP endpoint path used by minimal SDK clients (e.g. `se-trace-sdk`).
///
/// @implements COM-3160
pub const HTTP_INGEST_SHORT_PATH: &str = "/api/traces";
/// HTTP endpoint path serving the machine-readable versioned trace-ingest contract descriptor.
///
/// @implements COM-3160
pub const HTTP_INGEST_CONTRACT_PATH: &str = "/api/traces/contract";
const MAX_CLIENTS: usize = 256;

/// Machine-readable descriptor of the versioned local runtime trace-ingest contract
/// shared across all external language SDKs.
///
/// @implements COM-3160
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TraceIngestContract {
    pub schema_version: u32,
    pub supported_schema_versions: Vec<u32>,
    pub component: String,
    pub endpoints: TraceIngestEndpoints,
    pub auth_modes: Vec<String>,
    pub content_types: Vec<String>,
    pub envelope_formats: Vec<String>,
    pub idempotency_header: String,
    pub limits: TraceIngestLimits,
    pub canonical_event_fields: TraceIngestEventFields,
    pub storage_target: String,
}

/// Endpoint paths exposed by the versioned local trace-ingest contract.
///
/// @implements COM-3160
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TraceIngestEndpoints {
    pub canonical: String,
    pub short: String,
    pub contract: String,
}

/// Payload and batch limits enforced by the local trace-ingest contract.
///
/// @implements COM-3160
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TraceIngestLimits {
    pub max_frame_bytes: usize,
    pub max_batch_events: usize,
    pub max_request_id_bytes: usize,
}

/// Canonical runtime trace event field sets documented by the contract.
///
/// @implements COM-3160
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TraceIngestEventFields {
    pub required: Vec<String>,
    pub optional: Vec<String>,
}

/// Return the canonical versioned local trace-ingest contract descriptor.
///
/// @implements COM-3160
pub fn trace_ingest_contract() -> TraceIngestContract {
    TraceIngestContract {
        schema_version: TRACE_INGEST_SCHEMA_VERSION,
        supported_schema_versions: TRACE_INGEST_SUPPORTED_SCHEMA_VERSIONS.to_vec(),
        component: "COM-3160".to_owned(),
        endpoints: TraceIngestEndpoints {
            canonical: HTTP_INGEST_PATH.to_owned(),
            short: HTTP_INGEST_SHORT_PATH.to_owned(),
            contract: HTTP_INGEST_CONTRACT_PATH.to_owned(),
        },
        auth_modes: vec![
            "bearer_receiver".to_owned(),
            "bearer_storage".to_owned(),
            "x_receiver_token_header".to_owned(),
            "body_token".to_owned(),
        ],
        content_types: vec![
            "application/json".to_owned(),
            "application/x-ndjson".to_owned(),
        ],
        envelope_formats: vec![
            "json_events_envelope".to_owned(),
            "json_operations_envelope".to_owned(),
            "json_single_event".to_owned(),
            "json_array".to_owned(),
            "ndjson".to_owned(),
        ],
        idempotency_header: "X-Request-Id".to_owned(),
        limits: TraceIngestLimits {
            max_frame_bytes: MAX_FRAME,
            max_batch_events: MAX_BATCH_EVENTS,
            max_request_id_bytes: 128,
        },
        canonical_event_fields: TraceIngestEventFields {
            required: vec![
                "ts".to_owned(),
                "element_id".to_owned(),
                "operation".to_owned(),
                "event".to_owned(),
            ],
            optional: vec![
                "level".to_owned(),
                "message".to_owned(),
                "run_id".to_owned(),
                "span_id".to_owned(),
                "parent_span_id".to_owned(),
                "duration_ms".to_owned(),
                "outcome".to_owned(),
                "host".to_owned(),
                "source".to_owned(),
                "payload".to_owned(),
            ],
        },
        storage_target: "tracestorage/events.sqlite".to_owned(),
    }
}

/// Validate an optional `schema_version` value against the supported contract versions.
///
/// When omitted, defaults to [`TRACE_INGEST_SCHEMA_VERSION`]. When present, must be an
/// unsigned integer contained in [`TRACE_INGEST_SUPPORTED_SCHEMA_VERSIONS`].
///
/// @implements COM-3160
pub fn validate_trace_ingest_schema_version(value: Option<&serde_json::Value>) -> Result<u32> {
    let Some(raw) = value else {
        return Ok(TRACE_INGEST_SCHEMA_VERSION);
    };
    let Some(ver_u64) = raw.as_u64() else {
        return Err(format!(
            "unsupported trace ingest schema_version: expected integer in {:?}",
            TRACE_INGEST_SUPPORTED_SCHEMA_VERSIONS
        ));
    };
    let Ok(ver) = u32::try_from(ver_u64) else {
        return Err(format!(
            "unsupported trace ingest schema_version {ver_u64}: supported {:?}",
            TRACE_INGEST_SUPPORTED_SCHEMA_VERSIONS
        ));
    };
    if !TRACE_INGEST_SUPPORTED_SCHEMA_VERSIONS.contains(&ver) {
        return Err(format!(
            "unsupported trace ingest schema_version {ver}: supported {:?}",
            TRACE_INGEST_SUPPORTED_SCHEMA_VERSIONS
        ));
    }
    Ok(ver)
}

/// Parsed language-agnostic HTTP runtime trace ingest batch.
///
/// @implements COM-3160
#[derive(Clone, Debug, PartialEq)]
pub struct TraceIngestBatch {
    pub schema_version: u32,
    pub request_id: Option<String>,
    pub project_path: Option<String>,
    pub token: Option<String>,
    pub events: Vec<serde_json::Value>,
}

/// Parse a language-agnostic HTTP trace ingest payload (JSON envelope with `events` or
/// `operations`, single JSON event object, JSON array of events, or NDJSON).
///
/// @implements COM-3160
/// @implements COM-3160.ingest_runtime_traces
pub fn parse_trace_ingest_payload(body: &[u8]) -> Result<TraceIngestBatch> {
    if body.len() > MAX_FRAME {
        return Err("receiver frame exceeds 8MiB".into());
    }
    let text = std::str::from_utf8(body)
        .map_err(|e| format!("trace ingest payload must be valid UTF-8: {e}"))?
        .trim();
    if text.is_empty() {
        return Err("trace ingest payload must not be empty".into());
    }

    if let Ok(value) = serde_json::from_str::<serde_json::Value>(text) {
        return match value {
            serde_json::Value::Array(events) => Ok(TraceIngestBatch {
                schema_version: TRACE_INGEST_SCHEMA_VERSION,
                request_id: None,
                project_path: None,
                token: None,
                events,
            }),
            serde_json::Value::Object(mut obj) => {
                let raw_schema_version = obj.remove("schema_version");
                let schema_version =
                    validate_trace_ingest_schema_version(raw_schema_version.as_ref())?;
                let request_id = obj
                    .remove("request_id")
                    .and_then(|v| v.as_str().map(str::to_owned))
                    .filter(|s| !s.is_empty());
                let project_path = obj
                    .remove("project_path")
                    .and_then(|v| v.as_str().map(str::to_owned))
                    .filter(|s| !s.is_empty());
                let token = obj
                    .remove("token")
                    .and_then(|v| v.as_str().map(str::to_owned))
                    .filter(|s| !s.is_empty());
                let has_events = obj.contains_key("events");
                let has_operations = obj.contains_key("operations");
                if has_events || has_operations {
                    let raw = if has_events {
                        obj.remove("events")
                    } else {
                        obj.remove("operations")
                    };
                    let events = match raw {
                        Some(serde_json::Value::Array(arr)) => arr,
                        _ => {
                            return Err(
                                "trace ingest 'events'/'operations' field must be a JSON array"
                                    .into(),
                            );
                        }
                    };
                    Ok(TraceIngestBatch {
                        schema_version,
                        request_id,
                        project_path,
                        token,
                        events,
                    })
                } else {
                    // Single canonical trace event object without an envelope.
                    Ok(TraceIngestBatch {
                        schema_version,
                        request_id,
                        project_path,
                        token,
                        events: vec![serde_json::Value::Object(obj)],
                    })
                }
            }
            _ => Err("trace ingest payload must be a JSON object, array, or NDJSON".into()),
        };
    }

    // Fall back to NDJSON (one JSON object per non-empty line).
    let mut events = Vec::new();
    for (idx, line) in text.lines().enumerate() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let item: serde_json::Value = serde_json::from_str(trimmed)
            .map_err(|e| format!("invalid NDJSON on line {}: {e}", idx + 1))?;
        if !item.is_object() {
            return Err(format!("NDJSON line {} must be a JSON object", idx + 1));
        }
        events.push(item);
    }
    if events.is_empty() {
        return Err("trace ingest NDJSON payload contains no events".into());
    }
    Ok(TraceIngestBatch {
        schema_version: TRACE_INGEST_SCHEMA_VERSION,
        request_id: None,
        project_path: None,
        token: None,
        events,
    })
}

#[derive(Clone, Serialize, Deserialize)]
pub struct Endpoint {
    pub address: String,
    pub token: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ingest_url: Option<String>,
}
#[derive(Deserialize)]
struct Request {
    token: String,
    request: Option<crate::journal_backend::Append>,
    command: Option<String>,
    operations: Option<Vec<serde_json::Value>>,
    request_id: Option<String>,
}
pub fn send<T: Serialize>(stream: &mut TcpStream, value: &T) -> Result<()> {
    let bytes = serde_json::to_vec(value).map_err(|e| e.to_string())?;
    if bytes.len() > MAX_FRAME {
        return Err("receiver frame exceeds 8MiB".into());
    }
    stream
        .write_all(&(bytes.len() as u32).to_be_bytes())
        .map_err(|e| e.to_string())?;
    stream.write_all(&bytes).map_err(|e| e.to_string())
}
pub fn receive<T: DeserializeOwned>(stream: &mut TcpStream) -> Result<T> {
    let mut size = [0; 4];
    stream.read_exact(&mut size).map_err(|e| e.to_string())?;
    let size = u32::from_be_bytes(size) as usize;
    if size > MAX_FRAME {
        return Err("receiver frame exceeds 8MiB".into());
    }
    let mut bytes = vec![0; size];
    stream.read_exact(&mut bytes).map_err(|e| e.to_string())?;
    serde_json::from_slice(&bytes).map_err(|e| e.to_string())
}
fn authorized(given: &str, expected: &str) -> bool {
    given.len() == expected.len()
        && given
            .bytes()
            .zip(expected.bytes())
            .fold(0, |diff, (a, b)| diff | (a ^ b))
            == 0
}
struct State {
    stop: AtomicBool,
    serial: AtomicU64,
    sockets: Mutex<HashMap<u64, TcpStream>>,
}
pub struct Server {
    pub endpoint: Endpoint,
    state: Arc<State>,
    network: Option<JoinHandle<Result<()>>>,
    writer: Writer,
}
impl Server {
    pub fn start<B: JournalBackend + 'static>(
        backend: B,
        capacity: usize,
        batch: usize,
        coalesce: Duration,
    ) -> Result<Self> {
        let backend = Arc::new(backend);
        let writer = Writer::start(backend.clone(), capacity, batch, coalesce)?;
        let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
        listener.set_nonblocking(true).map_err(|e| e.to_string())?;
        let mut random = [0; 32];
        getrandom::fill(&mut random).map_err(|e| e.to_string())?;
        let endpoint = Endpoint {
            address: listener
                .local_addr()
                .map_err(|e| e.to_string())?
                .to_string(),
            token: random.iter().map(|b| format!("{b:02x}")).collect(),
            ingest_url: None,
        };
        let state = Arc::new(State {
            stop: AtomicBool::new(false),
            serial: AtomicU64::new(0),
            sockets: Mutex::new(HashMap::new()),
        });
        let running = state.clone();
        let token = endpoint.token.clone();
        let client = writer.client();
        let network = thread::Builder::new()
            .name("journal-receiver-transport".into())
            .spawn(move || {
                let mut handlers: Vec<JoinHandle<()>> = vec![];
                while !running.stop.load(Ordering::Acquire) {
                    let mut i = 0;
                    while i < handlers.len() {
                        if handlers[i].is_finished() {
                            let _ = handlers.swap_remove(i).join();
                        } else {
                            i += 1;
                        }
                    }
                    match listener.accept() {
                        Ok((mut socket, _)) => {
                            // macOS can inherit O_NONBLOCK from the listener.
                            // Each admitted connection has its own bounded blocking reader.
                            socket.set_nonblocking(false).map_err(|e| e.to_string())?;
                            let mut sockets = running.sockets.lock().map_err(|e| e.to_string())?;
                            if sockets.len() >= MAX_CLIENTS {
                                drop(socket);
                                continue;
                            }
                            socket.set_nodelay(true).map_err(|e| e.to_string())?;
                            socket
                                .set_read_timeout(Some(Duration::from_secs(30)))
                                .map_err(|e| e.to_string())?;
                            socket
                                .set_write_timeout(Some(Duration::from_secs(5)))
                                .map_err(|e| e.to_string())?;
                            let id = running.serial.fetch_add(1, Ordering::Relaxed);
                            sockets.insert(id, socket.try_clone().map_err(|e| e.to_string())?);
                            drop(sockets);
                            let state = running.clone();
                            let client = client.clone();
                            let token = token.clone();
                            let backend = backend.clone();
                            handlers.push(thread::spawn(move || {
                                while !state.stop.load(Ordering::Acquire) {
                                    let Ok(request) = receive::<Request>(&mut socket) else {
                                        break;
                                    };
                                    let result: Result<Ack> = if !authorized(&request.token, &token)
                                    {
                                        Err("receiver authentication refused".into())
                                    } else if let Some(append) = request.request {
                                        client
                                            .try_append(append)
                                            .and_then(|pending| pending.wait_profiled())
                                    } else if let Some(events) = request.operations {
                                        client
                                            .try_operations(
                                                request.request_id.unwrap_or_default(),
                                                events,
                                            )
                                            .and_then(|pending| pending.wait_profiled())
                                    } else if request.command.as_deref() == Some("continuity") {
                                        backend.continuity().map(|value| Ack {
                                            value,
                                            queue_ms: 0.,
                                            transaction_ms: 0.,
                                        })
                                    } else {
                                        Err("Unsupported receiver command".into())
                                    };
                                    if send(&mut socket, &result).is_err() {
                                        break;
                                    }
                                }
                                if let Ok(mut sockets) = state.sockets.lock() {
                                    sockets.remove(&id);
                                }
                            }));
                        }
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                            thread::sleep(Duration::from_millis(1))
                        }
                        Err(e) => return Err(e.to_string()),
                    }
                }
                for handler in handlers {
                    handler.join().map_err(|_| "receiver connection panicked")?;
                }
                Ok(())
            })
            .map_err(|e| e.to_string())?;
        Ok(Self {
            endpoint,
            state,
            network: Some(network),
            writer,
        })
    }
    /// Close admission, interrupt idle readers, finish accepted commits, then join.
    pub fn shutdown(&mut self) -> Result<()> {
        self.state.stop.store(true, Ordering::Release);
        for socket in self
            .state
            .sockets
            .lock()
            .map_err(|e| e.to_string())?
            .values()
        {
            let _ = socket.shutdown(Shutdown::Both);
        }
        let network = if let Some(network) = self.network.take() {
            network.join().map_err(|_| "receiver transport panicked")?
        } else {
            Ok(())
        };
        self.writer.shutdown()?;
        network
    }
}
impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.shutdown();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        journal_backend::{Append, SqliteJournal},
        storage::Store,
    };
    use serde_json::json;
    #[test]
    fn authenticated_loopback_retry_conflict_framing_and_shutdown() {
        let root = std::env::temp_dir().join(format!(
            "receiver-transport-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut store = Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        drop(store);
        let mut server = Server::start(
            SqliteJournal::open(&root).unwrap(),
            64,
            32,
            Duration::from_micros(100),
        )
        .unwrap();
        let mut socket = TcpStream::connect(&server.endpoint.address).unwrap();
        let append = Append {
            owner: Some("E".into()),
            request_id: Some("stable".into()),
            event: json!({"ts":"2026-10-20T00:00:00Z","kind":"test/event","payload":{"a":1}}),
        };
        send(&mut socket, &json!({"token":"wrong","request":append})).unwrap();
        assert!(
            receive::<Result<Ack>>(&mut socket)
                .unwrap()
                .unwrap_err()
                .contains("authentication")
        );
        let request = json!({"token":server.endpoint.token,"request":append});
        send(&mut socket, &request).unwrap();
        let first = receive::<Result<Ack>>(&mut socket).unwrap().unwrap();
        send(&mut socket, &request).unwrap();
        assert_eq!(
            receive::<Result<Ack>>(&mut socket).unwrap().unwrap().value,
            first.value
        );
        let mut conflict = request;
        conflict["request"]["event"]["payload"]["a"] = json!(2);
        send(&mut socket, &conflict).unwrap();
        assert!(receive::<Result<Ack>>(&mut socket).unwrap().is_err());
        let operations = json!({"token":server.endpoint.token,"request_id":"ops-1","operations":[{"ts":"2026-10-20T00:00:00Z","element_id":"E","operation":"read","event":"op/finished","level":"info","payload":{"exact":true}}]});
        send(&mut socket, &operations).unwrap();
        let ops = receive::<Result<Ack>>(&mut socket).unwrap().unwrap().value;
        send(&mut socket, &operations).unwrap();
        assert_eq!(
            receive::<Result<Ack>>(&mut socket).unwrap().unwrap().value,
            ops
        );
        let mut changed = operations;
        changed["operations"][0]["payload"] = json!(null);
        send(&mut socket, &changed).unwrap();
        assert!(receive::<Result<Ack>>(&mut socket).unwrap().is_err());
        socket
            .write_all(&((MAX_FRAME + 1) as u32).to_be_bytes())
            .unwrap();
        assert!(receive::<Result<Ack>>(&mut socket).is_err());
        let _idle = TcpStream::connect(&server.endpoint.address).unwrap();
        server.shutdown().unwrap();
        assert!(TcpStream::connect(&server.endpoint.address).is_err());
    }
}
