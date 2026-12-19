package io.fdpaper.mobile;

/** There is intentionally no payload channel from a message into a notification. */
final class NoticePolicy {
    private long nextAllowed;

    boolean accept(Venue venue, String source, boolean topFrame, String command,
                   boolean active, boolean optedIn, long elapsedMillis) {
        if (!active || !optedIn || !topFrame || !venue.allows(source)
                || !"notify".equals(command) || elapsedMillis < nextAllowed) return false;
        nextAllowed = elapsedMillis + 5000;
        return true;
    }
}
