-- Optional, derived projection metadata and historical content. No current
-- model table: current elements continue to come exclusively from files.
CREATE TABLE IF NOT EXISTS projection_state(name TEXT PRIMARY KEY,seq INTEGER NOT NULL,value BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS projection_rows(collection TEXT NOT NULL,key TEXT NOT NULL,seq INTEGER NOT NULL,value BLOB NOT NULL,PRIMARY KEY(collection,key,seq)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS projection_row_sequence ON projection_rows(collection,seq,key);
CREATE TABLE IF NOT EXISTS projection_checkpoints(name TEXT NOT NULL,seq INTEGER NOT NULL,value BLOB NOT NULL,PRIMARY KEY(name,seq)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS content_blobs(hash BLOB PRIMARY KEY,raw_size INTEGER NOT NULL,codec INTEGER NOT NULL,inline BLOB,blob BLOB,CHECK((inline IS NULL)!=(blob IS NULL)));
CREATE TABLE IF NOT EXISTS content_aliases(namespace TEXT NOT NULL,hash BLOB NOT NULL REFERENCES content_blobs,suffix TEXT NOT NULL,PRIMARY KEY(namespace,hash,suffix)) WITHOUT ROWID;
