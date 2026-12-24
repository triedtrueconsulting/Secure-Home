package com.triedtrueconsulting.securehome;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Handler;
import android.os.Looper;
import android.util.LruCache;
import android.widget.ImageView;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONObject;

/** Loads small pictures in the background and keeps a few, so scrolling stays smooth. */
final class Pictures {
    private static final int KEEP_BYTES = 12 * 1024 * 1024;

    private final Context context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService loader = Executors.newFixedThreadPool(2);
    private final LruCache<String, Bitmap> kept =
            new LruCache<String, Bitmap>(KEEP_BYTES) {
                @Override
                protected int sizeOf(String path, Bitmap picture) {
                    return picture.getAllocationByteCount();
                }
            };

    Pictures(Context context) {
        this.context = context;
    }

    static String path(JSONObject from, String key) {
        return from.isNull(key) ? null : from.optString(key);
    }

    /** small is for a picture in a list, which needs a quarter of the memory. */
    void show(final String path, final ImageView view, final boolean small) {
        view.setTag(path);
        final String key = small ? path + " small" : path;
        Bitmap ready = kept.get(key);
        if (ready != null) {
            view.setImageBitmap(ready);
            return;
        }
        loader.execute(
                new Runnable() {
                    @Override
                    public void run() {
                        final Bitmap picture = load(path, small);
                        if (picture == null) {
                            return;
                        }
                        kept.put(key, picture);
                        main.post(
                                new Runnable() {
                                    @Override
                                    public void run() {
                                        if (path.equals(view.getTag())) {
                                            view.setImageBitmap(picture);
                                        }
                                    }
                                });
                    }
                });
    }

    private Bitmap load(String path, boolean small) {
        try (InputStream body = Laptop.open(context, path, 40000).getInputStream()) {
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            Laptop.copy(body, bytes);
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inPreferredConfig = Bitmap.Config.RGB_565;
            options.inSampleSize = small ? 2 : 1;
            return BitmapFactory.decodeByteArray(bytes.toByteArray(), 0, bytes.size(), options);
        } catch (IOException error) {
            return null; // the row stays without a picture until the next refresh
        }
    }

    void close() {
        loader.shutdownNow();
    }
}
