// @implements COM-3159
package dev.speceditor.tracesdk;

/**
 * Wire encoding for HTTP trace ingest requests.
 */
public enum HttpFormat {
    JSON("json"),
    NDJSON("ndjson");

    private final String wireName;

    HttpFormat(String wireName) {
        this.wireName = wireName;
    }

    public String wireName() {
        return wireName;
    }
}
