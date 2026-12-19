package io.fdpaper.mobile;

import java.net.URI;
import java.net.URISyntaxException;

/** No caller-provided base URL. Each WebView instance is bound to exactly one origin. */
enum Venue {
    SYNTHETIC(38981), PUBLIC(39081);

    final int port;
    final String origin;

    Venue(int port) {
        this.port = port;
        this.origin = "http://127.0.0.1:" + port;
    }

    boolean allows(String url) {
        if (url == null) return false;
        try {
            URI uri = new URI(url);
            return "http".equals(uri.getScheme()) && ("127.0.0.1:" + port).equals(uri.getRawAuthority());
        } catch (URISyntaxException invalid) {
            return false;
        }
    }
}
