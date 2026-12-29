package io.fdpaper.mobile;

import static org.junit.Assert.*;

import org.junit.Test;

public class DevicePolicyTest {
    @Test public void acceptsOnlyFixedScreensAndNeverRedirectsAStaleNoticeAcrossVenues() {
        for (Venue venue : Venue.values()) {
            assertEquals("quick", LaunchRoute.resolve(LaunchRoute.QUICK, venue).name);
            assertEquals("messages", LaunchRoute.resolve(LaunchRoute.MESSAGES, venue).name);
            assertEquals("messages", LaunchRoute.resolve(LaunchRoute.notice(venue), venue).name);
            assertFalse(LaunchRoute.shortcut(LaunchRoute.notice(venue)));
            for (String action : new String[] {null, "", "quick", "javascript:void(0)", "/messages",
                    "https://example.org", LaunchRoute.QUICK + "?side=buy", LaunchRoute.MESSAGES + "#order"}) {
                assertFalse(LaunchRoute.shortcut(action));
                assertNull(LaunchRoute.resolve(action, venue));
            }
        }
        assertNull(LaunchRoute.resolve(LaunchRoute.notice(Venue.PUBLIC), Venue.SYNTHETIC));
        assertNull(LaunchRoute.resolve(LaunchRoute.notice(Venue.SYNTHETIC), Venue.PUBLIC));
    }

    @Test public void deliveryNeedsTheOriginalTabAnUnlockedForegroundAndAReadyRouter() {
        Venue venue = Venue.SYNTHETIC;
        String url = venue.origin + "/orders";
        LaunchRoute request = LaunchRoute.resolve(LaunchRoute.QUICK, venue);
        assertFalse(request.available(venue, url, true, true, false));
        assertFalse(request.available(venue, url, true, false, true));
        assertFalse(request.available(Venue.PUBLIC, Venue.PUBLIC.origin, true, true, true));
        assertFalse(request.available(venue, Venue.PUBLIC.origin, true, true, true));
        assertFalse(request.available(venue, null, true, true, true));
        AppLock lock = new AppLock(true);
        lock.resume();
        assertFalse(request.available(venue, url, lock.visible(), true, true));
        assertEquals(AppLock.Request.UNLOCK, lock.begin());
        lock.authenticated();
        assertTrue(request.available(venue, url, lock.visible(), true, true));
        lock.pause();
        lock.resume();
        assertFalse(request.available(venue, url, lock.visible(), true, true));
    }

    @Test public void bindsEachTabToAnExactLoopbackAuthority() {
        assertTrue(Venue.SYNTHETIC.allows("http://127.0.0.1:38981/trade/BTCUSDT?side=buy"));
        assertTrue(Venue.PUBLIC.allows("http://127.0.0.1:39081"));
        for (String url : new String[]{
                null, "//127.0.0.1:38981/", "https://127.0.0.1:38981/", "http://127.0.0.1:39081/",
                "http://localhost:38981/", "http://127.0.0.1:38981@elsewhere.invalid/",
                "http://user@127.0.0.1:38981/", "http://127.0.0.1:389810/", "file:///local",
                "http://127.0.0.1:38981\\@elsewhere.invalid/", "javascript:void(0)", "data:text/plain,test"
        }) assertFalse(url, Venue.SYNTHETIC.allows(url));
    }

    @Test public void cannotRevealALockedTabAfterBackgroundOrCancelledPrompt() {
        AppLock lock = new AppLock(true);
        lock.resume();
        assertFalse(lock.visible());
        assertEquals(AppLock.Request.UNLOCK, lock.begin());
        assertNull(lock.begin());
        lock.cancel();
        lock.authenticated();
        assertFalse(lock.visible());
        assertEquals(AppLock.Request.UNLOCK, lock.begin());
        lock.authenticated();
        assertTrue(lock.visible());
        lock.pause();
        assertFalse(lock.visible());
        lock.resume();
        assertFalse(lock.visible());
    }

    @Test public void requiresBiometricsForBothSettingChanges() {
        AppLock lock = new AppLock(false);
        assertFalse(lock.visible());
        lock.resume();
        assertTrue(lock.visible());
        assertEquals(AppLock.Request.ENABLE, lock.begin());
        assertFalse(lock.enabled());
        lock.authenticated();
        assertTrue(lock.enabled());
        assertEquals(AppLock.Request.DISABLE, lock.begin());
        lock.pause();
        lock.cancel();
        lock.authenticated();
        lock.resume();
        assertTrue(lock.enabled());
        assertFalse(lock.visible());
        assertEquals(AppLock.Request.UNLOCK, lock.begin());
        lock.authenticated();
        assertEquals(AppLock.Request.DISABLE, lock.begin());
        lock.authenticated();
        assertFalse(lock.enabled());
    }

    private static final class Channel implements NoticePolicy.Channel {
        int sends;
        boolean consent;
        boolean showing;
        NoticePolicy.Result result = NoticePolicy.Result.POSTED;

        @Override public boolean enabled() { return consent; }
        @Override public boolean showing() { return showing; }
        @Override public NoticePolicy.Result post() {
            sends++;
            return result;
        }
    }

    @Test public void onlyAcceptsRedactedTopFrameNoticesWhileOptedInAndVisible() {
        NoticePolicy policy = new NoticePolicy();
        Venue venue = Venue.PUBLIC;
        String origin = venue.origin;
        Channel channel = new Channel();
        assertNull(policy.receive(venue, origin, true, "notify", false, true, 100, channel));
        channel.consent = true;
        assertNull(policy.receive(venue, origin, false, "notify", false, true, 100, channel));
        assertNull(policy.receive(venue, origin, true, "notify", false, false, 100, channel));
        assertNull(policy.receive(venue, origin, true, "notify:42 BTC", false, true, 100, channel));
        assertNull(policy.receive(venue, Venue.SYNTHETIC.origin, true, "notify", false, true, 100, channel));
        assertEquals(0, channel.sends);
        assertNull(policy.receive(venue, origin, true, "notify", false, true, 100, channel));
        assertNull(policy.receive(venue, origin, true, "notify", false, true, 101, channel));
        assertEquals(1, channel.sends);
        assertNull(policy.receive(venue, origin, true, "notify", false, true, 5100, channel));
        assertEquals(2, channel.sends);
    }

    @Test public void confirmsSubmissionOrCoalescingButDoesNotConsumeFailedDeliveries() {
        NoticePolicy policy = new NoticePolicy();
        Venue venue = Venue.SYNTHETIC;
        String origin = venue.origin;
        String nonce = ":0123456789abcdef0123456789abcdef";
        String signal = "notify" + nonce;
        Channel channel = new Channel();
        assertEquals("muted" + nonce, policy.receive(venue, origin, true, signal, true, true, 100, channel));
        channel.consent = true;
        for (String input : new String[]{null, "notify", "notify:acct", signal + "0", signal + "\n", "order" + nonce}) {
            assertNull(policy.receive(venue, origin, true, input, true, true, 100, channel));
        }
        assertNull(policy.receive(venue, origin, false, signal, true, true, 100, channel));
        assertNull(policy.receive(venue, origin, true, signal, false, true, 100, channel));
        assertNull(policy.receive(venue, Venue.PUBLIC.origin, true, signal, true, true, 100, channel));
        assertEquals("retry" + nonce, policy.receive(venue, origin, true, signal, true, false, 100, channel));
        assertEquals(0, channel.sends);
        channel.result = NoticePolicy.Result.MUTED;
        assertEquals("muted" + nonce, policy.receive(venue, origin, true, signal, true, true, 100, channel));
        channel.result = NoticePolicy.Result.POSTED;
        assertEquals("posted" + nonce, policy.receive(venue, origin, true, signal, true, true, 101, channel));
        channel.showing = true;
        assertEquals("posted" + nonce, policy.receive(venue, origin, true, signal, true, true, 200, channel));
        channel.showing = false;
        assertEquals("retry" + nonce, policy.receive(venue, origin, true, signal, true, true, 5100, channel));
        assertEquals(2, channel.sends);
        assertEquals("posted" + nonce, policy.receive(venue, origin, true, signal, true, true, 5101, channel));
        assertEquals(3, channel.sends);
    }

    @Test public void reconnectsOnlyTheOriginalGetAfterTransientFailuresAndStopsAfterTwoRetries() {
        Venue venue = Venue.SYNTHETIC;
        String home = venue.origin + "/";
        for (int status : new int[]{0, 408, 502, 503, 504}) {
            assertTrue(StartupRetry.eligible(venue, true, "GET", home, status));
            assertFalse(StartupRetry.eligible(venue, false, "GET", home, status));
            assertFalse(StartupRetry.eligible(venue, true, "POST", home, status));
            assertFalse(StartupRetry.eligible(venue, true, "GET", home + "orders", status));
            assertFalse(StartupRetry.eligible(venue, true, "GET", home + "?from=order", status));
            assertFalse(StartupRetry.eligible(Venue.PUBLIC, true, "GET", home, status));
        }
        for (int status : new int[]{400, 401, 403, 404, 429, 500}) {
            assertFalse(StartupRetry.eligible(venue, true, "GET", home, status));
        }
        StartupRetry retry = new StartupRetry();
        assertEquals(4, retry.nextSeconds());
        assertEquals(12, retry.nextSeconds());
        assertEquals(0, retry.nextSeconds());
        assertEquals(0, retry.nextSeconds());
        retry.reset();
        assertEquals(4, retry.nextSeconds());
    }
}
