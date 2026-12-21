// @implements COM-3159
package dev.speceditor.tracesdk;

/**
 * Lifecycle stage of a canonical runtime trace event.
 */
public enum EventKind {
    OP_STARTED("op/started"),
    OP_FINISHED("op/finished"),
    OP_FAILED("op/failed"),
    LOG("log");

    private final String wireName;

    EventKind(String wireName) {
        this.wireName = wireName;
    }

    public String wireName() {
        return wireName;
    }
}
