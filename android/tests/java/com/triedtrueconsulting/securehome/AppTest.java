package com.triedtrueconsulting.securehome;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.robolectric.Shadows.shadowOf;

import android.app.Activity;
import android.app.Application;
import android.app.Notification;
import android.app.NotificationManager;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.SurfaceTexture;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Surface;
import android.view.View;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.Callable;
import org.junit.After;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.android.controller.ServiceController;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.GraphicsMode;
import org.robolectric.shadows.ShadowPowerManager;

/**
 * The app in a pretend Android, connected to the laptop's real programs (laptop.py). Only
 * the camera is made up. Sound, sleep and real Wi-Fi need a real phone.
 */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, qualifiers = "w400dp-h2400dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
public final class AppTest {
    private Process laptop;
    private PrintStream orders;
    private BufferedReader answers;
    private Application app;
    private ServiceController<AlertService> service;

    @Before
    public void startLaptop() throws Exception {
        app = RuntimeEnvironment.getApplication();
        laptop =
                new ProcessBuilder(System.getProperty("python"), System.getProperty("laptop"))
                        .redirectError(ProcessBuilder.Redirect.INHERIT)
                        .start();
        orders = new PrintStream(laptop.getOutputStream(), true);
        answers = new BufferedReader(new InputStreamReader(laptop.getInputStream()));
        assertEquals("ready", answers.readLine());
        AlertService.state = AlertService.State.CONNECTING;
        AlertService.silent = false;
        Laptop.viaAway = false;
        Notices.lastChime = -60000; // the pretend phone's clock starts at 0 in every test
    }

    @After
    public void stopLaptop() throws Exception {
        if (service != null) {
            service.destroy();
        }
        laptop.destroy();
        laptop.waitFor();
    }

    private String order(String text) throws Exception {
        orders.println(text);
        return answers.readLine();
    }

    private static void until(String what, Callable<Boolean> done) throws Exception {
        long end = System.nanoTime() + 10_000_000_000L;
        while (!done.call()) {
            assertTrue("Waited too long: " + what, System.nanoTime() < end);
            shadowOf(Looper.getMainLooper()).idle();
            Thread.sleep(20);
        }
    }

    private void pair() throws Exception {
        Laptop.pair(app, "127.0.0.1", order("code"), "Test phone");
    }

    private void listen() throws Exception {
        service = Robolectric.buildService(AlertService.class).create().startCommand(0, 1);
        until("connected", () -> AlertService.state == AlertService.State.CONNECTED);
    }

    private List<Notification> alerts() {
        List<Notification> found = new ArrayList<>();
        NotificationManager manager = app.getSystemService(NotificationManager.class);
        for (android.service.notification.StatusBarNotification one :
                manager.getActiveNotifications()) {
            if ("alert".equals(one.getTag())) {
                found.add(one.getNotification());
            }
        }
        return found;
    }

    private static String title(Notification notice) {
        return notice.extras.getString(Notification.EXTRA_TITLE);
    }

    private Notification alert(String title) throws Exception {
        until(title, () -> alerts().stream().anyMatch(one -> title.equals(title(one))));
        return alerts().stream().filter(one -> title.equals(title(one))).findFirst().get();
    }

    /** Keep a picture of the page, to look at. */
    private static void picture(Activity page, String name) throws Exception {
        View view = page.getWindow().getDecorView();
        Bitmap bitmap =
                Bitmap.createBitmap(view.getWidth(), view.getHeight(), Bitmap.Config.ARGB_8888);
        view.draw(new Canvas(bitmap));
        File folder = new File(System.getProperty("pictures"));
        folder.mkdirs();
        try (FileOutputStream out = new FileOutputStream(new File(folder, name + ".png"))) {
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, out);
        }
    }

    @Test
    public void connectsWithTheCodeFromTheScreen() throws Exception {
        ActivityController<MainActivity> page = Robolectric.buildActivity(MainActivity.class);
        MainActivity main = page.setup().get();
        EditText address = main.findViewById(R.id.address);
        EditText code = main.findViewById(R.id.code);
        TextView problem = main.findViewById(R.id.problem);
        assertEquals("10.42.0.1", address.getText().toString());
        picture(main, "connect");

        main.findViewById(R.id.connect).performClick();
        assertEquals(main.getString(R.string.pair_missing), problem.getText().toString());

        address.setText("127.0.0.1");
        String right = order("code");
        code.setText("AAAA-AAAA-AAAA");
        main.findViewById(R.id.connect).performClick();
        until("refused", () -> problem.getText().toString().equals("That code is not right"));
        assertFalse(Laptop.isPaired(app));

        code.setText(right.toLowerCase());
        main.findViewById(R.id.connect).performClick();
        until("connected", () -> Laptop.isPaired(app) && main.findViewById(R.id.cameras) != null);
        Intent started = shadowOf(app).getNextStartedService();
        assertEquals(AlertService.class.getName(), started.getComponent().getClassName());
        page.pause().stop().destroy();
    }

    @Test
    public void showsAlertsAtOnceWithTheRightSound() throws Exception {
        pair();
        listen();
        order("alert {\"title\": \"Movement at Gate\", \"text\": \"02:10\", \"camera\": \"driveway\"}");
        long sent = System.nanoTime();
        Notification first = alert("Movement at Gate");
        assertTrue(System.nanoTime() - sent < 2_000_000_000L);
        assertEquals(Notices.ALERT, first.getChannelId());
        Intent opens = shadowOf(first.contentIntent).getSavedIntent();
        assertEquals("driveway", opens.getStringExtra(MainActivity.CAMERA));

        // Another sensor right after it: shown, but one chime is enough
        order("alert {\"title\": \"Unknown device\", \"text\": \"Near\"}");
        assertEquals(Notices.QUIET, alert("Unknown device").getChannelId());

        order("alert {\"title\": \"HIGH: Person\", \"text\": \"Score 80\", \"urgent\": true}");
        assertEquals(Notices.URGENT, alert("HIGH: Person").getChannelId());
        Laptop.saved(app).edit().putBoolean("urgent_always", true).commit();
        order("alert {\"title\": \"HIGH: Again\", \"text\": \"Score 90\", \"urgent\": true}");
        assertEquals(Notices.URGENT_ALWAYS, alert("HIGH: Again").getChannelId());

        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMinutes(1));
        order("alert {\"title\": \"Animal again\", \"text\": \"\", \"quiet\": true}");
        assertEquals(Notices.QUIET, alert("Animal again").getChannelId());
        order("alert {\"title\": \"Later\", \"text\": \"\"}");
        assertEquals(Notices.ALERT, alert("Later").getChannelId());
        assertEquals(6, alerts().size());
    }

    @Test
    public void keepsThePhoneAwakeOnlyForAnAlert() throws Exception {
        pair();
        listen();
        // The laptop's sign of life has the same form as this.
        order("silent on");
        until("silent", () -> AlertService.silent);
        assertFalse(ShadowPowerManager.getLatestWakeLock().isHeld());
        order("alert {\"title\": \"Movement\", \"text\": \"\"}");
        alert("Movement");
        assertTrue(ShadowPowerManager.getLatestWakeLock().isHeld());
    }

    @Test
    public void getsWhatItMissedOnceAndNothingFromBeforeItWasConnected() throws Exception {
        order("alert {\"title\": \"Before\", \"text\": \"\"}");
        Thread.sleep(1200);
        pair();
        order("alert {\"title\": \"Missed\", \"text\": \"\"}");
        listen();
        alert("Missed");
        assertEquals(1, alerts().size());
        service.destroy();
        app.getSystemService(NotificationManager.class).cancelAll();
        listen();
        order("alert {\"title\": \"New\", \"text\": \"\"}");
        alert("New");
        assertEquals(1, alerts().size());
    }

    @Test
    public void saysSoWhenTheLaptopIsGone() throws Exception {
        pair();
        listen();
        NotificationManager manager = app.getSystemService(NotificationManager.class);
        // The service changes its state just before the notification.
        until(
                "connected notification",
                () ->
                        app.getString(R.string.status_connected)
                                .equals(
                                        title(
                                                shadowOf(manager)
                                                        .getNotification(Notices.STATUS_ID))));
        laptop.destroy();
        until("lost", () -> AlertService.state == AlertService.State.LOST);
        until(
                "lost notification",
                () ->
                        title(shadowOf(manager).getNotification(Notices.STATUS_ID))
                                .startsWith("Lost the computer"));
        // A short gap makes no noise. After three minutes the person hears about it.
        service.startCommand(0, 2);
        assertNull(shadowOf(manager).getNotification(2));
        SystemClock.setCurrentTimeMillis(SystemClock.uptimeMillis() + 181000);
        service.startCommand(0, 3);
        assertEquals(Notices.LOST, shadowOf(manager).getNotification(2).getChannelId());
    }

    @Test
    public void silentModeAndRemovalAreShown() throws Exception {
        pair();
        listen();
        MainActivity main = Robolectric.buildActivity(MainActivity.class).setup().get();
        order("silent on");
        until("silent", () -> AlertService.silent);
        until(
                "silent band",
                () -> main.findViewById(R.id.band).getVisibility() == View.VISIBLE);
        until(
                "cameras",
                () -> main.<LinearLayout>findViewById(R.id.cameras).getChildCount() == 3);
        picture(main, "silent");
        order("remove");
        until("removed", () -> AlertService.state == AlertService.State.REMOVED);
        until("connect page", () -> main.findViewById(R.id.code) != null);
        assertFalse(Laptop.isPaired(app));
        assertEquals(
                app.getString(R.string.state_removed),
                main.<TextView>findViewById(R.id.problem).getText().toString());
    }

    @Test
    public void findsTheLaptopAtItsAddressForAwayFromTheFarm() throws Exception {
        pair();
        order("away 127.0.0.1");
        listen();
        until("told", () -> "127.0.0.1".equals(Laptop.saved(app).getString("away", "")));
        service.destroy();
        service = null;
        AlertService.state = AlertService.State.CONNECTING;

        // Nobody answers here, like the farm's own address from somewhere else
        Laptop.saved(app).edit().putString("address", "127.0.0.2").commit();
        listen();
        assertTrue(Laptop.viaAway);
        order("alert {\"title\": \"Movement at Yard\", \"text\": \"12:00.\"}");
        alert("Movement at Yard");
        assertEquals(3, Laptop.getJson(app, "/v1/home").getJSONArray("cameras").length());

        // Back at the farm, where Tailscale may be off
        Laptop.saved(app).edit().putString("address", "127.0.0.1").commit();
        Laptop.saved(app).edit().putString("away", "127.0.0.2").commit();
        Laptop.getJson(app, "/v1/home");
        assertFalse(Laptop.viaAway);
    }

    @Test
    public void tailscaleAddressesAreNotTiedToTheWifi() {
        for (String one : new String[] {"100.64.0.1", "100.101.102.103", "100.127.255.254"}) {
            assertTrue(one, Laptop.isTailscale(one));
        }
        for (String one : new String[] {"100.63.0.1", "100.128.0.1", "10.42.0.1", "farm"}) {
            assertFalse(one, Laptop.isTailscale(one));
        }
    }

    @Test
    public void talksToNoOtherLaptop() throws Exception {
        pair();
        Laptop.getJson(app, "/v1/home");
        order("stranger");
        Thread.sleep(1500); // until the old connection has ended
        try {
            Laptop.getJson(app, "/v1/home");
        } catch (javax.net.ssl.SSLException expected) {
            return;
        }
        throw new AssertionError("The app trusted another certificate");
    }

    @Test
    public void showsCamerasAlertsAndRecordings() throws Exception {
        pair();
        listen();
        order(
                "alert {\"title\": \"HIGH: Person at Driveway\", \"text\": \"Started 05:58."
                        + " Score 72 of 100.\\nCheck the cameras. Call the police, do not go out.\","
                        + " \"urgent\": true, \"camera\": \"driveway\"}");
        order("alert {\"title\": \"Movement at North gate\", \"text\": \"06:01. Recording now.\"}");
        alert("Movement at North gate");
        MainActivity main = Robolectric.buildActivity(MainActivity.class).setup().get();
        LinearLayout cameras = main.findViewById(R.id.cameras);
        LinearLayout recordings = main.findViewById(R.id.recordings);
        until("cameras", () -> cameras.getChildCount() == 3);
        assertEquals(2, recordings.getChildCount());
        assertEquals(2, main.<LinearLayout>findViewById(R.id.alerts).getChildCount());
        TextView detail = cameras.getChildAt(0).findViewById(R.id.detail);
        assertTrue(detail.getText().toString().contains("83%"));
        for (LinearLayout list : new LinearLayout[] {cameras, recordings}) {
            android.widget.ImageView view = list.getChildAt(1).findViewById(R.id.picture);
            until("picture", () -> view.getDrawable() != null);
        }
        shadowOf(Looper.getMainLooper()).idle();
        picture(main, "home");

        cameras.getChildAt(0).findViewById(R.id.open).performClick();
        Intent live = shadowOf(main).getNextStartedActivity();
        assertEquals("/v1/live/driveway.mp4", live.getStringExtra("path"));
        recordings.getChildAt(0).performClick();
        String clip = shadowOf(main).getNextStartedActivity().getStringExtra("path");
        assertTrue(clip.startsWith("/v1/clips/driveway/"));
    }

    @Test
    public void playsSoundsAtTheLaptopAndSaysWhyACameraCannot() throws Exception {
        pair();
        MainActivity main = Robolectric.buildActivity(MainActivity.class).setup().get();
        View open = main.findViewById(R.id.play_sounds);
        until("sound button", () -> open.getVisibility() == View.VISIBLE);
        open.performClick();
        Intent intent = shadowOf(main).getNextStartedActivity();
        SoundsActivity sounds =
                Robolectric.buildActivity(SoundsActivity.class, intent).setup().get();
        TextView state = sounds.findViewById(R.id.sound_state);
        android.widget.RadioGroup places = sounds.findViewById(R.id.places);
        assertEquals(4, places.getChildCount());
        ArrayList<View> found = new ArrayList<>();
        sounds.findViewById(R.id.board)
                .findViewsWithText(found, "Siren", View.FIND_VIEWS_WITH_TEXT);
        picture(sounds, "sounds");

        found.get(0).performClick();
        assertEquals("Playing Siren", state.getText().toString());
        until("the end", () -> state.getText().length() == 0);

        places.getChildAt(1).performClick();
        found.get(0).performClick();
        assertTrue(state.getText().toString().contains("to Driveway"));
        until("reason", () -> state.getText().toString().startsWith("The battery is at 12%"));

        order("silent on");
        places.getChildAt(0).performClick();
        found.get(0).performClick();
        until("silent", () -> state.getText().toString().startsWith("Silent mode is on"));
        sounds.findViewById(R.id.sound_stop).performClick();
        until("stopped", () -> state.getText().toString().equals("Stopped"));
    }

    @Test
    public void anAlertOpensItsCamera() throws Exception {
        pair();
        Intent tapped = new Intent(app, MainActivity.class).putExtra(MainActivity.CAMERA, "north_gate");
        MainActivity main = Robolectric.buildActivity(MainActivity.class, tapped).setup().get();
        until("live view", () -> shadowOf(main).peekNextStartedActivity() != null);
        assertEquals(
                "/v1/live/north_gate.mp4",
                shadowOf(main).getNextStartedActivity().getStringExtra("path"));
    }

    /** What live view reports, with the decoder replaced by one that shows nothing. */
    private List<String> watch(String path) throws Exception {
        List<String> said = Collections.synchronizedList(new ArrayList<>());
        LiveVideo video =
                new LiveVideo(
                        app,
                        path,
                        new Surface(new SurfaceTexture(0)),
                        new LiveVideo.Listener() {
                            @Override
                            public void size(int width, int height) {
                                said.add(width + "x" + height);
                            }

                            @Override
                            public void started() {
                                said.add("started");
                            }

                            @Override
                            public void ended(String reason) {
                                said.add("ended " + reason);
                            }
                        });
        video.start();
        until("the end", () -> said.stream().anyMatch(one -> one.startsWith("ended")));
        return said;
    }

    @Test
    public void playsLiveVideoAndPassesOnWhyItCannot() throws Exception {
        pair();
        assertEquals(List.of("1280x720", "started", "ended "), watch("/v1/live/driveway.mp4"));
        List<String> refused = watch("/v1/live/yard.mp4");
        assertEquals(List.of("ended The battery is nearly empty"), refused);
    }

    @Test
    public void theVideoPageSaysWhatHappens() throws Exception {
        pair();
        Intent open = WatchActivity.live(app, "Yard", "/v1/live/yard.mp4");
        ActivityController<WatchActivity> page = Robolectric.buildActivity(WatchActivity.class, open);
        WatchActivity watch = page.setup().get();
        watch.surfaceCreated(null);
        TextView message = watch.findViewById(R.id.message);
        View again = watch.findViewById(R.id.again);
        assertEquals(View.GONE, again.getVisibility());
        until("reason", () -> message.getText().toString().equals("The battery is nearly empty"));
        assertEquals(View.VISIBLE, again.getVisibility());
        again.performClick();
        assertEquals(watch.getString(R.string.live_waking), message.getText().toString());
        page.pause().stop().destroy();
    }

    @Test
    public void readsEveryPictureOfAFragmentedVideo() throws Exception {
        for (String kind : new String[] {"h264", "hevc"}) {
            File video = new File(System.getProperty("videos"), kind + ".mp4");
            FragmentReader reader = new FragmentReader(new java.io.FileInputStream(video));
            reader.open();
            assertEquals(kind.equals("h264") ? "video/avc" : "video/hevc", reader.mime);
            assertEquals(640, reader.width);
            File taken = new File(System.getProperty("videos"), "taken." + kind);
            int[] count = new int[2];
            long[] last = {-1};
            try (FileOutputStream out = new FileOutputStream(taken)) {
                for (byte[] part : reader.setup) {
                    out.write(part);
                }
                reader.read(
                        picture -> {
                            out.write(picture.data);
                            assertTrue(picture.timeUs > last[0]);
                            last[0] = picture.timeUs;
                            count[0]++;
                            count[1] += picture.key ? 1 : 0;
                            return true;
                        });
            }
            assertEquals(45, count[0]);
            assertEquals(3, count[1]);
            // The same pictures come out of FFmpeg as from the original
            assertEquals(pictures(video, "mov"), pictures(taken, kind));
        }
    }

    private static String pictures(File video, String format) throws Exception {
        Process ffmpeg =
                new ProcessBuilder(
                                "ffmpeg", "-nostdin", "-loglevel", "error", "-f", format, "-i",
                                video.getPath(), "-f", "framehash", "-")
                        .start();
        StringBuilder found = new StringBuilder();
        try (BufferedReader lines =
                new BufferedReader(new InputStreamReader(ffmpeg.getInputStream()))) {
            for (String line; (line = lines.readLine()) != null; ) {
                if (!line.startsWith("#")) {
                    found.append(line.substring(line.lastIndexOf(' '))).append('\n');
                }
            }
        }
        assertNotEquals(0, found.length());
        return found.toString();
    }

    @Test
    public void refusesDamagedVideo() throws Exception {
        byte[] nonsense = new byte[64];
        nonsense[0] = 0x7f;
        try {
            new FragmentReader(new java.io.ByteArrayInputStream(nonsense)).open();
        } catch (java.io.IOException expected) {
            return;
        }
        throw new AssertionError("Read a box of 2 GB");
    }
}
