package io.fdpaper.mobile;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.service.notification.StatusBarNotification;

/** One redacted notification. Never accept a title, body, icon or link from a page. */
final class Alerts implements NoticePolicy.Channel {
    private static final String CHANNEL = "practice";
    private static final int ID = 1;
    private final Context context;
    private final Venue venue;

    Alerts(Context context, Venue venue) {
        this.context = context;
        this.venue = venue;
    }

    private static NotificationManager manager(Context context) {
        return context.getSystemService(NotificationManager.class);
    }

    static boolean needsPermission(Context context) {
        return Build.VERSION.SDK_INT >= 33 &&
                context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED;
    }

    static boolean allowed(Context context) {
        NotificationManager manager = manager(context);
        NotificationChannel channel = manager.getNotificationChannel(CHANNEL);
        return !needsPermission(context) && manager.areNotificationsEnabled()
                && (channel == null || channel.getImportance() != NotificationManager.IMPORTANCE_NONE);
    }

    static boolean enabled(Context context, Venue venue) {
        return context.getSharedPreferences(CHANNEL, Context.MODE_PRIVATE).getBoolean(venue.name(), false);
    }

    static void toggle(Context context, Venue venue, boolean on) {
        if (on) {
            NotificationChannel channel = new NotificationChannel(CHANNEL,
                    context.getString(R.string.channel), NotificationManager.IMPORTANCE_DEFAULT);
            channel.setLockscreenVisibility(Notification.VISIBILITY_SECRET);
            manager(context).createNotificationChannel(channel);
        } else {
            dismiss(context);
        }
        context.getSharedPreferences(CHANNEL, Context.MODE_PRIVATE).edit().putBoolean(venue.name(), on).apply();
    }

    static void dismiss(Context context) {
        manager(context).cancel(ID);
    }

    @Override public boolean enabled() {
        return enabled(context, venue) && allowed(context);
    }

    @Override public boolean showing() {
        for (StatusBarNotification notice : manager(context).getActiveNotifications()) {
            if (notice.getId() == ID && CHANNEL.equals(notice.getNotification().getChannelId())) return true;
        }
        return false;
    }

    @Override public NoticePolicy.Result post() {
        PendingIntent launch = PendingIntent.getActivity(context, 0,
                new Intent(context, VenueActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE);
        Notification notice = new Notification.Builder(context, CHANNEL)
                .setSmallIcon(R.drawable.ic_notice)
                .setContentTitle(context.getString(R.string.app_name))
                .setContentText(context.getString(R.string.notice))
                .setVisibility(Notification.VISIBILITY_SECRET)
                .setContentIntent(launch)
                .setAutoCancel(true)
                .setOnlyAlertOnce(true)
                .build();
        try {
            manager(context).notify(ID, notice);
            return NoticePolicy.Result.POSTED;
        } catch (SecurityException revoked) {
            // Permission can be revoked between the system check and delivery.
            dismiss(context);
            return NoticePolicy.Result.MUTED;
        }
    }
}
