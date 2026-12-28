package io.fdpaper.mobile;

/** Only a failed bootstrap GET can start another automatic connection. */
final class StartupRetry {
    private static final int[] DELAYS = {4, 12};
    private int retries;

    static boolean eligible(Venue venue, boolean initial, String method, String url, int httpStatus) {
        if (!initial || !"GET".equals(method) || !(venue.origin + "/").equals(url)) return false;
        return switch (httpStatus) {
            case 0, 408, 502, 503, 504 -> true;
            default -> false;
        };
    }

    void reset() { retries = 0; }

    int nextSeconds() {
        return retries < DELAYS.length ? DELAYS[retries++] : 0;
    }
}
