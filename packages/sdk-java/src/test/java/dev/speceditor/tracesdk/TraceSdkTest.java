// @implements COM-3159
package dev.speceditor.tracesdk;

import com.sun.net.httpserver.HttpServer;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Function;

/**
 * Unit tests for the thin Java Spec-Editor runtime tracing SDK.
 */
public final class TraceSdkTest {
    private static final Function<String, String> EMPTY_ENV = key -> null;

    private record ReceivedHttpBatch(String path, Map<String, List<String>> headers, String body) {}

    private record ReceivedTcpRequest(String token, String requestId, List<Map<String, Object>> operations) {}

    public static void main(String[] args) throws Exception {
        List<RunnableTest> tests = List.of(
                new RunnableTest("testNoopFallbackWhenUnattached", TraceSdkTest::testNoopFallbackWhenUnattached),
                new RunnableTest("testHttpIngestAndNestedSpanPropagation", TraceSdkTest::testHttpIngestAndNestedSpanPropagation),
                new RunnableTest("testErrorOutcomeAndImplementsModule", TraceSdkTest::testErrorOutcomeAndImplementsModule),
                new RunnableTest("testReceiverDiscoveryAndFramedTcpDelivery", TraceSdkTest::testReceiverDiscoveryAndFramedTcpDelivery),
                new RunnableTest("testReceiverDiscoveryHttpIngestUrl", TraceSdkTest::testReceiverDiscoveryHttpIngestUrl),
                new RunnableTest("testEnvReceiverUrlAndHostDiscovery", TraceSdkTest::testEnvReceiverUrlAndHostDiscovery),
                new RunnableTest("testRingBufferOverflowAndTraceLevelFiltering", TraceSdkTest::testRingBufferOverflowAndTraceLevelFiltering),
                new RunnableTest("testNdjsonAndUnreachableReceiverSwallowed", TraceSdkTest::testNdjsonAndUnreachableReceiverSwallowed),
                new RunnableTest("testRecursionGuardSuppressesSelfInstrumentation", TraceSdkTest::testRecursionGuardSuppressesSelfInstrumentation),
                new RunnableTest("testImplementsAnnotationAndElementWrapper", TraceSdkTest::testImplementsAnnotationAndElementWrapper),
                new RunnableTest("testConcurrentThreadTracingAndGracefulShutdown", TraceSdkTest::testConcurrentThreadTracingAndGracefulShutdown));

        int passed = 0;
        for (RunnableTest test : tests) {
            test.fn.run();
            passed++;
            System.out.println("PASS " + test.name);
        }
        System.out.println("Java SDK tests: " + passed + "/" + tests.size() + " passed");
    }

    @FunctionalInterface
    private interface ThrowingRunnable {
        void run() throws Exception;
    }

    private record RunnableTest(String name, ThrowingRunnable fn) {}

    private static void assertTrue(boolean cond, String msg) {
        if (!cond) {
            throw new AssertionError(msg);
        }
    }

    private static void assertEquals(Object expected, Object actual, String msg) {
        if (expected == null ? actual != null : !expected.equals(actual)) {
            throw new AssertionError(msg + " (expected=" + expected + ", actual=" + actual + ")");
        }
    }

    private static HttpServer startHttpServer(List<ReceivedHttpBatch> batches) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            byte[] raw = exchange.getRequestBody().readAllBytes();
            String body = new String(raw, StandardCharsets.UTF_8);
            Map<String, List<String>> hdrs = new LinkedHashMap<>();
            exchange.getRequestHeaders().forEach((k, v) -> hdrs.put(k, new ArrayList<>(v)));
            synchronized (batches) {
                batches.add(new ReceivedHttpBatch(exchange.getRequestURI().getPath(), hdrs, body));
            }
            byte[] resp = "{\"ok\":true}".getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, resp.length);
            try (OutputStream out = exchange.getResponseBody()) {
                out.write(resp);
            }
        });
        server.setExecutor(Executors.newCachedThreadPool(r -> {
            Thread t = new Thread(r, "test-http-server");
            t.setDaemon(true);
            return t;
        }));
        server.start();
        return server;
    }

    private static String baseUrl(HttpServer server) {
        return "http://127.0.0.1:" + server.getAddress().getPort();
    }

    private static void testNoopFallbackWhenUnattached() throws Exception {
        try (Tracer tracer = new Tracer(TracerConfig.builder()
                .flushIntervalMs(-1)
                .disableShutdownHook(true)
                .envProvider(EMPTY_ENV)
                .build())) {
            assertTrue(!tracer.isAttached(), "expected unattached tracer");

            int sum = tracer.trace("COM-3159", "add", () -> 2 + 3);
            assertEquals(5, sum, "traced callable return value");

            boolean threw = false;
            try {
                tracer.trace("COM-3159", "fail", () -> {
                    throw new IllegalStateException("boom");
                });
            } catch (IllegalStateException e) {
                threw = "boom".equals(e.getMessage());
            }
            assertTrue(threw, "expected boom exception to propagate");
            assertEquals(0, tracer.bufferedCount(), "expected empty buffer when unattached");
            assertEquals(0L, tracer.stats().enqueued(), "expected 0 enqueued when unattached");
        }
    }

    @SuppressWarnings("unchecked")
    private static void testHttpIngestAndNestedSpanPropagation() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        try {
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .receiverUrl(baseUrl(server))
                    .token("test-token")
                    .host("unit-host")
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());

            int result = tracer.trace("COM-3159", "outer_work", () ->
                    tracer.trace("COM-3159", "inner_work", Map.of("step", "inner"), false, () -> {
                        Thread.sleep(5);
                        return 10;
                    }));
            assertEquals(10, result, "nested trace result");
            tracer.shutdown();

            assertEquals(1, batches.size(), "expected 1 HTTP batch");
            ReceivedHttpBatch batch = batches.get(0);
            assertEquals(Transport.DEFAULT_INGEST_PATH, batch.path(), "default ingest path");
            List<String> auth = batch.headers().get("Authorization");
            assertTrue(auth != null && auth.contains("Bearer test-token"), "Authorization header");
            List<String> schemaHdr = batch.headers().get("X-trace-schema-version");
            if (schemaHdr == null) {
                schemaHdr = batch.headers().get("X-Trace-Schema-Version");
            }
            assertTrue(schemaHdr != null && schemaHdr.contains("1"), "X-Trace-Schema-Version header");

            Map<String, Object> body = JsonCodec.parseObject(batch.body());
            assertEquals(1, ((Number) body.get("schema_version")).intValue(), "schema_version=1");
            assertTrue(body.get("request_id") != null && !String.valueOf(body.get("request_id")).isEmpty(), "request_id");
            List<Map<String, Object>> events = (List<Map<String, Object>>) body.get("events");
            assertEquals(2, events.size(), "expected 2 events");

            Map<String, Object> innerEv = events.get(0);
            Map<String, Object> outerEv = events.get(1);
            assertEquals("COM-3159", innerEv.get("element_id"), "inner element_id");
            assertEquals("inner_work", innerEv.get("operation"), "inner operation");
            assertEquals("op/finished", innerEv.get("event"), "inner event");
            assertEquals("ok", innerEv.get("outcome"), "inner outcome");
            assertEquals("info", innerEv.get("level"), "inner level");
            assertEquals("unit-host", innerEv.get("host"), "inner host");
            assertEquals(Tracer.SDK_SOURCE, innerEv.get("source"), "inner source");
            assertTrue(((Number) innerEv.get("duration_ms")).doubleValue() >= 0.0, "non-negative duration_ms");

            Map<String, Object> innerPayload = (Map<String, Object>) innerEv.get("payload");
            assertEquals("inner", innerPayload.get("step"), "inner payload.step");

            assertEquals("outer_work", outerEv.get("operation"), "outer operation");
            assertEquals(null, outerEv.get("parent_span_id"), "outer parent_span_id must be null");
            assertEquals(outerEv.get("run_id"), innerEv.get("run_id"), "matching run_id");
            assertEquals(outerEv.get("span_id"), innerEv.get("parent_span_id"), "inner parent_span_id == outer span_id");
        } finally {
            server.stop(0);
        }
    }

    @SuppressWarnings("unchecked")
    private static void testErrorOutcomeAndImplementsModule() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        try {
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .receiverUrl(baseUrl(server) + "/custom/ingest")
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());

            tracer.implementsModule("COM-3159");
            assertEquals(List.of("COM-3159"), tracer.registeredModules(), "registered modules");

            boolean threw = false;
            try {
                tracer.traceVoid("COM-3159", "fail_op", () -> {
                    throw new IllegalArgumentException("bad input");
                });
            } catch (IllegalArgumentException e) {
                threw = "bad input".equals(e.getMessage());
            }
            assertTrue(threw, "expected IllegalArgumentException");
            tracer.shutdown();

            assertEquals(1, batches.size(), "expected 1 batch");
            assertEquals("/custom/ingest", batches.get(0).path(), "custom ingest path");
            Map<String, Object> body = JsonCodec.parseObject(batches.get(0).body());
            List<Map<String, Object>> events = (List<Map<String, Object>>) body.get("events");
            assertEquals(1, events.size(), "expected 1 event");
            Map<String, Object> ev = events.get(0);
            assertEquals("op/failed", ev.get("event"), "error event kind");
            assertEquals("error", ev.get("outcome"), "error outcome");
            assertEquals("error", ev.get("level"), "error level");
            Map<String, Object> payload = (Map<String, Object>) ev.get("payload");
            assertEquals("bad input", payload.get("error"), "payload.error");
        } finally {
            server.stop(0);
        }
    }

    @SuppressWarnings("unchecked")
    private static void testReceiverDiscoveryAndFramedTcpDelivery() throws Exception {
        String token = "a".repeat(64);
        List<ReceivedTcpRequest> requests = Collections.synchronizedList(new ArrayList<>());
        ServerSocket serverSocket = new ServerSocket(0, 50, java.net.InetAddress.getByName("127.0.0.1"));
        Thread acceptThread = new Thread(() -> {
            try {
                while (!serverSocket.isClosed()) {
                    Socket conn = serverSocket.accept();
                    try (conn) {
                        DataInputStream in = new DataInputStream(conn.getInputStream());
                        int frameLen = in.readInt();
                        byte[] payload = new byte[frameLen];
                        in.readFully(payload);
                        Map<String, Object> req = JsonCodec.parseObject(new String(payload, StandardCharsets.UTF_8));
                        requests.add(new ReceivedTcpRequest(
                                String.valueOf(req.get("token")),
                                String.valueOf(req.get("request_id")),
                                (List<Map<String, Object>>) req.get("operations")));
                        String ackJson = token.equals(req.get("token"))
                                ? "{\"Ok\":{\"queue_ms\":0.1}}"
                                : "{\"Err\":\"receiver authentication refused\"}";
                        byte[] ackBytes = ackJson.getBytes(StandardCharsets.UTF_8);
                        DataOutputStream out = new DataOutputStream(conn.getOutputStream());
                        out.writeInt(ackBytes.length);
                        out.write(ackBytes);
                        out.flush();
                    }
                }
            } catch (IOException ignored) {
                // Socket closed during teardown.
            }
        });
        acceptThread.setDaemon(true);
        acceptThread.start();

        Path tmpProject = Files.createTempDirectory("sdk-java-tcp-");
        try {
            Path tsDir = tmpProject.resolve("runtime").resolve("tracestorage");
            Files.createDirectories(tsDir);
            String addr = "127.0.0.1:" + serverSocket.getLocalPort();
            Map<String, Object> desc = new LinkedHashMap<>();
            desc.put("version", 1);
            desc.put("project", tmpProject.toString());
            desc.put("state", "ready");
            desc.put("mode", "receiver");
            desc.put("address", addr);
            desc.put("token", token);
            Files.writeString(tsDir.resolve("receiver.json"), JsonCodec.encode(desc), StandardCharsets.UTF_8);

            ReceiverDescriptor loaded = Transport.readReceiverDescriptor(tmpProject);
            assertEquals(addr, loaded.address(), "loaded receiver address");

            Transport.ResolvedEndpoint ep = Transport.resolveEndpoint(null, tmpProject.toString(), null, EMPTY_ENV);
            assertTrue(ep != null && ep.kind() == Transport.EndpointKind.TCP, "expected TCP endpoint");

            Tracer tracer = new Tracer(TracerConfig.builder()
                    .projectDir(tmpProject.toString())
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());
            tracer.traceVoid("COM-3159", "tcp_emit", () -> {});
            tracer.shutdown();

            assertEquals(1, requests.size(), "expected 1 TCP request");
            ReceivedTcpRequest req = requests.get(0);
            assertEquals(token, req.token(), "TCP token");
            assertEquals(1, req.operations().size(), "TCP operation count");
            assertEquals("COM-3159", req.operations().get(0).get("element_id"), "TCP element_id");
            assertEquals("tcp_emit", req.operations().get(0).get("operation"), "TCP operation");
        } finally {
            serverSocket.close();
            deleteRecursively(tmpProject);
        }
    }

    @SuppressWarnings("unchecked")
    private static void testReceiverDiscoveryHttpIngestUrl() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        Path tmpProject = Files.createTempDirectory("sdk-java-http-disc-");
        try {
            Path tsDir = tmpProject.resolve(".spec-editor").resolve("runtime").resolve("tracestorage");
            Files.createDirectories(tsDir);
            Map<String, Object> desc = new LinkedHashMap<>();
            desc.put("version", 1);
            desc.put("project", tmpProject.toString());
            desc.put("state", "ready");
            desc.put("mode", "receiver");
            desc.put("ingest_url", baseUrl(server));
            desc.put("token", "disc-token");
            Files.writeString(tsDir.resolve("receiver.json"), JsonCodec.encode(desc), StandardCharsets.UTF_8);

            Function<String, String> env = k -> "SPEC_EDITOR_PROJECT".equals(k) ? tmpProject.toString() : null;
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(env)
                    .build());
            assertTrue(tracer.isAttached(), "attached via SPEC_EDITOR_PROJECT receiver.json");
            tracer.traceVoid("COM-3159", "discovered_http_op", () -> {});
            tracer.shutdown();

            assertEquals(1, batches.size(), "expected 1 discovered HTTP batch");
            Map<String, Object> body = JsonCodec.parseObject(batches.get(0).body());
            List<Map<String, Object>> events = (List<Map<String, Object>>) body.get("events");
            assertEquals(1, events.size(), "expected 1 event");
            assertEquals("discovered_http_op", events.get(0).get("operation"), "discovered op");
        } finally {
            server.stop(0);
            deleteRecursively(tmpProject);
        }
    }

    @SuppressWarnings("unchecked")
    private static void testEnvReceiverUrlAndHostDiscovery() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        try {
            Map<String, String> envMap = Map.of(
                    "SPEC_EDITOR_RECEIVER_URL", baseUrl(server),
                    "SPEC_EDITOR_HOST", "env-java-host",
                    "SPEC_EDITOR_TRACE_LEVELS", "COM-3159=debug");
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(envMap::get)
                    .build());
            assertTrue(tracer.isAttached(), "attached via SPEC_EDITOR_RECEIVER_URL");
            assertEquals(TraceLevel.DEBUG, tracer.getTraceLevel("COM-3159"), "env trace level");
            tracer.traceVoid("COM-3159", "env_discovered_op", () -> {});
            tracer.shutdown();

            assertEquals(1, batches.size(), "expected 1 HTTP batch via env URL");
            Map<String, Object> body = JsonCodec.parseObject(batches.get(0).body());
            List<Map<String, Object>> events = (List<Map<String, Object>>) body.get("events");
            assertEquals(2, events.size(), "debug emits op/started and op/finished");
            assertEquals("env-java-host", events.get(1).get("host"), "SPEC_EDITOR_HOST applied");
            assertEquals("sdk-java", events.get(1).get("source"), "source is sdk-java");
        } finally {
            server.stop(0);
        }
    }

    @SuppressWarnings("unchecked")
    private static void testRingBufferOverflowAndTraceLevelFiltering() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        try {
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .receiverUrl(baseUrl(server))
                    .bufferCapacity(3)
                    .batchSize(10)
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());

            tracer.setTraceLevel("COM-OFF", TraceLevel.OFF, 0);
            tracer.traceVoid("COM-OFF", "ignored", () -> {});
            assertEquals(0, tracer.bufferedCount(), "COM-OFF must not buffer");
            assertEquals(1L, tracer.stats().suppressed(), "COM-OFF must increment suppressed");

            tracer.setTraceLevel("COM-DBG", TraceLevel.DEBUG, 0);
            tracer.traceVoid("COM-DBG", "verbose_op", () -> {});
            assertEquals(2, tracer.bufferedCount(), "DEBUG emits op/started + op/finished");

            tracer.emit("COM-3159", "ev1", EventKind.LOG, TraceLevel.INFO, null);
            tracer.emit("COM-3159", "ev2", EventKind.LOG, TraceLevel.INFO, null);
            tracer.emit("COM-3159", "ev3", EventKind.LOG, TraceLevel.INFO, null);
            assertEquals(3, tracer.bufferedCount(), "bounded buffer capacity");
            assertEquals(2L, tracer.stats().dropped(), "2 oldest events dropped");

            tracer.shutdown();

            assertEquals(1, batches.size(), "expected 1 batch");
            Map<String, Object> body = JsonCodec.parseObject(batches.get(0).body());
            List<Map<String, Object>> events = (List<Map<String, Object>>) body.get("events");
            List<String> ops = new ArrayList<>();
            for (Map<String, Object> ev : events) {
                ops.add(String.valueOf(ev.get("operation")));
            }
            assertEquals(List.of("ev1", "ev2", "ev3"), ops, "ring buffer keeps newest 3 events");
        } finally {
            server.stop(0);
        }
    }

    private static void testNdjsonAndUnreachableReceiverSwallowed() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        try {
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .receiverUrl(baseUrl(server))
                    .httpFormat(HttpFormat.NDJSON)
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());
            tracer.emit("COM-3159", "nd1", EventKind.OP_FINISHED, TraceLevel.INFO,
                    new Tracer.EmitOptions().outcome(Outcome.OK).durationMs(1.5));
            tracer.emit("COM-3159", "nd2", EventKind.OP_FINISHED, TraceLevel.INFO,
                    new Tracer.EmitOptions().outcome(Outcome.OK).durationMs(2.5));
            tracer.shutdown();

            assertEquals(1, batches.size(), "expected 1 NDJSON batch");
            ReceivedHttpBatch batch = batches.get(0);
            List<String> ct = batch.headers().get("Content-type");
            if (ct == null) {
                ct = batch.headers().get("Content-Type");
            }
            assertTrue(ct != null && ct.contains("application/x-ndjson"), "NDJSON Content-Type");
            String[] lines = batch.body().trim().split("\n");
            assertEquals(2, lines.length, "2 NDJSON lines");
            Map<String, Object> first = JsonCodec.parseObject(lines[0]);
            assertEquals("nd1", first.get("operation"), "first NDJSON op");

            Tracer broken = new Tracer(TracerConfig.builder()
                    .receiverUrl("http://127.0.0.1:1/api/traces/ingest")
                    .timeoutMs(250)
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());
            String res = broken.trace("COM-3159", "safe_op", () -> "still-works");
            assertEquals("still-works", res, "host app unaffected by unreachable receiver");
            broken.shutdown();
            assertEquals(1L, broken.stats().transportErrors(), "transport error counted");

            assertEquals(
                    "http://127.0.0.1:8765/api/traces/ingest",
                    Transport.normalizeIngestUrl("http://127.0.0.1:8765"),
                    "normalized URL");
        } finally {
            server.stop(0);
        }
    }

    private static void testRecursionGuardSuppressesSelfInstrumentation() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        try {
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .receiverUrl(baseUrl(server))
                    .flushIntervalMs(-1)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());

            AtomicInteger recursiveAttempts = new AtomicInteger();
            Object recursivePayloadValue = new Object() {
                @Override
                public String toString() {
                    recursiveAttempts.incrementAndGet();
                    boolean emitted = tracer.emit("COM-3159", "recursive_emit", EventKind.LOG, TraceLevel.INFO, null);
                    assertTrue(!emitted, "recursive emit during SDK flush must be suppressed");
                    return "safe-string";
                }
            };

            tracer.emit("COM-3159", "outer_event", EventKind.LOG, TraceLevel.INFO,
                    new Tracer.EmitOptions().payload(Map.of("dynamic", recursivePayloadValue)));
            tracer.flush();

            try (AutoCloseable ignored = Tracer.enterSdkScope()) {
                assertTrue(Tracer.isInSdk(), "inside SDK scope");
                try (Tracer.Span nestedSpan = tracer.startSpan("COM-3159", "recursive_span")) {
                    assertTrue(nestedSpan.isNoop(), "recursive startSpan must return noop span");
                }
            }
            assertTrue(!Tracer.isInSdk(), "exited SDK scope");
            tracer.shutdown();

            assertTrue(recursiveAttempts.get() >= 1, "expected recursive toString to run during flush");
            assertTrue(tracer.stats().suppressed() >= 2, "recursive emit and startSpan counted as suppressed");
            assertEquals(1L, tracer.stats().sent(), "only the single outer event is sent");
        } finally {
            server.stop(0);
        }
    }

    @Implements("COM-3159")
    private static final class AnnotatedSampleService {
        @Implements({"COM-3159", "COM-3159.ingest_multilang_op_event"})
        static int compute(Tracer tracer) throws Exception {
            return tracer.implementsElement("COM-3159", "annotated_compute", () -> 99);
        }
    }

    private static void testImplementsAnnotationAndElementWrapper() throws Exception {
        Implements classAnn = AnnotatedSampleService.class.getAnnotation(Implements.class);
        assertTrue(classAnn != null && List.of("COM-3159").equals(List.of(classAnn.value())), "class @Implements");
        Implements methodAnn = AnnotatedSampleService.class
                .getDeclaredMethod("compute", Tracer.class)
                .getAnnotation(Implements.class);
        assertTrue(
                methodAnn != null
                        && List.of("COM-3159", "COM-3159.ingest_multilang_op_event")
                                .equals(List.of(methodAnn.value())),
                "method @Implements");

        try (Tracer tracer = new Tracer(TracerConfig.builder()
                .flushIntervalMs(-1)
                .disableShutdownHook(true)
                .envProvider(EMPTY_ENV)
                .build())) {
            tracer.setTraceLevel("COM-3159", TraceLevel.DEBUG, 60_000);
            assertEquals(TraceLevel.DEBUG, tracer.getTraceLevel("COM-3159"), "set debug");
            tracer.clearTraceLevels();
            assertEquals(TraceLevel.INFO, tracer.getTraceLevel("COM-3159"), "cleared back to default");
            assertEquals(99, AnnotatedSampleService.compute(tracer), "implementsElement result");
        }
    }

    @SuppressWarnings("unchecked")
    private static void testConcurrentThreadTracingAndGracefulShutdown() throws Exception {
        List<ReceivedHttpBatch> batches = Collections.synchronizedList(new ArrayList<>());
        HttpServer server = startHttpServer(batches);
        try {
            Tracer tracer = new Tracer(TracerConfig.builder()
                    .receiverUrl(baseUrl(server))
                    .bufferCapacity(256)
                    .batchSize(32)
                    .flushIntervalMs(20)
                    .disableShutdownHook(true)
                    .envProvider(EMPTY_ENV)
                    .build());

            int workers = 16;
            ExecutorService pool = Executors.newFixedThreadPool(workers);
            CountDownLatch done = new CountDownLatch(workers);
            for (int i = 0; i < workers; i++) {
                pool.submit(() -> {
                    try (Tracer.Span span = tracer.startSpan("COM-3159", "concurrent_op")) {
                        tracer.emit("COM-3159", "concurrent_log", EventKind.LOG, TraceLevel.INFO, null);
                    } finally {
                        done.countDown();
                    }
                });
            }
            assertTrue(done.await(5, TimeUnit.SECONDS), "workers completed");
            pool.shutdown();
            tracer.shutdown();

            int total = 0;
            for (ReceivedHttpBatch b : batches) {
                Map<String, Object> body = JsonCodec.parseObject(b.body());
                List<Map<String, Object>> events = (List<Map<String, Object>>) body.get("events");
                total += events.size();
            }
            assertEquals(workers * 2, total, "all concurrent events delivered");
        } finally {
            server.stop(0);
        }
    }

    private static void deleteRecursively(Path root) {
        try {
            if (!Files.exists(root)) {
                return;
            }
            try (var stream = Files.walk(root)) {
                stream.sorted((a, b) -> b.compareTo(a)).forEach(p -> {
                    try {
                        Files.deleteIfExists(p);
                    } catch (IOException ignored) {
                        // Best-effort cleanup.
                    }
                });
            }
        } catch (IOException ignored) {
            // Best-effort cleanup.
        }
    }
}
