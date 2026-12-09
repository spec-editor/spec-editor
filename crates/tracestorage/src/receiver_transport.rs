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
const MAX_CLIENTS: usize = 16;
#[derive(Clone, Serialize, Deserialize)]
pub struct Endpoint {
    pub address: String,
    pub token: String,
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
                                .set_read_timeout(Some(Duration::from_secs(5)))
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
