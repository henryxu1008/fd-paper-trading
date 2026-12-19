package io.fdpaper.mobile;

import static org.junit.Assert.*;

import org.junit.Test;

public class DevicePolicyTest {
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

    @Test public void onlyAcceptsRedactedTopFrameNoticesWhileOptedInAndVisible() {
        NoticePolicy policy = new NoticePolicy();
        Venue venue = Venue.PUBLIC;
        String origin = venue.origin;
        assertFalse(policy.accept(venue, origin, false, "notify", true, true, 100));
        assertFalse(policy.accept(venue, origin, true, "notify", false, true, 100));
        assertFalse(policy.accept(venue, origin, true, "notify", true, false, 100));
        assertFalse(policy.accept(venue, origin, true, "notify:42 BTC", true, true, 100));
        assertFalse(policy.accept(venue, Venue.SYNTHETIC.origin, true, "notify", true, true, 100));
        assertTrue(policy.accept(venue, origin, true, "notify", true, true, 100));
        assertFalse(policy.accept(venue, origin, true, "notify", true, true, 101));
        assertTrue(policy.accept(venue, origin, true, "notify", true, true, 5100));
    }
}
