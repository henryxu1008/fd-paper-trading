package io.fdpaper.mobile;

/** Only an active biometric request can unlock or change the persistent lock setting. */
final class AppLock {
    enum Request { ENABLE, UNLOCK, DISABLE }

    private boolean enabled;
    private boolean locked;
    private boolean resumed;
    private Request pending;

    AppLock(boolean enabled) {
        this.enabled = enabled;
        this.locked = enabled;
    }

    void resume() { resumed = true; }
    void pause() {
        resumed = false;
        locked = enabled;
    }

    boolean visible() { return resumed && !locked; }
    boolean enabled() { return enabled; }
    void cancel() { pending = null; }

    Request begin() {
        if (!resumed || pending != null) return null;
        pending = locked ? Request.UNLOCK : enabled ? Request.DISABLE : Request.ENABLE;
        return pending;
    }

    void authenticated() {
        if (pending == null) return;
        enabled = pending != Request.DISABLE;
        locked = false;
        pending = null;
    }
}
