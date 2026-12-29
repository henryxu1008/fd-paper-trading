package io.fdpaper.mobile;

import android.Manifest;
import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.provider.Settings;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.biometric.BiometricManager;
import androidx.biometric.BiometricPrompt;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.fragment.app.FragmentActivity;

/** Native controls live outside the page and cannot be driven by the message bridge. */
public final class VenueActivity extends FragmentActivity implements VenueBrowser.Owner {
    private static final int STRONG = BiometricManager.Authenticators.BIOMETRIC_STRONG;
    private static final String SCREEN = "pending_screen";
    private static final String SITE = "pending_site";
    private AppLock lock;
    private Venue venue;
    private LaunchRoute pending;
    private BiometricPrompt prompt;
    private VenueBrowser browser;
    private FrameLayout host;
    private Button alerts, toggle, selector;
    private AlertDialog dialog;
    private final StartupRetry startup = new StartupRetry();
    private final Runnable reconnect = this::connect;
    private int retrySeconds;

    private final ActivityResultLauncher<String> permission =
            registerForActivityResult(new ActivityResultContracts.RequestPermission(), granted -> {
                if (granted && Alerts.allowed(this)) {
                    Alerts.toggle(this, venue, true);
                    syncButtons();
                } else {
                    settings();
                }
            });

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        setContentView(R.layout.venue);
        ViewCompat.setOnApplyWindowInsetsListener(findViewById(R.id.root), (root, insets) -> {
            Insets inset = insets.getInsets(WindowInsetsCompat.Type.systemBars()
                    | WindowInsetsCompat.Type.displayCutout() | WindowInsetsCompat.Type.ime());
            root.setPadding(inset.left, inset.top, inset.right, inset.bottom);
            return WindowInsetsCompat.CONSUMED;
        });

        lock = new AppLock(getPreferences(MODE_PRIVATE).getBoolean("locked", false));
        venue = getPreferences(MODE_PRIVATE).getBoolean("public", false) ? Venue.PUBLIC : Venue.SYNTHETIC;
        if (savedInstanceState == null) {
            receive(getIntent());
        } else if (venue.name().equals(savedInstanceState.getString(SITE))) {
            pending = LaunchRoute.resolve(savedInstanceState.getString(SCREEN), venue);
        }
        host = findViewById(R.id.web_host);
        alerts = findViewById(R.id.alerts);
        toggle = findViewById(R.id.lock);
        selector = findViewById(R.id.venue);
        toggle.setOnClickListener(v -> authenticate());
        findViewById(R.id.unlock).setOnClickListener(v -> authenticate());
        findViewById(R.id.retry).setOnClickListener(v -> start());
        alerts.setOnClickListener(v -> requestAlerts());
        selector.setOnClickListener(v -> switchVenue());
        prompt = new BiometricPrompt(this, getMainExecutor(), new BiometricPrompt.AuthenticationCallback() {
            @Override public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                lock.authenticated();
                getPreferences(MODE_PRIVATE).edit().putBoolean("locked", lock.enabled()).apply();
                render();
            }

            @Override public void onAuthenticationError(int code, CharSequence message) {
                lock.cancel();
                render();
            }
        });

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override public void handleOnBackPressed() {
                if (active() && host.isShown() && browser != null && browser.view.canGoBack()) browser.view.goBack();
                else finish();
            }
        });
    }

    private void receive(Intent input) {
        if (input.getData() != null || input.getType() != null
                || (input.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return;
        LaunchRoute next = LaunchRoute.resolve(input.getAction(), venue);
        if (next != null) pending = next;
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        receive(intent);
        if (browser != null) browser.dispatch();
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        // A consumed opening action must not run again on rotation.
        if (pending != null) {
            state.putString(SCREEN, pending.action);
            state.putString(SITE, pending.venue.name());
        }
    }

    @Override public LaunchRoute pendingRoute() { return pending; }

    @Override public void consumed(LaunchRoute delivered) {
        if (delivered == pending) pending = null;
    }

    private void authenticate() {
        if (BiometricManager.from(this).canAuthenticate(STRONG) != BiometricManager.BIOMETRIC_SUCCESS) {
            Toast.makeText(this, R.string.unavailable, Toast.LENGTH_LONG).show();
            return;
        }
        AppLock.Request request = lock.begin();
        if (request == null) return;
        int title = switch (request) {
            case ENABLE -> R.string.enable_lock;
            case DISABLE -> R.string.disable_lock;
            case UNLOCK -> R.string.unlock;
        };
        prompt.authenticate(new BiometricPrompt.PromptInfo.Builder()
                .setTitle(getString(title))
                .setDescription(getString(R.string.lock_hint))
                .setAllowedAuthenticators(STRONG)
                .setNegativeButtonText(getString(android.R.string.cancel))
                .build());
    }

    private void switchVenue() {
        if (!active()) return;
        dialog = new AlertDialog.Builder(this).setTitle(R.string.switch_title)
                .setMessage(R.string.switch_hint).setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.switch_venue, (d, which) -> {
                    if (!active()) return;
                    Alerts.dismiss(this);
                    pending = null;
                    venue = venue == Venue.PUBLIC ? Venue.SYNTHETIC : Venue.PUBLIC;
                    getPreferences(MODE_PRIVATE).edit().putBoolean("public", venue == Venue.PUBLIC).apply();
                    syncButtons();
                    start();
                }).show();
    }

    private void requestAlerts() {
        if (!active()) return;
        if (!VenueBrowser.hasBridge()) {
            Toast.makeText(this, R.string.legacy, Toast.LENGTH_LONG).show();
        } else if (Alerts.enabled(this, venue)) {
            Alerts.toggle(this, venue, false);
            syncButtons();
        } else {
            dialog = new AlertDialog.Builder(this).setTitle(R.string.enable_alerts)
                    .setMessage(R.string.alert_hint).setNegativeButton(android.R.string.cancel, null)
                    .setPositiveButton(R.string.allow, (d, which) -> {
                        if (!active()) return;
                        if (Alerts.needsPermission(this)) {
                            permission.launch(Manifest.permission.POST_NOTIFICATIONS);
                        } else if (Alerts.allowed(this)) {
                            Alerts.toggle(this, venue, true);
                            syncButtons();
                        } else {
                            settings();
                        }
                    }).show();
        }
    }

    private void settings() {
        dialog = new AlertDialog.Builder(this).setMessage(R.string.alert_blocked)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.settings, (d, which) -> startActivity(new Intent(
                        Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName()))))
                .show();
    }

    private void syncButtons() {
        if (Alerts.enabled(this, venue) && !Alerts.allowed(this)) Alerts.toggle(this, venue, false);
        boolean enabled = Alerts.enabled(this, venue);
        alerts.setText(enabled ? R.string.alerts_on : R.string.alerts_off);
        toggle.setText(lock.enabled() ? R.string.locked_on : R.string.locked_off);
        selector.setText(venue == Venue.SYNTHETIC ? R.string.synthetic : R.string.quotes);
        alerts.setContentDescription(getString(enabled ? R.string.stop_alerts : R.string.enable_alerts));
        toggle.setContentDescription(getString(lock.enabled() ? R.string.disable_lock : R.string.enable_lock));
        selector.setContentDescription(getString(venue == Venue.SYNTHETIC
                ? R.string.to_public : R.string.to_synthetic));
    }

    @Override public boolean active() { return lock.visible() && !isFinishing() && !isDestroyed(); }

    private void render() {
        if (isFinishing() || isDestroyed()) return;
        boolean visible = active();
        findViewById(R.id.curtain).setVisibility(visible ? View.GONE : View.VISIBLE);
        findViewById(R.id.content).setVisibility(visible ? View.VISIBLE : View.INVISIBLE);
        if (!visible) return;
        syncButtons();
        if (pending != null && !VenueBrowser.hasBridge()) {
            pending = null;
            Toast.makeText(this, R.string.legacy, Toast.LENGTH_LONG).show();
        }
        if (browser == null) start();
        else {
            browser.view.onResume();
            scheduleReconnect();
            browser.dispatch();
        }
    }

    private void start() {
        startup.reset();
        connect();
    }

    private void connect() {
        if (!active()) return;
        retrySeconds = 0;
        closeBrowser();
        findViewById(R.id.offline).setVisibility(View.GONE);
        findViewById(R.id.connecting).setVisibility(View.VISIBLE);
        host.setVisibility(View.VISIBLE);
        browser = new VenueBrowser(this, venue, this);
        host.addView(browser.view);
        browser.view.loadUrl(venue.origin + "/");
    }

    @Override public void loaded() {
        findViewById(R.id.connecting).setVisibility(View.GONE);
    }

    @Override public void offline(boolean transientFailure) {
        retrySeconds = transientFailure ? startup.nextSeconds() : 0;
        findViewById(R.id.connecting).setVisibility(View.GONE);
        String help = getString(R.string.offline, venue.port);
        if (retrySeconds != 0) help += "\n" + getString(R.string.reconnecting, retrySeconds);
        ((TextView) findViewById(R.id.help)).setText(help);
        host.setVisibility(View.GONE);
        findViewById(R.id.offline).setVisibility(View.VISIBLE);
        scheduleReconnect();
    }

    private void scheduleReconnect() {
        host.removeCallbacks(reconnect);
        if (retrySeconds > 0 && active()) host.postDelayed(reconnect, retrySeconds * 1000L);
    }

    private void closeBrowser() {
        host.removeCallbacks(reconnect);
        if (browser == null) return;
        host.removeAllViews();
        browser.destroy();
        browser = null;
    }

    @Override protected void onResume() {
        super.onResume();
        lock.resume();
        render();
    }

    @Override public void onWindowFocusChanged(boolean focused) {
        super.onWindowFocusChanged(focused);
        if (focused && browser != null) browser.dispatch();
    }

    @Override protected void onPause() {
        lock.pause();
        host.removeCallbacks(reconnect);
        render();
        if (dialog != null) dialog.dismiss();
        if (browser != null) browser.view.onPause();
        super.onPause();
    }

    @Override protected void onStop() {
        lock.cancel();
        prompt.cancelAuthentication();
        super.onStop();
    }

    @Override protected void onDestroy() {
        closeBrowser();
        super.onDestroy();
    }
}
