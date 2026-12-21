// @implements COM-3159
// Transport layer: receiver.json discovery, HTTP JSON/NDJSON batch ingest, and loopback framed TCP.

using System.Buffers.Binary;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace SpecEditor.TraceSdk;

public enum EndpointKind
{
    Http,
    Tcp,
}

public sealed record ResolvedEndpoint(
    EndpointKind Kind,
    string? Url,
    string? Host,
    int Port,
    string? Token,
    string? ProjectDir);

public sealed class SendBatchOptions
{
    public TimeSpan Timeout { get; set; } = TimeSpan.FromSeconds(2);
    public HttpFormat HttpFormat { get; set; } = HttpFormat.Json;
    public string? RequestId { get; set; }
}

public static class Transport
{
    /// <summary>Maximum framed payload size accepted by tracestorage (8 MiB).</summary>
    public const int MaxFrameBytes = 8 * 1024 * 1024;

    /// <summary>Maximum number of events sent in a single batch.</summary>
    public const int MaxBatchSize = 256;

    /// <summary>Default HTTP trace ingest path when URL path is empty or "/".</summary>
    public const string DefaultIngestPath = "/api/traces/ingest";

    /// <summary>Canonical trace ingest schema version.</summary>
    public const int SchemaVersion = 1;

    private static readonly Regex LoopbackAddrRegex = new(@"^127\.0\.0\.1:(\d{1,5})$", RegexOptions.Compiled);
    private static readonly Regex HexTokenRegex = new(@"^[0-9a-f]{64}$", RegexOptions.Compiled);

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNameCaseInsensitive = true,
    };

    private static readonly HttpClient SharedHttpClient = new();

    /// <summary>
    /// Validates an HTTP(S) URL and defaults empty or "/" paths to <see cref="DefaultIngestPath"/>.
    /// </summary>
    public static bool TryNormalizeIngestUrl(string? rawUrl, out string normalized)
    {
        normalized = string.Empty;
        if (string.IsNullOrWhiteSpace(rawUrl))
        {
            return false;
        }
        if (!Uri.TryCreate(rawUrl.Trim(), UriKind.Absolute, out var uri))
        {
            return false;
        }
        if (!string.Equals(uri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)
            && !string.Equals(uri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }
        if (string.IsNullOrEmpty(uri.Host))
        {
            return false;
        }
        var builder = new UriBuilder(uri);
        if (string.IsNullOrEmpty(builder.Path) || builder.Path == "/")
        {
            builder.Path = DefaultIngestPath;
        }
        normalized = builder.Uri.ToString();
        return true;
    }

    /// <summary>
    /// Reads and validates &lt;projectDir&gt;/.spec-editor/runtime/tracestorage/receiver.json
    /// or &lt;projectDir&gt;/runtime/tracestorage/receiver.json.
    /// </summary>
    public static ReceiverDescriptor? ReadReceiverDescriptor(string? projectDir)
    {
        if (string.IsNullOrWhiteSpace(projectDir))
        {
            return null;
        }
        var root = projectDir.Trim();
        var candidates = new[]
        {
            Path.Combine(root, ".spec-editor", "runtime", "tracestorage", "receiver.json"),
            Path.Combine(root, "runtime", "tracestorage", "receiver.json"),
        };

        foreach (var candidate in candidates)
        {
            try
            {
                var info = new FileInfo(candidate);
                if (!info.Exists || info.Attributes.HasFlag(FileAttributes.ReparsePoint))
                {
                    continue;
                }
                var raw = File.ReadAllText(candidate, Encoding.UTF8);
                var desc = JsonSerializer.Deserialize<ReceiverDescriptor>(raw, JsonOptions);
                if (desc is null || desc.Version != 1)
                {
                    continue;
                }
                if (!string.Equals(desc.State, "ready", StringComparison.Ordinal))
                {
                    continue;
                }
                if (!string.IsNullOrEmpty(desc.Mode)
                    && !string.Equals(desc.Mode, "receiver", StringComparison.Ordinal))
                {
                    continue;
                }
                return desc;
            }
            catch
            {
                continue;
            }
        }
        return null;
    }

    /// <summary>
    /// Resolves the trace ingest destination from explicit config, environment variables
    /// (SPEC_EDITOR_RECEIVER_URL, SPEC_EDITOR_PROJECT, SPEC_EDITOR_TOKEN, SPEC_EDITOR_RECEIVER_TOKEN),
    /// or &lt;project&gt;/runtime/tracestorage/receiver.json. Returns null when unattached.
    /// </summary>
    public static ResolvedEndpoint? ResolveEndpoint(
        string? receiverUrl = null,
        string? projectDir = null,
        string? token = null)
    {
        var envUrl = FirstNonEmpty(receiverUrl, Environment.GetEnvironmentVariable("SPEC_EDITOR_RECEIVER_URL"));
        var envProject = FirstNonEmpty(projectDir, Environment.GetEnvironmentVariable("SPEC_EDITOR_PROJECT"));
        var envToken = FirstNonEmpty(
            token,
            Environment.GetEnvironmentVariable("SPEC_EDITOR_TOKEN"),
            Environment.GetEnvironmentVariable("SPEC_EDITOR_RECEIVER_TOKEN"));

        if (!string.IsNullOrEmpty(envUrl))
        {
            if (TryNormalizeIngestUrl(envUrl, out var normalized))
            {
                return new ResolvedEndpoint(EndpointKind.Http, normalized, null, 0, envToken, envProject);
            }
            return null;
        }

        if (!string.IsNullOrEmpty(envProject))
        {
            var desc = ReadReceiverDescriptor(envProject);
            if (desc is null)
            {
                return null;
            }
            if (!string.IsNullOrWhiteSpace(desc.IngestUrl)
                && TryNormalizeIngestUrl(desc.IngestUrl, out var normalizedIngestUrl))
            {
                var tok = FirstNonEmpty(desc.Token, envToken);
                return new ResolvedEndpoint(EndpointKind.Http, normalizedIngestUrl, null, 0, tok, envProject);
            }
            if (!string.IsNullOrEmpty(desc.Address)
                && !string.IsNullOrEmpty(desc.Token)
                && HexTokenRegex.IsMatch(desc.Token))
            {
                var match = LoopbackAddrRegex.Match(desc.Address);
                if (match.Success
                    && int.TryParse(match.Groups[1].Value, out var port)
                    && port > 0
                    && port < 65536)
                {
                    return new ResolvedEndpoint(
                        EndpointKind.Tcp,
                        null,
                        "127.0.0.1",
                        port,
                        desc.Token,
                        envProject);
                }
            }
        }

        return null;
    }

    /// <summary>
    /// Delivers a batch of canonical runtime trace events to the resolved endpoint.
    /// </summary>
    public static Task SendBatchAsync(
        ResolvedEndpoint? endpoint,
        IReadOnlyList<RuntimeTraceEvent> events,
        SendBatchOptions? options = null,
        CancellationToken cancellationToken = default)
    {
        if (endpoint is null || events.Count == 0)
        {
            return Task.CompletedTask;
        }
        var opts = options ?? new SendBatchOptions();
        var requestId = string.IsNullOrWhiteSpace(opts.RequestId) ? Guid.NewGuid().ToString("D") : opts.RequestId;
        var timeout = opts.Timeout > TimeSpan.Zero ? opts.Timeout : TimeSpan.FromSeconds(2);

        return endpoint.Kind == EndpointKind.Http
            ? SendHttpBatchAsync(endpoint, events, requestId, timeout, opts.HttpFormat, cancellationToken)
            : SendTcpBatchAsync(endpoint, events, requestId, timeout, cancellationToken);
    }

    private static async Task SendHttpBatchAsync(
        ResolvedEndpoint endpoint,
        IReadOnlyList<RuntimeTraceEvent> events,
        string requestId,
        TimeSpan timeout,
        HttpFormat format,
        CancellationToken cancellationToken)
    {
        byte[] bodyBytes;
        string mediaType;

        if (format == HttpFormat.Ndjson)
        {
            var sb = new StringBuilder();
            foreach (var ev in events)
            {
                sb.Append(JsonSerializer.Serialize(ev, JsonOptions));
                sb.Append('\n');
            }
            bodyBytes = Encoding.UTF8.GetBytes(sb.ToString());
            mediaType = "application/x-ndjson";
        }
        else
        {
            var envelope = new
            {
                schema_version = SchemaVersion,
                request_id = requestId,
                events,
                operations = events,
            };
            bodyBytes = JsonSerializer.SerializeToUtf8Bytes(envelope, JsonOptions);
            mediaType = "application/json";
        }

        if (bodyBytes.Length > MaxFrameBytes)
        {
            throw new InvalidOperationException("Trace ingest payload exceeds 8MiB.");
        }

        using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        cts.CancelAfter(timeout);

        using var request = new HttpRequestMessage(HttpMethod.Post, endpoint.Url);
        request.Content = new ByteArrayContent(bodyBytes);
        request.Content.Headers.ContentType = new MediaTypeHeaderValue(mediaType);
        request.Headers.TryAddWithoutValidation("X-Spec-Editor-Request-Id", requestId);
        request.Headers.TryAddWithoutValidation("X-Trace-Schema-Version", SchemaVersion.ToString());
        if (!string.IsNullOrEmpty(endpoint.Token))
        {
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", endpoint.Token);
        }
        if (!string.IsNullOrEmpty(endpoint.ProjectDir))
        {
            request.Headers.TryAddWithoutValidation("X-Spec-Editor-Project", endpoint.ProjectDir);
        }

        using var response = await SharedHttpClient.SendAsync(request, cts.Token).ConfigureAwait(false);
        if (!response.IsSuccessStatusCode)
        {
            throw new HttpRequestException($"Trace ingest HTTP status {(int)response.StatusCode}.");
        }
    }

    private static async Task SendTcpBatchAsync(
        ResolvedEndpoint endpoint,
        IReadOnlyList<RuntimeTraceEvent> events,
        string requestId,
        TimeSpan timeout,
        CancellationToken cancellationToken)
    {
        var framePayload = new
        {
            token = endpoint.Token ?? string.Empty,
            request_id = requestId,
            operations = events,
        };
        var payloadBytes = JsonSerializer.SerializeToUtf8Bytes(framePayload, JsonOptions);
        if (payloadBytes.Length > MaxFrameBytes)
        {
            throw new InvalidOperationException("Receiver frame exceeds 8MiB.");
        }

        using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        cts.CancelAfter(timeout);

        using var client = new TcpClient { NoDelay = true };
        await client.ConnectAsync(endpoint.Host ?? "127.0.0.1", endpoint.Port, cts.Token).ConfigureAwait(false);
        await using var stream = client.GetStream();

        var header = new byte[4];
        BinaryPrimitives.WriteUInt32BigEndian(header, (uint)payloadBytes.Length);
        await stream.WriteAsync(header, cts.Token).ConfigureAwait(false);
        await stream.WriteAsync(payloadBytes, cts.Token).ConfigureAwait(false);
        await stream.FlushAsync(cts.Token).ConfigureAwait(false);

        var ackHeader = new byte[4];
        await ReadExactAsync(stream, ackHeader, cts.Token).ConfigureAwait(false);
        var ackLen = BinaryPrimitives.ReadUInt32BigEndian(ackHeader);
        if (ackLen > MaxFrameBytes)
        {
            throw new InvalidOperationException("Receiver ACK frame exceeds 8MiB.");
        }

        var ackBytes = new byte[ackLen];
        if (ackLen > 0)
        {
            await ReadExactAsync(stream, ackBytes, cts.Token).ConfigureAwait(false);
            using var doc = JsonDocument.Parse(ackBytes);
            if (doc.RootElement.TryGetProperty("Err", out var errProp))
            {
                throw new InvalidOperationException($"Receiver refused batch: {errProp}");
            }
        }
    }

    private static async Task ReadExactAsync(NetworkStream stream, byte[] buffer, CancellationToken ct)
    {
        var offset = 0;
        while (offset < buffer.Length)
        {
            var read = await stream.ReadAsync(buffer.AsMemory(offset), ct).ConfigureAwait(false);
            if (read == 0)
            {
                throw new EndOfStreamException("Receiver closed connection before completing frame.");
            }
            offset += read;
        }
    }

    private static string? FirstNonEmpty(params string?[] values)
    {
        foreach (var v in values)
        {
            if (!string.IsNullOrWhiteSpace(v))
            {
                return v.Trim();
            }
        }
        return null;
    }
}
