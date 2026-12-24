package com.triedtrueconsulting.securehome;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.res.Configuration;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.media.MediaPlayer;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.MotionEvent;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.MediaController;
import android.widget.TextView;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;

/**
 * One camera or recording, as large as the screen allows. Live video runs only while this
 * page is open, because it uses the camera's battery.
 */
public final class WatchActivity extends Activity implements SurfaceHolder.Callback {
    private static final String KIND = "kind";
    private static final String PATH = "path";
    private static final String NAME = "name";
    private static final String LIVE = "live";
    private static final String CLIP = "clip";
    private static final String STILL = "still";
    private static final int STILL_MS = 1000;

    private final Handler main = new Handler(Looper.getMainLooper());
    private String kind;
    private String path;
    private SurfaceView video;
    private boolean surfaceReady;
    private int videoWidth = 16;
    private int videoHeight = 9;
    private LiveVideo live;
    private MediaPlayer player;
    private MediaController controls;
    private WifiManager.WifiLock fastWifi;

    /** Goes up when the page closes or starts again, so that late answers are ignored. */
    private volatile int turn;

    static Intent live(Context context, String name, String path) {
        return intent(context, LIVE, name, path);
    }

    static Intent clip(Context context, String name, String path) {
        return intent(context, CLIP, name, path);
    }

    /** For cameras without live video in the app: a new picture every second. */
    static Intent still(Context context, String name, String path) {
        return intent(context, STILL, name, path);
    }

    private static Intent intent(Context context, String kind, String name, String path) {
        return new Intent(context, WatchActivity.class)
                .putExtra(KIND, kind)
                .putExtra(NAME, name)
                .putExtra(PATH, path);
    }

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        kind = getIntent().getStringExtra(KIND);
        path = getIntent().getStringExtra(PATH);
        setContentView(R.layout.watch);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        this.<TextView>findViewById(R.id.name).setText(getIntent().getStringExtra(NAME));
        findViewById(R.id.back)
                .setOnClickListener(
                        new View.OnClickListener() {
                            @Override
                            public void onClick(View view) {
                                finish();
                            }
                        });
        findViewById(R.id.again)
                .setOnClickListener(
                        new View.OnClickListener() {
                            @Override
                            public void onClick(View view) {
                                begin();
                            }
                        });
        findViewById(R.id.screen)
                .addOnLayoutChangeListener(
                        new View.OnLayoutChangeListener() {
                            @Override
                            public void onLayoutChange(
                                    View view, int left, int top, int right, int bottom,
                                    int oldLeft, int oldTop, int oldRight, int oldBottom) {
                                if (right - left != oldRight - oldLeft
                                        || bottom - top != oldBottom - oldTop) {
                                    view.post(fit);
                                }
                            }
                        });
        video = findViewById(R.id.video);
        video.getHolder().addCallback(this);
        fastWifi =
                getApplicationContext()
                        .getSystemService(WifiManager.class)
                        .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "SecureHome:live");
        if (kind.equals(STILL)) {
            video.setVisibility(View.GONE);
            findViewById(R.id.still).setVisibility(View.VISIBLE);
        }
        hideBars();
    }

    @Override
    protected void onStart() {
        super.onStart();
        if (surfaceReady || kind.equals(STILL)) {
            begin();
        }
    }

    @Override
    protected void onStop() {
        end();
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        clipFile().delete();
        super.onDestroy();
    }

    @Override
    public void surfaceCreated(SurfaceHolder holder) {
        surfaceReady = true;
        begin();
    }

    @Override
    public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {}

    @Override
    public void surfaceDestroyed(SurfaceHolder holder) {
        surfaceReady = false;
        end();
    }

    private void begin() {
        end();
        fastWifi.acquire();
        switch (kind) {
            case LIVE:
                message(getString(R.string.live_waking), 0);
                startLive();
                break;
            case CLIP:
                message(getString(R.string.clip_loading), 0);
                loadClip();
                break;
            default:
                message(getString(R.string.clip_loading), 0);
                loadStills();
        }
    }

    private void end() {
        turn++;
        if (live != null) {
            live.finish();
            live = null;
        }
        if (controls != null) {
            controls.hide();
            controls = null;
        }
        if (player != null) {
            player.release();
            player = null;
        }
        if (fastWifi.isHeld()) {
            fastWifi.release();
        }
        findViewById(R.id.live).setVisibility(View.GONE);
    }

    /** Run on the main thread, unless the page has moved on. */
    private void later(final int from, final Runnable what) {
        main.post(
                new Runnable() {
                    @Override
                    public void run() {
                        if (from == turn) {
                            what.run();
                        }
                    }
                });
    }

    // Live

    private void startLive() {
        final int now = turn;
        live =
                new LiveVideo(
                        this,
                        path,
                        video.getHolder().getSurface(),
                        new LiveVideo.Listener() {
                            @Override
                            public void size(final int width, final int height) {
                                later(
                                        now,
                                        new Runnable() {
                                            @Override
                                            public void run() {
                                                setSize(width, height);
                                            }
                                        });
                            }

                            @Override
                            public void started() {
                                later(
                                        now,
                                        new Runnable() {
                                            @Override
                                            public void run() {
                                                hideMessage();
                                                findViewById(R.id.live).setVisibility(View.VISIBLE);
                                            }
                                        });
                            }

                            @Override
                            public void ended(final String reason) {
                                later(
                                        now,
                                        new Runnable() {
                                            @Override
                                            public void run() {
                                                end();
                                                message(
                                                        reason.isEmpty()
                                                                ? getString(R.string.live_ended)
                                                                : reason,
                                                        R.string.live_again);
                                            }
                                        });
                            }
                        });
        live.start();
    }

    // A recording. It is loaded first, which takes a few seconds, and can then be paused
    // and rewound without asking the laptop again.

    private File clipFile() {
        return new File(getCacheDir(), "clip.mp4");
    }

    private void loadClip() {
        final int now = turn;
        new Thread("clip") {
            @Override
            public void run() {
                final File file = clipFile();
                try {
                    download(file, now);
                } catch (final IOException error) {
                    later(
                            now,
                            new Runnable() {
                                @Override
                                public void run() {
                                    failed(error);
                                }
                            });
                    return;
                }
                later(
                        now,
                        new Runnable() {
                            @Override
                            public void run() {
                                playClip(file);
                            }
                        });
            }
        }.start();
    }

    private void download(File file, final int now) throws IOException {
        HttpURLConnection connection = Laptop.open(this, path, 60000);
        long all = connection.getContentLengthLong();
        try (InputStream from = connection.getInputStream();
                OutputStream to = new FileOutputStream(file)) {
            byte[] part = new byte[65536];
            long done = 0;
            int shown = 0;
            int count;
            while ((count = from.read(part)) != -1) {
                if (now != turn) {
                    throw new IOException("Closed");
                }
                to.write(part, 0, count);
                done += count;
                final int percent = all > 0 ? (int) (done * 100 / all) : 0;
                if (percent >= shown + 5) {
                    shown = percent;
                    later(
                            now,
                            new Runnable() {
                                @Override
                                public void run() {
                                    message(getString(R.string.clip_loading_part, percent), 0);
                                }
                            });
                }
            }
        } finally {
            connection.disconnect();
        }
    }

    private void playClip(File file) {
        player = new MediaPlayer();
        try {
            player.setDataSource(file.getPath());
        } catch (IOException error) {
            message(getString(R.string.video_failed), R.string.retry);
            return;
        }
        player.setDisplay(video.getHolder());
        player.setOnVideoSizeChangedListener(
                new MediaPlayer.OnVideoSizeChangedListener() {
                    @Override
                    public void onVideoSizeChanged(MediaPlayer same, int width, int height) {
                        setSize(width, height);
                    }
                });
        player.setOnErrorListener(
                new MediaPlayer.OnErrorListener() {
                    @Override
                    public boolean onError(MediaPlayer same, int what, int extra) {
                        end();
                        message(getString(R.string.video_failed), R.string.retry);
                        return true;
                    }
                });
        player.setOnPreparedListener(
                new MediaPlayer.OnPreparedListener() {
                    @Override
                    public void onPrepared(MediaPlayer same) {
                        hideMessage();
                        same.start();
                        controls = new MediaController(WatchActivity.this, false);
                        controls.setMediaPlayer(new Controls(same));
                        controls.setAnchorView(findViewById(R.id.screen));
                        controls.setEnabled(true);
                        controls.show();
                    }
                });
        player.prepareAsync();
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        if (event.getAction() == MotionEvent.ACTION_DOWN && controls != null) {
            if (controls.isShowing()) {
                controls.hide();
            } else {
                controls.show();
            }
            return true;
        }
        return super.onTouchEvent(event);
    }

    private static final class Controls implements MediaController.MediaPlayerControl {
        private final MediaPlayer player;

        Controls(MediaPlayer player) {
            this.player = player;
        }

        @Override
        public void start() {
            player.start();
        }

        @Override
        public void pause() {
            player.pause();
        }

        @Override
        public int getDuration() {
            return player.getDuration();
        }

        @Override
        public int getCurrentPosition() {
            return player.getCurrentPosition();
        }

        @Override
        public void seekTo(int position) {
            player.seekTo(position);
        }

        @Override
        public boolean isPlaying() {
            return player.isPlaying();
        }

        @Override
        public int getBufferPercentage() {
            return 100;
        }

        @Override
        public boolean canPause() {
            return true;
        }

        @Override
        public boolean canSeekBackward() {
            return true;
        }

        @Override
        public boolean canSeekForward() {
            return true;
        }

        @Override
        public int getAudioSessionId() {
            return player.getAudioSessionId();
        }
    }

    // A new picture every second

    private void loadStills() {
        final int now = turn;
        new Thread("pictures") {
            @Override
            public void run() {
                while (now == turn) {
                    try {
                        HttpURLConnection connection =
                                Laptop.open(WatchActivity.this, path, 10000);
                        final Bitmap picture;
                        try (InputStream body = connection.getInputStream()) {
                            picture = BitmapFactory.decodeStream(body);
                        }
                        later(
                                now,
                                new Runnable() {
                                    @Override
                                    public void run() {
                                        if (picture != null) {
                                            WatchActivity.this
                                                    .<ImageView>findViewById(R.id.still)
                                                    .setImageBitmap(picture);
                                            hideMessage();
                                        }
                                    }
                                });
                        Thread.sleep(STILL_MS);
                    } catch (final IOException error) {
                        later(
                                now,
                                new Runnable() {
                                    @Override
                                    public void run() {
                                        end();
                                        failed(error);
                                    }
                                });
                        return;
                    } catch (InterruptedException ignored) {
                        return;
                    }
                }
            }
        }.start();
    }

    // The page itself

    private void failed(IOException error) {
        boolean said = error instanceof Laptop.Refused && !error.getMessage().isEmpty();
        message(said ? error.getMessage() : getString(R.string.unreachable), R.string.retry);
    }

    /** button is 0 while something is still going on. */
    private void message(String text, int button) {
        findViewById(R.id.waiting).setVisibility(View.VISIBLE);
        findViewById(R.id.progress).setVisibility(button == 0 ? View.VISIBLE : View.GONE);
        this.<TextView>findViewById(R.id.message).setText(text);
        Button again = findViewById(R.id.again);
        again.setVisibility(button == 0 ? View.GONE : View.VISIBLE);
        if (button != 0) {
            again.setText(button);
        }
    }

    private void hideMessage() {
        findViewById(R.id.waiting).setVisibility(View.GONE);
    }

    private void setSize(int width, int height) {
        if (width > 0 && height > 0) {
            videoWidth = width;
            videoHeight = height;
            fit.run();
        }
    }

    /** As large as possible without stretching the picture. */
    private final Runnable fit =
            new Runnable() {
                @Override
                public void run() {
                    View screen = findViewById(R.id.screen);
                    int wide = screen.getWidth();
                    int high = screen.getHeight();
                    if (wide == 0 || high == 0) {
                        return;
                    }
                    ViewGroup.LayoutParams size = video.getLayoutParams();
                    size.width = Math.min(wide, high * videoWidth / videoHeight);
                    size.height = Math.min(high, wide * videoHeight / videoWidth);
                    video.setLayoutParams(size);
                }
            };

    @Override
    public void onConfigurationChanged(Configuration changed) {
        super.onConfigurationChanged(changed);
        hideBars();
    }

    /** Sideways, the picture gets the whole screen. */
    private void hideBars() {
        boolean sideways =
                getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE;
        getWindow()
                .getDecorView()
                .setSystemUiVisibility(
                        sideways
                                ? View.SYSTEM_UI_FLAG_FULLSCREEN
                                        | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                                        | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                                : View.SYSTEM_UI_FLAG_VISIBLE);
    }
}
