// @implements COM-3159
// Core C# runtime tracer: AsyncLocal span propagation, bounded ring buffer,
// per-element trace-level caching, recursive self-instrumentation guard, and zero-overhead no-op fallback.

using System.Diagnostics;

namespace SpecEditor.TraceSdk;

/// <summary>
/// Active traced span. Dispose (or call <see cref="End"/>) to emit the completion event.
/// </summary>
public sealed class Span : IDisposable
{
    internal static readonly Span Noop = new();

    private readonly Tracer? _tracer;
    private readonly bool _noop;
    private readonly string _elementId;
    private readonly string _operation;
    private readonly string _runId;
    private readonly string _spanId;
    private readonly string? _parentSpanId;
    private readonly string _host;
    private readonly Dictionary<string, object?> _basePayload;
    private readonly Stopwatch? _stopwatch;
    private readonly SpanContext? _previousContext;
    private readonly bool _restoreContext;
    private int _ended;
    private Exception? _error;

    private Span()
    {
        _noop = true;
        _elementId = string.Empty;
        _operation = string.Empty;
        _runId = string.Empty;
        _spanId = string.Empty;
        _host = string.Empty;
        _basePayload = new Dictionary<string, object?>();
    }

    internal Span(
        Tracer tracer,
        string elementId,
        string operation,
        string runId,
        string spanId,
        string? parentSpanId,
        string host,
        Dictionary<string, object?> basePayload,
        SpanContext? previousContext)
    {
        _tracer = tracer;
        _noop = false;
        _elementId = elementId;
        _operation = operation;
        _runId = runId;
        _spanId = spanId;
        _parentSpanId = parentSpanId;
        _host = host;
        _basePayload = basePayload;
        _stopwatch = Stopwatch.StartNew();
        _previousContext = previousContext;
        _restoreContext = true;
    }

    public bool IsNoop => _noop;
    public string RunId => _runId;
    public string SpanId => _spanId;

    /// <summary>
    /// Records the span completion or failure event. Safe to invoke multiple times.
    /// </summary>
    public void End(Exception? error = null)
    {
        if (_noop || Interlocked.Exchange(ref _ended, 1) != 0)
        {
            return;
        }
        try
        {
            var durationMs = Math.Round(Math.Max(0.0, _stopwatch?.Elapsed.TotalMilliseconds ?? 0.0), 3);
            var payload = new Dictionary<string, object?>(_basePayload);
            var eventKind = EventKinds.OpFinished;
            var level = TraceLevels.Info;
            var outcome = Outcomes.Ok;

            if (error is not null)
            {
                eventKind = EventKinds.OpFailed;
                level = TraceLevels.Error;
                outcome = Outcomes.Error;
                payload["error_type"] = error.GetType().FullName ?? error.GetType().Name;
                payload["error"] = error.Message;
            }

            _tracer!.Enqueue(new RuntimeTraceEvent
            {
                ElementId = _elementId,
                Operation = _operation,
                Event = eventKind,
                Level = level,
                Ts = Tracer.NowIsoUtc(),
                RunId = _runId,
                SpanId = _spanId,
                ParentSpanId = _parentSpanId,
                Outcome = outcome,
                DurationMs = durationMs,
                Payload = payload,
                Host = _host,
                Source = "sdk-csharp",
            });
        }
        finally
        {
            if (_restoreContext)
            {
                Tracer.RestoreSpanContext(_previousContext);
            }
        }
    }

    /// <summary>
    /// Attaches an exception to emit when the span is disposed.
    /// </summary>
    public void SetError(Exception error) => _error = error;

    public void Dispose() => End(_error);
}

/// <summary>
/// Batches and delivers canonical runtime trace events to se-server or tracestorage.
/// </summary>
public sealed class Tracer : IAsyncDisposable, IDisposable
{
    private sealed record LevelCacheEntry(string Level, DateTimeOffset? ExpiresAt);

    private static readonly AsyncLocal<SpanContext?> CurrentSpanLocal = new();
    private static readonly AsyncLocal<bool> InTransportLocal = new();

    private readonly object _lock = new();
    private readonly SemaphoreSlim _flushLock = new(1, 1);
    private readonly Queue<RuntimeTraceEvent> _buffer = new();
    private readonly Dictionary<string, LevelCacheEntry> _levelCache = new(StringComparer.Ordinal);
    private readonly HashSet<string> _registeredModules = new(StringComparer.Ordinal);

    private NormalizedConfig _cfg;
    private Timer? _timer;
    private bool _closed;

    private long _enqueued;
    private long _sent;
    private long _dropped;
    private long _transportErrors;
    private long _suppressed;

    private sealed record NormalizedConfig(
        string? ReceiverUrl,
        string? Token,
        string? ProjectDir,
        string Host,
        int BufferCapacity,
        int BatchSize,
        TimeSpan FlushInterval,
        TimeSpan Timeout,
        string DefaultLevel,
        TimeSpan LevelCacheTtl,
        HttpFormat HttpFormat);

    public Tracer(TracerConfig? config = null)
    {
        _cfg = NormalizeConfig(config ?? new TracerConfig());
        LoadEnvLevelsLocked();
        StartTimer();
    }

    /// <summary>Active span context in the current async execution flow, if any.</summary>
    public static SpanContext? CurrentSpan => CurrentSpanLocal.Value;

    /// <summary>Whether the current async execution flow is inside SDK transport/flush.</summary>
    internal static bool IsInTransport => InTransportLocal.Value;

    internal static IDisposable EnterTransportScope()
    {
        var previous = InTransportLocal.Value;
        InTransportLocal.Value = true;
        return new TransportScopeGuard(previous);
    }

    private sealed class TransportScopeGuard(bool previous) : IDisposable
    {
        public void Dispose() => InTransportLocal.Value = previous;
    }

    internal static void RestoreSpanContext(SpanContext? previous)
    {
        CurrentSpanLocal.Value = previous;
    }

    internal static string NowIsoUtc() => DateTimeOffset.UtcNow.ToString("O");

    private static NormalizedConfig NormalizeConfig(TracerConfig cfg)
    {
        var capacity = cfg.BufferCapacity > 0 ? cfg.BufferCapacity : 1024;
        var batchSize = cfg.BatchSize > 0 ? Math.Min(cfg.BatchSize, Transport.MaxBatchSize) : 64;
        var timeout = cfg.Timeout > TimeSpan.Zero ? cfg.Timeout : TimeSpan.FromSeconds(2);
        var defaultLevel = TraceLevels.Normalize(cfg.DefaultLevel, TraceLevels.Info);
        var levelCacheTtl = cfg.LevelCacheTtl >= TimeSpan.Zero ? cfg.LevelCacheTtl : TimeSpan.FromSeconds(5);

        var host = cfg.Host?.Trim();
        if (string.IsNullOrEmpty(host))
        {
            host = Environment.GetEnvironmentVariable("SPEC_EDITOR_HOST")?.Trim();
        }
        if (string.IsNullOrEmpty(host))
        {
            host = Environment.MachineName;
        }

        return new NormalizedConfig(
            cfg.ReceiverUrl,
            cfg.Token,
            cfg.ProjectDir,
            host,
            capacity,
            batchSize,
            cfg.FlushInterval,
            timeout,
            defaultLevel,
            levelCacheTtl,
            cfg.HttpFormat);
    }

    private static Dictionary<string, string> ParseEnvLevels()
    {
        var result = new Dictionary<string, string>(StringComparer.Ordinal);
        var raw = Environment.GetEnvironmentVariable("SPEC_EDITOR_TRACE_LEVELS");
        if (string.IsNullOrWhiteSpace(raw))
        {
            return result;
        }
        foreach (var part in raw.Split(',', StringSplitOptions.RemoveEmptyEntries))
        {
            var eq = part.IndexOf('=');
            if (eq <= 0)
            {
                continue;
            }
            var id = part[..eq].Trim();
            var level = part[(eq + 1)..].Trim().ToLowerInvariant();
            if (!string.IsNullOrEmpty(id) && TraceLevels.TryGetRank(level, out _))
            {
                result[id] = level;
            }
        }
        return result;
    }

    private void LoadEnvLevelsLocked()
    {
        var now = DateTimeOffset.UtcNow;
        DateTimeOffset? expires = _cfg.LevelCacheTtl > TimeSpan.Zero ? now + _cfg.LevelCacheTtl : null;
        foreach (var (id, lvl) in ParseEnvLevels())
        {
            _levelCache[id] = new LevelCacheEntry(lvl, expires);
        }
    }

    private void StartTimer()
    {
        StopTimer();
        TimeSpan interval;
        bool closed;
        lock (_lock)
        {
            interval = _cfg.FlushInterval;
            closed = _closed;
        }
        if (interval <= TimeSpan.Zero || closed)
        {
            return;
        }
        _timer = new Timer(_ => _ = FlushAsync(), null, interval, interval);
    }

    private void StopTimer()
    {
        var t = Interlocked.Exchange(ref _timer, null);
        t?.Dispose();
    }

    /// <summary>Reconfigures the tracer and restarts the background flush timer if enabled.</summary>
    public void Configure(TracerConfig config)
    {
        lock (_lock)
        {
            _closed = false;
            _cfg = NormalizeConfig(config);
            _levelCache.Clear();
            LoadEnvLevelsLocked();
        }
        StartTimer();
    }

    /// <summary>Reports whether a trace ingest endpoint is currently discoverable.</summary>
    public bool IsAttached()
    {
        NormalizedConfig cfg;
        lock (_lock)
        {
            cfg = _cfg;
        }
        return Transport.ResolveEndpoint(cfg.ReceiverUrl, cfg.ProjectDir, cfg.Token) is not null;
    }

    /// <summary>Overrides the trace level for an element ID.</summary>
    public void SetTraceLevel(string elementId, string level, TimeSpan? ttl = null)
    {
        if (string.IsNullOrWhiteSpace(elementId) || !TraceLevels.TryGetRank(level, out _))
        {
            return;
        }
        lock (_lock)
        {
            var effectiveTtl = ttl ?? _cfg.LevelCacheTtl;
            DateTimeOffset? expires = effectiveTtl > TimeSpan.Zero
                ? DateTimeOffset.UtcNow + effectiveTtl
                : null;
            _levelCache[elementId] = new LevelCacheEntry(level.Trim().ToLowerInvariant(), expires);
        }
    }

    /// <summary>Returns the effective trace level for an element ID.</summary>
    public string GetTraceLevel(string elementId)
    {
        lock (_lock)
        {
            if (_levelCache.TryGetValue(elementId, out var entry))
            {
                if (entry.ExpiresAt is null || DateTimeOffset.UtcNow <= entry.ExpiresAt.Value)
                {
                    return entry.Level;
                }
                _levelCache.Remove(elementId);
            }
            var envLevels = ParseEnvLevels();
            if (envLevels.TryGetValue(elementId, out var envLvl))
            {
                DateTimeOffset? expires = _cfg.LevelCacheTtl > TimeSpan.Zero
                    ? DateTimeOffset.UtcNow + _cfg.LevelCacheTtl
                    : null;
                _levelCache[elementId] = new LevelCacheEntry(envLvl, expires);
                return envLvl;
            }
            return _cfg.DefaultLevel;
        }
    }

    /// <summary>Clears cached per-element trace levels.</summary>
    public void ClearTraceLevels()
    {
        lock (_lock)
        {
            _levelCache.Clear();
        }
    }

    /// <summary>Registers a Spec-Editor element ID implemented by the calling assembly/module.</summary>
    public void ImplementsModule(string elementId)
    {
        if (string.IsNullOrWhiteSpace(elementId))
        {
            return;
        }
        lock (_lock)
        {
            _registeredModules.Add(elementId.Trim());
        }
    }

    /// <summary>Returns a sorted list of registered module element IDs.</summary>
    public IReadOnlyList<string> RegisteredModules()
    {
        lock (_lock)
        {
            var list = new List<string>(_registeredModules);
            list.Sort(StringComparer.Ordinal);
            return list;
        }
    }

    /// <summary>Returns a snapshot of tracer counters.</summary>
    public TracerStats Stats() => new(
        Interlocked.Read(ref _enqueued),
        Interlocked.Read(ref _sent),
        Interlocked.Read(ref _dropped),
        Interlocked.Read(ref _transportErrors),
        Interlocked.Read(ref _suppressed));

    /// <summary>Number of events currently queued in the bounded ring buffer.</summary>
    public int BufferedCount
    {
        get
        {
            lock (_lock)
            {
                return _buffer.Count;
            }
        }
    }

    private bool ShouldEmit(string elementId, string eventLevel)
    {
        var effective = GetTraceLevel(elementId);
        if (effective == TraceLevels.Off)
        {
            return false;
        }
        return TraceLevels.TryGetRank(effective, out var effRank)
            && TraceLevels.TryGetRank(eventLevel, out var evRank)
            && effRank >= evRank;
    }

    /// <summary>
    /// Enqueues a pre-built event into the bounded ring buffer when attached and permitted by trace level.
    /// Drops the oldest event when the buffer is full. Non-blocking.
    /// </summary>
    public bool Enqueue(RuntimeTraceEvent traceEvent)
    {
        if (InTransportLocal.Value)
        {
            Interlocked.Increment(ref _suppressed);
            return false;
        }

        lock (_lock)
        {
            if (_closed)
            {
                Interlocked.Increment(ref _suppressed);
                return false;
            }
        }

        if (!ShouldEmit(traceEvent.ElementId, traceEvent.Level))
        {
            Interlocked.Increment(ref _suppressed);
            return false;
        }

        if (!IsAttached())
        {
            return false;
        }

        bool shouldFlush;
        lock (_lock)
        {
            if (_closed)
            {
                Interlocked.Increment(ref _suppressed);
                return false;
            }
            while (_buffer.Count >= _cfg.BufferCapacity)
            {
                _buffer.Dequeue();
                Interlocked.Increment(ref _dropped);
            }
            _buffer.Enqueue(traceEvent);
            shouldFlush = _buffer.Count >= _cfg.BatchSize && _cfg.FlushInterval > TimeSpan.Zero;
        }

        Interlocked.Increment(ref _enqueued);
        if (shouldFlush)
        {
            _ = Task.Run(() => FlushAsync());
        }
        return true;
    }

    /// <summary>
    /// Builds and enqueues a canonical runtime trace event using the current AsyncLocal span context.
    /// </summary>
    public bool Emit(
        string elementId,
        string operation,
        string eventKind = EventKinds.OpFinished,
        string level = TraceLevels.Info,
        EmitOptions? options = null)
    {
        if (InTransportLocal.Value)
        {
            Interlocked.Increment(ref _suppressed);
            return false;
        }

        var normalizedLevel = string.IsNullOrWhiteSpace(level) || level == TraceLevels.Off
            ? TraceLevels.Info
            : TraceLevels.Normalize(level, TraceLevels.Info);

        var parent = CurrentSpanLocal.Value;
        var runId = !string.IsNullOrEmpty(options?.RunId)
            ? options!.RunId!
            : parent?.RunId ?? Guid.NewGuid().ToString("D");
        var spanId = !string.IsNullOrEmpty(options?.SpanId)
            ? options!.SpanId!
            : Guid.NewGuid().ToString("D");
        var parentSpanId = options?.ParentSpanId ?? parent?.SpanId;

        var payload = options?.Payload is not null
            ? new Dictionary<string, object?>(options.Payload)
            : new Dictionary<string, object?>();

        string host;
        lock (_lock)
        {
            host = _cfg.Host;
        }

        double? durationMs = options?.DurationMs is double d
            ? Math.Round(Math.Max(0.0, d), 3)
            : null;

        return Enqueue(new RuntimeTraceEvent
        {
            ElementId = elementId,
            Operation = operation,
            Event = eventKind,
            Level = normalizedLevel,
            Ts = NowIsoUtc(),
            RunId = runId,
            SpanId = spanId,
            ParentSpanId = parentSpanId,
            Outcome = options?.Outcome,
            DurationMs = durationMs,
            Payload = payload,
            Host = host,
            Source = "sdk-csharp",
        });
    }

    /// <summary>
    /// Starts a traced span. Returns a zero-overhead no-op span when unattached, closed,
    /// inside transport (recursion guard), or when the element's trace level is off.
    /// </summary>
    public Span StartSpan(string elementId, string operation, SpanOptions? options = null)
    {
        if (InTransportLocal.Value)
        {
            Interlocked.Increment(ref _suppressed);
            return Span.Noop;
        }

        bool closed;
        string host;
        lock (_lock)
        {
            closed = _closed;
            host = _cfg.Host;
        }

        if (closed || !IsAttached())
        {
            return Span.Noop;
        }

        var level = GetTraceLevel(elementId);
        if (level == TraceLevels.Off)
        {
            Interlocked.Increment(ref _suppressed);
            return Span.Noop;
        }

        var previous = CurrentSpanLocal.Value;
        var runId = previous?.RunId ?? Guid.NewGuid().ToString("D");
        var parentSpanId = previous?.SpanId;
        var spanId = Guid.NewGuid().ToString("D");
        var basePayload = options?.Payload is not null
            ? new Dictionary<string, object?>(options.Payload)
            : new Dictionary<string, object?>();

        if (options?.Silent != true && level == TraceLevels.Debug)
        {
            Enqueue(new RuntimeTraceEvent
            {
                ElementId = elementId,
                Operation = operation,
                Event = EventKinds.OpStarted,
                Level = TraceLevels.Debug,
                Ts = NowIsoUtc(),
                RunId = runId,
                SpanId = spanId,
                ParentSpanId = parentSpanId,
                Payload = new Dictionary<string, object?>(basePayload),
                Host = host,
                Source = "sdk-csharp",
            });
        }

        CurrentSpanLocal.Value = new SpanContext(runId, spanId);
        return new Span(this, elementId, operation, runId, spanId, parentSpanId, host, basePayload, previous);
    }

    /// <summary>Executes a synchronous action inside a traced span.</summary>
    public void Trace(string elementId, string operation, Action action, SpanOptions? options = null)
    {
        var span = StartSpan(elementId, operation, options);
        try
        {
            action();
            span.End(null);
        }
        catch (Exception ex)
        {
            span.End(ex);
            throw;
        }
    }

    /// <summary>Executes a synchronous function inside a traced span.</summary>
    public T Trace<T>(string elementId, string operation, Func<T> func, SpanOptions? options = null)
    {
        var span = StartSpan(elementId, operation, options);
        try
        {
            var result = func();
            span.End(null);
            return result;
        }
        catch (Exception ex)
        {
            span.End(ex);
            throw;
        }
    }

    /// <summary>Executes an asynchronous task inside a traced span.</summary>
    public async Task TraceAsync(string elementId, string operation, Func<Task> func, SpanOptions? options = null)
    {
        var span = StartSpan(elementId, operation, options);
        try
        {
            await func().ConfigureAwait(false);
            span.End(null);
        }
        catch (Exception ex)
        {
            span.End(ex);
            throw;
        }
    }

    /// <summary>Executes an asynchronous function inside a traced span.</summary>
    public async Task<T> TraceAsync<T>(string elementId, string operation, Func<Task<T>> func, SpanOptions? options = null)
    {
        var span = StartSpan(elementId, operation, options);
        try
        {
            var result = await func().ConfigureAwait(false);
            span.End(null);
            return result;
        }
        catch (Exception ex)
        {
            span.End(ex);
            throw;
        }
    }

    /// <summary>
    /// Flushes all buffered events in batches. Runs under the recursion guard so transport
    /// internals cannot recursively emit trace events. Transport errors are counted and never crash callers.
    /// </summary>
    public async Task FlushAsync(CancellationToken cancellationToken = default)
    {
        await _flushLock.WaitAsync(cancellationToken).ConfigureAwait(false);
        var prevInTransport = InTransportLocal.Value;
        InTransportLocal.Value = true;
        try
        {
            while (true)
            {
                NormalizedConfig cfg;
                lock (_lock)
                {
                    if (_buffer.Count == 0)
                    {
                        return;
                    }
                    cfg = _cfg;
                }

                var endpoint = Transport.ResolveEndpoint(cfg.ReceiverUrl, cfg.ProjectDir, cfg.Token);
                if (endpoint is null)
                {
                    lock (_lock)
                    {
                        _buffer.Clear();
                    }
                    return;
                }

                List<RuntimeTraceEvent> batch;
                lock (_lock)
                {
                    if (_buffer.Count == 0)
                    {
                        return;
                    }
                    var count = Math.Min(_buffer.Count, cfg.BatchSize);
                    batch = new List<RuntimeTraceEvent>(count);
                    for (var i = 0; i < count; i++)
                    {
                        batch.Add(_buffer.Dequeue());
                    }
                }

                try
                {
                    await Transport.SendBatchAsync(
                        endpoint,
                        batch,
                        new SendBatchOptions
                        {
                            Timeout = cfg.Timeout,
                            HttpFormat = cfg.HttpFormat,
                        },
                        cancellationToken).ConfigureAwait(false);
                    Interlocked.Add(ref _sent, batch.Count);
                }
                catch
                {
                    Interlocked.Increment(ref _transportErrors);
                    return;
                }
            }
        }
        finally
        {
            InTransportLocal.Value = prevInTransport;
            _flushLock.Release();
        }
    }

    /// <summary>
    /// Gracefully stops the background flusher, drains buffered events, and marks the tracer closed.
    /// </summary>
    public async Task ShutdownAsync(CancellationToken cancellationToken = default)
    {
        StopTimer();
        await FlushAsync(cancellationToken).ConfigureAwait(false);
        lock (_lock)
        {
            _closed = true;
        }
    }

    public ValueTask DisposeAsync() => new(ShutdownAsync());

    public void Dispose()
    {
        ShutdownAsync().GetAwaiter().GetResult();
    }
}

/// <summary>
/// Process-wide default tracer facade for ergonomic C# instrumentation.
/// </summary>
public static class SpecEditorTracing
{
    public static Tracer Default { get; } = new(new TracerConfig { FlushInterval = TimeSpan.Zero });

    public static void Configure(TracerConfig config) => Default.Configure(config);
    public static void ImplementsModule(string elementId) => Default.ImplementsModule(elementId);
    public static Span StartSpan(string elementId, string operation, SpanOptions? options = null) =>
        Default.StartSpan(elementId, operation, options);
    public static void Trace(string elementId, string operation, Action action, SpanOptions? options = null) =>
        Default.Trace(elementId, operation, action, options);
    public static T Trace<T>(string elementId, string operation, Func<T> func, SpanOptions? options = null) =>
        Default.Trace(elementId, operation, func, options);
    public static Task TraceAsync(string elementId, string operation, Func<Task> func, SpanOptions? options = null) =>
        Default.TraceAsync(elementId, operation, func, options);
    public static Task<T> TraceAsync<T>(string elementId, string operation, Func<Task<T>> func, SpanOptions? options = null) =>
        Default.TraceAsync(elementId, operation, func, options);
    public static bool Emit(
        string elementId,
        string operation,
        string eventKind = EventKinds.OpFinished,
        string level = TraceLevels.Info,
        EmitOptions? options = null) =>
        Default.Emit(elementId, operation, eventKind, level, options);
    public static void SetTraceLevel(string elementId, string level, TimeSpan? ttl = null) =>
        Default.SetTraceLevel(elementId, level, ttl);
    public static string GetTraceLevel(string elementId) => Default.GetTraceLevel(elementId);
    public static Task FlushAsync(CancellationToken ct = default) => Default.FlushAsync(ct);
    public static Task ShutdownAsync(CancellationToken ct = default) => Default.ShutdownAsync(ct);
}
