package io.fdpaper.mobile;

import java.util.regex.Pattern;

/** No page data reaches the notification. Only the delivery bridge echoes a short-lived nonce. */
final class NoticePolicy {
    private static final Pattern DELIVERY = Pattern.compile("notify:[0-9a-f]{32}");
    private long nextAllowed;

    enum Result { POSTED, MUTED, RETRY }

    interface Channel {
        boolean enabled();
        boolean showing();
        Result post();
    }

    /** A null reply means unsupported input or the legacy one-way protocol. */
    String receive(Venue venue, String source, boolean topFrame, String command, boolean withReply,
                   boolean active, long elapsedMillis, Channel channel) {
        if (!topFrame || !venue.allows(source) || command == null) return null;
        if (withReply ? !DELIVERY.matcher(command).matches() : !"notify".equals(command)) return null;
        Result result = deliver(active, elapsedMillis, channel);
        if (!withReply) return null;
        String status = switch (result) {
            case POSTED -> "posted";
            case MUTED -> "muted";
            case RETRY -> "retry";
        };
        return status + command.substring("notify".length());
    }

    private Result deliver(boolean active, long elapsedMillis, Channel channel) {
        if (!active) return Result.RETRY;
        if (!channel.enabled()) return Result.MUTED;
        if (elapsedMillis < nextAllowed) {
            // Do not claim delivery if the previous notification was already dismissed.
            return channel.showing() ? Result.POSTED : Result.RETRY;
        }
        Result result = channel.post();
        if (result == Result.POSTED) nextAllowed = elapsedMillis + 5000;
        return result;
    }
}
