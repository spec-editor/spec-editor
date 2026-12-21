// @implements COM-3163
// @implements COM-3194
// Unit tests for the Golang Spec-Editor runtime tracing SDK.
package tracesdk

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

type receivedHTTPBatch struct {
	URL     string
	Headers http.Header
	Body    string
	JSON    struct {
		RequestID  string              `json:"request_id"`
		Events     []RuntimeTraceEvent `json:"events"`
		Operations []RuntimeTraceEvent `json:"operations"`
	}
}

func startHTTPIngestServer(t *testing.T) (*httptest.Server, *[]receivedHTTPBatch, *sync.Mutex) {
	t.Helper()
	var mu sync.Mutex
	var batches []receivedHTTPBatch
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodGet {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"levels":{}}`))
			return
		}
		raw, err := io.ReadAll(r.Body)
		if err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		entry := receivedHTTPBatch{
			URL:     r.URL.Path,
			Headers: r.Header.Clone(),
			Body:    string(raw),
		}
		if strings.Contains(r.Header.Get("Content-Type"), "application/json") {
			_ = json.Unmarshal(raw, &entry.JSON)
		}
		mu.Lock()
		batches = append(batches, entry)
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	t.Cleanup(srv.Close)
	return srv, &batches, &mu
}

type receivedTCPRequest struct {
	Token      string              `json:"token"`
	RequestID  string              `json:"request_id"`
	Operations []RuntimeTraceEvent `json:"operations"`
}

func startTCPReceiverServer(t *testing.T, expectedToken string) (string, *[]receivedTCPRequest, *sync.Mutex) {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen tcp: %v", err)
	}
	var mu sync.Mutex
	var requests []receivedTCPRequest
	var wg sync.WaitGroup

	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			wg.Add(1)
			go func(c net.Conn) {
				defer wg.Done()
				defer c.Close()
				for {
					var hdr [4]byte
					if _, err := io.ReadFull(c, hdr[:]); err != nil {
						return
					}
					frameLen := binary.BigEndian.Uint32(hdr[:])
					payload := make([]byte, frameLen)
					if _, err := io.ReadFull(c, payload); err != nil {
						return
					}
					var req receivedTCPRequest
					if err := json.Unmarshal(payload, &req); err != nil {
						return
					}
					mu.Lock()
					requests = append(requests, req)
					mu.Unlock()

					var ack []byte
					if req.Token == expectedToken {
						ack, _ = json.Marshal(map[string]any{
							"Ok": map[string]any{
								"value":          req.Operations,
								"queue_ms":       0.1,
								"transaction_ms": 0.2,
							},
						})
					} else {
						ack, _ = json.Marshal(map[string]any{
							"Err": "receiver authentication refused",
						})
					}
					var ackHdr [4]byte
					binary.BigEndian.PutUint32(ackHdr[:], uint32(len(ack)))
					if _, err := c.Write(ackHdr[:]); err != nil {
						return
					}
					if _, err := c.Write(ack); err != nil {
						return
					}
				}
			}(conn)
		}
	}()

	t.Cleanup(func() {
		_ = ln.Close()
		wg.Wait()
	})
	return ln.Addr().String(), &requests, &mu
}

func TestNoopFallbackWhenUnattached(t *testing.T) {
	t.Setenv("SPEC_EDITOR_RECEIVER_URL", "")
	t.Setenv("SPEC_EDITOR_PROJECT", "")
	t.Setenv("SPEC_EDITOR_TOKEN", "")
	t.Setenv("SPEC_EDITOR_RECEIVER_TOKEN", "")

	tracer := NewTracer(Config{FlushInterval: -1})
	if tracer.IsAttached() {
		t.Fatalf("expected unattached tracer")
	}

	val, err := TraceFunc(context.Background(), tracer, "COM-3163", "add", func(ctx context.Context) (int, error) {
		return 2 + 3, nil
	})
	if err != nil || val != 5 {
		t.Fatalf("unexpected result: val=%d err=%v", val, err)
	}

	errBoom := errors.New("boom")
	err = tracer.Trace(context.Background(), "COM-3163", "fail", func(ctx context.Context) error {
		return errBoom
	})
	if !errors.Is(err, errBoom) {
		t.Fatalf("expected boom error, got %v", err)
	}

	if tracer.BufferedCount() != 0 {
		t.Fatalf("expected empty buffer, got %d", tracer.BufferedCount())
	}
	if tracer.Stats().Enqueued != 0 {
		t.Fatalf("expected 0 enqueued, got %d", tracer.Stats().Enqueued)
	}
	_ = tracer.Shutdown(context.Background())
}

func TestHTTPIngestAndNestedContextPropagation(t *testing.T) {
	srv, batches, mu := startHTTPIngestServer(t)

	tracer := NewTracer(Config{
		ReceiverURL:   srv.URL,
		Token:         "test-token",
		Host:          "unit-host",
		FlushInterval: -1,
	})

	val, err := TraceFunc(context.Background(), tracer, "COM-3163", "outer_work", func(ctx context.Context) (int, error) {
		return TraceFunc(ctx, tracer, "COM-3163", "inner_work", func(innerCtx context.Context) (int, error) {
			time.Sleep(5 * time.Millisecond)
			return 10, nil
		}, WithPayload(map[string]any{"step": "inner"}))
	})
	if err != nil || val != 10 {
		t.Fatalf("unexpected result: val=%d err=%v", val, err)
	}
	if err := tracer.Shutdown(context.Background()); err != nil {
		t.Fatalf("shutdown failed: %v", err)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(*batches) != 1 {
		t.Fatalf("expected 1 batch, got %d", len(*batches))
	}
	batch := (*batches)[0]
	if batch.URL != DefaultIngestPath {
		t.Fatalf("expected path %q, got %q", DefaultIngestPath, batch.URL)
	}
	if got := batch.Headers.Get("Authorization"); got != "Bearer test-token" {
		t.Fatalf("unexpected Authorization header: %q", got)
	}
	if batch.JSON.RequestID == "" {
		t.Fatalf("expected non-empty request_id")
	}
	if len(batch.JSON.Events) != 2 {
		t.Fatalf("expected 2 events, got %d", len(batch.JSON.Events))
	}

	innerEv := batch.JSON.Events[0]
	outerEv := batch.JSON.Events[1]
	if innerEv.ElementID != "COM-3163" || innerEv.Operation != "inner_work" || innerEv.Event != EventOpFinished {
		t.Fatalf("unexpected inner event: %+v", innerEv)
	}
	if innerEv.Outcome != OutcomeOK || innerEv.Level != LevelInfo || innerEv.Host != "unit-host" {
		t.Fatalf("unexpected inner metadata: %+v", innerEv)
	}
	if innerEv.Payload["step"] != "inner" {
		t.Fatalf("expected payload.step=inner, got %v", innerEv.Payload["step"])
	}
	if innerEv.DurationMS == nil || *innerEv.DurationMS < 0 {
		t.Fatalf("expected non-negative duration_ms, got %v", innerEv.DurationMS)
	}
	if outerEv.Operation != "outer_work" || outerEv.ParentSpanID != nil {
		t.Fatalf("unexpected outer event: %+v", outerEv)
	}
	if innerEv.RunID != outerEv.RunID {
		t.Fatalf("expected matching run_id: inner=%s outer=%s", innerEv.RunID, outerEv.RunID)
	}
	if innerEv.ParentSpanID == nil || *innerEv.ParentSpanID != outerEv.SpanID {
		t.Fatalf("expected inner parent_span_id=%s, got %v", outerEv.SpanID, innerEv.ParentSpanID)
	}
}

func TestErrorOutcomesAndImplementsModule(t *testing.T) {
	srv, batches, mu := startHTTPIngestServer(t)

	tracer := NewTracer(Config{
		ReceiverURL:   srv.URL + "/custom/ingest",
		FlushInterval: -1,
	})
	tracer.ImplementsModule("COM-3163")
	mods := tracer.RegisteredModules()
	if len(mods) != 1 || mods[0] != "COM-3163" {
		t.Fatalf("unexpected registered modules: %v", mods)
	}

	errBad := errors.New("bad input")
	err := tracer.Trace(context.Background(), "COM-3163", "fail_op", func(ctx context.Context) error {
		return errBad
	})
	if !errors.Is(err, errBad) {
		t.Fatalf("expected errBad, got %v", err)
	}
	if err := tracer.Shutdown(context.Background()); err != nil {
		t.Fatalf("shutdown failed: %v", err)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(*batches) != 1 || (*batches)[0].URL != "/custom/ingest" {
		t.Fatalf("unexpected batches: %+v", *batches)
	}
	events := (*batches)[0].JSON.Events
	if len(events) != 1 {
		t.Fatalf("expected 1 event, got %d", len(events))
	}
	ev := events[0]
	if ev.Event != EventOpFailed || ev.Outcome != OutcomeError || ev.Level != LevelError {
		t.Fatalf("unexpected error event: %+v", ev)
	}
	if ev.Payload["error"] != "bad input" {
		t.Fatalf("expected payload.error='bad input', got %v", ev.Payload["error"])
	}
}

func TestReceiverDiscoveryAndFramedTCPDelivery(t *testing.T) {
	token := strings.Repeat("a", 64)
	addr, requests, mu := startTCPReceiverServer(t, token)

	tmpProject := t.TempDir()
	tsDir := filepath.Join(tmpProject, "runtime", "tracestorage")
	if err := os.MkdirAll(tsDir, 0o755); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	descBytes, _ := json.Marshal(ReceiverDescriptor{
		Version: 1,
		Project: tmpProject,
		State:   "ready",
		Mode:    "receiver",
		Address: addr,
		Token:   token,
	})
	if err := os.WriteFile(filepath.Join(tsDir, "receiver.json"), descBytes, 0o600); err != nil {
		t.Fatalf("write receiver.json: %v", err)
	}

	desc, err := ReadReceiverDescriptor(tmpProject)
	if err != nil || desc == nil || desc.Address != addr {
		t.Fatalf("unexpected descriptor: desc=%+v err=%v", desc, err)
	}
	ep := ResolveEndpoint("", tmpProject, "")
	if ep == nil || ep.Kind != EndpointTCP {
		t.Fatalf("expected TCP endpoint, got %+v", ep)
	}

	tracer := NewTracer(Config{
		ProjectDir:    tmpProject,
		FlushInterval: -1,
	})
	err = tracer.Trace(context.Background(), "COM-3163", "tcp_emit", func(ctx context.Context) error {
		return nil
	})
	if err != nil {
		t.Fatalf("trace failed: %v", err)
	}
	if err := tracer.Shutdown(context.Background()); err != nil {
		t.Fatalf("shutdown failed: %v", err)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(*requests) != 1 {
		t.Fatalf("expected 1 TCP request, got %d", len(*requests))
	}
	req := (*requests)[0]
	if req.Token != token || req.RequestID == "" || len(req.Operations) != 1 {
		t.Fatalf("unexpected TCP request: %+v", req)
	}
	if req.Operations[0].ElementID != "COM-3163" || req.Operations[0].Operation != "tcp_emit" {
		t.Fatalf("unexpected operation event: %+v", req.Operations[0])
	}
}

func TestRingBufferOverflowAndTraceLevelFiltering(t *testing.T) {
	srv, batches, mu := startHTTPIngestServer(t)

	tracer := NewTracer(Config{
		ReceiverURL:    srv.URL,
		BufferCapacity: 3,
		BatchSize:      10,
		FlushInterval:  -1,
	})

	tracer.SetTraceLevel("COM-OFF", LevelOff, 0)
	_ = tracer.Trace(context.Background(), "COM-OFF", "ignored", func(ctx context.Context) error {
		return nil
	})
	if tracer.BufferedCount() != 0 || tracer.Stats().Suppressed != 1 {
		t.Fatalf("expected off level suppression, buf=%d stats=%+v", tracer.BufferedCount(), tracer.Stats())
	}

	tracer.SetTraceLevel("COM-DBG", LevelDebug, 0)
	_ = tracer.Trace(context.Background(), "COM-DBG", "verbose_op", func(ctx context.Context) error {
		return nil
	})
	if tracer.BufferedCount() != 2 {
		t.Fatalf("expected 2 events (op/started + op/finished), got %d", tracer.BufferedCount())
	}

	tracer.Emit(context.Background(), "COM-3163", "ev1", EventLog, LevelInfo, nil)
	tracer.Emit(context.Background(), "COM-3163", "ev2", EventLog, LevelInfo, nil)
	tracer.Emit(context.Background(), "COM-3163", "ev3", EventLog, LevelInfo, nil)
	if tracer.BufferedCount() != 3 || tracer.Stats().Dropped != 2 {
		t.Fatalf("expected ring buffer capacity 3 and 2 dropped, buf=%d stats=%+v", tracer.BufferedCount(), tracer.Stats())
	}

	if err := tracer.Shutdown(context.Background()); err != nil {
		t.Fatalf("shutdown failed: %v", err)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(*batches) != 1 {
		t.Fatalf("expected 1 batch, got %d", len(*batches))
	}
	ops := make([]string, 0, len((*batches)[0].JSON.Events))
	for _, ev := range (*batches)[0].JSON.Events {
		ops = append(ops, ev.Operation)
	}
	if strings.Join(ops, ",") != "ev1,ev2,ev3" {
		t.Fatalf("expected ev1,ev2,ev3, got %v", ops)
	}
}

func TestNDJSONAndUnreachableReceiverSwallowed(t *testing.T) {
	srv, batches, mu := startHTTPIngestServer(t)

	tracer := NewTracer(Config{
		ReceiverURL:   srv.URL,
		HTTPFormat:    HTTPFormatNDJSON,
		FlushInterval: -1,
	})
	d1, d2 := 1.5, 2.5
	tracer.Emit(context.Background(), "COM-3163", "nd1", EventOpFinished, LevelInfo, &EmitOptions{Outcome: OutcomeOK, DurationMS: &d1})
	tracer.Emit(context.Background(), "COM-3163", "nd2", EventOpFinished, LevelInfo, &EmitOptions{Outcome: OutcomeOK, DurationMS: &d2})
	if err := tracer.Shutdown(context.Background()); err != nil {
		t.Fatalf("shutdown failed: %v", err)
	}

	mu.Lock()
	if len(*batches) != 1 {
		mu.Unlock()
		t.Fatalf("expected 1 NDJSON batch, got %d", len(*batches))
	}
	b := (*batches)[0]
	mu.Unlock()
	if b.Headers.Get("Content-Type") != "application/x-ndjson" {
		t.Fatalf("expected application/x-ndjson, got %q", b.Headers.Get("Content-Type"))
	}
	lines := strings.Split(strings.TrimSpace(b.Body), "\n")
	if len(lines) != 2 {
		t.Fatalf("expected 2 NDJSON lines, got %d", len(lines))
	}
	var first RuntimeTraceEvent
	if err := json.Unmarshal([]byte(lines[0]), &first); err != nil || first.Operation != "nd1" {
		t.Fatalf("unexpected first NDJSON event: %+v err=%v", first, err)
	}

	// Unreachable receiver must never crash host app.
	broken := NewTracer(Config{
		ReceiverURL:   "http://127.0.0.1:1/api/traces/ingest",
		Timeout:       200 * time.Millisecond,
		FlushInterval: -1,
	})
	res, err := TraceFunc(context.Background(), broken, "COM-3163", "safe_op", func(ctx context.Context) (string, error) {
		return "still-works", nil
	})
	if err != nil || res != "still-works" {
		t.Fatalf("unexpected result from unreachable receiver trace: res=%q err=%v", res, err)
	}
	_ = broken.Shutdown(context.Background())
	if broken.Stats().TransportErrors != 1 {
		t.Fatalf("expected 1 transport error, got %d", broken.Stats().TransportErrors)
	}

	normalized, err := NormalizeIngestURL("http://127.0.0.1:8765")
	if err != nil || normalized != "http://127.0.0.1:8765/api/traces/ingest" {
		t.Fatalf("unexpected normalized URL: %q err=%v", normalized, err)
	}
}

func TestConcurrentGoroutineTracing(t *testing.T) {
	srv, batches, mu := startHTTPIngestServer(t)

	tracer := NewTracer(Config{
		ReceiverURL:    srv.URL,
		BufferCapacity: 256,
		BatchSize:      32,
		FlushInterval:  20 * time.Millisecond,
	})

	const workers = 16
	var wg sync.WaitGroup
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ctx, span := tracer.StartSpan(context.Background(), "COM-3163", "concurrent_op")
			defer span.End(nil)
			tracer.Emit(ctx, "COM-3163", "concurrent_log", EventLog, LevelInfo, nil)
		}()
	}
	wg.Wait()
	if err := tracer.Shutdown(context.Background()); err != nil {
		t.Fatalf("shutdown failed: %v", err)
	}

	mu.Lock()
	total := 0
	for _, b := range *batches {
		total += len(b.JSON.Events)
	}
	mu.Unlock()
	if total != workers*2 {
		t.Fatalf("expected %d events, got %d", workers*2, total)
	}
}

func TestSyncTraceLevelsFromServerAndLocalCache(t *testing.T) {
	var levelGets atomic.Int64
	var mu sync.Mutex
	var lastAuth string
	var lastHostQuery string
	var lastProjectHeader string
	var ingested []RuntimeTraceEvent

	phase := atomic.Int32{}
	phase.Store(1)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodGet && r.URL.Path == DefaultLevelsPath {
			levelGets.Add(1)
			mu.Lock()
			lastAuth = r.Header.Get("Authorization")
			lastHostQuery = r.URL.Query().Get("host")
			lastProjectHeader = r.Header.Get("X-Spec-Editor-Project")
			mu.Unlock()

			w.Header().Set("Content-Type", "application/json")
			if phase.Load() == 1 {
				_, _ = w.Write([]byte(`{
					"levels": [
						{"element": "COM-DBG", "host": "host-a", "level": "debug", "flag": true},
						{"element": "COM-TRC", "host": "host-a", "level": "trace", "flag": true},
						{"element": "COM-OFF", "host": "host-a", "level": "off", "flag": false},
						{"element": "COM-OTHER", "host": "host-b", "level": "debug", "flag": true}
					]
				}`))
			} else {
				_, _ = w.Write([]byte(`{
					"levels": [
						{"element": "COM-DBG", "host": "host-a", "level": "error", "flag": false}
					]
				}`))
			}
			return
		}

		if r.Method == http.MethodPost && r.URL.Path == DefaultIngestPath {
			raw, _ := io.ReadAll(r.Body)
			var payload struct {
				Events []RuntimeTraceEvent `json:"events"`
			}
			_ = json.Unmarshal(raw, &payload)
			mu.Lock()
			ingested = append(ingested, payload.Events...)
			mu.Unlock()
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"ok":true}`))
			return
		}

		w.WriteHeader(http.StatusNotFound)
	}))
	t.Cleanup(srv.Close)

	tracer := NewTracer(Config{
		ReceiverURL:   srv.URL,
		Token:         "sync-secret",
		ProjectDir:    "/tmp/sample-project",
		Host:          "host-a",
		DefaultLevel:  LevelInfo,
		LevelCacheTTL: 80 * time.Millisecond,
		FlushInterval: -1,
	})

	if got := tracer.GetTraceLevel("COM-DBG"); got != LevelDebug {
		t.Fatalf("expected COM-DBG=debug from se-server, got %q", got)
	}
	if got := tracer.GetTraceLevel("COM-TRC"); got != LevelDebug {
		t.Fatalf("expected COM-TRC=debug (normalized from trace), got %q", got)
	}
	if got := tracer.GetTraceLevel("COM-OFF"); got != LevelOff {
		t.Fatalf("expected COM-OFF=off, got %q", got)
	}
	if got := tracer.GetTraceLevel("COM-OTHER"); got != LevelInfo {
		t.Fatalf("expected COM-OTHER (different host) to fall back to default info, got %q", got)
	}

	// Repeated lookups and traced operations within TTL must use the local cache (1 GET total).
	_ = tracer.Trace(context.Background(), "COM-DBG", "debug_op", func(ctx context.Context) error {
		return nil
	})
	_ = tracer.Trace(context.Background(), "COM-OFF", "suppressed_op", func(ctx context.Context) error {
		return nil
	})
	if gets := levelGets.Load(); gets != 1 {
		t.Fatalf("expected exactly 1 trace-levels GET within TTL window, got %d", gets)
	}
	if tracer.Stats().LevelSyncs != 1 || tracer.Stats().LevelSyncErrors != 0 {
		t.Fatalf("unexpected sync stats: %+v", tracer.Stats())
	}

	mu.Lock()
	if lastAuth != "Bearer sync-secret" || lastHostQuery != "host-a" || lastProjectHeader != "/tmp/sample-project" {
		mu.Unlock()
		t.Fatalf("unexpected sync request headers/query: auth=%q host=%q project=%q", lastAuth, lastHostQuery, lastProjectHeader)
	}
	mu.Unlock()

	// Wait for short local cache TTL to expire, then verify live update is picked up.
	phase.Store(2)
	time.Sleep(110 * time.Millisecond)

	if got := tracer.GetTraceLevel("COM-DBG"); got != LevelError {
		t.Fatalf("expected COM-DBG=error after cache TTL expiry, got %q", got)
	}
	if got := tracer.GetTraceLevel("COM-OFF"); got != LevelInfo {
		t.Fatalf("expected removed COM-OFF override to revert to info, got %q", got)
	}
	if gets := levelGets.Load(); gets != 2 {
		t.Fatalf("expected 2 trace-levels GETs after TTL refresh, got %d", gets)
	}

	if err := tracer.Shutdown(context.Background()); err != nil {
		t.Fatalf("shutdown failed: %v", err)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(ingested) != 2 {
		t.Fatalf("expected 2 events (op/started + op/finished for COM-DBG; COM-OFF suppressed), got %d: %+v", len(ingested), ingested)
	}
	if ingested[0].Event != EventOpStarted || ingested[1].Event != EventOpFinished {
		t.Fatalf("expected op/started then op/finished, got %s then %s", ingested[0].Event, ingested[1].Event)
	}
}

func TestSyncTraceLevelsServerTTLExpiry(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodGet && r.URL.Path == DefaultLevelsPath {
			expMS := time.Now().Add(60 * time.Millisecond).UnixMilli()
			body, _ := json.Marshal(map[string]any{
				"levels": []map[string]any{
					{
						"element":        "COM-SHORT",
						"host":           "host-ttl",
						"level":          "debug",
						"flag":           true,
						"ttl_expires_ms": expMS,
					},
				},
			})
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write(body)
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	t.Cleanup(srv.Close)

	tracer := NewTracer(Config{
		ReceiverURL:   srv.URL,
		Host:          "host-ttl",
		DefaultLevel:  LevelInfo,
		LevelCacheTTL: 5 * time.Second,
		FlushInterval: -1,
	})
	defer func() { _ = tracer.Shutdown(context.Background()) }()

	if got := tracer.GetTraceLevel("COM-SHORT"); got != LevelDebug {
		t.Fatalf("expected COM-SHORT=debug before server TTL expiry, got %q", got)
	}
	time.Sleep(90 * time.Millisecond)
	if got := tracer.GetTraceLevel("COM-SHORT"); got != LevelInfo {
		t.Fatalf("expected COM-SHORT to revert to default info after server ttl_expires_ms elapsed, got %q", got)
	}
}

func TestSyncTraceLevelsResponseFormats(t *testing.T) {
	// 1. Map envelope
	fromMap, err := ParseTraceLevelsResponse([]byte(`{"levels":{"COM-1":"debug","COM-2":"trace","COM-3":"off"}}`), "h1")
	if err != nil {
		t.Fatalf("parse map envelope: %v", err)
	}
	byID := make(map[string]TraceLevel, len(fromMap))
	for _, entry := range fromMap {
		byID[entry.ElementID] = entry.Level
	}
	if byID["COM-1"] != LevelDebug || byID["COM-2"] != LevelDebug || byID["COM-3"] != LevelOff {
		t.Fatalf("unexpected map envelope levels: %+v", byID)
	}

	// 2. Top-level array with host precedence (exact host beats wildcard)
	fromArr, err := ParseTraceLevelsResponse([]byte(`[
		{"element":"COM-1","host":"*","level":"warn"},
		{"element":"COM-1","host":"h1","level":"debug"},
		{"element":"COM-2","host":"other-host","level":"error"}
	]`), "h1")
	if err != nil {
		t.Fatalf("parse top-level array: %v", err)
	}
	if len(fromArr) != 1 || fromArr[0].ElementID != "COM-1" || fromArr[0].Level != LevelDebug {
		t.Fatalf("expected exact host match COM-1=debug only, got %+v", fromArr)
	}
}

func TestSyncTraceLevelsUnattachedAndUnreachableNonBlocking(t *testing.T) {
	t.Setenv("SPEC_EDITOR_RECEIVER_URL", "")
	t.Setenv("SPEC_EDITOR_TRACE_LEVELS_URL", "")
	t.Setenv("SPEC_EDITOR_PROJECT", "")
	t.Setenv("SPEC_EDITOR_TOKEN", "")
	t.Setenv("SPEC_EDITOR_RECEIVER_TOKEN", "")
	t.Setenv("SPEC_EDITOR_TRACE_LEVELS", "COM-ENV=warn")

	unattached := NewTracer(Config{
		DefaultLevel:  LevelInfo,
		FlushInterval: -1,
	})
	if err := unattached.SyncTraceLevels(context.Background()); err != nil {
		t.Fatalf("expected nil error when unattached, got %v", err)
	}
	if got := unattached.GetTraceLevel("COM-ENV"); got != LevelWarn {
		t.Fatalf("expected env fallback warn when unattached, got %q", got)
	}
	if got := unattached.GetTraceLevel("COM-DEFAULT"); got != LevelInfo {
		t.Fatalf("expected default info when unattached, got %q", got)
	}
	if unattached.Stats().LevelSyncs != 0 || unattached.Stats().LevelSyncErrors != 0 {
		t.Fatalf("expected zero sync attempts when unattached, got %+v", unattached.Stats())
	}
	_ = unattached.Shutdown(context.Background())

	// Failing server must not block, must cache backoff for TTL, and must not fail local overrides.
	var errHits atomic.Int64
	errSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		errHits.Add(1)
		w.WriteHeader(http.StatusInternalServerError)
	}))
	t.Cleanup(errSrv.Close)

	failing := NewTracer(Config{
		ReceiverURL:   errSrv.URL,
		DefaultLevel:  LevelInfo,
		LevelCacheTTL: 5 * time.Second,
		Timeout:       200 * time.Millisecond,
		FlushInterval: -1,
	})
	defer func() { _ = failing.Shutdown(context.Background()) }()

	if got := failing.GetTraceLevel("COM-X"); got != LevelInfo {
		t.Fatalf("expected fallback info on 500 error, got %q", got)
	}
	if got := failing.GetTraceLevel("COM-X"); got != LevelInfo {
		t.Fatalf("expected cached fallback info on second call, got %q", got)
	}
	if errHits.Load() != 1 {
		t.Fatalf("expected error backoff to prevent per-call retries, got %d requests", errHits.Load())
	}
	if failing.Stats().LevelSyncErrors != 1 || failing.Stats().TransportErrors != 0 {
		t.Fatalf("expected LevelSyncErrors=1 and TransportErrors=0, got %+v", failing.Stats())
	}

	failing.SetTraceLevel("COM-LOCAL", LevelDebug, 0)
	if got := failing.GetTraceLevel("COM-LOCAL"); got != LevelDebug {
		t.Fatalf("expected local SetTraceLevel override to take precedence, got %q", got)
	}
}

func TestResolveTraceLevelsEndpointAndDerivation(t *testing.T) {
	cases := []struct {
		in   string
		want string
	}{
		{"http://127.0.0.1:8765/api/traces/ingest", "http://127.0.0.1:8765/api/traces/levels"},
		{"http://127.0.0.1:8765/api/traces", "http://127.0.0.1:8765/api/traces/levels"},
		{"http://127.0.0.1:8765/sub/api/traces/ingest", "http://127.0.0.1:8765/sub/api/traces/levels"},
		{"http://127.0.0.1:8765", "http://127.0.0.1:8765/api/traces/levels"},
	}
	for _, tc := range cases {
		got, err := DeriveTraceLevelsURL(tc.in)
		if err != nil || got != tc.want {
			t.Fatalf("DeriveTraceLevelsURL(%q) = (%q, %v), want (%q, nil)", tc.in, got, err, tc.want)
		}
	}

	tmpProject := t.TempDir()
	tsDir := filepath.Join(tmpProject, "runtime", "tracestorage")
	if err := os.MkdirAll(tsDir, 0o755); err != nil {
		t.Fatalf("mkdir: %v", err)
	}
	descBytes, _ := json.Marshal(ReceiverDescriptor{
		Version:   1,
		Project:   tmpProject,
		State:     "ready",
		Mode:      "receiver",
		IngestURL: "http://127.0.0.1:9999/api/traces/ingest",
		Token:     "tok-123",
	})
	if err := os.WriteFile(filepath.Join(tsDir, "receiver.json"), descBytes, 0o600); err != nil {
		t.Fatalf("write receiver.json: %v", err)
	}

	ep := ResolveTraceLevelsEndpoint("", "", tmpProject, "")
	if ep == nil || ep.Kind != EndpointHTTP || ep.URL != "http://127.0.0.1:9999/api/traces/levels" || ep.Token != "tok-123" {
		t.Fatalf("unexpected resolved trace levels endpoint from receiver.json: %+v", ep)
	}

	explicit := ResolveTraceLevelsEndpoint("http://127.0.0.1:7777", "", "", "explicit-tok")
	if explicit == nil || explicit.URL != "http://127.0.0.1:7777/api/traces/levels" || explicit.Token != "explicit-tok" {
		t.Fatalf("unexpected explicit trace levels endpoint: %+v", explicit)
	}
}
