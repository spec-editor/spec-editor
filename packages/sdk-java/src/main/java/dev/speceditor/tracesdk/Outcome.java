// @implements COM-3159
package dev.speceditor.tracesdk;

/**
 * Outcome classification of a traced operation.
 */
public enum Outcome {
    OK("ok"),
    ERROR("error"),
    EMPTY("empty"),
    REFUSED("refused");

    private final String wireName;

    Outcome(String wireName) {
        this.wireName = wireName;
    }

    public String wireName() {
        return wireName;
    }
}
