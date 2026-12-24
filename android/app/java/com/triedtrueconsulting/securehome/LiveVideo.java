package com.triedtrueconsulting.securehome;

import android.content.Context;
import android.media.MediaCodec;
import android.media.MediaFormat;
import android.os.Build;
import android.util.Log;
import android.view.Surface;
import java.io.BufferedInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.nio.ByteBuffer;

/**
 * Shows live video from the laptop with the phone's own video chip. Each picture is shown
 * as soon as it arrives, so there is no delay from storing some up first.
 */
final class LiveVideo extends Thread {
    /** Called on this thread, not on the main one. */
    interface Listener {
        void size(int width, int height);

        void started();

        /** reason is empty if the video simply ended. */
        void ended(String reason);
    }

    /** The camera can take half a minute to wake up. */
    private static final int WAKE_MS = 50000;

    private static final int DECODER_WAIT_US = 10000;

    private final Context context;
    private final String path;
    private final Surface surface;
    private final Listener listener;
    private volatile boolean stopped;
    private volatile HttpURLConnection connection;
    private MediaCodec decoder;
    private boolean shown;
    private boolean begun;

    LiveVideo(Context context, String path, Surface surface, Listener listener) {
        super("live");
        this.context = context;
        this.path = path;
        this.surface = surface;
        this.listener = listener;
    }

    /** Stop and wait until the screen is no longer used. Closing lets the camera sleep. */
    void finish() {
        stopped = true;
        final HttpURLConnection open = connection;
        if (open == null) {
            return; // still waiting for the camera, and will not touch the screen
        }
        // Not on the main thread, where Android refuses to use the network
        new Thread("closing") {
            @Override
            public void run() {
                open.disconnect();
            }
        }.start();
        try {
            join(1000);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }

    @Override
    public void run() {
        String reason = "";
        try {
            play();
        } catch (Laptop.Refused refused) {
            reason = refused.getMessage();
        } catch (IOException error) {
            Log.i("SecureHome", "Live view stopped: " + error);
            reason = shown ? "" : context.getString(R.string.unreachable);
        } catch (IllegalStateException | IllegalArgumentException error) {
            // From the decoder: the phone can't show this kind of video, or gave it up
            Log.w("SecureHome", "Live view failed", error);
            reason = context.getString(R.string.video_failed);
        } finally {
            if (decoder != null) {
                decoder.release();
            }
        }
        if (!stopped) {
            listener.ended(reason);
        }
    }

    private void play() throws IOException {
        connection = Laptop.open(context, path, WAKE_MS);
        if (stopped) {
            connection.disconnect();
            return;
        }
        try (InputStream body = new BufferedInputStream(connection.getInputStream(), 65536)) {
            FragmentReader reader = new FragmentReader(body);
            reader.open();
            listener.size(reader.width, reader.height);
            decoder = MediaCodec.createDecoderByType(reader.mime);
            decoder.configure(format(reader), surface, null, 0);
            decoder.start();
            reader.read(
                    new FragmentReader.Receiver() {
                        @Override
                        public boolean picture(FragmentReader.Picture picture) {
                            decode(picture);
                            return !stopped;
                        }
                    });
            // The video ended. Show the last pictures that are still being decoded.
            for (int i = 0; i < 5 && !stopped; i++) {
                show(DECODER_WAIT_US * 3);
            }
        } finally {
            connection.disconnect();
        }
    }

    private static MediaFormat format(FragmentReader reader) {
        MediaFormat format =
                MediaFormat.createVideoFormat(reader.mime, reader.width, reader.height);
        for (int part = 0; part < reader.setup.size(); part++) {
            format.setByteBuffer("csd-" + part, ByteBuffer.wrap(reader.setup.get(part)));
        }
        // Room for a large first picture
        format.setInteger(
                MediaFormat.KEY_MAX_INPUT_SIZE,
                Math.max(reader.width * reader.height, 1024 * 1024));
        if (Build.VERSION.SDK_INT >= 30) {
            format.setInteger(MediaFormat.KEY_LOW_LATENCY, 1);
        }
        return format;
    }

    private void decode(FragmentReader.Picture picture) {
        if (!begun && !picture.key) {
            return; // cannot be shown without the ones before it
        }
        begun = true;
        while (!stopped) {
            show(0);
            int free = decoder.dequeueInputBuffer(DECODER_WAIT_US);
            if (free >= 0) {
                ByteBuffer input = decoder.getInputBuffer(free);
                boolean fits = input.capacity() >= picture.data.length;
                if (fits) {
                    input.clear();
                    input.put(picture.data);
                }
                int size = fits ? picture.data.length : 0;
                decoder.queueInputBuffer(free, 0, size, picture.timeUs, 0);
                break;
            }
        }
        show(0);
    }

    private void show(long waitUs) {
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        int ready;
        while ((ready = decoder.dequeueOutputBuffer(info, waitUs)) != MediaCodec.INFO_TRY_AGAIN_LATER) {
            if (ready >= 0) {
                decoder.releaseOutputBuffer(ready, true);
                if (!shown) {
                    shown = true;
                    listener.started();
                }
            }
        }
    }
}
