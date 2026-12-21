//! Bounded cross-process FIFO. Fixed slots contain no payload and are not a WAL.
use super::*;
use std::{
    fs::File,
    io::{Read, Seek, SeekFrom, Write},
    time::{Duration, Instant},
};
pub(super) const CAPACITY: usize = 64;
const WORDS: usize = CAPACITY + 1;
pub(super) struct Ticket {
    dir: PathBuf,
    gate: File,
    _lease: File,
    slot: usize,
    number: u64,
}
fn busy(reason: &str) -> String {
    format!("database is locked: bounded writer queue {reason}")
}
fn lock(file: &File, deadline: Instant) -> Result<()> {
    loop {
        match file.try_lock() {
            Ok(()) => return Ok(()),
            Err(std::fs::TryLockError::WouldBlock) if Instant::now() < deadline => {
                std::thread::sleep(Duration::from_micros(100))
            }
            Err(std::fs::TryLockError::WouldBlock) => {
                return Err(busy("admission deadline expired"));
            }
            Err(e) => return Err(err(e)),
        }
    }
}
fn read(gate: &mut File) -> Result<[u64; WORDS]> {
    gate.seek(SeekFrom::Start(0)).map_err(err)?;
    let mut bytes = [0u8; WORDS * 8];
    if gate.metadata().map_err(err)?.len() == 0 {
        return Ok([0; WORDS]);
    }
    gate.read_exact(&mut bytes).map_err(err)?;
    Ok(std::array::from_fn(|i| {
        u64::from_le_bytes(bytes[i * 8..i * 8 + 8].try_into().unwrap())
    }))
}
fn write(gate: &mut File, state: &[u64; WORDS]) -> Result<()> {
    gate.seek(SeekFrom::Start(0)).map_err(err)?;
    let mut bytes = [0u8; WORDS * 8];
    for (i, n) in state.iter().enumerate() {
        bytes[i * 8..i * 8 + 8].copy_from_slice(&n.to_le_bytes());
    }
    gate.write_all(&bytes).map_err(err)
}
fn lease(dir: &Path, slot: usize) -> Result<File> {
    File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(dir.join(format!("slot-{slot:02}")))
        .map_err(err)
}
fn reclaim(dir: &Path, state: &mut [u64; WORDS], only: Option<usize>) -> Result<()> {
    for (slot, number) in state.iter_mut().enumerate().skip(1) {
        if *number == 0 || only.is_some_and(|n| n != slot) {
            continue;
        }
        let file = lease(dir, slot)?;
        match file.try_lock() {
            Ok(()) => *number = 0,
            Err(std::fs::TryLockError::WouldBlock) => (),
            Err(e) => return Err(err(e)),
        }
    }
    Ok(())
}
impl Drop for Ticket {
    fn drop(&mut self) {
        // Only short metadata operations occur under this lock. Kernel leases
        // release after a crashed process; no transaction is held by the gate.
        if self.gate.lock().is_err() {
            return;
        }
        if let Ok(mut state) = read(&mut self.gate)
            && state[self.slot] == self.number
        {
            state[self.slot] = 0;
            let _ = write(&mut self.gate, &state);
        }
        let _ = self.gate.unlock();
    }
}
impl Ticket {
    pub(super) fn acquire(root: &Path, deadline: Instant) -> Result<Self> {
        let dir = super::resolve_native_runtime_dir(root).join("tracestorage/writer-queue");
        std::fs::create_dir_all(&dir).map_err(err)?;
        let mut gate = File::options()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(dir.join("state-v1"))
            .map_err(err)?;
        lock(&gate, deadline)?;
        let result = (|| {
            let mut state = read(&mut gate)?;
            if state[1..].iter().all(|n| *n != 0) {
                reclaim(&dir, &mut state, None)?;
                write(&mut gate, &state)?;
            }
            let mut chosen = None;
            for (slot, number) in state.iter().enumerate().skip(1) {
                if *number != 0 {
                    continue;
                }
                let file = lease(&dir, slot)?;
                match file.try_lock() {
                    Ok(()) => {
                        chosen = Some((slot, file));
                        break;
                    }
                    Err(std::fs::TryLockError::WouldBlock) => (),
                    Err(e) => return Err(err(e)),
                }
            }
            let (slot, file) =
                chosen.ok_or_else(|| busy("is full (64 requests); write not acknowledged"))?;
            let number = state[0]
                .checked_add(1)
                .ok_or("writer queue counter exhausted")?;
            state[0] = number;
            state[slot] = number;
            write(&mut gate, &state)?;
            Ok((slot, file, number))
        })();
        gate.unlock().map_err(err)?;
        let (slot, file, number) = result?;
        let mut ticket = Self {
            dir,
            gate,
            _lease: file,
            slot,
            number,
        };
        let mut unchanged = Instant::now();
        let mut previous = 0;
        loop {
            lock(&ticket.gate, deadline)?;
            let current: Result<bool> = (|| {
                let mut state = read(&mut ticket.gate)?;
                let head = (1..WORDS)
                    .filter(|i| state[*i] != 0)
                    .min_by_key(|i| state[*i])
                    .ok_or("writer queue lost its active ticket")?;
                if state[head] != previous {
                    previous = state[head];
                    unchanged = Instant::now();
                }
                if head != slot && unchanged.elapsed() >= Duration::from_millis(5) {
                    reclaim(&ticket.dir, &mut state, Some(head))?;
                    write(&mut ticket.gate, &state)?;
                }
                Ok(head == slot)
            })();
            ticket.gate.unlock().map_err(err)?;
            if current? {
                return Ok(ticket);
            }
            if Instant::now() >= deadline {
                return Err(busy("admission deadline expired; write not committed"));
            }
            std::thread::sleep(Duration::from_micros(100));
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fifo_capacity_expiry_and_orphan_cleanup() {
        let root = std::env::temp_dir().join(format!(
            "writer-queue-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut first = Ticket::acquire(&root, Instant::now() + Duration::from_secs(1)).unwrap();
        assert!(
            Ticket::acquire(&root, Instant::now() + Duration::from_millis(5))
                .err()
                .unwrap()
                .contains("deadline")
        );
        first.gate.lock().unwrap();
        let mut state = read(&mut first.gate).unwrap();
        let mut leases = Vec::new();
        for (slot, number) in state.iter_mut().enumerate().skip(2) {
            let file = lease(&first.dir, slot).unwrap();
            file.lock().unwrap();
            leases.push(file);
            *number = slot as u64 + 100;
        }
        write(&mut first.gate, &state).unwrap();
        first.gate.unlock().unwrap();
        assert!(
            Ticket::acquire(&root, Instant::now() + Duration::from_secs(1))
                .err()
                .unwrap()
                .contains("full")
        );
        drop(leases);
        drop(first);
        let next = Ticket::acquire(&root, Instant::now() + Duration::from_secs(1)).unwrap();
        drop(next);
        std::fs::remove_dir_all(root).unwrap();
    }
}
