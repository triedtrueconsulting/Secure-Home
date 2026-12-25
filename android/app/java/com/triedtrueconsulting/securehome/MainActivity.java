package com.triedtrueconsulting.securehome;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.NotificationManager;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.KeyEvent;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.Switch;
import android.widget.TextView;
import java.io.IOException;
import java.security.GeneralSecurityException;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The first page: the cameras, the latest alerts and recordings. Or how to connect. */
public final class MainActivity extends Activity {
    static final String CAMERA = "camera";

    private static final int REFRESH_MS = 20000;
    private static final int LONG_AGO_MS = 72000000; // 20 hours

    private final Handler main = new Handler(Looper.getMainLooper());
    private Pictures pictures;
    private boolean visible;
    private boolean paired;
    private boolean loading;
    private String drawn = "";
    private String openCamera;
    private MediaPlayer sample;

    private final Runnable refresh =
            new Runnable() {
                @Override
                public void run() {
                    main.removeCallbacks(this);
                    if (visible && paired) {
                        load();
                        main.postDelayed(this, REFRESH_MS);
                    }
                }
            };

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        Notices.makeChannels(this);
        pictures = new Pictures(getApplicationContext());
        if (state == null) {
            openCamera = getIntent().getStringExtra(CAMERA);
        }
        showPage();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        openCamera = intent.getStringExtra(CAMERA);
    }

    @Override
    protected void onResume() {
        super.onResume();
        visible = true;
        if (paired != Laptop.isPaired(this)) {
            showPage();
        }
        AlertService.start(this);
        AlertService.watcher =
                new Runnable() {
                    @Override
                    public void run() {
                        main.post(changed);
                    }
                };
        changed.run();
    }

    @Override
    protected void onPause() {
        visible = false;
        AlertService.watcher = null;
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        pictures.close();
        silence();
        super.onDestroy();
    }

    /** The alert service has news. */
    private final Runnable changed =
            new Runnable() {
                @Override
                public void run() {
                    if (paired && AlertService.state != AlertService.State.REMOVED) {
                        showState();
                        showAllow();
                        refresh.run();
                    } else if (paired) {
                        showPage();
                    }
                }
            };

    private void showPage() {
        paired = Laptop.isPaired(this);
        drawn = "";
        if (paired) {
            setContentView(R.layout.main);
            setUpHome();
        } else {
            setContentView(R.layout.pair);
            setUpPairing();
        }
    }

    // Connecting

    private void setUpPairing() {
        final EditText address = findViewById(R.id.address);
        final EditText code = findViewById(R.id.code);
        address.setText(Laptop.saved(this).getString("address", Laptop.USUAL_ADDRESS));
        if (AlertService.state == AlertService.State.REMOVED) {
            problem(getString(R.string.state_removed));
        }
        onClick(
                R.id.wifi,
                new Runnable() {
                    @Override
                    public void run() {
                        startActivity(new Intent(Settings.ACTION_WIFI_SETTINGS));
                    }
                });
        final Runnable connect =
                new Runnable() {
                    @Override
                    public void run() {
                        connect(address.getText().toString().trim(), code.getText().toString());
                    }
                };
        onClick(R.id.connect, connect);
        code.setOnEditorActionListener(
                new TextView.OnEditorActionListener() {
                    @Override
                    public boolean onEditorAction(TextView view, int action, KeyEvent event) {
                        connect.run();
                        return true;
                    }
                });
    }

    private void connect(final String address, final String code) {
        if (!address.matches("[A-Za-z0-9.-]+")
                || Laptop.plainCode(code).length() != Laptop.CODE_LENGTH) {
            problem(getString(R.string.pair_missing));
            return;
        }
        problem("");
        final Button button = findViewById(R.id.connect);
        button.setEnabled(false);
        button.setText(R.string.pair_working);
        final WifiFinder wifi = new WifiFinder(this);
        new Thread("pair") {
            @Override
            public void run() {
                String problem = "";
                try {
                    wifi.await();
                    Laptop.pair(getApplicationContext(), address, code, Build.MODEL);
                } catch (Laptop.Refused refused) {
                    problem = refused.getMessage();
                    if (problem.isEmpty()) {
                        problem = getString(R.string.pair_unreachable);
                    }
                } catch (Laptop.NotTheLaptop | JSONException error) {
                    problem = getString(R.string.pair_not_laptop);
                } catch (IOException | GeneralSecurityException error) {
                    problem = getString(R.string.pair_unreachable);
                }
                final String shown = problem;
                main.post(
                        new Runnable() {
                            @Override
                            public void run() {
                                wifi.close();
                                if (isDestroyed()) {
                                    return;
                                }
                                button.setEnabled(true);
                                button.setText(R.string.pair_button);
                                if (shown.isEmpty()) {
                                    connected();
                                } else {
                                    problem(shown);
                                }
                            }
                        });
            }
        }.start();
    }

    private void connected() {
        AlertService.state = AlertService.State.CONNECTING;
        showPage();
        AlertService.start(this);
        changed.run();
        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 0);
        }
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] names, int[] results) {
        changed.run();
    }

    private void problem(String text) {
        TextView view = findViewById(R.id.problem);
        view.setText(text);
        view.setVisibility(text.isEmpty() ? View.GONE : View.VISIBLE);
    }

    // The first page

    private void setUpHome() {
        findViewById(R.id.dot).setBackground(getDrawable(R.drawable.dot).mutate());
        playOnClick(R.id.play_notice, R.raw.notice);
        playOnClick(R.id.play_urgent, R.raw.urgent);
        final SharedPreferences saved = Laptop.saved(this);
        Switch always = findViewById(R.id.always);
        always.setSaveEnabled(false);
        always.setChecked(Notices.urgentAlways(this));
        always.setOnCheckedChangeListener(
                new CompoundButton.OnCheckedChangeListener() {
                    @Override
                    public void onCheckedChanged(CompoundButton view, boolean on) {
                        saved.edit().putBoolean("urgent_always", on).apply();
                    }
                });
        onClick(
                R.id.sound_settings,
                new Runnable() {
                    @Override
                    public void run() {
                        openNotificationSettings();
                    }
                });
        onClick(
                R.id.disconnect,
                new Runnable() {
                    @Override
                    public void run() {
                        askToDisconnect();
                    }
                });
    }

    private void showState() {
        AlertService.State state = AlertService.state;
        boolean lost = state == AlertService.State.LOST;
        boolean silent = state == AlertService.State.CONNECTED && AlertService.silent;
        int color = lost ? R.color.alert : R.color.second;
        int text = R.string.state_connecting;
        if (state == AlertService.State.CONNECTED) {
            color = silent ? R.color.second : R.color.good;
            text = R.string.state_connected;
        }
        ((GradientDrawable) findViewById(R.id.dot).getBackground()).setColor(getColor(color));
        this.<TextView>findViewById(R.id.state)
                .setText(lost ? R.string.state_connecting : text);
        findViewById(R.id.band).setVisibility(lost || silent ? View.VISIBLE : View.GONE);
        findViewById(R.id.band)
                .getBackground()
                .mutate()
                .setTint(getColor(lost ? R.color.alert : R.color.text));
        if (lost) {
            this.<TextView>findViewById(R.id.band_title)
                    .setText(
                            getString(
                                    R.string.state_lost,
                                    AlertService.time(this, AlertService.lostAt)));
            this.<TextView>findViewById(R.id.band_hint).setText(R.string.state_lost_hint);
        } else if (silent) {
            this.<TextView>findViewById(R.id.band_title).setText(R.string.state_silent);
            this.<TextView>findViewById(R.id.band_hint).setText(R.string.state_silent_hint);
        }
    }

    /** Ask for the one thing Android still blocks, if any. */
    private void showAllow() {
        boolean noNotices =
                !getSystemService(NotificationManager.class).areNotificationsEnabled();
        boolean heldBack =
                !getSystemService(PowerManager.class)
                        .isIgnoringBatteryOptimizations(getPackageName());
        findViewById(R.id.allow).setVisibility(noNotices || heldBack ? View.VISIBLE : View.GONE);
        TextView text = findViewById(R.id.allow_text);
        Button button = findViewById(R.id.allow_button);
        if (noNotices) {
            text.setText(R.string.allow_notifications);
            button.setText(R.string.allow_notifications_button);
            onClick(
                    R.id.allow_button,
                    new Runnable() {
                        @Override
                        public void run() {
                            openNotificationSettings();
                        }
                    });
        } else if (heldBack) {
            text.setText(R.string.allow_battery);
            button.setText(R.string.allow_battery_button);
            onClick(
                    R.id.allow_button,
                    new Runnable() {
                        @Override
                        public void run() {
                            startActivity(
                                    new Intent(
                                            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                            Uri.parse("package:" + getPackageName())));
                        }
                    });
        }
    }

    private void openNotificationSettings() {
        startActivity(
                new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
    }

    private void askToDisconnect() {
        new AlertDialog.Builder(this)
                .setMessage(R.string.disconnect_question)
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(
                        R.string.disconnect,
                        new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                Laptop.forget(MainActivity.this);
                                AlertService.stop(MainActivity.this);
                                showPage();
                            }
                        })
                .show();
    }

    private void load() {
        if (loading) {
            return;
        }
        loading = true;
        new Thread("home") {
            @Override
            public void run() {
                JSONObject found = null;
                try {
                    found = Laptop.getJson(getApplicationContext(), "/v1/home");
                } catch (IOException | JSONException error) {
                    // The line at the top already says so if the laptop is gone
                }
                final JSONObject home = found;
                main.post(
                        new Runnable() {
                            @Override
                            public void run() {
                                loading = false;
                                if (home != null && paired && !isDestroyed()) {
                                    show(home);
                                }
                            }
                        });
            }
        }.start();
    }

    private void show(JSONObject home) {
        try {
            JSONArray cameras = home.getJSONArray("cameras");
            JSONArray alerts = home.getJSONArray("alerts");
            JSONArray recordings = home.getJSONArray("recordings");
            showSoundButton(home.optJSONObject("sounds"));
            String now = cameras.toString() + alerts + recordings;
            if (!now.equals(drawn)) { // drawing again would make the list jump
                drawn = now;
                showCameras(cameras);
                showAlerts(alerts, cameras);
                showRecordings(recordings);
            }
            openFromAlert(cameras);
        } catch (JSONException error) {
            throw new IllegalStateException("The laptop and the app don't match", error);
        }
    }

    /** A laptop with an older version has no sounds. */
    private void showSoundButton(final JSONObject sounds) {
        findViewById(R.id.play_sounds).setVisibility(sounds == null ? View.GONE : View.VISIBLE);
        onClick(
                R.id.play_sounds,
                new Runnable() {
                    @Override
                    public void run() {
                        startActivity(SoundsActivity.with(MainActivity.this, sounds));
                    }
                });
    }

    /** The camera of the alert that was tapped. */
    private void openFromAlert(JSONArray cameras) throws JSONException {
        String wanted = openCamera;
        openCamera = null;
        JSONObject camera = find(cameras, wanted);
        if (camera != null && visible) {
            open(camera);
        }
    }

    private static JSONObject find(JSONArray cameras, String name) throws JSONException {
        for (int i = 0; name != null && i < cameras.length(); i++) {
            if (name.equals(cameras.getJSONObject(i).getString("name"))) {
                return cameras.getJSONObject(i);
            }
        }
        return null;
    }

    private void open(JSONObject camera) {
        String name = readable(camera.optString("name"));
        String live = Pictures.path(camera, "live");
        String large = Pictures.path(camera, "large");
        if (live != null) {
            startActivity(WatchActivity.live(this, name, live));
        } else if (large != null) {
            startActivity(WatchActivity.still(this, name, large));
        }
    }

    private void showCameras(JSONArray cameras) throws JSONException {
        LinearLayout list = empty(R.id.cameras, cameras, R.string.no_cameras);
        for (int i = 0; i < cameras.length(); i++) {
            final JSONObject camera = cameras.getJSONObject(i);
            View card = add(list, R.layout.camera);
            String name = readable(camera.getString("name"));
            card.<TextView>findViewById(R.id.name).setText(name);
            String detail = getString(R.string.picture_none);
            if (camera.getBoolean("current")) {
                detail = getString(R.string.picture_now);
            } else if (!camera.isNull("time")) {
                detail = getString(R.string.picture_from, moment(camera.getDouble("time")));
            }
            if (!camera.isNull("battery")) {
                detail += "\n" + getString(R.string.battery, camera.getInt("battery"));
            }
            card.<TextView>findViewById(R.id.detail).setText(detail);
            String picture = Pictures.path(camera, "picture");
            ImageView view = card.findViewById(R.id.picture);
            card.findViewById(R.id.no_picture)
                    .setVisibility(picture == null ? View.VISIBLE : View.GONE);
            if (picture != null) {
                pictures.show(picture, view, false);
            }
            Button open = card.findViewById(R.id.open);
            boolean live = !camera.isNull("live");
            open.setVisibility(live || !camera.isNull("large") ? View.VISIBLE : View.GONE);
            open.setText(live ? R.string.go_live : R.string.open_camera);
            open.setContentDescription(open.getText() + ", " + name);
            onClick(
                    open,
                    new Runnable() {
                        @Override
                        public void run() {
                            open(camera);
                        }
                    });
        }
    }

    private void showAlerts(JSONArray alerts, JSONArray cameras) throws JSONException {
        LinearLayout list = empty(R.id.alerts, alerts, R.string.no_alerts);
        for (int i = 0; i < alerts.length(); i++) {
            JSONObject alert = alerts.getJSONObject(i);
            View row = add(list, R.layout.row);
            row.<TextView>findViewById(R.id.time).setText(moment(alert.getDouble("time")));
            TextView title = row.findViewById(R.id.title);
            title.setText(alert.getString("title"));
            if (alert.optBoolean("urgent")) {
                title.setTextColor(getColor(R.color.alert));
            }
            TextView text = row.findViewById(R.id.text);
            text.setText(alert.getString("text"));
            text.setVisibility(View.VISIBLE);
            final JSONObject camera = find(cameras, Pictures.path(alert, "camera"));
            if (camera != null) {
                onClick(
                        row,
                        new Runnable() {
                            @Override
                            public void run() {
                                open(camera);
                            }
                        });
            }
        }
    }

    private void showRecordings(JSONArray recordings) throws JSONException {
        LinearLayout list = empty(R.id.recordings, recordings, R.string.no_recordings);
        for (int i = 0; i < recordings.length(); i++) {
            JSONObject recording = recordings.getJSONObject(i);
            View row = add(list, R.layout.row);
            String time = moment(recording.getDouble("time"));
            final String name = readable(recording.getString("camera"));
            row.<TextView>findViewById(R.id.time).setText(time);
            row.<TextView>findViewById(R.id.title).setText(name);
            TextView what = row.findViewById(R.id.text);
            what.setText(readable(recording.getString("what")));
            what.setVisibility(View.VISIBLE);
            ImageView view = row.findViewById(R.id.picture);
            view.setVisibility(View.VISIBLE);
            String picture = Pictures.path(recording, "picture");
            if (picture != null) {
                pictures.show(picture, view, true);
            }
            final String clip = recording.getString("clip");
            final String heading = getString(R.string.place_and_time, name, time);
            row.setContentDescription(getString(R.string.play_recording, heading));
            onClick(
                    row,
                    new Runnable() {
                        @Override
                        public void run() {
                            startActivity(WatchActivity.clip(MainActivity.this, heading, clip));
                        }
                    });
        }
    }

    private LinearLayout empty(int id, JSONArray items, int none) {
        LinearLayout list = findViewById(id);
        list.removeAllViews();
        if (items.length() == 0) {
            TextView text = new TextView(this, null, 0, R.style.Text_Second);
            text.setText(none);
            list.addView(text);
        }
        return list;
    }

    private static View add(ViewGroup list, int layout) {
        View view = LayoutInflater.from(list.getContext()).inflate(layout, list, false);
        list.addView(view);
        return view;
    }

    private String moment(double seconds) {
        long time = (long) (seconds * 1000);
        String clock = AlertService.time(this, time);
        if (Math.abs(System.currentTimeMillis() - time) < LONG_AGO_MS) {
            return clock;
        }
        String day = android.text.format.DateFormat.format("EEE", time).toString();
        return day + " " + clock;
    }

    /** "north_gate" is how a camera is stored. "North gate" is how it reads. */
    private static String readable(String name) {
        String words = name.replace('_', ' ');
        return words.isEmpty()
                ? words
                : words.substring(0, 1).toUpperCase(Locale.getDefault()) + words.substring(1);
    }

    // Sounds

    private void playOnClick(int button, final int sound) {
        onClick(
                button,
                new Runnable() {
                    @Override
                    public void run() {
                        silence();
                        AudioAttributes media =
                                new AudioAttributes.Builder()
                                        .setUsage(AudioAttributes.USAGE_MEDIA)
                                        .build();
                        sample = MediaPlayer.create(MainActivity.this, sound, media, 0);
                        if (sample != null) {
                            sample.start();
                        }
                    }
                });
    }

    private void silence() {
        if (sample != null) {
            sample.release();
            sample = null;
        }
    }

    private void onClick(int id, Runnable what) {
        onClick(findViewById(id), what);
    }

    private static void onClick(View view, final Runnable what) {
        view.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View clicked) {
                        what.run();
                    }
                });
    }
}
