use super::compression::{FRAME, REFERENCE, reference};
use super::*;
use crate::{Query, normalized::Snapshot};

#[test]
fn compressed_rows_blocks_versions_and_old_snapshots_are_exact() {
    let root = std::env::temp_dir().join(format!(
        "trace-compression-{}-{}",
        std::process::id(),
        crate::next_generation()
    ));
    let mut store = Store::create(&root).unwrap();
    store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
    let mut expected = Vec::new();
    let mut ids = Vec::new();
    store.begin().unwrap();
    for seq in 1..=2048 {
        let value = json!({"seq":seq,"ts":"2099-01-01T00:00:00.000Z","kind":"test/compression",
            "elements":["E"],"payload":{"numbers":(0..96).map(|n|n+seq%5).collect::<Vec<_>>(),"exact":1.2345678901234567}});
        let id = store
            .import_journal(value, "fixture", seq <= 1024, "E")
            .unwrap();
        expected.push(store.journal_event(id).unwrap());
        ids.push(id);
    }
    let mut operations = Vec::new();
    for seq in 1..=256 {
        let id = store
            .import_operation(
                json!({"seq":seq,"ts":"2099-01-01T00:00:00.000Z",
            "event":"test/operation","element_id":"E","operation":"test","level":"info",
            "payload":{"numbers":(0..96).collect::<Vec<_>>()}}),
                "operations",
                seq <= 128,
            )
            .unwrap();
        let value = store.operation_event(id).unwrap();
        operations.push((id, value));
    }
    store.commit().unwrap();
    store.finish_migration().unwrap();
    let mut old = Snapshot::open(
        &root,
        Query {
            archive: true,
            min_seq: Some(1),
            ..Default::default()
        },
        crate::hot_window_since(),
    )
    .unwrap();
    let report = store.compress_payloads().unwrap();
    assert!(report["dictionary"].is_i64());
    assert_eq!(report["archive_verified"], 1152);
    let blocks: i64 = store
        .conn
        .query_row("SELECT COUNT(*) FROM archive_payload_blocks", [], |r| {
            r.get(0)
        })
        .unwrap();
    assert!(blocks >= 3);
    let rows = store.journal_batch(&ids, None).unwrap();
    assert_eq!(rows, expected);
    for (id, value) in operations {
        assert_eq!(store.operation_event(id).unwrap(), value);
    }
    let mut old_values = Vec::new();
    loop {
        let page = old.read_selected(512, None).unwrap();
        if page.is_empty() {
            break;
        }
        old_values.extend(page);
    }
    assert_eq!(old_values, expected);
    drop(old);
    let again = store.compress_payloads().unwrap();
    assert_eq!(again["hot_verified"], 0);
    assert_eq!(again["archive_verified"], 0);
    let sample = json!({"numbers":(0..96).collect::<Vec<_>>()});
    let frame = store.compact(&sample).unwrap();
    assert!(frame.starts_with(FRAME));
    assert_eq!(store.expand(&frame).unwrap(), sample);
    let raw = store.decompress_bytes(&frame).unwrap().into_owned();
    let first = store.compression_active().unwrap().unwrap().0;
    let second = store.train_dictionary(&vec![raw; 128]).unwrap();
    assert!(second > first);
    assert_eq!(store.expand(&frame).unwrap(), sample); // Old dictionary remains readable.
    assert!(store.decompress_bytes(&frame[..10]).is_err());
    let mut invalid = frame.clone();
    invalid[3..11].copy_from_slice(&i64::MAX.to_le_bytes());
    assert!(
        store
            .decompress_bytes(&invalid)
            .unwrap_err()
            .contains("dictionary")
    );
    let pointer: Vec<u8> = store
        .conn
        .query_row("SELECT inline FROM payloads WHERE event=?", [ids[0]], |r| {
            r.get(0)
        })
        .unwrap();
    assert!(pointer.starts_with(REFERENCE));
    assert!(
        store
            .decompress_bytes(&reference(1, u32::MAX as usize, 10).unwrap())
            .is_err()
    );
    store.begin().unwrap();
    store.train_dictionary(&vec![vec![42; 256]; 128]).unwrap();
    store.rollback();
    assert_eq!(store.compression_active().unwrap().unwrap().0, second);
    assert_eq!(store.expand(&frame).unwrap(), sample);
    // Force a deteriorated rolling window, then exercise automatic retraining.
    store
        .conn
        .execute(
            "UPDATE compression_dictionaries SET baseline_ratio=1000000 WHERE version=?",
            [second],
        )
        .unwrap();
    *store.compression.borrow_mut() = Default::default();
    for _ in 0..4096 {
        store.compact(&sample).unwrap();
    }
    assert!(store.compression_active().unwrap().unwrap().0 > second);
    assert_eq!(store.expand(&frame).unwrap(), sample);
    let large = vec![42; 300000];
    let encoded = store.compress_large_frame(&large).unwrap();
    assert_eq!(store.decompress_bytes(&encoded).unwrap().as_ref(), large);
    drop(store);
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn parallel_scan_is_exact_during_repeated_compressed_archiving() {
    let (root, mut store) = crate::parallel::tests::fixture();
    store.compress_payloads().unwrap();
    let query = Query {
        archive: true,
        min_seq: Some(1),
        ..Default::default()
    };
    let mut expected_snapshot =
        Snapshot::open(&root, query.clone(), crate::hot_window_since()).unwrap();
    let mut expected = Vec::new();
    loop {
        let page = expected_snapshot.read_selected(512, None).unwrap();
        if page.is_empty() {
            break;
        }
        expected.extend(page);
    }
    drop(expected_snapshot);
    let mut scan = crate::parallel::Scan::open(&root, query, crate::hot_window_since(), 8)
        .unwrap()
        .unwrap();
    let (start, run) = std::sync::mpsc::sync_channel(0);
    let (committed, first) = std::sync::mpsc::sync_channel(1);
    let writer = std::thread::spawn(move || {
        run.recv().unwrap();
        let base = epoch("2099-01-01T00:00:00.000Z") + 3 * 86400000;
        for step in 1..=16 {
            store.retain(base + step * 4000).unwrap();
            if step == 1 {
                committed.send(()).unwrap();
            }
        }
        store
    });
    let mut actual = Vec::new();
    let mut started = false;
    scan.visit(None, &std::collections::HashSet::new(), |page| {
        if !started {
            started = true;
            start.send(()).unwrap();
            first.recv().unwrap();
        }
        actual.extend(page);
        Ok(())
    })
    .unwrap();
    assert_eq!(actual, expected);
    assert_eq!(actual.len(), 10000);
    drop(scan);
    let mut store = writer.join().unwrap();
    let archived: i64 = store
        .conn
        .query_row("SELECT COUNT(*) FROM events WHERE archived=1", [], |r| {
            r.get(0)
        })
        .unwrap();
    assert_eq!(archived, 10000);
    let mut after = Snapshot::open(
        &root,
        Query {
            archive: true,
            min_seq: Some(1),
            ..Default::default()
        },
        crate::hot_window_since(),
    )
    .unwrap();
    let mut values = Vec::new();
    loop {
        let page = after.read_selected(512, None).unwrap();
        if page.is_empty() {
            break;
        }
        values.extend(page);
    }
    // Equal timestamps retain sequence order within both original partitions.
    // Repartitioning changes reader order, so compare complete records by sequence.
    values.sort_by_key(|v| v["seq"].as_i64().unwrap());
    expected.sort_by_key(|v| v["seq"].as_i64().unwrap());
    assert_eq!(values, expected);
    drop(after);
    assert_eq!(store.compress_payloads().unwrap()["archive_verified"], 0);
    drop(store);
    std::fs::remove_dir_all(root).unwrap();
}
