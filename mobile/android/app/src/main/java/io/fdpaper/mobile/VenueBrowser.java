package io.fdpaper.mobile;

import android.annotation.SuppressLint;
import android.content.Context;
import android.graphics.Bitmap;
import android.os.SystemClock;
import android.webkit.CookieManager;
import android.webkit.ServiceWorkerClient;
import android.webkit.ServiceWorkerController;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import androidx.webkit.WebMessageCompat;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import java.io.ByteArrayInputStream;
import java.util.Collections;

/** A tab never changes origin. Switching venues destroys the old sessionStorage. */
final class VenueBrowser extends WebViewClient {
    interface Owner {
        void offline(boolean transientFailure);
        void loaded();
        boolean active();
        LaunchRoute pendingRoute();
        void consumed(LaunchRoute delivered);
    }

    final WebView view;
    final Venue venue;
    private final Owner owner;
    private final NoticePolicy notices = new NoticePolicy();
    private boolean destroyed;
    private boolean online;
    private boolean initial = true;
    private boolean failed;
    private int navigation;
    private int readiness;
    private LaunchRoute sending;

    @SuppressLint("SetJavaScriptEnabled") // The first-party React terminal needs JavaScript.
    VenueBrowser(Context context, Venue venue, Owner owner) {
        this.venue = venue;
        this.owner = owner;
        WebView.setWebContentsDebuggingEnabled(false);
        view = new WebView(context);
        view.setBackgroundColor(0xff0b0e11);
        view.setSaveEnabled(false);
        view.setFilterTouchesWhenObscured(true);
        WebSettings settings = view.getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setGeolocationEnabled(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setDomStorageEnabled(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        settings.setJavaScriptEnabled(true);
        CookieManager.getInstance().setAcceptCookie(false);
        view.setWebViewClient(this);
        // The worker is process-wide. Its client only retains the fixed venue enum.
        restrictWorker(venue);
        if (hasBridge()) {
            Alerts alerts = new Alerts(context, venue);
            listen("fdPaperDevice", false, alerts);
            listen("fdPaperDelivery", true, alerts);
            WebViewCompat.addWebMessageListener(view, "fdPaperNavigation", Collections.singleton(venue.origin),
                    (sender, message, source, topFrame, reply) -> {
                        if (destroyed || failed || sender != view || !topFrame || !venue.allows(source.toString())
                                || message.getType() != WebMessageCompat.TYPE_STRING
                                || !"ready".equals(message.getData())) return;
                        readiness++;
                        dispatch();
                    });
        }
    }

    void dispatch() {
        if (destroyed || failed || sending != null) return;
        LaunchRoute route = owner.pendingRoute();
        if (route == null || !route.available(venue, view.getUrl(),
                owner.active() && view.isShown() && view.hasWindowFocus(), online, readiness > 0)) return;
        int page = navigation;
        int attempt = readiness;
        sending = route;
        // Only the two native constants are inserted. No links, form fields or commands.
        view.evaluateJavascript("typeof window.fdPaperNavigate === 'function' && window.fdPaperNavigate('"
                + route.name + "') === true", accepted -> {
            if (destroyed || failed || page != navigation) return;
            sending = null;
            if ("true".equals(accepted)) owner.consumed(route);
            // A remount or a new tap during evaluation must not be swallowed.
            if (owner.pendingRoute() != route || readiness != attempt) dispatch();
        });
    }

    private void listen(String name, boolean withReply, Alerts alerts) {
        WebViewCompat.addWebMessageListener(view, name, Collections.singleton(venue.origin),
                (sender, message, source, topFrame, reply) -> {
                    if (destroyed || failed || sender != view || message.getType() != WebMessageCompat.TYPE_STRING) return;
                    String receipt = notices.receive(venue, source.toString(), topFrame, message.getData(), withReply,
                            online && sender.isShown() && owner.active(), SystemClock.elapsedRealtime(), alerts);
                    if (receipt != null) reply.postMessage(receipt);
                });
    }

    static boolean hasBridge() {
        return WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER);
    }

    private static void restrictWorker(Venue venue) {
        ServiceWorkerController controller = ServiceWorkerController.getInstance();
        controller.getServiceWorkerWebSettings().setAllowContentAccess(false);
        controller.getServiceWorkerWebSettings().setAllowFileAccess(false);
        controller.setServiceWorkerClient(new ServiceWorkerClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebResourceRequest request) {
                return filter(venue, request);
            }
        });
    }

    private static WebResourceResponse filter(Venue venue, WebResourceRequest request) {
        if (venue.allows(request.getUrl().toString())) return null;
        return new WebResourceResponse("text/plain", "utf-8", 403, "Blocked",
                Collections.emptyMap(), new ByteArrayInputStream(new byte[0]));
    }

    @Override public WebResourceResponse shouldInterceptRequest(WebView sender, WebResourceRequest request) {
        return filter(venue, request);
    }

    @Override public boolean shouldOverrideUrlLoading(WebView sender, WebResourceRequest request) {
        return !venue.allows(request.getUrl().toString());
    }

    @Override public void onPageStarted(WebView sender, String url, Bitmap favicon) {
        online = false;
        readiness = 0;
        sending = null;
        if (++navigation > 1 || !(venue.origin + "/").equals(url)) initial = false;
        if (!destroyed && !venue.allows(url)) {
            sender.stopLoading();
            fail(false);
        }
    }

    // Commit visibility may precede parsing the offline marker. Use the
    // completed main-frame document for this decision, including slow loads.
    @Override public void onPageFinished(WebView sender, String url) {
        if (destroyed || failed || sender != view || !venue.allows(url)) return;
        boolean startup = StartupRetry.eligible(venue, initial, "GET", url, 0);
        if (!startup) {
            loaded(url);
            return;
        }
        // A controlled WebView may receive the Workbox fallback as a successful
        // root navigation. Read one static marker, never the page's contents.
        int page = navigation;
        sender.evaluateJavascript("!!document.querySelector('meta[name=fd-paper-offline]')", offline -> {
            if (destroyed || failed || navigation != page) return;
            initial = false;
            if ("true".equals(offline)) fail(true);
            else if ("false".equals(offline)) loaded(url);
            else fail(false);
        });
    }

    private void loaded(String url) {
        online = !destroyed && !failed && venue.allows(url);
        if (online) {
            owner.loaded();
            dispatch();
        }
    }

    private void fail(boolean transientFailure) {
        if (destroyed || failed) return;
        failed = true;
        online = false;
        owner.offline(transientFailure);
    }

    private boolean startup(WebResourceRequest request, int status) {
        return StartupRetry.eligible(venue, initial, request.getMethod(), request.getUrl().toString(), status);
    }

    @Override public void onReceivedError(WebView sender, WebResourceRequest request, WebResourceError error) {
        if (!request.isForMainFrame()) return;
        boolean transientError = switch (error.getErrorCode()) {
            case ERROR_CONNECT, ERROR_HOST_LOOKUP, ERROR_IO, ERROR_TIMEOUT -> true;
            default -> false;
        };
        fail(transientError && startup(request, 0));
    }

    @Override public void onReceivedHttpError(WebView sender, WebResourceRequest request, WebResourceResponse response) {
        if (request.isForMainFrame()) fail(startup(request, response.getStatusCode()));
    }

    void destroy() {
        destroyed = true;
        view.stopLoading();
        view.destroy();
    }
}
