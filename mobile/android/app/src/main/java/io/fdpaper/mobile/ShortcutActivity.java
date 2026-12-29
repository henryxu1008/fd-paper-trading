package io.fdpaper.mobile;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;

/** Only the launcher shortcuts use this disposable task. Notifications open the app directly. */
public final class ShortcutActivity extends Activity {
    static Intent open(Context context, String action) {
        return new Intent(context, VenueActivity.class).setAction(action).addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        Intent input = getIntent();
        if (state == null && input.getData() == null && input.getType() == null
                && LaunchRoute.shortcut(input.getAction())) {
            // Do not forward URI, extras, clip data, flags, or the caller's component.
            startActivity(open(this, input.getAction()));
        }
        finish();
    }
}
