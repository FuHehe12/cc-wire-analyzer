# feature_ids: REC-01, REC-02, REC-04
"""Version-one fact schema; migrations must never guess newer versions."""

RAW_SCHEMA = """
CREATE TABLE raw_meta(id INTEGER PRIMARY KEY CHECK(id=1), schema_version INTEGER NOT NULL,
 source_id TEXT NOT NULL, day TEXT NOT NULL, capture_timezone TEXT NOT NULL, source_host TEXT,
 producer_version TEXT NOT NULL, source_kind TEXT NOT NULL CHECK(source_kind IN ('local','legacy')));
CREATE TABLE commits(commit_seq INTEGER PRIMARY KEY, committed_utc_us INTEGER NOT NULL,
 previous_digest BLOB NOT NULL, batch_digest BLOB NOT NULL);
CREATE TABLE capture_runs(run_id TEXT PRIMARY KEY,started_utc_us INTEGER NOT NULL,
 mono_origin_ns INTEGER NOT NULL,producer_version TEXT NOT NULL,commit_seq INTEGER NOT NULL REFERENCES commits);
CREATE TABLE capture_run_events(run_id TEXT REFERENCES capture_runs, event_seq INTEGER,
 kind TEXT NOT NULL,wall_utc_us INTEGER,mono_ns INTEGER,payload_json TEXT NOT NULL,
 commit_seq INTEGER NOT NULL REFERENCES commits,PRIMARY KEY(run_id,event_seq));
CREATE TABLE exchanges(exchange_id TEXT PRIMARY KEY,origin_ingest_seq INTEGER NOT NULL UNIQUE,
 run_id TEXT NOT NULL REFERENCES capture_runs,line_id TEXT NOT NULL,launch_id TEXT,
 recording_session_id TEXT,control_session_id TEXT,started_utc_us INTEGER NOT NULL,
 started_mono_ns INTEGER NOT NULL,method TEXT NOT NULL,request_target_safe TEXT NOT NULL,
 upstream_safe TEXT NOT NULL,client_hint TEXT,provider_hint TEXT,
 commit_seq INTEGER NOT NULL REFERENCES commits);
CREATE INDEX exchanges_started ON exchanges(started_utc_us,exchange_id);
CREATE TABLE headers(exchange_id TEXT REFERENCES exchanges,direction TEXT CHECK(direction IN ('request','response')),
 ordinal INTEGER,name TEXT NOT NULL,value_safe TEXT NOT NULL,redacted INTEGER NOT NULL,
 commit_seq INTEGER NOT NULL REFERENCES commits,PRIMARY KEY(exchange_id,direction,ordinal));
CREATE TABLE lifecycle_events(exchange_id TEXT REFERENCES exchanges,event_seq INTEGER,
 kind TEXT NOT NULL,wall_utc_us INTEGER,mono_ns INTEGER,payload_json TEXT NOT NULL,
 commit_seq INTEGER NOT NULL REFERENCES commits,PRIMARY KEY(exchange_id,event_seq));
CREATE INDEX lifecycle_snapshot ON lifecycle_events(exchange_id,commit_seq,event_seq);
CREATE TABLE body_chunks(chunk_id INTEGER PRIMARY KEY,codec TEXT NOT NULL,codec_version INTEGER NOT NULL,
 dictionary_chunk_id INTEGER REFERENCES body_chunks,dependency_depth INTEGER NOT NULL CHECK(dependency_depth BETWEEN 0 AND 4),
 raw_len INTEGER NOT NULL CHECK(raw_len BETWEEN 1 AND 65536),stored_bytes BLOB NOT NULL,
 raw_sha256 BLOB NOT NULL,stored_sha256 BLOB NOT NULL,commit_seq INTEGER NOT NULL REFERENCES commits);
CREATE INDEX chunks_hash ON body_chunks(raw_sha256,raw_len);
CREATE TABLE body_ranges(exchange_id TEXT REFERENCES exchanges,direction TEXT CHECK(direction IN ('request','response')),
 body_offset INTEGER CHECK(body_offset>=0),length INTEGER NOT NULL CHECK(length>0),
 chunk_id INTEGER NOT NULL REFERENCES body_chunks,chunk_offset INTEGER NOT NULL CHECK(chunk_offset>=0),
 mapping_digest BLOB NOT NULL,commit_seq INTEGER NOT NULL REFERENCES commits,
 PRIMARY KEY(exchange_id,direction,body_offset));
CREATE TABLE arrivals(exchange_id TEXT REFERENCES exchanges,direction TEXT CHECK(direction IN ('request','response')),
 arrival_seq INTEGER,body_offset INTEGER NOT NULL,observed_len INTEGER NOT NULL,
 observed_mono_ns INTEGER NOT NULL,descriptor_digest BLOB NOT NULL,commit_seq INTEGER NOT NULL REFERENCES commits,
 PRIMARY KEY(exchange_id,direction,arrival_seq));
CREATE TABLE gaps(exchange_id TEXT REFERENCES exchanges,direction TEXT CHECK(direction IN ('request','response')),
 gap_no INTEGER,start_offset INTEGER NOT NULL,end_offset INTEGER,reason TEXT NOT NULL,
 commit_seq INTEGER NOT NULL REFERENCES commits,PRIMARY KEY(exchange_id,direction,gap_no));
CREATE TABLE legacy_records(exchange_id TEXT PRIMARY KEY REFERENCES exchanges,input_file_sha256 BLOB NOT NULL,
 input_record_no INTEGER NOT NULL,canonical_record_bytes BLOB NOT NULL,canonical_sha256 BLOB NOT NULL,
 limitations_json TEXT NOT NULL,commit_seq INTEGER NOT NULL REFERENCES commits);
PRAGMA user_version=1;
"""

FACT_TABLES = ("capture_runs", "exchanges", "headers", "lifecycle_events", "body_chunks", "body_ranges",
               "arrivals", "gaps", "legacy_records", "capture_run_events")
