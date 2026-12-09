CREATE SCHEMA journal_eval;
CREATE TABLE journal_eval.meta(id boolean PRIMARY KEY CHECK(id), token text NOT NULL, salt bytea NOT NULL);
CREATE TABLE journal_eval.publication(id boolean PRIMARY KEY CHECK(id), head bigint NOT NULL CHECK(head>=0));
INSERT INTO journal_eval.publication VALUES(true,0);
CREATE TABLE journal_eval.leaves(owner bytea PRIMARY KEY);
CREATE TABLE journal_eval.kinds(kind bytea PRIMARY KEY, classification bytea NOT NULL);
CREATE TABLE journal_eval.records(seq bigint PRIMARY KEY, owner bytea REFERENCES journal_eval.leaves, body bytea NOT NULL);
CREATE TABLE journal_eval.receipts(request bytea PRIMARY KEY, fingerprint bytea NOT NULL, seq bigint NOT NULL);
CREATE TABLE journal_eval.signals(kind bytea PRIMARY KEY, body bytea NOT NULL);
