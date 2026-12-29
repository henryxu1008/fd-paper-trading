package io.fdpaper.mobile;

import static androidx.test.espresso.Espresso.onView;
import static androidx.test.espresso.action.ViewActions.click;
import static androidx.test.espresso.matcher.RootMatchers.isDialog;
import static androidx.test.espresso.matcher.ViewMatchers.withText;
import static org.junit.Assert.*;

import android.Manifest;
import android.app.Activity;
import android.app.Instrumentation;
import android.app.Notification;
import android.app.NotificationManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ShortcutInfo;
import android.content.pm.ShortcutManager;
import android.os.SystemClock;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.WebView;
import android.widget.TextView;

import androidx.lifecycle.Lifecycle;
import androidx.test.core.app.ActivityScenario;
import androidx.test.core.app.ApplicationProvider;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.filters.SdkSuppress;
import androidx.test.platform.app.InstrumentationRegistry;
import androidx.test.rule.GrantPermissionRule;
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry;
import androidx.test.runner.lifecycle.Stage;

import org.junit.After;
import org.junit.Before;
import org.junit.Rule;
import org.junit.Test;
import org.junit.runner.RunWith;

import java.net.InetAddress;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Predicate;

import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;

@RunWith(AndroidJUnit4.class)
@SdkSuppress(minSdkVersion = 33)
public class VenueSmokeTest {
    // Run on a disposable emulator. No desktop reverse tunnel or practice account.
    @Rule public final GrantPermissionRule permission =
            GrantPermissionRule.grant(Manifest.permission.POST_NOTIFICATIONS);
    private final Context context = ApplicationProvider.getApplicationContext();
    private final SharedPreferences settings = context.getSharedPreferences("VenueActivity", Context.MODE_PRIVATE);

    @Before @After public void reset() {
        settings.edit().clear().commit();
        Alerts.toggle(context, Venue.SYNTHETIC, false);
    }

    private static void await(ActivityScenario<VenueActivity> scenario, Predicate<VenueActivity> check) {
        await(scenario, "a native venue state", check);
    }

    private static void await(ActivityScenario<VenueActivity> scenario, String label, Predicate<VenueActivity> check) {
        AtomicBoolean ok = new AtomicBoolean(false);
        long deadline = SystemClock.elapsedRealtime() + 20000;
        do {
            scenario.onActivity(activity -> ok.set(check.test(activity)));
            if (ok.get()) return;
            SystemClock.sleep(100);
        } while (SystemClock.elapsedRealtime() < deadline);
        fail("Timed out waiting for " + label);
    }

    private static void assertLockedWindow(ActivityScenario<VenueActivity> scenario) {
        // RESUMED can precede the first focused frame.
        await(scenario, VenueActivity::hasWindowFocus);
        scenario.onActivity(activity -> {
            assertTrue((activity.getWindow().getAttributes().flags & WindowManager.LayoutParams.FLAG_SECURE) != 0);
            assertTrue(activity.findViewById(R.id.unlock).isShown());
            assertFalse(activity.findViewById(R.id.content).isShown());
            assertEquals(0, ((ViewGroup) activity.findViewById(R.id.web_host)).getChildCount());
        });
    }

    private static WebView page(VenueActivity activity) {
        return (WebView) ((ViewGroup) activity.findViewById(R.id.web_host)).getChildAt(0);
    }

    @Test public void protectedColdStartNeverCreatesAnAuthenticatedTab() {
        settings.edit().putBoolean("locked", true).commit();
        Intent alert = ShortcutActivity.open(context, LaunchRoute.notice(Venue.SYNTHETIC));
        try (ActivityScenario<VenueActivity> scenario = ActivityScenario.launch(alert)) {
            assertLockedWindow(scenario);
            scenario.onActivity(activity -> assertEquals("messages", activity.pendingRoute().name));
            // AndroidX's shared EmptyActivity can be finishing from the previous
            // scenario. Keep our own opaque window open until the original
            // activity has actually stopped, then return to that same instance.
            Instrumentation test = InstrumentationRegistry.getInstrumentation();
            AtomicReference<VenueActivity> original = new AtomicReference<>();
            Instrumentation.ActivityMonitor monitor = test.addMonitor(Activity.class.getName(), null, false);
            Activity cover;
            try {
                scenario.onActivity(activity -> {
                    original.set(activity);
                    activity.startActivity(new Intent(activity, Activity.class));
                });
                cover = monitor.waitForActivityWithTimeout(20000);
            } finally {
                test.removeMonitor(monitor);
            }
            assertNotNull("Missing debug lifecycle cover", cover);
            try {
                await(scenario, activity -> cover.hasWindowFocus()
                        && ActivityLifecycleMonitorRegistry.getInstance().getLifecycleStageOf(activity) == Stage.STOPPED);
                scenario.onActivity(activity -> {
                    assertSame(original.get(), activity);
                    assertFalse(activity.active());
                    assertEquals(View.INVISIBLE, activity.findViewById(R.id.content).getVisibility());
                    assertEquals(0, ((ViewGroup) activity.findViewById(R.id.web_host)).getChildCount());
                });
            } finally {
                test.runOnMainSync(cover::finish);
            }
            assertLockedWindow(scenario);
            scenario.onActivity(activity -> {
                assertSame(original.get(), activity);
                assertEquals("messages", activity.pendingRoute().name);
                assertEquals(Stage.RESUMED, ActivityLifecycleMonitorRegistry.getInstance().getLifecycleStageOf(activity));
            });
        }
    }

    private Intent launcherShortcut(String id, String action) {
        ShortcutInfo item = context.getSystemService(ShortcutManager.class).getManifestShortcuts().stream()
                .filter(shortcut -> id.equals(shortcut.getId())).findFirst().orElseThrow(AssertionError::new);
        Intent intent = item.getIntent();
        assertEquals(ShortcutActivity.class.getName(), intent.getComponent().getClassName());
        assertEquals(action, intent.getAction());
        return intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK);
    }

    private static void awaitScreen(ActivityScenario<VenueActivity> scenario, String title) {
        await(scenario, title, activity -> activity.hasWindowFocus() && activity.pendingRoute() == null
                && page(activity) != null && title.equals(page(activity).getTitle()));
    }

    @Test public void coldShortcutWarmLauncherAndNotificationReuseTheSamePendingTab() throws Exception {
        NotificationManager notifications = context.getSystemService(NotificationManager.class);
        Intent quick = launcherShortcut("quick", LaunchRoute.QUICK);
        Intent messages = launcherShortcut("messages", LaunchRoute.MESSAGES);
        AtomicInteger roots = new AtomicInteger();
        AtomicInteger writes = new AtomicInteger();
        try (MockWebServer server = new MockWebServer()) {
            server.start(InetAddress.getByName("127.0.0.1"), Venue.SYNTHETIC.port);
            server.setDispatcher(new okhttp3.mockwebserver.Dispatcher() {
                @Override public MockResponse dispatch(okhttp3.mockwebserver.RecordedRequest request) {
                    if (!"GET".equals(request.getMethod())) writes.incrementAndGet();
                    if (!"/".equals(request.getPath())) return new MockResponse().setResponseCode(404);
                    roots.incrementAndGet();
                    return new MockResponse().setHeader("Content-Type", "text/html").setBody(
                            "<title>Boot</title><script>"
                            + "let calls=0;sessionStorage.pending='original';"
                            + "window.fdPaperNavigate=name=>{history.pushState({},'', '/'+name);"
                            + "document.title=name+':'+(++calls)+':'+sessionStorage.pending;return true};"
                            + "fdPaperNavigation.postMessage('quick');</script>");
                }
            });
            Intent cold = ShortcutActivity.open(context, quick.getAction());
            try (ActivityScenario<VenueActivity> scenario = ActivityScenario.launch(cold)) {
                await(scenario, "loaded before router handshake", activity -> page(activity) != null
                        && "Boot".equals(page(activity).getTitle()) && !activity.findViewById(R.id.connecting).isShown());
                AtomicReference<WebView> original = new AtomicReference<>();
                scenario.onActivity(activity -> {
                    original.set(page(activity));
                    assertEquals("quick", activity.pendingRoute().name);
                    page(activity).evaluateJavascript(
                            "fdPaperNavigation.postMessage('ready');fdPaperNavigation.postMessage('ready')", null);
                });
                awaitScreen(scenario, "quick:1:original");
                scenario.onActivity(activity -> activity.startActivity(messages));
                awaitScreen(scenario, "messages:2:original");
                scenario.onActivity(activity -> activity.startActivity(quick));
                awaitScreen(scenario, "quick:3:original");

                Alerts.toggle(context, Venue.SYNTHETIC, true);
                assertEquals(NoticePolicy.Result.POSTED, new Alerts(context, Venue.SYNTHETIC).post());
                await(scenario, "generic notification", activity -> notifications.getActiveNotifications().length == 1);
                Notification alert = notifications.getActiveNotifications()[0].getNotification();
                assertTrue(alert.contentIntent.isImmutable());
                alert.contentIntent.send();
                awaitScreen(scenario, "messages:4:original");
                scenario.onActivity(activity -> assertSame(original.get(), page(activity)));
                assertEquals(1, roots.get());
                assertEquals(0, writes.get());
            }
        }
    }

    @Test public void offlineFallbackWithHttpSuccessStillRetriesOnlyTheStartupGet() throws Exception {
        AtomicInteger roots = new AtomicInteger();
        AtomicInteger writes = new AtomicInteger();
        CountDownLatch recovered = new CountDownLatch(1);
        try (MockWebServer server = new MockWebServer()) {
            server.start(InetAddress.getByName("127.0.0.1"), Venue.SYNTHETIC.port);
            server.setDispatcher(new okhttp3.mockwebserver.Dispatcher() {
                @Override public MockResponse dispatch(okhttp3.mockwebserver.RecordedRequest request) {
                    if (!"GET".equals(request.getMethod())) writes.incrementAndGet();
                    if (!"/".equals(request.getPath())) return new MockResponse().setResponseCode(404);
                    // A controlling service worker can supply an offline navigation
                    // document with status 200 and without a WebView network error.
                    MockResponse response = new MockResponse().setHeader("Content-Type", "text/html; charset=utf-8")
                            .setHeader("Cache-Control", "no-store");
                    if (roots.incrementAndGet() == 1) {
                        // Deliver the marker after the initial head, as on a slow connection.
                        String head = "<!doctype html><html><head><title>Offline</title>";
                        return response.setBody(head + "<meta name='fd-paper-offline' content='1'></head><p>Retry</p>")
                                .throttleBody(head.length(), 1, TimeUnit.SECONDS);
                    }
                    recovered.countDown();
                    return response.setBody("<title>Recovered</title><p>Connected</p><script>"
                            + "window.fdPaperNavigate=name=>{document.title+=':'+name;return true};"
                            + "fdPaperNavigation.postMessage('ready')</script>");
                }
            });
            Intent launch = ShortcutActivity.open(context, LaunchRoute.MESSAGES);
            try (ActivityScenario<VenueActivity> scenario = ActivityScenario.launch(launch)) {
                await(scenario, "offline document recognition", activity -> activity.findViewById(R.id.retry).isShown());
                scenario.onActivity(activity -> assertTrue(((TextView) activity.findViewById(R.id.help))
                        .getText().toString().contains(context.getString(R.string.reconnecting, 4))));
                assertTrue("No retry of the initial GET", recovered.await(10, TimeUnit.SECONDS));
                await(scenario, "visible recovered page", activity -> page(activity) != null
                        && page(activity).isShown() && "Recovered:messages".equals(page(activity).getTitle())
                        && activity.pendingRoute() == null
                        && !activity.findViewById(R.id.connecting).isShown());
                assertEquals(2, roots.get());
                assertEquals(0, writes.get());
            }
        }
    }

    @Test public void retriesOnlyTheRootAndRequiresConsentBeforeSendingGenericAlerts() throws Exception {
        NotificationManager notifications = context.getSystemService(NotificationManager.class);
        try (MockWebServer server = new MockWebServer()) {
            server.start(InetAddress.getByName("127.0.0.1"), Venue.SYNTHETIC.port);
            server.setDispatcher(new okhttp3.mockwebserver.Dispatcher() {
                private boolean first = true;
                @Override public synchronized MockResponse dispatch(okhttp3.mockwebserver.RecordedRequest request) {
                    if (!"/".equals(request.getPath())) return new MockResponse().setResponseCode(404);
                    if (first) {
                        first = false;
                        return new MockResponse().setResponseCode(503)
                                .setHeader("Content-Type", "text/html").setBody("<p>Unavailable</p>");
                    }
                    return new MockResponse().setHeader("Content-Type", "text/html")
                            .setBody("<title>Ready</title><p>Connected</p><script>setInterval(function(){"
                                    + "window.fdPaperDevice.postMessage('notify')},250)</script>");
                }
            });
            try (ActivityScenario<VenueActivity> scenario = ActivityScenario.launch(VenueActivity.class)) {
                await(scenario, activity -> activity.findViewById(R.id.retry).isShown());
                scenario.onActivity(activity -> {
                    assertEquals(context.getString(R.string.connection_failed),
                            activity.findViewById(R.id.offline).getAccessibilityPaneTitle().toString());
                    assertEquals(View.ACCESSIBILITY_LIVE_REGION_POLITE,
                            activity.findViewById(R.id.help).getAccessibilityLiveRegion());
                });
                var firstRequest = server.takeRequest(5, TimeUnit.SECONDS);
                assertNotNull("WebView must reach the loopback server", firstRequest);
                assertEquals("GET", firstRequest.getMethod());
                assertEquals("/", firstRequest.getPath());
                scenario.onActivity(activity -> activity.findViewById(R.id.retry).performClick());
                await(scenario, activity -> {
                    View child = ((ViewGroup) activity.findViewById(R.id.web_host)).getChildAt(0);
                    return child instanceof WebView && "Ready".equals(((WebView) child).getTitle());
                });
                assertFalse(Alerts.enabled(context, Venue.SYNTHETIC));
                assertEquals(0, notifications.getActiveNotifications().length);
                scenario.onActivity(activity -> activity.findViewById(R.id.alerts).performClick());
                // The activity loses focus while the consent window opens. Wait
                // for the dialog root instead of selecting the activity mid-transition.
                onView(withText(R.string.allow)).inRoot(isDialog()).perform(click());
                await(scenario, activity -> notifications.getActiveNotifications().length == 1);
                scenario.onActivity(activity -> assertEquals(context.getString(R.string.stop_alerts),
                        activity.findViewById(R.id.alerts).getContentDescription().toString()));
                Notification notice = notifications.getActiveNotifications()[0].getNotification();
                assertEquals(Notification.VISIBILITY_SECRET, notice.visibility);
                assertEquals(context.getString(R.string.notice), notice.extras.getString(Notification.EXTRA_TEXT));
                scenario.onActivity(activity -> activity.findViewById(R.id.alerts).performClick());
                await(scenario, activity -> notifications.getActiveNotifications().length == 0);
                assertFalse(Alerts.enabled(context, Venue.SYNTHETIC));
                assertFalse(Alerts.enabled(context, Venue.PUBLIC));
            }
        }
    }

    @Test public void retriesOnlyInForegroundThenConfirmsRedactedDeliveryToTheCurrentPage() throws Exception {
        NotificationManager notifications = context.getSystemService(NotificationManager.class);
        AtomicInteger roots = new AtomicInteger();
        CountDownLatch secondRoot = new CountDownLatch(1);
        String nonce = "0123456789abcdef0123456789abcdef";
        try (MockWebServer server = new MockWebServer()) {
            server.start(InetAddress.getByName("127.0.0.1"), Venue.SYNTHETIC.port);
            server.setDispatcher(new okhttp3.mockwebserver.Dispatcher() {
                @Override public MockResponse dispatch(okhttp3.mockwebserver.RecordedRequest request) {
                    if (!"/".equals(request.getPath()) || !"GET".equals(request.getMethod())) {
                        return new MockResponse().setResponseCode(404);
                    }
                    if (roots.incrementAndGet() == 1) {
                        return new MockResponse().setResponseCode(503)
                                .setHeader("Content-Type", "text/html").setBody("<p>Not ready</p>");
                    }
                    secondRoot.countDown();
                    return new MockResponse().setHeader("Content-Type", "text/html").setBody(
                            "<title>Connected</title><script>"
                            + "function send(){fdPaperDelivery.onmessage=e=>{document.title=e.data;"
                            + "fdPaperDelivery.onmessage=null};fdPaperDelivery.postMessage('notify:" + nonce + "')}"
                            + "const timer=setInterval(()=>{if(document.title.startsWith('muted:'))"
                            + "clearInterval(timer);else send()},250)</script>");
                }
            });
            try (ActivityScenario<VenueActivity> scenario = ActivityScenario.launch(VenueActivity.class)) {
                await(scenario, activity -> activity.hasWindowFocus() && activity.findViewById(R.id.retry).isShown());
                scenario.onActivity(activity -> assertTrue(((TextView) activity.findViewById(R.id.help))
                        .getText().toString().contains(context.getString(R.string.reconnecting, 4))));
                scenario.moveToState(Lifecycle.State.STARTED);
                assertFalse("No automatic requests while hidden", secondRoot.await(5, TimeUnit.SECONDS));
                scenario.moveToState(Lifecycle.State.RESUMED);
                await(scenario, activity -> page(activity) != null && ("muted:" + nonce).equals(page(activity).getTitle()));
                assertEquals(0, notifications.getActiveNotifications().length);
                scenario.onActivity(activity -> {
                    Alerts.toggle(activity, Venue.SYNTHETIC, true);
                    page(activity).evaluateJavascript("clearInterval(timer); send()", null);
                });
                await(scenario, activity -> ("posted:" + nonce).equals(page(activity).getTitle())
                        && notifications.getActiveNotifications().length == 1);
                Notification notice = notifications.getActiveNotifications()[0].getNotification();
                assertEquals(context.getString(R.string.notice), notice.extras.getString(Notification.EXTRA_TEXT));
                assertFalse(notice.extras.toString().contains(nonce));
                assertEquals(2, roots.get());
            }
        }
    }
}
