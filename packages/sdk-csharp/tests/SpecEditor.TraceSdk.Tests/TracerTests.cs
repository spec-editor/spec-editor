// @implements COM-3159
// Unit tests for the C# Spec-Editor runtime tracing SDK.

using System.Buffers.Binary;
using System.Collections.Concurrent;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using Xunit;

namespace SpecEditor.TraceSdk.Tests;

public sealed class TracerTests
{
    private sealed record ReceivedHttpBatch(
        string Path,
        Dictionary<string, string> Headers,
        string Body);

    private sealed record ReceivedTcpBatch(
        string Token,
        string RequestId,
        List<RuntimeTraceEvent> Operations);

    private sealed class LoopbackHttpIngestServer : IAsyncDisposable
    {
        private readonly TcpListener _listener;
        private readonly CancellationTokenSource _cts = new();
        private readonly Task _acceptLoop;
        public ConcurrentQueue<ReceivedHttpBatch> Batches { get; } = new();
        public string BaseUrl { get; }

        public LoopbackHttpIngestServer()
        {
            _listener = new TcpListener(IPAddress.Loopback, 0);
            _listener.Start();
            var port = ((IPEndPoint)_listener.LocalEndpoint).Port;
            BaseUrl = $"http://127.0.0.1:{port}";
            _acceptLoop = Task.Run(AcceptAsync);
        }

        private async Task AcceptAsync()
        {
            while (!_cts.IsCancellationRequested)
            {
                TcpClient client;
                try
                {
                    client = await _listener.AcceptTcpClientAsync(_cts.Token).ConfigureAwait(false);
                }
                catch
                {
                    break;
                }
                _ = Task.Run(() => HandleClientAsync(client));
            }
        }

        private async Task HandleClientAsync(TcpClient client)
        {
            using (client)
            await using (var stream = client.GetStream())
            {
                var headerBuf = new MemoryStream();
                var buf = new byte[4096];
                var headerEnd = -1;
                while (headerEnd < 0)
                {
                    var n = await stream.ReadAsync(buf, _cts.Token).ConfigureAwait(false);
                    if (n == 0) return;
                    headerBuf.Write(buf, 0, n);
                    var bytes = headerBuf.ToArray();
                    headerEnd = FindHeaderEnd(bytes);
                }

                var allBytes = headerBuf.ToArray();
                var headerText = Encoding.ASCII.GetString(allBytes, 0, headerEnd);
                var lines = headerText.Split("\r\n", StringSplitOptions.RemoveEmptyEntries);
                var requestParts = lines[0].Split(' ');
                var path = requestParts.Length >= 2 ? requestParts[1] : "/";
                var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                foreach (var line in lines.Skip(1))
                {
                    var colon = line.IndexOf(':');
                    if (colon > 0)
                    {
                        headers[line[..colon].Trim()] = line[(colon + 1)..].Trim();
                    }
                }

                var contentLength = headers.TryGetValue("Content-Length", out var clStr)
                    && int.TryParse(clStr, out var cl)
                    ? cl
                    : 0;
                var bodyStart = headerEnd + 4;
                var bodyStream = new MemoryStream();
                if (allBytes.Length > bodyStart)
                {
                    bodyStream.Write(allBytes, bodyStart, allBytes.Length - bodyStart);
                }
                while (bodyStream.Length < contentLength)
                {
                    var n = await stream.ReadAsync(buf, _cts.Token).ConfigureAwait(false);
                    if (n == 0) break;
                    bodyStream.Write(buf, 0, n);
                }

                var body = Encoding.UTF8.GetString(bodyStream.ToArray(), 0, Math.Min((int)bodyStream.Length, contentLength));
                Batches.Enqueue(new ReceivedHttpBatch(path, headers, body));

                const string replyBody = "{\"status\":\"ok\",\"schema_version\":1}";
                var response = $"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {replyBody.Length}\r\nConnection: close\r\n\r\n{replyBody}";
                await stream.WriteAsync(Encoding.ASCII.GetBytes(response), _cts.Token).ConfigureAwait(false);
            }
        }

        private static int FindHeaderEnd(byte[] data)
        {
            for (var i = 0; i <= data.Length - 4; i++)
            {
                if (data[i] == '\r' && data[i + 1] == '\n' && data[i + 2] == '\r' && data[i + 3] == '\n')
                {
                    return i;
                }
            }
            return -1;
        }

        public async ValueTask DisposeAsync()
        {
            _cts.Cancel();
            _listener.Stop();
            try { await _acceptLoop.ConfigureAwait(false); } catch { }
            _cts.Dispose();
        }
    }

    private sealed class LoopbackTcpReceiverServer : IAsyncDisposable
    {
        private readonly TcpListener _listener;
        private readonly string _expectedToken;
        private readonly CancellationTokenSource _cts = new();
        private readonly Task _acceptLoop;
        public ConcurrentQueue<ReceivedTcpBatch> Requests { get; } = new();
        public string Address { get; }

        public LoopbackTcpReceiverServer(string expectedToken)
        {
            _expectedToken = expectedToken;
            _listener = new TcpListener(IPAddress.Loopback, 0);
            _listener.Start();
            var port = ((IPEndPoint)_listener.LocalEndpoint).Port;
            Address = $"127.0.0.1:{port}";
            _acceptLoop = Task.Run(AcceptAsync);
        }

        private async Task AcceptAsync()
        {
            while (!_cts.IsCancellationRequested)
            {
                TcpClient client;
                try
                {
                    client = await _listener.AcceptTcpClientAsync(_cts.Token).ConfigureAwait(false);
                }
                catch
                {
                    break;
                }
                _ = Task.Run(() => HandleClientAsync(client));
            }
        }

        private async Task HandleClientAsync(TcpClient client)
        {
            using (client)
            await using (var stream = client.GetStream())
            {
                var hdr = new byte[4];
                if (!await ReadExactAsync(stream, hdr, _cts.Token).ConfigureAwait(false)) return;
                var len = BinaryPrimitives.ReadUInt32BigEndian(hdr);
                var payload = new byte[len];
                if (!await ReadExactAsync(stream, payload, _cts.Token).ConfigureAwait(false)) return;

                using var doc = JsonDocument.Parse(payload);
                var token = doc.RootElement.GetProperty("token").GetString() ?? "";
                var reqId = doc.RootElement.GetProperty("request_id").GetString() ?? "";
                var ops = JsonSerializer.Deserialize<List<RuntimeTraceEvent>>(
                    doc.RootElement.GetProperty("operations").GetRawText()) ?? new();
                Requests.Enqueue(new ReceivedTcpBatch(token, reqId, ops));

                var ackJson = token == _expectedToken
                    ? "{\"Ok\":{\"value\":[],\"queue_ms\":0.1,\"transaction_ms\":0.2}}"
                    : "{\"Err\":\"receiver authentication refused\"}";
                var ackBytes = Encoding.UTF8.GetBytes(ackJson);
                var ackHdr = new byte[4];
                BinaryPrimitives.WriteUInt32BigEndian(ackHdr, (uint)ackBytes.Length);
                await stream.WriteAsync(ackHdr, _cts.Token).ConfigureAwait(false);
                await stream.WriteAsync(ackBytes, _cts.Token).ConfigureAwait(false);
            }
        }

        private static async Task<bool> ReadExactAsync(NetworkStream stream, byte[] buf, CancellationToken ct)
        {
            var offset = 0;
            while (offset < buf.Length)
            {
                var n = await stream.ReadAsync(buf.AsMemory(offset), ct).ConfigureAwait(false);
                if (n == 0) return false;
                offset += n;
            }
            return true;
        }

        public async ValueTask DisposeAsync()
        {
            _cts.Cancel();
            _listener.Stop();
            try { await _acceptLoop.ConfigureAwait(false); } catch { }
            _cts.Dispose();
        }
    }

    [Fact]
    public async Task UnattachedTracerIsZeroOverheadNoop()
    {
        var prevUrl = Environment.GetEnvironmentVariable("SPEC_EDITOR_RECEIVER_URL");
        var prevProj = Environment.GetEnvironmentVariable("SPEC_EDITOR_PROJECT");
        try
        {
            Environment.SetEnvironmentVariable("SPEC_EDITOR_RECEIVER_URL", null);
            Environment.SetEnvironmentVariable("SPEC_EDITOR_PROJECT", null);

            await using var tracer = new Tracer(new TracerConfig { FlushInterval = TimeSpan.Zero });
            Assert.False(tracer.IsAttached());

            var value = tracer.Trace("COM-3159", "add", () => 2 + 3);
            Assert.Equal(5, value);

            Assert.Throws<InvalidOperationException>(() =>
                tracer.Trace("COM-3159", "fail_op", () => throw new InvalidOperationException("boom")));

            Assert.Equal(0, tracer.BufferedCount);
            Assert.Equal(0, tracer.Stats().Enqueued);
            Assert.Equal(0, tracer.Stats().Sent);
        }
        finally
        {
            Environment.SetEnvironmentVariable("SPEC_EDITOR_RECEIVER_URL", prevUrl);
            Environment.SetEnvironmentVariable("SPEC_EDITOR_PROJECT", prevProj);
        }
    }

    [Fact]
    public async Task AttachedHttpJsonAndNdjsonEmitCanonicalOpEvents()
    {
        await using var server = new LoopbackHttpIngestServer();

        await using var jsonTracer = new Tracer(new TracerConfig
        {
            ReceiverUrl = server.BaseUrl,
            Token = "secret-token",
            Host = "HOST-csharp-test",
            FlushInterval = TimeSpan.Zero,
            HttpFormat = HttpFormat.Json,
        });

        Assert.True(jsonTracer.IsAttached());
        var result = await jsonTracer.TraceAsync("COM-3159", "outer_op", async () =>
        {
            await Task.Yield();
            return jsonTracer.Trace("COM-3159", "inner_op", () => 42, new SpanOptions
            {
                Payload = new Dictionary<string, object?> { ["step"] = "inner" },
            });
        });
        Assert.Equal(42, result);
        await jsonTracer.FlushAsync();

        Assert.True(server.Batches.TryDequeue(out var jsonBatch));
        Assert.Equal(Transport.DefaultIngestPath, jsonBatch.Path);
        Assert.Equal("application/json", jsonBatch.Headers["Content-Type"]);
        Assert.Equal("Bearer secret-token", jsonBatch.Headers["Authorization"]);
        Assert.Equal("1", jsonBatch.Headers["X-Trace-Schema-Version"]);

        using var doc = JsonDocument.Parse(jsonBatch.Body);
        Assert.Equal(1, doc.RootElement.GetProperty("schema_version").GetInt32());
        var events = JsonSerializer.Deserialize<List<RuntimeTraceEvent>>(
            doc.RootElement.GetProperty("events").GetRawText())!;
        Assert.Equal(2, events.Count);
        var inner = events.Single(e => e.Operation == "inner_op");
        var outer = events.Single(e => e.Operation == "outer_op");
        Assert.Equal(outer.RunId, inner.RunId);
        Assert.Equal(outer.SpanId, inner.ParentSpanId);
        Assert.Null(outer.ParentSpanId);
        Assert.Equal("HOST-csharp-test", outer.Host);
        Assert.Equal("sdk-csharp", outer.Source);
        Assert.Equal(Outcomes.Ok, outer.Outcome);
        Assert.NotNull(outer.DurationMs);

        // NDJSON format
        await using var ndjsonTracer = new Tracer(new TracerConfig
        {
            ReceiverUrl = server.BaseUrl,
            Host = "HOST-csharp-ndjson",
            FlushInterval = TimeSpan.Zero,
            HttpFormat = HttpFormat.Ndjson,
        });
        Assert.True(ndjsonTracer.Emit("COM-3159", "ndjson_op", EventKinds.OpFinished, TraceLevels.Info, new EmitOptions
        {
            Outcome = Outcomes.Ok,
            DurationMs = 1.5,
        }));
        await ndjsonTracer.FlushAsync();

        Assert.True(server.Batches.TryDequeue(out var ndjsonBatch));
        Assert.Equal("application/x-ndjson", ndjsonBatch.Headers["Content-Type"]);
        var lines = ndjsonBatch.Body.Split('\n', StringSplitOptions.RemoveEmptyEntries);
        Assert.Single(lines);
        var ndEv = JsonSerializer.Deserialize<RuntimeTraceEvent>(lines[0])!;
        Assert.Equal("ndjson_op", ndEv.Operation);
        Assert.Equal("sdk-csharp", ndEv.Source);
    }

    [Fact]
    public async Task ReceiverJsonDiscoveryAndFramedTcpDelivery()
    {
        var token = new string('a', 64);
        await using var tcpServer = new LoopbackTcpReceiverServer(token);

        var tempProject = Path.Combine(Path.GetTempPath(), $"se-csharp-sdk-{Guid.NewGuid():N}");
        var receiverDir = Path.Combine(tempProject, "runtime", "tracestorage");
        Directory.CreateDirectory(receiverDir);
        try
        {
            var descriptor = new
            {
                version = 1,
                schema_version = 1,
                project = tempProject,
                state = "ready",
                mode = "receiver",
                address = tcpServer.Address,
                token,
            };
            await File.WriteAllTextAsync(
                Path.Combine(receiverDir, "receiver.json"),
                JsonSerializer.Serialize(descriptor));

            await using var tracer = new Tracer(new TracerConfig
            {
                ProjectDir = tempProject,
                Host = "HOST-tcp",
                FlushInterval = TimeSpan.Zero,
            });
            Assert.True(tracer.IsAttached());
            tracer.Trace("COM-3159", "tcp_op", () => { });
            await tracer.ShutdownAsync();

            Assert.True(tcpServer.Requests.TryDequeue(out var req));
            Assert.Equal(token, req.Token);
            Assert.Single(req.Operations);
            Assert.Equal("tcp_op", req.Operations[0].Operation);
            Assert.Equal("COM-3159", req.Operations[0].ElementId);
            Assert.Equal("sdk-csharp", req.Operations[0].Source);
        }
        finally
        {
            if (Directory.Exists(tempProject))
            {
                Directory.Delete(tempProject, recursive: true);
            }
        }
    }

    [Fact]
    public async Task BoundedRingBufferDropsOldestWhenFull()
    {
        await using var server = new LoopbackHttpIngestServer();
        await using var tracer = new Tracer(new TracerConfig
        {
            ReceiverUrl = server.BaseUrl,
            BufferCapacity = 3,
            BatchSize = 10,
            FlushInterval = TimeSpan.Zero,
        });

        for (var i = 0; i < 5; i++)
        {
            Assert.True(tracer.Emit("COM-3159", $"op_{i}"));
        }

        Assert.Equal(3, tracer.BufferedCount);
        Assert.Equal(2, tracer.Stats().Dropped);

        await tracer.FlushAsync();
        Assert.True(server.Batches.TryDequeue(out var batch));
        using var doc = JsonDocument.Parse(batch.Body);
        var ops = JsonSerializer.Deserialize<List<RuntimeTraceEvent>>(
            doc.RootElement.GetProperty("events").GetRawText())!;
        Assert.Equal(new[] { "op_2", "op_3", "op_4" }, ops.Select(o => o.Operation).ToArray());
    }

    [Fact]
    public async Task TraceLevelsAndShutdownSuppressionWork()
    {
        await using var server = new LoopbackHttpIngestServer();
        await using var tracer = new Tracer(new TracerConfig
        {
            ReceiverUrl = server.BaseUrl,
            FlushInterval = TimeSpan.Zero,
        });

        tracer.SetTraceLevel("COM-3159", TraceLevels.Off);
        using (var noopSpan = tracer.StartSpan("COM-3159", "suppressed_op"))
        {
            Assert.True(noopSpan.IsNoop);
        }
        Assert.Equal(0, tracer.BufferedCount);
        Assert.True(tracer.Stats().Suppressed >= 1);

        tracer.SetTraceLevel("COM-3159", TraceLevels.Debug);
        tracer.Trace("COM-3159", "debug_op", () => { });
        Assert.Equal(2, tracer.BufferedCount); // op/started + op/finished

        await tracer.ShutdownAsync();
        Assert.Equal(2, tracer.Stats().Sent);
        Assert.False(tracer.Emit("COM-3159", "after_shutdown"));
    }

    [Fact]
    public async Task RecursionGuardSuppressesReentryDuringTransport()
    {
        await using var server = new LoopbackHttpIngestServer();
        await using var tracer = new Tracer(new TracerConfig
        {
            ReceiverUrl = server.BaseUrl,
            FlushInterval = TimeSpan.Zero,
        });

        using (Tracer.EnterTransportScope())
        {
            Assert.False(tracer.Emit("COM-3159", "recursive_emit"));
            using var span = tracer.StartSpan("COM-3159", "recursive_span");
            Assert.True(span.IsNoop);
        }

        Assert.Equal(0, tracer.BufferedCount);
        Assert.Equal(2, tracer.Stats().Suppressed);
    }

    [Fact]
    public void ImplementsModuleAndAttributeAreAvailable()
    {
        using var tracer = new Tracer(new TracerConfig { FlushInterval = TimeSpan.Zero });
        tracer.ImplementsModule("COM-3159");
        tracer.ImplementsModule("MOD-033");
        Assert.Equal(new[] { "COM-3159", "MOD-033" }, tracer.RegisteredModules());

        var attr = new ImplementsAttribute("COM-3159");
        Assert.Single(attr.ElementIds);
        Assert.Equal("COM-3159", attr.ElementIds[0]);
    }
}
