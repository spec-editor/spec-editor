// @implements COM-3159
package dev.speceditor.tracesdk;

import java.time.Instant;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Deque;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Thin Java runtime tracing SDK for Spec-Editor.
 *
 * Provides ThreadLocal span context propagation, bounded ring-buffer batching,
 * async non-blocking delivery, graceful shutdown flush, zero-overhead no-op fallback
 * when unattached, per-element trace-level caching, and a recursive self-instrumentation guard.
 */
public final class Tracer implements AutoCloseable {
    public static final String SDK_SOURCE = "sdk-java";

    private static final ThreadLocal<Deque<SpanContext>> SPAN_STACK =
            ThreadLocal.withInitial(ArrayDeque::new);
    private static final ThreadLocal<Boolean> IN_SDK =
            ThreadLocal.withInitial(() -> Boolean.FALSE);

    public static boolean isInSdk() {
        return Boolean.TRUE.equals(IN_SDK.get());
    }

    static AutoCloseable enterSdkScope() {
        boolean prev = isInSdk();
        IN_SDK.set(Boolean.TRUE);
        return () -> restoreInSdk(prev);
    }

    private static void restoreInSdk(boolean prev) {
        if (prev) {
            IN_SDK.set(Boolean.TRUE);
        } else {
            IN_SDK.remove();
        }
    }

    public static final class SpanContext {
        private final String runId;
        private final String spanId;

        public SpanContext(String runId, String spanId) {
            this.runId = runId;
            this.spanId = spanId;
        }

        public String runId() {
            return runId;
        }

        public String spanId() {
            return spanId;
        }
    }

    public static final class Stats {
        private final long enqueued;
        private final long sent;
        private final long dropped;
        private final long transportErrors;
        private final long suppressed;

        public Stats(long enqueued, long sent, long dropped, long transportErrors, long suppressed) {
            this.enqueued = enqueued;
            this.sent = sent;
            this.dropped = dropped;
            this.transportErrors = transportErrors;
            this.suppressed = suppressed;
        }

        public long enqueued() {
            return enqueued;
        }

        public long sent() {
            return sent;
        }

        public long dropped() {
            return dropped;
        }

        public long transportErrors() {
            return transportErrors;
        }

        public long suppressed() {
            return suppressed;
        }
    }

    public static final class EmitOptions {
        private Outcome outcome;
        private Double durationMs;
        private Map<String, Object> payload;
        private String runId;
        private String spanId;
        private String parentSpanId;

        public EmitOptions outcome(Outcome outcome) {
            this.outcome = outcome;
            return this;
        }

        public EmitOptions durationMs(Double durationMs) {
            this.durationMs = durationMs;
            return this;
        }

        public EmitOptions payload(Map<String, Object> payload) {
            this.payload = payload;
            return this;
        }

        public EmitOptions runId(String runId) {
            this.runId = runId;
            return this;
        }

        public EmitOptions spanId(String spanId) {
            this.spanId = spanId;
            return this;
        }

        public EmitOptions parentSpanId(String parentSpanId) {
            this.parentSpanId = parentSpanId;
            return this;
        }
    }

    public static final class Span implements AutoCloseable {
        private static final Span NOOP = new Span();

        private final Tracer tracer;
        private final boolean noop;
        private final String elementId;
        private final String operation;
        private final String runId;
        private final String spanId;
        private final String parentSpanId;
        private final String host;
        private final Map<String, Object> basePayload;
        private final long startedNanos;
        private final AtomicBoolean ended = new AtomicBoolean(false);
        private final boolean pushedToStack;

        private Span() {
            this.tracer = null;
            this.noop = true;
            this.elementId = null;
            this.operation = null;
            this.runId = null;
            this.spanId = null;
            this.parentSpanId = null;
            this.host = null;
            this.basePayload = Collections.emptyMap();
            this.startedNanos = 0L;
            this.pushedToStack = false;
        }

        private Span(
                Tracer tracer,
                String elementId,
                String operation,
                String runId,
                String spanId,
                String parentSpanId,
                String host,
                Map<String, Object> basePayload,
                boolean pushedToStack) {
            this.tracer = tracer;
            this.noop = false;
            this.elementId = elementId;
            this.operation = operation;
            this.runId = runId;
            this.spanId = spanId;
            this.parentSpanId = parentSpanId;
            this.host = host;
            this.basePayload = basePayload == null
                    ? Collections.emptyMap()
                    : new LinkedHashMap<>(basePayload);
            this.startedNanos = System.nanoTime();
            this.pushedToStack = pushedToStack;
        }

        public boolean isNoop() {
            return noop;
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

        public void end() {
            end(null);
        }

        public void end(Throwable error) {
            if (noop || !ended.compareAndSet(false, true)) {
                return;
            }
            if (pushedToStack) {
                Deque<SpanContext> stack = SPAN_STACK.get();
                stack.removeIf(ctx -> spanId.equals(ctx.spanId()));
                if (stack.isEmpty()) {
                    SPAN_STACK.remove();
                }
            }
            double rawMs = Math.max(0.0, (System.nanoTime() - startedNanos) / 1_000_000.0);
            double durationMs = Math.round(rawMs * 1000.0) / 1000.0;
            Map<String, Object> payload = new LinkedHashMap<>(basePayload);
            EventKind kind = EventKind.OP_FINISHED;
            TraceLevel level = TraceLevel.INFO;
            Outcome outcome = Outcome.OK;
            if (error != null) {
                kind = EventKind.OP_FAILED;
                level = TraceLevel.ERROR;
                outcome = Outcome.ERROR;
                payload.put("error_type", error.getClass().getName());
                payload.put("error", error.getMessage() != null ? error.getMessage() : error.toString());
            }
            tracer.enqueue(new RuntimeTraceEvent(
                    elementId,
                    operation,
                    kind,
                    level,
                    Instant.now().toString(),
                    runId,
                    spanId,
                    parentSpanId,
                    outcome,
                    durationMs,
                    payload,
                    host,
                    SDK_SOURCE));
        }

        @Override
        public void close() {
            end(null);
        }
    }

    private static final class LevelCacheEntry {
        final TraceLevel level;
        final long expiresAtMs;
        final boolean noExpiry;

        LevelCacheEntry(TraceLevel level, long expiresAtMs, boolean noExpiry) {
            this.level = level;
            this.expiresAtMs = expiresAtMs;
            this.noExpiry = noExpiry;
        }
    }

    private final Object bufferLock = new Object();
    private final Object flushLock = new Object();
    private final ArrayDeque<RuntimeTraceEvent> buffer = new ArrayDeque<>();
    private final Map<String, LevelCacheEntry> levelCache = new ConcurrentHashMap<>();
    private final Set<String> registeredModules = ConcurrentHashMap.newKeySet();

    private final AtomicLong enqueued = new AtomicLong();
    private final AtomicLong sent = new AtomicLong();
    private final AtomicLong dropped = new AtomicLong();
    private final AtomicLong transportErrors = new AtomicLong();
    private final AtomicLong suppressed = new AtomicLong();

    private final TracerConfig config;
    private final ExecutorService flushExecutor;
    private final ScheduledExecutorService scheduler;
    private final Thread shutdownHook;
    private volatile boolean closed = false;

    public Tracer() {
        this(TracerConfig.defaults());
    }

    public Tracer(TracerConfig config) {
        this.config = config != null ? config : TracerConfig.defaults();
        loadEnvLevels();

        this.flushExecutor = Executors.newSingleThreadExecutor(r -> {
            Thread t = new Thread(r, "spec-editor-trace-flush");
            t.setDaemon(true);
            return t;
        });

        if (this.config.flushIntervalMs() > 0) {
            this.scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "spec-editor-trace-timer");
                t.setDaemon(true);
                return t;
            });
            this.scheduler.scheduleAtFixedRate(
                    this::triggerAsyncFlush,
                    this.config.flushIntervalMs(),
                    this.config.flushIntervalMs(),
                    TimeUnit.MILLISECONDS);
        } else {
            this.scheduler = null;
        }

        if (!this.config.disableShutdownHook()) {
            this.shutdownHook = new Thread(this::shutdown, "spec-editor-trace-shutdown");
            try {
                Runtime.getRuntime().addShutdownHook(this.shutdownHook);
            } catch (IllegalStateException ignored) {
                // JVM is already shutting down.
            }
        } else {
            this.shutdownHook = null;
        }
    }

    private void loadEnvLevels() {
        String raw = config.envProvider().apply("SPEC_EDITOR_TRACE_LEVELS");
        if (raw == null || raw.trim().isEmpty()) {
            return;
        }
        long ttl = config.levelCacheTtlMs();
        long expiresAt = ttl > 0 ? System.currentTimeMillis() + ttl : 0L;
        boolean noExpiry = ttl <= 0;
        for (String part : raw.split(",")) {
            String trimmed = part.trim();
            int eq = trimmed.indexOf('=');
            if (eq <= 0) {
                continue;
            }
            String id = trimmed.substring(0, eq).trim();
            TraceLevel level = TraceLevel.parse(trimmed.substring(eq + 1));
            if (!id.isEmpty() && level != null) {
                levelCache.put(id, new LevelCacheEntry(level, expiresAt, noExpiry));
            }
        }
    }

    public boolean isAttached() {
        return resolveEndpoint() != null;
    }

    public Transport.ResolvedEndpoint resolveEndpoint() {
        boolean prev = isInSdk();
        IN_SDK.set(Boolean.TRUE);
        try {
            return Transport.resolveEndpoint(
                    config.receiverUrl(),
                    config.projectDir(),
                    config.token(),
                    config.envProvider());
        } finally {
            restoreInSdk(prev);
        }
    }

    public void clearTraceLevels() {
        levelCache.clear();
    }

    public void setTraceLevel(String elementId, TraceLevel level, long ttlMs) {
        if (elementId == null || elementId.isEmpty() || level == null) {
            return;
        }
        boolean noExpiry = ttlMs <= 0;
        long expiresAt = noExpiry ? 0L : System.currentTimeMillis() + ttlMs;
        levelCache.put(elementId, new LevelCacheEntry(level, expiresAt, noExpiry));
    }

    public TraceLevel getTraceLevel(String elementId) {
        if (elementId != null) {
            LevelCacheEntry entry = levelCache.get(elementId);
            if (entry != null) {
                if (entry.noExpiry || entry.expiresAtMs > System.currentTimeMillis()) {
                    return entry.level;
                }
                levelCache.remove(elementId, entry);
            }
        }
        return config.defaultLevel();
    }

    public void implementsModule(String elementId) {
        if (elementId != null && !elementId.trim().isEmpty()) {
            registeredModules.add(elementId.trim());
        }
    }

    public List<String> registeredModules() {
        return new ArrayList<>(new TreeSet<>(registeredModules));
    }

    public Stats stats() {
        return new Stats(
                enqueued.get(),
                sent.get(),
                dropped.get(),
                transportErrors.get(),
                suppressed.get());
    }

    public int bufferedCount() {
        synchronized (bufferLock) {
            return buffer.size();
        }
    }

    public static SpanContext currentSpan() {
        Deque<SpanContext> stack = SPAN_STACK.get();
        return stack.isEmpty() ? null : stack.peek();
    }

    private boolean shouldEmit(String elementId, TraceLevel eventLevel) {
        TraceLevel effective = getTraceLevel(elementId);
        if (effective == TraceLevel.OFF || eventLevel == null || eventLevel == TraceLevel.OFF) {
            return false;
        }
        return effective.rank() >= eventLevel.rank();
    }

    public boolean enqueue(RuntimeTraceEvent event) {
        if (event == null) {
            return false;
        }
        if (isInSdk()) {
            suppressed.incrementAndGet();
            return false;
        }
        IN_SDK.set(Boolean.TRUE);
        try {
            if (closed) {
                suppressed.incrementAndGet();
                return false;
            }
            if (!shouldEmit(event.elementId(), event.level())) {
                suppressed.incrementAndGet();
                return false;
            }
            if (!isAttached()) {
                return false;
            }

            boolean shouldNotify;
            synchronized (bufferLock) {
                if (closed) {
                    suppressed.incrementAndGet();
                    return false;
                }
                if (buffer.size() >= config.bufferCapacity()) {
                    buffer.pollFirst();
                    dropped.incrementAndGet();
                }
                buffer.addLast(event);
                shouldNotify = buffer.size() >= config.batchSize();
            }
            enqueued.incrementAndGet();
            if (shouldNotify) {
                triggerAsyncFlush();
            }
            return true;
        } finally {
            IN_SDK.remove();
        }
    }

    public boolean emit(
            String elementId,
            String operation,
            EventKind eventKind,
            TraceLevel level,
            EmitOptions opts) {
        if (Boolean.TRUE.equals(IN_SDK.get())) {
            suppressed.incrementAndGet();
            return false;
        }
        TraceLevel effectiveLevel = (level == null || level == TraceLevel.OFF) ? TraceLevel.INFO : level;
        SpanContext parent = currentSpan();

        String runId = opts != null ? opts.runId : null;
        String spanId = opts != null ? opts.spanId : null;
        String parentSpanId = opts != null ? opts.parentSpanId : null;

        if (runId == null || runId.isEmpty()) {
            runId = parent != null ? parent.runId() : UUID.randomUUID().toString();
        }
        if (spanId == null || spanId.isEmpty()) {
            spanId = UUID.randomUUID().toString();
        }
        if (parentSpanId == null && parent != null) {
            parentSpanId = parent.spanId();
        }

        Map<String, Object> payload = (opts != null && opts.payload != null)
                ? new LinkedHashMap<>(opts.payload)
                : Collections.emptyMap();
        Double durationMs = null;
        if (opts != null && opts.durationMs != null) {
            durationMs = Math.round(Math.max(0.0, opts.durationMs) * 1000.0) / 1000.0;
        }

        RuntimeTraceEvent ev = new RuntimeTraceEvent(
                elementId,
                operation,
                eventKind != null ? eventKind : EventKind.LOG,
                effectiveLevel,
                Instant.now().toString(),
                runId,
                spanId,
                parentSpanId,
                opts != null ? opts.outcome : null,
                durationMs,
                payload,
                config.host(),
                SDK_SOURCE);
        return enqueue(ev);
    }

    public Span startSpan(String elementId, String operation) {
        return startSpan(elementId, operation, null, false);
    }

    public Span startSpan(String elementId, String operation, Map<String, Object> payload, boolean silent) {
        if (Boolean.TRUE.equals(IN_SDK.get())) {
            suppressed.incrementAndGet();
            return Span.NOOP;
        }
        if (closed) {
            suppressed.incrementAndGet();
            return Span.NOOP;
        }
        TraceLevel effective = getTraceLevel(elementId);
        if (effective == TraceLevel.OFF) {
            suppressed.incrementAndGet();
            return Span.NOOP;
        }
        if (!isAttached()) {
            return Span.NOOP;
        }

        SpanContext parent = currentSpan();
        String runId = parent != null ? parent.runId() : UUID.randomUUID().toString();
        String spanId = UUID.randomUUID().toString();
        String parentSpanId = parent != null ? parent.spanId() : null;

        SPAN_STACK.get().push(new SpanContext(runId, spanId));

        if (!silent && effective.rank() >= TraceLevel.DEBUG.rank()) {
            enqueue(new RuntimeTraceEvent(
                    elementId,
                    operation,
                    EventKind.OP_STARTED,
                    TraceLevel.DEBUG,
                    Instant.now().toString(),
                    runId,
                    spanId,
                    parentSpanId,
                    null,
                    null,
                    payload != null ? new LinkedHashMap<>(payload) : Collections.emptyMap(),
                    config.host(),
                    SDK_SOURCE));
        }

        return new Span(
                this,
                elementId,
                operation,
                runId,
                spanId,
                parentSpanId,
                config.host(),
                payload,
                true);
    }

    public <T> T trace(String elementId, String operation, Callable<T> fn) throws Exception {
        return trace(elementId, operation, null, false, fn);
    }

    public <T> T trace(
            String elementId,
            String operation,
            Map<String, Object> payload,
            boolean silent,
            Callable<T> fn) throws Exception {
        Span span = startSpan(elementId, operation, payload, silent);
        Throwable caught = null;
        try {
            return fn.call();
        } catch (Throwable t) {
            caught = t;
            throw t;
        } finally {
            span.end(caught);
        }
    }

    public void traceVoid(String elementId, String operation, Runnable fn) {
        traceVoid(elementId, operation, null, false, fn);
    }

    public void traceVoid(
            String elementId,
            String operation,
            Map<String, Object> payload,
            boolean silent,
            Runnable fn) {
        Span span = startSpan(elementId, operation, payload, silent);
        Throwable caught = null;
        try {
            fn.run();
        } catch (Throwable t) {
            caught = t;
            throw t;
        } finally {
            span.end(caught);
        }
    }

    public <T> T implementsElement(String elementId, String operation, Callable<T> fn) throws Exception {
        return trace(elementId, operation, fn);
    }

    public void implementsElement(String elementId, String operation, Runnable fn) {
        traceVoid(elementId, operation, fn);
    }

    private void triggerAsyncFlush() {
        if (closed) {
            return;
        }
        try {
            flushExecutor.execute(this::flush);
        } catch (Exception ignored) {
            // Executor already shut down.
        }
    }

    public void flush() {
        synchronized (flushLock) {
            Transport.ResolvedEndpoint endpoint = resolveEndpoint();
            if (endpoint == null) {
                return;
            }
            boolean prevInSdk = isInSdk();
            IN_SDK.set(Boolean.TRUE);
            try {
                while (true) {
                    List<RuntimeTraceEvent> batch;
                    synchronized (bufferLock) {
                        if (buffer.isEmpty()) {
                            return;
                        }
                        int count = Math.min(config.batchSize(), buffer.size());
                        batch = new ArrayList<>(count);
                        for (int i = 0; i < count; i++) {
                            batch.add(buffer.pollFirst());
                        }
                    }
                    try {
                        Transport.sendBatch(
                                endpoint,
                                batch,
                                UUID.randomUUID().toString(),
                                config.timeoutMs(),
                                config.httpFormat());
                        sent.addAndGet(batch.size());
                    } catch (Exception ignored) {
                        transportErrors.incrementAndGet();
                    }
                }
            } finally {
                restoreInSdk(prevInSdk);
            }
        }
    }

    public void shutdown() {
        closed = true;
        if (scheduler != null) {
            scheduler.shutdownNow();
        }
        if (shutdownHook != null) {
            try {
                Runtime.getRuntime().removeShutdownHook(shutdownHook);
            } catch (IllegalStateException ignored) {
                // Already in shutdown sequence.
            }
        }
        flush();
        flushExecutor.shutdown();
        try {
            flushExecutor.awaitTermination(Math.max(500, config.timeoutMs()), TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    @Override
    public void close() {
        shutdown();
    }
}
