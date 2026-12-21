// @implements COM-3159
// Canonical wire types, configuration, and marker attributes for the C# Spec-Editor runtime tracing SDK.

using System.Text.Json.Serialization;

namespace SpecEditor.TraceSdk;

/// <summary>
/// Canonical trace verbosity levels for per-element runtime tracing.
/// </summary>
public static class TraceLevels
{
    public const string Off = "off";
    public const string Error = "error";
    public const string Warn = "warn";
    public const string Info = "info";
    public const string Debug = "debug";

    public static bool TryGetRank(string? level, out int rank)
    {
        switch (level?.Trim().ToLowerInvariant())
        {
            case Off:
                rank = 0;
                return true;
            case Error:
                rank = 1;
                return true;
            case Warn:
                rank = 2;
                return true;
            case Info:
                rank = 3;
                return true;
            case Debug:
                rank = 4;
                return true;
            default:
                rank = 0;
                return false;
        }
    }

    public static string Normalize(string? level, string fallback = Info)
    {
        if (TryGetRank(level, out _))
        {
            return level!.Trim().ToLowerInvariant();
        }
        return fallback;
    }
}

/// <summary>
/// Canonical lifecycle event kinds emitted into op_events.
/// </summary>
public static class EventKinds
{
    public const string OpStarted = "op/started";
    public const string OpFinished = "op/finished";
    public const string OpFailed = "op/failed";
    public const string Log = "log";
}

/// <summary>
/// Canonical operation outcomes accepted by op_events.
/// </summary>
public static class Outcomes
{
    public const string Ok = "ok";
    public const string Error = "error";
    public const string Empty = "empty";
    public const string Refused = "refused";
}

/// <summary>
/// Wire encoding for HTTP trace ingest batches.
/// </summary>
public enum HttpFormat
{
    Json,
    Ndjson,
}

/// <summary>
/// Canonical runtime trace event record accepted by se-server and tracestorage op_events.
/// </summary>
public sealed class RuntimeTraceEvent
{
    [JsonPropertyName("element_id")]
    public string ElementId { get; set; } = string.Empty;

    [JsonPropertyName("operation")]
    public string Operation { get; set; } = string.Empty;

    [JsonPropertyName("event")]
    public string Event { get; set; } = EventKinds.OpFinished;

    [JsonPropertyName("level")]
    public string Level { get; set; } = TraceLevels.Info;

    [JsonPropertyName("ts")]
    public string Ts { get; set; } = string.Empty;

    [JsonPropertyName("run_id")]
    public string RunId { get; set; } = string.Empty;

    [JsonPropertyName("span_id")]
    public string SpanId { get; set; } = string.Empty;

    [JsonPropertyName("parent_span_id")]
    public string? ParentSpanId { get; set; }

    [JsonPropertyName("outcome")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public string? Outcome { get; set; }

    [JsonPropertyName("duration_ms")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? DurationMs { get; set; }

    [JsonPropertyName("payload")]
    public Dictionary<string, object?> Payload { get; set; } = new();

    [JsonPropertyName("host")]
    public string Host { get; set; } = string.Empty;

    [JsonPropertyName("source")]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public string? Source { get; set; } = "sdk-csharp";
}

/// <summary>
/// Models &lt;project&gt;/runtime/tracestorage/receiver.json.
/// </summary>
public sealed class ReceiverDescriptor
{
    [JsonPropertyName("version")]
    public int Version { get; set; }

    [JsonPropertyName("schema_version")]
    public int? SchemaVersion { get; set; }

    [JsonPropertyName("project")]
    public string? Project { get; set; }

    [JsonPropertyName("pid")]
    public int? Pid { get; set; }

    [JsonPropertyName("state")]
    public string? State { get; set; }

    [JsonPropertyName("mode")]
    public string? Mode { get; set; }

    [JsonPropertyName("address")]
    public string? Address { get; set; }

    [JsonPropertyName("token")]
    public string? Token { get; set; }

    [JsonPropertyName("ingest_url")]
    public string? IngestUrl { get; set; }

    [JsonPropertyName("generation")]
    public string? Generation { get; set; }
}

/// <summary>
/// Configuration for a <see cref="Tracer"/> instance.
/// </summary>
public sealed class TracerConfig
{
    /// <summary>Explicit HTTP trace ingest URL (overrides SPEC_EDITOR_RECEIVER_URL).</summary>
    public string? ReceiverUrl { get; set; }

    /// <summary>Optional bearer token for HTTP ingest (overrides SPEC_EDITOR_TOKEN / SPEC_EDITOR_RECEIVER_TOKEN).</summary>
    public string? Token { get; set; }

    /// <summary>Project root containing runtime/tracestorage/receiver.json (overrides SPEC_EDITOR_PROJECT).</summary>
    public string? ProjectDir { get; set; }

    /// <summary>Host identifier attached to emitted events. Defaults to SPEC_EDITOR_HOST or machine name.</summary>
    public string? Host { get; set; }

    /// <summary>Maximum events held in the bounded ring buffer before dropping oldest. Default: 1024.</summary>
    public int BufferCapacity { get; set; } = 1024;

    /// <summary>Maximum events sent per batch (capped at 256). Default: 64.</summary>
    public int BatchSize { get; set; } = 64;

    /// <summary>Periodic background flush interval. Zero or negative disables background timer. Default: 250ms.</summary>
    public TimeSpan FlushInterval { get; set; } = TimeSpan.FromMilliseconds(250);

    /// <summary>Per-request network timeout. Default: 2s.</summary>
    public TimeSpan Timeout { get; set; } = TimeSpan.FromSeconds(2);

    /// <summary>Default trace level for elements without an explicit override. Default: info.</summary>
    public string DefaultLevel { get; set; } = TraceLevels.Info;

    /// <summary>Cache TTL for per-element trace level overrides. Default: 5s.</summary>
    public TimeSpan LevelCacheTtl { get; set; } = TimeSpan.FromSeconds(5);

    /// <summary>Wire format for HTTP ingest: Json (default) or Ndjson.</summary>
    public HttpFormat HttpFormat { get; set; } = HttpFormat.Json;
}

/// <summary>
/// Active run and span identifiers propagated via AsyncLocal.
/// </summary>
public sealed record SpanContext(string RunId, string SpanId);

/// <summary>
/// Options customizing a single span.
/// </summary>
public sealed class SpanOptions
{
    public bool Silent { get; set; }
    public IDictionary<string, object?>? Payload { get; set; }
}

/// <summary>
/// Options customizing a direct <see cref="Tracer.Emit"/> call.
/// </summary>
public sealed class EmitOptions
{
    public string? Outcome { get; set; }
    public double? DurationMs { get; set; }
    public IDictionary<string, object?>? Payload { get; set; }
    public string? RunId { get; set; }
    public string? SpanId { get; set; }
    public string? ParentSpanId { get; set; }
}

/// <summary>
/// Snapshot of tracer observability counters.
/// </summary>
public readonly record struct TracerStats(
    long Enqueued,
    long Sent,
    long Dropped,
    long TransportErrors,
    long Suppressed);

/// <summary>
/// Declarative requirement binding attribute recognized by Spec-Editor static marker scanning.
/// </summary>
[AttributeUsage(
    AttributeTargets.Class
    | AttributeTargets.Struct
    | AttributeTargets.Interface
    | AttributeTargets.Method
    | AttributeTargets.Assembly,
    AllowMultiple = true,
    Inherited = false)]
public sealed class ImplementsAttribute : Attribute
{
    public IReadOnlyList<string> ElementIds { get; }

    public ImplementsAttribute(params string[] elementIds)
    {
        ElementIds = elementIds ?? Array.Empty<string>();
    }
}
