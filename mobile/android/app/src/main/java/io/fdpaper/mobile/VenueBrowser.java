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
        void offline();
        boolean active();
        void notifyUser();
    }

    final WebView view;
    final Venue venue;
    private final Owner owner;
    private final NoticePolicy notices = new NoticePolicy();
    private boolean destroyed;
    private boolean online;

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
        settings.setJavaScriptEnabled(true);
        CookieManager.getInstance().setAcceptCookie(false);
        view.setWebViewClient(this);
        // The worker is process-wide. Its client only retains the fixed venue enum.
        restrictWorker(venue);
        if (hasBridge()) {
            WebViewCompat.addWebMessageListener(view, "fdPaperDevice", Collections.singleton(venue.origin),
                    (sender, message, source, topFrame, reply) -> {
                        if (destroyed || !online || !sender.isShown()
                                || message.getType() != WebMessageCompat.TYPE_STRING) return;
                        if (notices.accept(venue, source.toString(), topFrame, message.getData(),
                                owner.active(), Alerts.enabled(context, venue), SystemClock.elapsedRealtime())) {
                            owner.notifyUser();
                        }
                    });
        }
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
        if (!destroyed && !venue.allows(url)) {
            sender.stopLoading();
            owner.offline();
        }
    }

    @Override public void onPageCommitVisible(WebView sender, String url) {
        online = !destroyed && venue.allows(url);
    }

    @Override public void onReceivedError(WebView sender, WebResourceRequest request, WebResourceError error) {
        if (!destroyed && request.isForMainFrame()) owner.offline();
    }

    @Override public void onReceivedHttpError(WebView sender, WebResourceRequest request, WebResourceResponse response) {
        if (!destroyed && request.isForMainFrame()) owner.offline();
    }

    void destroy() {
        destroyed = true;
        view.stopLoading();
        view.destroy();
    }
}
