// @implements COM-3163
// @implements COM-3194
// Canonical types for the Golang Spec-Editor runtime tracing SDK.
package tracesdk

import (
	"strings"
	"time"
)

// TraceLevel controls per-element runtime tracing verbosity.
type TraceLevel string

const (
	LevelOff   TraceLevel = "off"
	LevelError TraceLevel = "error"
	LevelWarn  TraceLevel = "warn"
	LevelInfo  TraceLevel = "info"
	LevelDebug TraceLevel = "debug"
)

func levelRank(level TraceLevel) (int, bool) {
	switch level {
	case LevelOff:
		return 0, true
	case LevelError:
		return 1, true
	case LevelWarn:
		return 2, true
	case LevelInfo:
		return 3, true
	case LevelDebug:
		return 4, true
	default:
		return 0, false
	}
}

func normalizeTraceLevel(raw string) (TraceLevel, bool) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "off":
		return LevelOff, true
	case "error":
		return LevelError, true
	case "warn", "warning":
		return LevelWarn, true
	case "info":
		return LevelInfo, true
	case "debug", "trace":
		return LevelDebug, true
	default:
		return "", false
	}
}

// EventKind identifies the lifecycle stage of a runtime trace event.
type EventKind string

const (
	EventOpStarted  EventKind = "op/started"
	EventOpFinished EventKind = "op/finished"
	EventOpFailed   EventKind = "op/failed"
	EventLog        EventKind = "log"
)

// Outcome classifies how a traced operation completed.
type Outcome string

const (
	OutcomeOK      Outcome = "ok"
	OutcomeError   Outcome = "error"
	OutcomeEmpty   Outcome = "empty"
	OutcomeRefused Outcome = "refused"
)

// HTTPFormat selects the wire encoding for HTTP trace ingest.
type HTTPFormat string

const (
	HTTPFormatJSON   HTTPFormat = "json"
	HTTPFormatNDJSON HTTPFormat = "ndjson"
)

// RuntimeTraceEvent is the canonical event record accepted by se-server and tracestorage.
type RuntimeTraceEvent struct {
	ElementID    string         `json:"element_id"`
	Operation    string         `json:"operation"`
	Event        EventKind      `json:"event"`
	Level        TraceLevel     `json:"level"`
	TS           string         `json:"ts"`
	RunID        string         `json:"run_id"`
	SpanID       string         `json:"span_id"`
	ParentSpanID *string        `json:"parent_span_id"`
	Outcome      Outcome        `json:"outcome,omitempty"`
	DurationMS   *float64       `json:"duration_ms,omitempty"`
	Payload      map[string]any `json:"payload"`
	Host         string         `json:"host"`
	Source       string         `json:"source,omitempty"`
}

// ReceiverDescriptor models <project>/runtime/tracestorage/receiver.json.
type ReceiverDescriptor struct {
	Version        int    `json:"version"`
	Project        string `json:"project"`
	PID            int    `json:"pid,omitempty"`
	State          string `json:"state"`
	Mode           string `json:"mode,omitempty"`
	Address        string `json:"address,omitempty"`
	Token          string `json:"token,omitempty"`
	IngestURL      string `json:"ingest_url,omitempty"`
	LevelsURL      string `json:"levels_url,omitempty"`
	TraceLevelsURL string `json:"trace_levels_url,omitempty"`
	Generation     string `json:"generation,omitempty"`
}

// RemoteTraceLevel represents a single per-element trace level override returned by se-server.
type RemoteTraceLevel struct {
	ElementID    string
	Host         string
	Level        TraceLevel
	Flag         bool
	TTLExpiresMS *int64
}

// Config configures a Tracer instance. Zero values use safe defaults.
type Config struct {
	// Explicit HTTP trace ingest URL (overrides SPEC_EDITOR_RECEIVER_URL).
	ReceiverURL string
	// Explicit HTTP trace level override sync URL (overrides SPEC_EDITOR_TRACE_LEVELS_URL).
	TraceLevelsURL string
	// Optional bearer token for HTTP ingest (overrides SPEC_EDITOR_TOKEN / SPEC_EDITOR_RECEIVER_TOKEN).
	Token string
	// Project root containing runtime/tracestorage/receiver.json (overrides SPEC_EDITOR_PROJECT).
	ProjectDir string
	// Host identifier attached to emitted events. Defaults to os.Hostname().
	Host string
	// Maximum events held in the bounded ring buffer before dropping oldest. Default: 1024.
	BufferCapacity int
	// Maximum events sent per batch (tracestorage cap is 256). Default: 64.
	BatchSize int
	// Periodic flush interval. Zero uses default (250ms); negative disables background timer.
	FlushInterval time.Duration
	// Per-request network timeout. Default: 2s.
	Timeout time.Duration
	// Default trace level for elements without an explicit override. Default: LevelInfo.
	DefaultLevel TraceLevel
	// Cache TTL for per-element trace level overrides. Default: 5s.
	LevelCacheTTL time.Duration
	// Wire format for HTTP ingest: HTTPFormatJSON (default) or HTTPFormatNDJSON.
	HTTPFormat HTTPFormat
}

// SpanContext carries active run and span identifiers via context.Context.
type SpanContext struct {
	RunID  string
	SpanID string
}

// SpanOptions customizes a single span or event.
type SpanOptions struct {
	Silent  bool
	Payload map[string]any
}

// SpanOption mutates SpanOptions.
type SpanOption func(*SpanOptions)

// WithSilent suppresses op/started even at debug level.
func WithSilent() SpanOption {
	return func(o *SpanOptions) {
		o.Silent = true
	}
}

// WithPayload attaches static metadata merged into event.payload.
func WithPayload(payload map[string]any) SpanOption {
	return func(o *SpanOptions) {
		if len(payload) == 0 {
			return
		}
		if o.Payload == nil {
			o.Payload = make(map[string]any, len(payload))
		}
		for k, v := range payload {
			o.Payload[k] = v
		}
	}
}

// EmitOptions customizes direct Emit calls.
type EmitOptions struct {
	Outcome      Outcome
	DurationMS   *float64
	Payload      map[string]any
	RunID        string
	SpanID       string
	ParentSpanID *string
}

// Stats reports tracer counters for observability and testing.
type Stats struct {
	Enqueued        int64
	Sent            int64
	Dropped         int64
	TransportErrors int64
	Suppressed      int64
	LevelSyncs      int64
	LevelSyncErrors int64
}
