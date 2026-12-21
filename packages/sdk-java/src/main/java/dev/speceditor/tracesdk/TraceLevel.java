// @implements COM-3159
package dev.speceditor.tracesdk;

import java.util.Locale;

/**
 * Per-element runtime tracing verbosity level.
 */
public enum TraceLevel {
    OFF("off", 0),
    ERROR("error", 1),
    WARN("warn", 2),
    INFO("info", 3),
    DEBUG("debug", 4);

    private final String wireName;
    private final int rank;

    TraceLevel(String wireName, int rank) {
        this.wireName = wireName;
        this.rank = rank;
    }

    public String wireName() {
        return wireName;
    }

    public int rank() {
        return rank;
    }

    public static TraceLevel parse(String raw) {
        if (raw == null) {
            return null;
        }
        String normalized = raw.trim().toLowerCase(Locale.ROOT);
        for (TraceLevel level : values()) {
            if (level.wireName.equals(normalized)) {
                return level;
            }
        }
        return null;
    }
}
