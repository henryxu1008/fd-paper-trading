package io.fdpaper.mobile;

import static androidx.test.espresso.Espresso.onView;
import static androidx.test.espresso.action.ViewActions.click;
import static androidx.test.espresso.matcher.RootMatchers.isDialog;
import static androidx.test.espresso.matcher.ViewMatchers.withText;
import static org.junit.Assert.*;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.SystemClock;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.WebView;

import androidx.lifecycle.Lifecycle;
import androidx.test.core.app.ActivityScenario;
import androidx.test.core.app.ApplicationProvider;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.filters.SdkSuppress;
import androidx.test.rule.GrantPermissionRule;

import org.junit.After;
import org.junit.Before;
import org.junit.Rule;
import org.junit.Test;
import org.junit.runner.RunWith;

import java.net.InetAddress;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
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
        AtomicBoolean ok = new AtomicBoolean(false);
        long deadline = SystemClock.elapsedRealtime() + 20000;
        do {
            scenario.onActivity(activity -> ok.set(check.test(activity)));
            if (ok.get()) return;
            SystemClock.sleep(100);
        } while (SystemClock.elapsedRealtime() < deadline);
        fail("Timed out waiting for a native venue state");
    }

    private static void assertLockedWindow(ActivityScenario<VenueActivity> scenario) {
        // RESUMED can precede the first focused frame. Before AndroidX opens
        // its covering activity, verify the cold-start window is in front.
        await(scenario, VenueActivity::hasWindowFocus);
        scenario.onActivity(activity -> {
            assertTrue((activity.getWindow().getAttributes().flags & WindowManager.LayoutParams.FLAG_SECURE) != 0);
            assertTrue(activity.findViewById(R.id.unlock).isShown());
            assertFalse(activity.findViewById(R.id.content).isShown());
            assertEquals(0, ((ViewGroup) activity.findViewById(R.id.web_host)).getChildCount());
        });
    }

    @Test public void protectedColdStartNeverCreatesAnAuthenticatedTab() {
        settings.edit().putBoolean("locked", true).commit();
        try (ActivityScenario<VenueActivity> scenario = ActivityScenario.launch(VenueActivity.class)) {
            assertLockedWindow(scenario);
            scenario.moveToState(Lifecycle.State.CREATED).moveToState(Lifecycle.State.RESUMED);
            assertLockedWindow(scenario);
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
}
