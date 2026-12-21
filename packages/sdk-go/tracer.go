// @implements COM-3163
// @implements COM-3163.emit_multilang_runtime_trace
// @implements COM-3194
// @implements COM-3194.sync_ts_go_trace_levels
// Core runtime tracer with context.Context span propagation, bounded ring buffer,
// per-element trace-level caching and se-server override sync, recursive
// self-instrumentation guard, and no-op fallback.
package tracesdk

import (
	"context"
	"fmt"
	"math"
	"os"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type spanContextKey struct{}
type transportContextKey struct{}

// ContextWithSpan attaches a SpanContext to ctx.
func ContextWithSpan(ctx context.Context, sc SpanContext) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, spanContextKey{}, sc)
}

// SpanFromContext extracts the active SpanContext from ctx, if any.
func SpanFromContext(ctx context.Context) (SpanContext, bool) {
	if ctx == nil {
		return SpanContext{}, false
	}
	sc, ok := ctx.Value(spanContextKey{}).(SpanContext)
	return sc, ok
}

func withTransportContext(ctx context.Context) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, transportContextKey{}, true)
}

func isTransportContext(ctx context.Context) bool {
	if ctx == nil {
		return false
	}
	v, _ := ctx.Value(transportContextKey{}).(bool)
	return v
}

type levelCacheEntry struct {
	level     TraceLevel
	expiresAt time.Time
	noExpiry  bool
}

type normalizedConfig struct {
	receiverURL    string
	traceLevelsURL string
	token          string
	projectDir     string
	host           string
	bufferCapacity int
	batchSize      int
	flushInterval  time.Duration
	timeout        time.Duration
	defaultLevel   TraceLevel
	levelCacheTTL  time.Duration
	httpFormat     HTTPFormat
}

func normalizeConfig(cfg Config) normalizedConfig {
	capacity := cfg.BufferCapacity
	if capacity <= 0 {
		capacity = 1024
	}
	batchSize := cfg.BatchSize
	if batchSize <= 0 {
		batchSize = 64
	}
	if batchSize > MaxBatchSize {
		batchSize = MaxBatchSize
	}
	flushInterval := cfg.FlushInterval
	if flushInterval == 0 {
		flushInterval = 250 * time.Millisecond
	}
	timeout := cfg.Timeout
	if timeout <= 0 {
		timeout = 2 * time.Second
	}
	defaultLevel := cfg.DefaultLevel
	if _, ok := levelRank(defaultLevel); !ok {
		defaultLevel = LevelInfo
	}
	levelCacheTTL := cfg.LevelCacheTTL
	if levelCacheTTL == 0 {
		levelCacheTTL = 5 * time.Second
	}
	httpFormat := cfg.HTTPFormat
	if httpFormat != HTTPFormatNDJSON {
		httpFormat = HTTPFormatJSON
	}
	host := strings.TrimSpace(cfg.Host)
	if host == "" {
		host = strings.TrimSpace(os.Getenv("SPEC_EDITOR_HOST"))
	}
	if host == "" {
		if h, err := os.Hostname(); err == nil {
			host = h
		}
	}
	return normalizedConfig{
		receiverURL:    cfg.ReceiverURL,
		traceLevelsURL: cfg.TraceLevelsURL,
		token:          cfg.Token,
		projectDir:     cfg.ProjectDir,
		host:           host,
		bufferCapacity: capacity,
		batchSize:      batchSize,
		flushInterval:  flushInterval,
		timeout:        timeout,
		defaultLevel:   defaultLevel,
		levelCacheTTL:  levelCacheTTL,
		httpFormat:     httpFormat,
	}
}

func parseEnvLevels() map[string]TraceLevel {
	result := make(map[string]TraceLevel)
	raw := os.Getenv("SPEC_EDITOR_TRACE_LEVELS")
	if raw == "" {
		return result
	}
	for _, part := range strings.Split(raw, ",") {
		trimmed := strings.TrimSpace(part)
		if trimmed == "" {
			continue
		}
		eq := strings.IndexByte(trimmed, '=')
		if eq <= 0 {
			continue
		}
		id := strings.TrimSpace(trimmed[:eq])
		lvl := TraceLevel(strings.ToLower(strings.TrimSpace(trimmed[eq+1:])))
		if id != "" {
			if _, ok := levelRank(lvl); ok {
				result[id] = lvl
			}
		}
	}
	return result
}

func nowISOUTC() string {
	return time.Now().UTC().Format(time.RFC3339Nano)
}

func clonePayload(in map[string]any) map[string]any {
	out := make(map[string]any, len(in))
	for k, v := range in {
		out[k] = v
	}
	return out
}

// Tracer batches and delivers runtime trace events to se-server or tracestorage.
type Tracer struct {
	mu                   sync.Mutex
	flushMu              sync.Mutex
	syncMu               sync.Mutex
	cfg                  normalizedConfig
	buffer               []RuntimeTraceEvent
	levelCache           map[string]levelCacheEntry
	remoteLevelCache     map[string]levelCacheEntry
	remoteCacheExpiresAt time.Time
	remoteCacheLoaded    bool
	registeredModules    map[string]struct{}
	closed               bool

	enqueued        atomic.Int64
	sent            atomic.Int64
	dropped         atomic.Int64
	transportErrors atomic.Int64
	suppressed      atomic.Int64
	levelSyncs      atomic.Int64
	levelSyncErrors atomic.Int64

	workerMu    sync.Mutex
	stopCh      chan struct{}
	flushNotify chan struct{}
	workerWG    sync.WaitGroup
}

// NewTracer creates a new Tracer with the given Config.
func NewTracer(cfg Config) *Tracer {
	t := &Tracer{
		cfg:               normalizeConfig(cfg),
		levelCache:        make(map[string]levelCacheEntry),
		remoteLevelCache:  make(map[string]levelCacheEntry),
		registeredModules: make(map[string]struct{}),
		flushNotify:       make(chan struct{}, 1),
	}
	t.startWorker()
	return t
}

func (t *Tracer) startWorker() {
	t.workerMu.Lock()
	defer t.workerMu.Unlock()

	if t.stopCh != nil {
		close(t.stopCh)
		t.workerWG.Wait()
		t.stopCh = nil
	}

	t.mu.Lock()
	interval := t.cfg.flushInterval
	closed := t.closed
	t.mu.Unlock()

	if interval <= 0 || closed {
		return
	}

	stopCh := make(chan struct{})
	t.stopCh = stopCh
	t.workerWG.Add(1)
	go func() {
		defer t.workerWG.Done()
		ticker := time.NewTicker(interval)
		defer ticker.Stop()
		for {
			select {
			case <-stopCh:
				return
			case <-ticker.C:
				_ = t.Flush(context.Background())
			case <-t.flushNotify:
				_ = t.Flush(context.Background())
			}
		}
	}()
}

func (t *Tracer) stopWorker() {
	t.workerMu.Lock()
	stopCh := t.stopCh
	t.stopCh = nil
	t.workerMu.Unlock()

	if stopCh != nil {
		close(stopCh)
		t.workerWG.Wait()
	}
}

// Configure updates tracer configuration and restarts the background flusher if enabled.
func (t *Tracer) Configure(cfg Config) {
	t.mu.Lock()
	t.closed = false
	t.cfg = normalizeConfig(cfg)
	t.levelCache = make(map[string]levelCacheEntry)
	t.remoteLevelCache = make(map[string]levelCacheEntry)
	t.remoteCacheExpiresAt = time.Time{}
	t.remoteCacheLoaded = false
	t.mu.Unlock()
	t.startWorker()
}

// IsAttached reports whether a trace ingest endpoint is currently discoverable.
func (t *Tracer) IsAttached() bool {
	t.mu.Lock()
	receiverURL := t.cfg.receiverURL
	projectDir := t.cfg.projectDir
	token := t.cfg.token
	t.mu.Unlock()
	return ResolveEndpoint(receiverURL, projectDir, token) != nil
}

// SetTraceLevel overrides the trace level for elementID for ttl (or default LevelCacheTTL if ttl <= 0).
func (t *Tracer) SetTraceLevel(elementID string, level TraceLevel, ttl time.Duration) {
	if _, ok := levelRank(level); !ok {
		return
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	effectiveTTL := ttl
	if effectiveTTL == 0 {
		effectiveTTL = t.cfg.levelCacheTTL
	}
	entry := levelCacheEntry{level: level}
	if effectiveTTL > 0 {
		entry.expiresAt = time.Now().Add(effectiveTTL)
	} else {
		entry.noExpiry = true
	}
	t.levelCache[elementID] = entry
}

// SyncTraceLevels queries se-server for active per-element runtime trace level overrides
// and updates the local short-lived cache. Returns nil when unattached (no HTTP endpoint).
func (t *Tracer) SyncTraceLevels(ctx context.Context) error {
	return t.syncRemoteLevels(ctx, true)
}

func (t *Tracer) syncRemoteLevels(ctx context.Context, force bool) error {
	if ctx == nil {
		ctx = context.Background()
	}
	if isTransportContext(ctx) {
		return nil
	}

	t.mu.Lock()
	if t.closed {
		t.mu.Unlock()
		return nil
	}
	now := time.Now()
	if !force && t.remoteCacheLoaded && (t.remoteCacheExpiresAt.IsZero() || !now.After(t.remoteCacheExpiresAt)) {
		t.mu.Unlock()
		return nil
	}
	cfg := t.cfg
	t.mu.Unlock()

	endpoint := ResolveTraceLevelsEndpoint(cfg.traceLevelsURL, cfg.receiverURL, cfg.projectDir, cfg.token)
	if endpoint == nil {
		return nil
	}

	t.syncMu.Lock()
	defer t.syncMu.Unlock()

	t.mu.Lock()
	if t.closed {
		t.mu.Unlock()
		return nil
	}
	now = time.Now()
	if !force && t.remoteCacheLoaded && (t.remoteCacheExpiresAt.IsZero() || !now.After(t.remoteCacheExpiresAt)) {
		t.mu.Unlock()
		return nil
	}
	cfg = t.cfg
	t.mu.Unlock()

	syncTimeout := cfg.timeout
	if syncTimeout <= 0 {
		syncTimeout = 2 * time.Second
	}
	if !force && syncTimeout > 500*time.Millisecond {
		syncTimeout = 500 * time.Millisecond
	}

	transportCtx := withTransportContext(ctx)
	overrides, err := FetchTraceLevels(transportCtx, endpoint, cfg.host, syncTimeout)
	fetchDone := time.Now()

	t.mu.Lock()
	defer t.mu.Unlock()

	ttl := cfg.levelCacheTTL
	var cacheExpiry time.Time
	if ttl > 0 {
		cacheExpiry = fetchDone.Add(ttl)
	}

	if err != nil {
		t.levelSyncErrors.Add(1)
		t.remoteCacheLoaded = true
		t.remoteCacheExpiresAt = cacheExpiry
		return err
	}

	t.levelSyncs.Add(1)
	nextCache := make(map[string]levelCacheEntry, len(overrides))
	for _, ov := range overrides {
		entry := levelCacheEntry{level: ov.Level}
		hasExpiry := false
		var exp time.Time
		if ttl > 0 {
			exp = cacheExpiry
			hasExpiry = true
		}
		if ov.TTLExpiresMS != nil {
			srvExp := time.UnixMilli(*ov.TTLExpiresMS)
			if !srvExp.After(fetchDone) {
				continue
			}
			if !hasExpiry || srvExp.Before(exp) {
				exp = srvExp
				hasExpiry = true
			}
		}
		if hasExpiry {
			entry.expiresAt = exp
		} else {
			entry.noExpiry = true
		}
		nextCache[ov.ElementID] = entry
	}
	t.remoteLevelCache = nextCache
	t.remoteCacheLoaded = true
	t.remoteCacheExpiresAt = cacheExpiry
	return nil
}

// GetTraceLevel returns the effective trace level for elementID.
// Precedence: local SetTraceLevel override > synced se-server override > SPEC_EDITOR_TRACE_LEVELS env > DefaultLevel.
func (t *Tracer) GetTraceLevel(elementID string) TraceLevel {
	now := time.Now()
	t.mu.Lock()
	if entry, ok := t.levelCache[elementID]; ok {
		if entry.noExpiry || !now.After(entry.expiresAt) {
			t.mu.Unlock()
			return entry.level
		}
		delete(t.levelCache, elementID)
	}
	needSync := !t.closed && (!t.remoteCacheLoaded || (!t.remoteCacheExpiresAt.IsZero() && now.After(t.remoteCacheExpiresAt)))
	t.mu.Unlock()

	if needSync {
		_ = t.syncRemoteLevels(context.Background(), false)
		now = time.Now()
	}

	t.mu.Lock()
	defer t.mu.Unlock()
	if entry, ok := t.remoteLevelCache[elementID]; ok {
		if entry.noExpiry || !now.After(entry.expiresAt) {
			return entry.level
		}
		delete(t.remoteLevelCache, elementID)
	}
	if envLvl, ok := parseEnvLevels()[elementID]; ok {
		return envLvl
	}
	return t.cfg.defaultLevel
}

// ClearTraceLevels clears all cached per-element trace levels (local and remote).
func (t *Tracer) ClearTraceLevels() {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.levelCache = make(map[string]levelCacheEntry)
	t.remoteLevelCache = make(map[string]levelCacheEntry)
	t.remoteCacheExpiresAt = time.Time{}
	t.remoteCacheLoaded = false
}

// ImplementsModule registers a Spec-Editor element ID implemented by the calling Go package.
func (t *Tracer) ImplementsModule(elementID string) {
	if elementID == "" {
		return
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	t.registeredModules[elementID] = struct{}{}
}

// RegisteredModules returns a sorted slice of registered module element IDs.
func (t *Tracer) RegisteredModules() []string {
	t.mu.Lock()
	defer t.mu.Unlock()
	out := make([]string, 0, len(t.registeredModules))
	for id := range t.registeredModules {
		out = append(out, id)
	}
	sort.Strings(out)
	return out
}

// Stats returns a snapshot of tracer counters.
func (t *Tracer) Stats() Stats {
	return Stats{
		Enqueued:        t.enqueued.Load(),
		Sent:            t.sent.Load(),
		Dropped:         t.dropped.Load(),
		TransportErrors: t.transportErrors.Load(),
		Suppressed:      t.suppressed.Load(),
		LevelSyncs:      t.levelSyncs.Load(),
		LevelSyncErrors: t.levelSyncErrors.Load(),
	}
}

// BufferedCount returns the number of events currently waiting in the ring buffer.
func (t *Tracer) BufferedCount() int {
	t.mu.Lock()
	defer t.mu.Unlock()
	return len(t.buffer)
}

func (t *Tracer) shouldEmit(elementID string, eventLevel TraceLevel) bool {
	effective := t.GetTraceLevel(elementID)
	if effective == LevelOff {
		return false
	}
	effRank, okEff := levelRank(effective)
	evRank, okEv := levelRank(eventLevel)
	return okEff && okEv && effRank >= evRank
}

// Enqueue adds a pre-built event into the bounded ring buffer when attached and permitted by level.
func (t *Tracer) Enqueue(event RuntimeTraceEvent) bool {
	t.mu.Lock()
	closed := t.closed
	t.mu.Unlock()
	if closed {
		t.suppressed.Add(1)
		return false
	}
	if !t.shouldEmit(event.ElementID, event.Level) {
		t.suppressed.Add(1)
		return false
	}
	if !t.IsAttached() {
		return false
	}

	t.mu.Lock()
	if t.closed {
		t.mu.Unlock()
		t.suppressed.Add(1)
		return false
	}
	if len(t.buffer) >= t.cfg.bufferCapacity {
		t.buffer = t.buffer[1:]
		t.dropped.Add(1)
	}
	t.buffer = append(t.buffer, event)
	shouldNotify := len(t.buffer) >= t.cfg.batchSize
	t.mu.Unlock()

	t.enqueued.Add(1)
	if shouldNotify {
		select {
		case t.flushNotify <- struct{}{}:
		default:
		}
	}
	return true
}

// Emit builds and enqueues a canonical runtime trace event using ctx for span propagation.
func (t *Tracer) Emit(
	ctx context.Context,
	elementID string,
	operation string,
	eventKind EventKind,
	level TraceLevel,
	opts *EmitOptions,
) bool {
	if isTransportContext(ctx) {
		t.suppressed.Add(1)
		return false
	}
	if level == "" || level == LevelOff {
		level = LevelInfo
	}
	parent, hasParent := SpanFromContext(ctx)

	runID := ""
	spanID := ""
	var parentSpanID *string
	if opts != nil {
		runID = opts.RunID
		spanID = opts.SpanID
		parentSpanID = opts.ParentSpanID
	}
	if runID == "" {
		if hasParent {
			runID = parent.RunID
		} else {
			runID = newUUID()
		}
	}
	if spanID == "" {
		spanID = newUUID()
	}
	if parentSpanID == nil && hasParent && (opts == nil || opts.ParentSpanID == nil) {
		pid := parent.SpanID
		parentSpanID = &pid
	}

	var payload map[string]any
	if opts != nil && opts.Payload != nil {
		payload = clonePayload(opts.Payload)
	} else {
		payload = map[string]any{}
	}

	t.mu.Lock()
	host := t.cfg.host
	t.mu.Unlock()

	ev := RuntimeTraceEvent{
		ElementID:    elementID,
		Operation:    operation,
		Event:        eventKind,
		Level:        level,
		TS:           nowISOUTC(),
		RunID:        runID,
		SpanID:       spanID,
		ParentSpanID: parentSpanID,
		Payload:      payload,
		Host:         host,
		Source:       "go-sdk",
	}
	if opts != nil {
		ev.Outcome = opts.Outcome
		if opts.DurationMS != nil {
			rounded := math.Round(math.Max(0, *opts.DurationMS)*1000) / 1000
			ev.DurationMS = &rounded
		}
	}
	return t.Enqueue(ev)
}

// Span represents an active traced operation. Call End(err) (typically via defer) when done.
type Span struct {
	tracer       *Tracer
	noop         bool
	elementID    string
	operation    string
	runID        string
	spanID       string
	parentSpanID *string
	host         string
	basePayload  map[string]any
	startedAt    time.Time
	endOnce      sync.Once
}

// End records the span completion or failure event. Safe to call more than once.
func (s *Span) End(err error) {
	if s == nil || s.noop {
		return
	}
	s.endOnce.Do(func() {
		durationMS := math.Round(math.Max(0, float64(time.Since(s.startedAt).Microseconds())/1000.0)*1000) / 1000
		payload := clonePayload(s.basePayload)
		eventKind := EventOpFinished
		level := LevelInfo
		outcome := OutcomeOK
		if err != nil {
			eventKind = EventOpFailed
			level = LevelError
			outcome = OutcomeError
			payload["error_type"] = fmt.Sprintf("%T", err)
			payload["error"] = err.Error()
		}
		s.tracer.Enqueue(RuntimeTraceEvent{
			ElementID:    s.elementID,
			Operation:    s.operation,
			Event:        eventKind,
			Level:        level,
			TS:           nowISOUTC(),
			RunID:        s.runID,
			SpanID:       s.spanID,
			ParentSpanID: s.parentSpanID,
			Outcome:      outcome,
			DurationMS:   &durationMS,
			Payload:      payload,
			Host:         s.host,
			Source:       "go-sdk",
		})
	})
}

// StartSpan starts a traced span and returns a derived context carrying the span's IDs.
// When the tracer is unattached or the element's trace level is off, returns a zero-overhead no-op span.
func (t *Tracer) StartSpan(
	ctx context.Context,
	elementID string,
	operation string,
	opts ...SpanOption,
) (context.Context, *Span) {
	if ctx == nil {
		ctx = context.Background()
	}
	t.mu.Lock()
	closed := t.closed
	host := t.cfg.host
	t.mu.Unlock()

	if closed || isTransportContext(ctx) || !t.IsAttached() {
		return ctx, &Span{noop: true}
	}

	level := t.GetTraceLevel(elementID)
	if level == LevelOff {
		t.suppressed.Add(1)
		return ctx, &Span{noop: true}
	}

	var spanOpts SpanOptions
	for _, opt := range opts {
		if opt != nil {
			opt(&spanOpts)
		}
	}

	parent, hasParent := SpanFromContext(ctx)
	runID := newUUID()
	var parentSpanID *string
	if hasParent {
		runID = parent.RunID
		pid := parent.SpanID
		parentSpanID = &pid
	}
	spanID := newUUID()
	basePayload := clonePayload(spanOpts.Payload)

	if !spanOpts.Silent && level == LevelDebug {
		t.Enqueue(RuntimeTraceEvent{
			ElementID:    elementID,
			Operation:    operation,
			Event:        EventOpStarted,
			Level:        LevelDebug,
			TS:           nowISOUTC(),
			RunID:        runID,
			SpanID:       spanID,
			ParentSpanID: parentSpanID,
			Payload:      clonePayload(basePayload),
			Host:         host,
			Source:       "go-sdk",
		})
	}

	span := &Span{
		tracer:       t,
		elementID:    elementID,
		operation:    operation,
		runID:        runID,
		spanID:       spanID,
		parentSpanID: parentSpanID,
		host:         host,
		basePayload:  basePayload,
		startedAt:    time.Now(),
	}
	childCtx := ContextWithSpan(ctx, SpanContext{RunID: runID, SpanID: spanID})
	return childCtx, span
}

// Trace executes fn inside a span for elementID and operation.
func (t *Tracer) Trace(
	ctx context.Context,
	elementID string,
	operation string,
	fn func(context.Context) error,
	opts ...SpanOption,
) error {
	spanCtx, span := t.StartSpan(ctx, elementID, operation, opts...)
	err := fn(spanCtx)
	span.End(err)
	return err
}

// TraceFunc executes a generic function returning (T, error) inside a span.
// If tracer is nil, the package default tracer is used.
func TraceFunc[T any](
	ctx context.Context,
	tracer *Tracer,
	elementID string,
	operation string,
	fn func(context.Context) (T, error),
	opts ...SpanOption,
) (T, error) {
	if tracer == nil {
		tracer = defaultTracer
	}
	spanCtx, span := tracer.StartSpan(ctx, elementID, operation, opts...)
	res, err := fn(spanCtx)
	span.End(err)
	return res, err
}

// Flush delivers all currently buffered events in batches. Transport errors are counted and never panic.
func (t *Tracer) Flush(ctx context.Context) error {
	if ctx == nil {
		ctx = context.Background()
	}
	t.flushMu.Lock()
	defer t.flushMu.Unlock()

	transportCtx := withTransportContext(ctx)
	for {
		t.mu.Lock()
		if len(t.buffer) == 0 {
			t.mu.Unlock()
			return nil
		}
		cfg := t.cfg
		t.mu.Unlock()

		endpoint := ResolveEndpoint(cfg.receiverURL, cfg.projectDir, cfg.token)
		if endpoint == nil {
			t.mu.Lock()
			t.buffer = nil
			t.mu.Unlock()
			return nil
		}

		t.mu.Lock()
		n := len(t.buffer)
		if n == 0 {
			t.mu.Unlock()
			return nil
		}
		if n > cfg.batchSize {
			n = cfg.batchSize
		}
		batch := make([]RuntimeTraceEvent, n)
		copy(batch, t.buffer[:n])
		t.buffer = t.buffer[n:]
		t.mu.Unlock()

		err := SendBatch(transportCtx, endpoint, batch, SendBatchOptions{
			Timeout:    cfg.timeout,
			HTTPFormat: cfg.httpFormat,
		})
		if err != nil {
			t.transportErrors.Add(1)
			return err
		}
		t.sent.Add(int64(len(batch)))
	}
}

// Shutdown stops the background flusher, drains buffered events, and marks the tracer closed.
func (t *Tracer) Shutdown(ctx context.Context) error {
	t.stopWorker()
	err := t.Flush(ctx)
	t.mu.Lock()
	t.closed = true
	t.mu.Unlock()
	return err
}

var defaultTracer = NewTracer(Config{FlushInterval: -1})

// GetDefaultTracer returns the package-level default Tracer.
func GetDefaultTracer() *Tracer {
	return defaultTracer
}

// Configure reconfigures the package-level default Tracer.
func Configure(cfg Config) {
	defaultTracer.Configure(cfg)
}

// StartSpan starts a span using the package-level default Tracer.
func StartSpan(ctx context.Context, elementID, operation string, opts ...SpanOption) (context.Context, *Span) {
	return defaultTracer.StartSpan(ctx, elementID, operation, opts...)
}

// Trace runs fn in a span using the package-level default Tracer.
func Trace(ctx context.Context, elementID, operation string, fn func(context.Context) error, opts ...SpanOption) error {
	return defaultTracer.Trace(ctx, elementID, operation, fn, opts...)
}

// ImplementsModule registers elementID on the package-level default Tracer.
func ImplementsModule(elementID string) {
	defaultTracer.ImplementsModule(elementID)
}

// Emit emits an event on the package-level default Tracer.
func Emit(ctx context.Context, elementID, operation string, eventKind EventKind, level TraceLevel, opts *EmitOptions) bool {
	return defaultTracer.Emit(ctx, elementID, operation, eventKind, level, opts)
}

// SetTraceLevel overrides elementID's trace level on the package-level default Tracer.
func SetTraceLevel(elementID string, level TraceLevel, ttl time.Duration) {
	defaultTracer.SetTraceLevel(elementID, level, ttl)
}

// GetTraceLevel returns elementID's effective trace level from the package-level default Tracer.
func GetTraceLevel(elementID string) TraceLevel {
	return defaultTracer.GetTraceLevel(elementID)
}

// SyncTraceLevels refreshes per-element trace level overrides on the package-level default Tracer.
func SyncTraceLevels(ctx context.Context) error {
	return defaultTracer.SyncTraceLevels(ctx)
}

// Flush flushes the package-level default Tracer.
func Flush(ctx context.Context) error {
	return defaultTracer.Flush(ctx)
}

// Shutdown shuts down the package-level default Tracer.
func Shutdown(ctx context.Context) error {
	return defaultTracer.Shutdown(ctx)
}
