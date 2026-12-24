package com.triedtrueconsulting.securehome;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.media.AudioAttributes;
import android.net.Uri;
import android.os.SystemClock;
import java.util.Arrays;
import org.json.JSONException;
import org.json.JSONObject;

/** Shows alerts as notifications, each with the right sound. */
final class Notices {
    static final int STATUS_ID = 1;
    private static final int LOST_ID = 2;

    static final String ALERT = "alert";
    static final String URGENT = "urgent";
    static final String URGENT_ALWAYS = "urgent_always";
    static final String QUIET = "quiet";
    static final String LOST = "lost";
    static final String STATUS = "status";

    /** Older than this when it arrives, an alert is shown without a sound. */
    private static final int LATE_SECONDS = 600;

    private static final int LATE_URGENT_SECONDS = 3600;

    /** Several sensors often notice the same thing. One chime is enough for them all. */
    private static final int CHIME_GAP_MS = 20000;

    static long lastChime = -CHIME_GAP_MS;

    private Notices() {}

    private static NotificationManager manager(Context context) {
        return context.getSystemService(NotificationManager.class);
    }

    /** Safe to repeat. Android keeps what the person changed. */
    static void makeChannels(Context context) {
        int notice = AudioAttributes.USAGE_NOTIFICATION_EVENT;
        NotificationChannel alert =
                channel(context, ALERT, R.string.channel_alert, NotificationManager.IMPORTANCE_HIGH);
        alert.setSound(sound(context, R.raw.notice), attributes(notice));
        alert.setVibrationPattern(new long[] {0, 120, 120, 120});
        NotificationChannel urgent =
                channel(context, URGENT, R.string.channel_urgent, NotificationManager.IMPORTANCE_HIGH);
        urgent.setSound(sound(context, R.raw.urgent), attributes(notice));
        NotificationChannel always =
                channel(
                        context,
                        URGENT_ALWAYS,
                        R.string.channel_urgent_always,
                        NotificationManager.IMPORTANCE_HIGH);
        // Alarms are heard in silent mode, at the alarm volume.
        always.setSound(sound(context, R.raw.urgent), attributes(AudioAttributes.USAGE_ALARM));
        for (NotificationChannel one : new NotificationChannel[] {urgent, always}) {
            one.setVibrationPattern(new long[] {0, 300, 150, 300, 150, 500});
        }
        NotificationChannel quiet =
                channel(context, QUIET, R.string.channel_quiet, NotificationManager.IMPORTANCE_LOW);
        NotificationChannel lost =
                channel(context, LOST, R.string.channel_lost, NotificationManager.IMPORTANCE_DEFAULT);
        lost.setSound(sound(context, R.raw.lost), attributes(notice));
        NotificationChannel status =
                channel(context, STATUS, R.string.channel_status, NotificationManager.IMPORTANCE_LOW);
        status.setShowBadge(false);
        manager(context)
                .createNotificationChannels(
                        Arrays.asList(alert, urgent, always, quiet, lost, status));
    }

    private static NotificationChannel channel(Context context, String id, int name, int level) {
        NotificationChannel channel =
                new NotificationChannel(id, context.getString(name), level);
        channel.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        return channel;
    }

    private static AudioAttributes attributes(int usage) {
        return new AudioAttributes.Builder()
                .setUsage(usage)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build();
    }

    static Uri sound(Context context, int resource) {
        // By name, because numbers can change in an update and channels keep the address.
        return Uri.parse(
                ContentResolver.SCHEME_ANDROID_RESOURCE
                        + "://"
                        + context.getPackageName()
                        + "/raw/"
                        + context.getResources().getResourceEntryName(resource));
    }

    /** Show one alert. age is how many seconds ago the laptop sent it. */
    static void show(Context context, JSONObject alert, long age) throws JSONException {
        boolean urgent = alert.optBoolean("urgent");
        String camera = alert.isNull("camera") ? null : alert.optString("camera");
        long id = alert.getLong("id");
        Intent open = new Intent(context, MainActivity.class).setAction("alert " + id);
        open.putExtra(MainActivity.CAMERA, camera);
        open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        String text = alert.getString("text");
        Notification.Builder notice =
                new Notification.Builder(context, channelFor(context, alert, age))
                        .setSmallIcon(R.drawable.logo)
                        .setContentTitle(alert.getString("title"))
                        .setContentText(text)
                        .setStyle(new Notification.BigTextStyle().bigText(text))
                        .setWhen(System.currentTimeMillis() - age * 1000)
                        .setShowWhen(true)
                        .setAutoCancel(true)
                        .setCategory(Notification.CATEGORY_EVENT)
                        .setContentIntent(pending(context, open));
        if (urgent) {
            notice.setColor(context.getColor(R.color.alert));
        }
        manager(context).notify("alert", (int) (id % Integer.MAX_VALUE), notice.build());
    }

    private static String channelFor(Context context, JSONObject alert, long age) {
        boolean urgent = alert.optBoolean("urgent");
        long now = SystemClock.elapsedRealtime();
        if (alert.optBoolean("quiet") || age > (urgent ? LATE_URGENT_SECONDS : LATE_SECONDS)) {
            return QUIET;
        }
        if (urgent) {
            lastChime = now;
            return urgentAlways(context) ? URGENT_ALWAYS : URGENT;
        }
        if (now - lastChime < CHIME_GAP_MS) {
            return QUIET;
        }
        lastChime = now;
        return ALERT;
    }

    static boolean urgentAlways(Context context) {
        return Laptop.saved(context).getBoolean("urgent_always", false);
    }

    static void showLost(Context context, String text) {
        Notification notice =
                new Notification.Builder(context, LOST)
                        .setSmallIcon(R.drawable.logo)
                        .setContentTitle(context.getString(R.string.lost_title))
                        .setContentText(text)
                        .setStyle(new Notification.BigTextStyle().bigText(text))
                        .setAutoCancel(true)
                        .setContentIntent(home(context))
                        .build();
        manager(context).notify(LOST_ID, notice);
    }

    static void hideLost(Context context) {
        manager(context).cancel(LOST_ID);
    }

    /** The line that stays while the app listens. */
    static Notification status(Context context, String text) {
        return new Notification.Builder(context, STATUS)
                .setSmallIcon(R.drawable.logo)
                .setContentTitle(text)
                .setOngoing(true)
                .setShowWhen(false)
                .setCategory(Notification.CATEGORY_SERVICE)
                .setContentIntent(home(context))
                .build();
    }

    static void updateStatus(Context context, String text) {
        manager(context).notify(STATUS_ID, status(context, text));
    }

    private static PendingIntent home(Context context) {
        return pending(context, new Intent(context, MainActivity.class));
    }

    private static PendingIntent pending(Context context, Intent intent) {
        return PendingIntent.getActivity(
                context,
                0,
                intent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }
}
