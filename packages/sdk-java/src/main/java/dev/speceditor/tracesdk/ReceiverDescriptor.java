// @implements COM-3159
package dev.speceditor.tracesdk;

/**
 * Models runtime/tracestorage/receiver.json discovery descriptor.
 */
public final class ReceiverDescriptor {
    private final int version;
    private final Integer schemaVersion;
    private final String project;
    private final Integer pid;
    private final String state;
    private final String mode;
    private final String address;
    private final String token;
    private final String ingestUrl;
    private final String generation;

    public ReceiverDescriptor(
            int version,
            String project,
            Integer pid,
            String state,
            String mode,
            String address,
            String token,
            String ingestUrl,
            String generation) {
        this(version, null, project, pid, state, mode, address, token, ingestUrl, generation);
    }

    public ReceiverDescriptor(
            int version,
            Integer schemaVersion,
            String project,
            Integer pid,
            String state,
            String mode,
            String address,
            String token,
            String ingestUrl,
            String generation) {
        this.version = version;
        this.schemaVersion = schemaVersion;
        this.project = project;
        this.pid = pid;
        this.state = state;
        this.mode = mode;
        this.address = address;
        this.token = token;
        this.ingestUrl = ingestUrl;
        this.generation = generation;
    }

    public int version() {
        return version;
    }

    public Integer schemaVersion() {
        return schemaVersion;
    }

    public String project() {
        return project;
    }

    public Integer pid() {
        return pid;
    }

    public String state() {
        return state;
    }

    public String mode() {
        return mode;
    }

    public String address() {
        return address;
    }

    public String token() {
        return token;
    }

    public String ingestUrl() {
        return ingestUrl;
    }

    public String generation() {
        return generation;
    }
}
