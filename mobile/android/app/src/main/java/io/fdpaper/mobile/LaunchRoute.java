package io.fdpaper.mobile;

/** A one-use request to show a screen. Only fixed names can reach the router. */
final class LaunchRoute {
    static final String QUICK = "io.fdpaper.mobile.QUICK";
    static final String MESSAGES = "io.fdpaper.mobile.MESSAGES";

    final Venue venue;
    final String name;
    final String action;

    private LaunchRoute(Venue venue, String name, String action) {
        this.venue = venue;
        this.name = name;
        this.action = action;
    }

    static boolean shortcut(String action) {
        return QUICK.equals(action) || MESSAGES.equals(action);
    }

    static String notice(Venue venue) {
        return "io.fdpaper.mobile.NOTICE." + venue.name();
    }

    static LaunchRoute resolve(String action, Venue selected) {
        if (QUICK.equals(action)) return new LaunchRoute(selected, "quick", QUICK);
        if (MESSAGES.equals(action)) return new LaunchRoute(selected, "messages", MESSAGES);
        if (notice(selected).equals(action)) return new LaunchRoute(selected, "messages", notice(selected));
        return null;
    }

    boolean available(Venue current, String url, boolean visible, boolean online, boolean ready) {
        return venue == current && visible && online && ready && current.allows(url);
    }
}
