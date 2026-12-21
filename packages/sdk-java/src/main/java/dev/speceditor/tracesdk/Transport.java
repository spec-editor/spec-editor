// @implements COM-3159
package dev.speceditor.tracesdk;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.Function;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Transport layer: receiver.json discovery, HTTP JSON/NDJSON trace ingest, and loopback framed TCP.
 */
public final class Transport {
    public static final int MAX_FRAME_BYTES = 8 * 1024 * 1024;
    public static final int MAX_BATCH_SIZE = 256;
    public static final int SCHEMA_VERSION = 1;
    public static final String DEFAULT_INGEST_PATH = "/api/traces/ingest";

    private static final Pattern LOOPBACK_ADDR = Pattern.compile("^127\\.0\\.0\\.1:(\\d{1,5})$");
    private static final Pattern HEX_TOKEN = Pattern.compile("^[0-9a-f]{64}$");
    private static final HttpClient SHARED_HTTP_CLIENT = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(2))
            .build();

    private Transport() {}

    public enum EndpointKind {
        HTTP,
        TCP
    }

    public static final class ResolvedEndpoint {
        private final EndpointKind kind;
        private final String url;
        private final String host;
        private final int port;
        private final String token;
        private final String projectDir;

        public ResolvedEndpoint(
                EndpointKind kind,
                String url,
                String host,
                int port,
                String token,
                String projectDir) {
            this.kind = kind;
            this.url = url;
            this.host = host;
            this.port = port;
            this.token = token;
            this.projectDir = projectDir;
        }

        public EndpointKind kind() {
            return kind;
        }

        public String url() {
            return url;
        }

        public String host() {
            return host;
        }

        public int port() {
            return port;
        }

        public String token() {
            return token;
        }

        public String projectDir() {
            return projectDir;
        }
    }

    public static String normalizeIngestUrl(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            throw new IllegalArgumentException("trace ingest URL is empty");
        }
        URI uri = URI.create(rawUrl.trim());
        String scheme = uri.getScheme();
        if (!"http".equals(scheme) && !"https".equals(scheme)) {
            throw new IllegalArgumentException("unsupported trace ingest scheme: " + scheme);
        }
        if (uri.getHost() == null || uri.getHost().isEmpty()) {
            throw new IllegalArgumentException("trace ingest URL missing host");
        }
        String path = uri.getRawPath();
        if (path == null || path.isEmpty() || "/".equals(path)) {
            try {
                URI normalized = new URI(
                        uri.getScheme(),
                        uri.getUserInfo(),
                        uri.getHost(),
                        uri.getPort(),
                        DEFAULT_INGEST_PATH,
                        uri.getQuery(),
                        uri.getFragment());
                return normalized.toString();
            } catch (Exception e) {
                throw new IllegalArgumentException("invalid trace ingest URL: " + rawUrl, e);
            }
        }
        return uri.toString();
    }

    public static ReceiverDescriptor readReceiverDescriptor(Path projectDir) throws IOException {
        if (projectDir == null) {
            throw new IOException("projectDir is null");
        }
        List<Path> candidates = List.of(
                projectDir.resolve(".spec-editor").resolve("runtime").resolve("tracestorage").resolve("receiver.json"),
                projectDir.resolve("runtime").resolve("tracestorage").resolve("receiver.json"));
        IOException lastError = null;
        for (Path descriptorPath : candidates) {
            try {
                if (!Files.isRegularFile(descriptorPath, LinkOption.NOFOLLOW_LINKS)) {
                    lastError = new IOException("receiver descriptor is not a regular file: " + descriptorPath);
                    continue;
                }
                String raw = Files.readString(descriptorPath, StandardCharsets.UTF_8);
                Map<String, Object> obj = JsonCodec.parseObject(raw);
                int version = asInt(obj.get("version"), -1);
                String state = asString(obj.get("state"));
                String mode = asString(obj.get("mode"));
                if (version != 1 || !"ready".equals(state)) {
                    lastError = new IOException("receiver descriptor not ready");
                    continue;
                }
                if (mode != null && !mode.isEmpty() && !"receiver".equals(mode)) {
                    lastError = new IOException("receiver descriptor mode is not receiver");
                    continue;
                }
                return new ReceiverDescriptor(
                        version,
                        obj.get("schema_version") instanceof Number sn ? sn.intValue() : null,
                        asString(obj.get("project")),
                        obj.get("pid") instanceof Number n ? n.intValue() : null,
                        state,
                        mode,
                        asString(obj.get("address")),
                        asString(obj.get("token")),
                        asString(obj.get("ingest_url")),
                        asString(obj.get("generation")));
            } catch (IOException e) {
                lastError = e;
            } catch (RuntimeException e) {
                lastError = new IOException("invalid receiver descriptor JSON: " + e.getMessage(), e);
            }
        }
        throw lastError != null ? lastError : new IOException("receiver descriptor not found");
    }

    public static ResolvedEndpoint resolveEndpoint(
            String receiverUrl,
            String projectDir,
            String token,
            Function<String, String> envProvider) {
        Function<String, String> env = envProvider != null ? envProvider : System::getenv;
        String resolvedUrl = trimToEmpty(receiverUrl);
        if (resolvedUrl.isEmpty()) {
            resolvedUrl = trimToEmpty(env.apply("SPEC_EDITOR_RECEIVER_URL"));
        }
        String resolvedProject = trimToEmpty(projectDir);
        if (resolvedProject.isEmpty()) {
            resolvedProject = trimToEmpty(env.apply("SPEC_EDITOR_PROJECT"));
        }
        String resolvedToken = trimToEmpty(token);
        if (resolvedToken.isEmpty()) {
            resolvedToken = trimToEmpty(env.apply("SPEC_EDITOR_TOKEN"));
        }
        if (resolvedToken.isEmpty()) {
            resolvedToken = trimToEmpty(env.apply("SPEC_EDITOR_RECEIVER_TOKEN"));
        }

        if (!resolvedUrl.isEmpty()) {
            try {
                String normalized = normalizeIngestUrl(resolvedUrl);
                return new ResolvedEndpoint(
                        EndpointKind.HTTP,
                        normalized,
                        null,
                        0,
                        resolvedToken,
                        resolvedProject);
            } catch (IllegalArgumentException ignored) {
                return null;
            }
        }

        if (!resolvedProject.isEmpty()) {
            ReceiverDescriptor desc;
            try {
                desc = readReceiverDescriptor(Path.of(resolvedProject));
            } catch (IOException ignored) {
                return null;
            }
            String ingestUrl = trimToEmpty(desc.ingestUrl());
            if (!ingestUrl.isEmpty()) {
                try {
                    String normalized = normalizeIngestUrl(ingestUrl);
                    String tok = trimToEmpty(desc.token());
                    if (tok.isEmpty()) {
                        tok = resolvedToken;
                    }
                    return new ResolvedEndpoint(
                            EndpointKind.HTTP,
                            normalized,
                            null,
                            0,
                            tok,
                            resolvedProject);
                } catch (IllegalArgumentException ignored) {
                    // Fall through to TCP address check.
                }
            }
            String address = trimToEmpty(desc.address());
            String descToken = trimToEmpty(desc.token());
            if (!address.isEmpty() && HEX_TOKEN.matcher(descToken).matches()) {
                Matcher matcher = LOOPBACK_ADDR.matcher(address);
                if (matcher.matches()) {
                    int port = Integer.parseInt(matcher.group(1));
                    if (port > 0 && port < 65536) {
                        return new ResolvedEndpoint(
                                EndpointKind.TCP,
                                null,
                                "127.0.0.1",
                                port,
                                descToken,
                                resolvedProject);
                    }
                }
            }
        }

        return null;
    }

    public static void sendBatch(
            ResolvedEndpoint endpoint,
            List<RuntimeTraceEvent> events,
            String requestId,
            int timeoutMs,
            HttpFormat format)
            throws IOException, InterruptedException {
        if (endpoint == null || events == null || events.isEmpty()) {
            return;
        }
        String reqId = (requestId == null || requestId.isEmpty())
                ? UUID.randomUUID().toString()
                : requestId;
        int effectiveTimeout = timeoutMs > 0 ? timeoutMs : 2000;
        if (endpoint.kind() == EndpointKind.HTTP) {
            sendHttpBatch(
                    endpoint,
                    events,
                    reqId,
                    effectiveTimeout,
                    format != null ? format : HttpFormat.JSON);
        } else {
            sendTcpBatch(endpoint, events, reqId, effectiveTimeout);
        }
    }

    private static void sendHttpBatch(
            ResolvedEndpoint endpoint,
            List<RuntimeTraceEvent> events,
            String requestId,
            int timeoutMs,
            HttpFormat format)
            throws IOException, InterruptedException {
        byte[] body;
        String contentType;
        if (format == HttpFormat.NDJSON) {
            StringBuilder sb = new StringBuilder(events.size() * 256);
            for (RuntimeTraceEvent ev : events) {
                sb.append(JsonCodec.encode(ev.toWireMap())).append('\n');
            }
            body = sb.toString().getBytes(StandardCharsets.UTF_8);
            contentType = "application/x-ndjson";
        } else {
            List<Map<String, Object>> wireEvents = new ArrayList<>(events.size());
            for (RuntimeTraceEvent ev : events) {
                wireEvents.add(ev.toWireMap());
            }
            Map<String, Object> envelope = new LinkedHashMap<>();
            envelope.put("schema_version", SCHEMA_VERSION);
            envelope.put("request_id", requestId);
            envelope.put("events", wireEvents);
            envelope.put("operations", wireEvents);
            body = JsonCodec.encode(envelope).getBytes(StandardCharsets.UTF_8);
            contentType = "application/json";
        }

        if (body.length > MAX_FRAME_BYTES) {
            throw new IOException("trace ingest payload exceeds 8MiB");
        }

        HttpRequest.Builder reqBuilder = HttpRequest.newBuilder()
                .uri(URI.create(endpoint.url()))
                .timeout(Duration.ofMillis(timeoutMs))
                .header("Content-Type", contentType)
                .header("X-Trace-Schema-Version", Integer.toString(SCHEMA_VERSION))
                .header("X-Request-Id", requestId)
                .header("X-Spec-Editor-Request-Id", requestId)
                .POST(HttpRequest.BodyPublishers.ofByteArray(body));
        if (endpoint.token() != null && !endpoint.token().isEmpty()) {
            reqBuilder.header("Authorization", "Bearer " + endpoint.token());
        }
        if (endpoint.projectDir() != null && !endpoint.projectDir().isEmpty()) {
            reqBuilder.header("X-Project-Path", endpoint.projectDir());
            reqBuilder.header("X-Spec-Editor-Project", endpoint.projectDir());
        }

        HttpResponse<Void> response =
                SHARED_HTTP_CLIENT.send(reqBuilder.build(), HttpResponse.BodyHandlers.discarding());
        int status = response.statusCode();
        if (status < 200 || status >= 300) {
            throw new IOException("trace ingest HTTP status " + status);
        }
    }

    private static void sendTcpBatch(
            ResolvedEndpoint endpoint,
            List<RuntimeTraceEvent> events,
            String requestId,
            int timeoutMs)
            throws IOException {
        List<Map<String, Object>> wireEvents = new ArrayList<>(events.size());
        for (RuntimeTraceEvent ev : events) {
            wireEvents.add(ev.toWireMap());
        }
        Map<String, Object> frame = new LinkedHashMap<>();
        frame.put("token", endpoint.token());
        frame.put("request_id", requestId);
        frame.put("operations", wireEvents);
        byte[] payloadBytes = JsonCodec.encode(frame).getBytes(StandardCharsets.UTF_8);
        if (payloadBytes.length > MAX_FRAME_BYTES) {
            throw new IOException("receiver frame exceeds 8MiB");
        }

        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress(endpoint.host(), endpoint.port()), timeoutMs);
            socket.setTcpNoDelay(true);
            socket.setSoTimeout(timeoutMs);

            DataOutputStream out = new DataOutputStream(socket.getOutputStream());
            out.writeInt(payloadBytes.length);
            out.write(payloadBytes);
            out.flush();

            DataInputStream in = new DataInputStream(socket.getInputStream());
            int ackLen = in.readInt();
            if (ackLen < 0 || ackLen > MAX_FRAME_BYTES) {
                throw new IOException("receiver ACK frame length invalid: " + ackLen);
            }
            byte[] ackBytes = new byte[ackLen];
            in.readFully(ackBytes);

            String ackJson = new String(ackBytes, StandardCharsets.UTF_8);
            Map<String, Object> ack = JsonCodec.parseObject(ackJson);
            Object errVal = ack.get("Err");
            if (errVal != null && !String.valueOf(errVal).isEmpty()) {
                throw new IOException(String.valueOf(errVal));
            }
        }
    }

    private static String trimToEmpty(String s) {
        return s == null ? "" : s.trim();
    }

    private static String asString(Object v) {
        return v == null ? null : String.valueOf(v);
    }

    private static int asInt(Object v, int fallback) {
        return v instanceof Number n ? n.intValue() : fallback;
    }
}
