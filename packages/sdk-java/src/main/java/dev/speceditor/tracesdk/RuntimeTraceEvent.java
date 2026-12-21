// @implements COM-3159
package dev.speceditor.tracesdk;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Canonical runtime trace event accepted by se-server and tracestorage op_events.
 */
public final class RuntimeTraceEvent {
    private final String elementId;
    private final String operation;
    private final EventKind event;
    private final TraceLevel level;
    private final String ts;
    private final String runId;
    private final String spanId;
    private final String parentSpanId;
    private final Outcome outcome;
    private final Double durationMs;
    private final Map<String, Object> payload;
    private final String host;
    private final String source;

    public RuntimeTraceEvent(
            String elementId,
            String operation,
            EventKind event,
            TraceLevel level,
            String ts,
            String runId,
            String spanId,
            String parentSpanId,
            Outcome outcome,
            Double durationMs,
            Map<String, Object> payload,
            String host,
            String source) {
        this.elementId = elementId;
        this.operation = operation;
        this.event = event;
        this.level = level;
        this.ts = ts;
        this.runId = runId;
        this.spanId = spanId;
        this.parentSpanId = parentSpanId;
        this.outcome = outcome;
        this.durationMs = durationMs;
        this.payload = payload == null
                ? Collections.emptyMap()
                : Collections.unmodifiableMap(new LinkedHashMap<>(payload));
        this.host = host;
        this.source = source;
    }

    public String elementId() {
        return elementId;
    }

    public String operation() {
        return operation;
    }

    public EventKind event() {
        return event;
    }

    public TraceLevel level() {
        return level;
    }

    public String ts() {
        return ts;
    }

    public String runId() {
        return runId;
    }

    public String spanId() {
        return spanId;
    }

    public String parentSpanId() {
        return parentSpanId;
    }

    public Outcome outcome() {
        return outcome;
    }

    public Double durationMs() {
        return durationMs;
    }

    public Map<String, Object> payload() {
        return payload;
    }

    public String host() {
        return host;
    }

    public String source() {
        return source;
    }

    public Map<String, Object> toWireMap() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("element_id", elementId);
        m.put("operation", operation);
        m.put("event", event.wireName());
        m.put("level", level.wireName());
        m.put("ts", ts);
        m.put("run_id", runId);
        m.put("span_id", spanId);
        m.put("parent_span_id", parentSpanId);
        if (outcome != null) {
            m.put("outcome", outcome.wireName());
        }
        if (durationMs != null) {
            m.put("duration_ms", durationMs);
        }
        m.put("payload", payload);
        m.put("host", host);
        if (source != null && !source.isEmpty()) {
            m.put("source", source);
        }
        return m;
    }
}
