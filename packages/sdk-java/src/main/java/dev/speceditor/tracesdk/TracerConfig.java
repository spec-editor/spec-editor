// @implements COM-3159
package dev.speceditor.tracesdk;

import java.net.InetAddress;
import java.util.function.Function;

/**
 * Configuration for a {@link Tracer} instance.
 */
public final class TracerConfig {
    private final String receiverUrl;
    private final String token;
    private final String projectDir;
    private final String host;
    private final int bufferCapacity;
    private final int batchSize;
    private final long flushIntervalMs;
    private final int timeoutMs;
    private final TraceLevel defaultLevel;
    private final long levelCacheTtlMs;
    private final HttpFormat httpFormat;
    private final boolean disableShutdownHook;
    private final Function<String, String> envProvider;

    private TracerConfig(Builder builder) {
        this.envProvider = builder.envProvider != null ? builder.envProvider : System::getenv;
        this.receiverUrl = builder.receiverUrl;
        this.token = builder.token;
        this.projectDir = builder.projectDir;
        this.host = resolveHost(builder.host, this.envProvider);
        this.bufferCapacity = Math.max(1, builder.bufferCapacity);
        this.batchSize = Math.min(Transport.MAX_BATCH_SIZE, Math.max(1, builder.batchSize));
        this.flushIntervalMs = builder.flushIntervalMs;
        this.timeoutMs = builder.timeoutMs > 0 ? builder.timeoutMs : 2000;
        this.defaultLevel = builder.defaultLevel != null ? builder.defaultLevel : TraceLevel.INFO;
        this.levelCacheTtlMs = builder.levelCacheTtlMs;
        this.httpFormat = builder.httpFormat != null ? builder.httpFormat : HttpFormat.JSON;
        this.disableShutdownHook = builder.disableShutdownHook;
    }

    private static String resolveHost(String configuredHost, Function<String, String> envProvider) {
        if (configuredHost != null && !configuredHost.trim().isEmpty()) {
            return configuredHost.trim();
        }
        String envHost = envProvider.apply("SPEC_EDITOR_HOST");
        if (envHost != null && !envHost.trim().isEmpty()) {
            return envHost.trim();
        }
        return defaultHostname();
    }

    private static String defaultHostname() {
        try {
            String name = InetAddress.getLocalHost().getHostName();
            if (name != null && !name.isEmpty()) {
                return name;
            }
        } catch (Exception ignored) {
            // Fall back to localhost when hostname resolution is unavailable.
        }
        return "localhost";
    }

    public static Builder builder() {
        return new Builder();
    }

    public static TracerConfig defaults() {
        return new Builder().build();
    }

    public String receiverUrl() {
        return receiverUrl;
    }

    public String token() {
        return token;
    }

    public String projectDir() {
        return projectDir;
    }

    public String host() {
        return host;
    }

    public int bufferCapacity() {
        return bufferCapacity;
    }

    public int batchSize() {
        return batchSize;
    }

    public long flushIntervalMs() {
        return flushIntervalMs;
    }

    public int timeoutMs() {
        return timeoutMs;
    }

    public TraceLevel defaultLevel() {
        return defaultLevel;
    }

    public long levelCacheTtlMs() {
        return levelCacheTtlMs;
    }

    public HttpFormat httpFormat() {
        return httpFormat;
    }

    public boolean disableShutdownHook() {
        return disableShutdownHook;
    }

    public Function<String, String> envProvider() {
        return envProvider;
    }

    public static final class Builder {
        private String receiverUrl;
        private String token;
        private String projectDir;
        private String host;
        private int bufferCapacity = 1024;
        private int batchSize = 64;
        private long flushIntervalMs = 250;
        private int timeoutMs = 2000;
        private TraceLevel defaultLevel = TraceLevel.INFO;
        private long levelCacheTtlMs = 5000;
        private HttpFormat httpFormat = HttpFormat.JSON;
        private boolean disableShutdownHook = false;
        private Function<String, String> envProvider = System::getenv;

        public Builder receiverUrl(String receiverUrl) {
            this.receiverUrl = receiverUrl;
            return this;
        }

        public Builder token(String token) {
            this.token = token;
            return this;
        }

        public Builder projectDir(String projectDir) {
            this.projectDir = projectDir;
            return this;
        }

        public Builder host(String host) {
            this.host = host;
            return this;
        }

        public Builder bufferCapacity(int bufferCapacity) {
            this.bufferCapacity = bufferCapacity;
            return this;
        }

        public Builder batchSize(int batchSize) {
            this.batchSize = batchSize;
            return this;
        }

        public Builder flushIntervalMs(long flushIntervalMs) {
            this.flushIntervalMs = flushIntervalMs;
            return this;
        }

        public Builder timeoutMs(int timeoutMs) {
            this.timeoutMs = timeoutMs;
            return this;
        }

        public Builder defaultLevel(TraceLevel defaultLevel) {
            this.defaultLevel = defaultLevel;
            return this;
        }

        public Builder levelCacheTtlMs(long levelCacheTtlMs) {
            this.levelCacheTtlMs = levelCacheTtlMs;
            return this;
        }

        public Builder httpFormat(HttpFormat httpFormat) {
            this.httpFormat = httpFormat;
            return this;
        }

        public Builder disableShutdownHook(boolean disableShutdownHook) {
            this.disableShutdownHook = disableShutdownHook;
            return this;
        }

        public Builder envProvider(Function<String, String> envProvider) {
            this.envProvider = envProvider;
            return this;
        }

        public TracerConfig build() {
            return new TracerConfig(this);
        }
    }
}
