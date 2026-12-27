package com.triedtrueconsulting.securehome;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.Network;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;
import android.text.format.DateFormat;
import android.util.Log;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.nio.charset.StandardCharsets;
import java.util.Date;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * Keeps one quiet connection to the laptop, so that alerts arrive at once, without the
 * internet and with the screen off. The laptop says something every minute. When it
 * doesn't, the person is told, because silence must not look like "all quiet".
 */
public final class AlertService extends Service {
    enum State {
        CONNECTING,
        CONNECTED,
        LOST,
        REMOVED
    }

    private static final String TAG = "SecureHome";
    private static final int SILENCE_MS = 100000;
    private static final int LOST_NOTICE_MS = 180000;
    private static final int CHECK_MS = 900000;
    private static final int RETRY_MIN_MS = 2000;
    private static final int RETRY_MAX_MS = 60000;

    static volatile State state = State.CONNECTING;
    static volatile boolean silent;
    static volatile long lostAt;

    /** The page that is open, if any. */
    static volatile Runnable watcher;

    private final Object pause = new Object();
    private volatile boolean running;
    private volatile HttpURLConnection connection;
    private volatile long heardAt;
    private long lostSince;
    private boolean told;
    private Thread worker;
    private PowerManager.WakeLock awake;
    private WifiFinder wifi;

    /** Away from the farm: Tailscale or the phone's internet came back, or went. */
    private final ConnectivityManager.NetworkCallback internet =
            new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    hurry();
                }

                @Override
                public void onLost(Network network) {
                    if (Laptop.viaAway) {
                        drop();
                    }
                }
            };

    static void start(Context context) {
        if (!Laptop.isPaired(context)) {
            return;
        }
        try {
            context.startForegroundService(new Intent(context, AlertService.class));
        } catch (IllegalStateException error) {
            // Android refuses this in the background until the person allows it
            Log.w(TAG, "Could not start listening", error);
        }
    }

    static void stop(Context context) {
        context.stopService(new Intent(context, AlertService.class));
        state = State.CONNECTING;
        silent = false;
    }

    @Override
    public void onCreate() {
        Notices.makeChannels(this);
        state = State.CONNECTING;
        lostSince = SystemClock.elapsedRealtime();
        awake =
                getSystemService(PowerManager.class)
                        .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "SecureHome:alert");
        awake.setReferenceCounted(false);
        wifi =
                new WifiFinder(this) {
                    @Override
                    public void onAvailable(Network network) {
                        super.onAvailable(network);
                        hurry();
                    }

                    @Override
                    public void onLost(Network network) {
                        super.onLost(network);
                        drop();
                    }
                };
        getSystemService(ConnectivityManager.class).registerDefaultNetworkCallback(internet);
        running = true;
        worker =
                new Thread("alerts") {
                    @Override
                    public void run() {
                        listen();
                    }
                };
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int id) {
        // Android wants this after every start, also when it is already running.
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(
                    Notices.STATUS_ID,
                    Notices.status(this, statusText()),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(Notices.STATUS_ID, Notices.status(this, statusText()));
        }
        if (!Laptop.isPaired(this)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (worker.getState() == Thread.State.NEW) {
            worker.start();
        }
        check();
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        hurry();
        drop();
        getSystemService(AlarmManager.class).cancel(alarm());
        wifi.close();
        getSystemService(ConnectivityManager.class).unregisterNetworkCallback(internet);
        if (state != State.REMOVED) {
            Notices.hideLost(this);
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void listen() {
        int delay = RETRY_MIN_MS;
        while (running) {
            long started = SystemClock.elapsedRealtime();
            try {
                readAlerts();
            } catch (Laptop.Refused refused) {
                if (refused.code == 401 && running) {
                    removed();
                    return;
                }
            } catch (IOException | JSONException error) {
                Log.i(TAG, "Not connected: " + error);
            }
            if (!running) {
                return;
            }
            boolean had = state == State.CONNECTED;
            lost();
            // At once after a working connection, then slower and slower
            delay = had ? RETRY_MIN_MS : Math.min(delay * 2, RETRY_MAX_MS);
            long left = delay - (SystemClock.elapsedRealtime() - started);
            rest(had ? delay : Math.max(left, RETRY_MIN_MS));
        }
    }

    private void readAlerts() throws IOException, JSONException {
        long newest = Laptop.saved(this).getLong("newest", 0);
        connection = Laptop.open(this, "/v1/alerts?after=" + newest, SILENCE_MS);
        try (BufferedReader lines =
                new BufferedReader(
                        new InputStreamReader(
                                connection.getInputStream(), StandardCharsets.UTF_8))) {
            String line;
            while (running && (line = lines.readLine()) != null) {
                heard();
                take(new JSONObject(line));
            }
        } finally {
            drop();
        }
    }

    private void take(JSONObject message) throws JSONException {
        if (message.has("silent")) {
            silent = message.getBoolean("silent");
            changed();
        }
        String away = message.optString("away");
        if (!away.isEmpty() && !away.equals(Laptop.saved(this).getString("away", ""))) {
            Laptop.saved(this).edit().putString("away", away).apply();
        }
        JSONObject alert = message.optJSONObject("alert");
        if (alert != null) {
            // Long enough to show it and start the sound. Not for the laptop's sign of life
            // every minute, which would keep the phone awake for hours a day.
            awake.acquire(10000);
            Notices.show(this, alert, message.optLong("age"));
            // After showing it, so that it comes again if the app is stopped here
            Laptop.saved(this).edit().putLong("newest", alert.getLong("id")).commit();
            changed();
        }
    }

    private void heard() {
        heardAt = SystemClock.elapsedRealtime();
        if (state != State.CONNECTED) {
            state = State.CONNECTED;
            told = false;
            Notices.hideLost(this);
            schedule(CHECK_MS);
            changed();
        }
    }

    private void lost() {
        if (state == State.CONNECTED) {
            state = State.LOST;
            lostAt = System.currentTimeMillis();
            lostSince = SystemClock.elapsedRealtime();
            schedule(LOST_NOTICE_MS);
            changed();
        } else if (state == State.CONNECTING) {
            lostAt = System.currentTimeMillis();
            state = State.LOST;
            schedule(LOST_NOTICE_MS);
            changed();
        }
        check();
    }

    private void removed() {
        state = State.REMOVED;
        Laptop.forget(this);
        Notices.showLost(this, getString(R.string.state_removed));
        changed();
        stopSelf();
    }

    /** Also run by an alarm, because this phone's own timers stop while it sleeps. */
    private synchronized void check() {
        long now = SystemClock.elapsedRealtime();
        if (state == State.CONNECTED) {
            if (now - heardAt > SILENCE_MS) {
                drop();
            }
            schedule(CHECK_MS);
        } else if (state == State.LOST) {
            if (!told && now - lostSince >= LOST_NOTICE_MS) {
                told = true;
                Notices.showLost(this, statusText());
            }
            schedule(told ? CHECK_MS : LOST_NOTICE_MS);
            hurry();
        }
    }

    private void schedule(long delay) {
        getSystemService(AlarmManager.class)
                .setAndAllowWhileIdle(
                        AlarmManager.ELAPSED_REALTIME_WAKEUP,
                        SystemClock.elapsedRealtime() + delay,
                        alarm());
    }

    private PendingIntent alarm() {
        return PendingIntent.getForegroundService(
                this,
                0,
                new Intent(this, AlertService.class),
                PendingIntent.FLAG_IMMUTABLE);
    }

    private void drop() {
        final HttpURLConnection old = connection;
        connection = null;
        if (old == null) {
            return;
        }
        // Closing can use the network, which Android refuses on the main thread.
        new Thread("closing") {
            @Override
            public void run() {
                old.disconnect();
            }
        }.start();
    }

    private void rest(long time) {
        synchronized (pause) {
            try {
                pause.wait(time);
            } catch (InterruptedException ignored) {
                // Try again a little early
            }
        }
    }

    private void hurry() {
        synchronized (pause) {
            pause.notifyAll();
        }
    }

    private void changed() {
        if (running && state != State.REMOVED) {
            Notices.updateStatus(this, statusText());
        }
        Runnable page = watcher;
        if (page != null) {
            page.run();
        }
    }

    private String statusText() {
        switch (state) {
            case CONNECTED:
                return getString(silent ? R.string.state_silent : R.string.status_connected);
            case LOST:
                return getString(R.string.status_lost, time(this, lostAt));
            default:
                return getString(R.string.status_connecting);
        }
    }

    static String time(Context context, long moment) {
        return DateFormat.getTimeFormat(context).format(new Date(moment));
    }
}
