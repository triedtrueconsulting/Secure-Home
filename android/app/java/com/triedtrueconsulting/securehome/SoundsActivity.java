package com.triedtrueconsulting.securehome;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.TextView;
import java.io.IOException;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Buttons that play a sound on the laptop or on a camera, not on this phone. */
public final class SoundsActivity extends Activity {
    private static final String SOUNDS = "sounds";
    private static final int COLUMNS = 2;
    // The laptop answers when the sound has ended. A camera may have to wake up first.
    private static final int ANSWER_MS = 100000;

    private final Handler main = new Handler(Looper.getMainLooper());
    private JSONArray places;
    private TextView state;
    private int newest;

    static Intent with(Context context, JSONObject sounds) {
        return new Intent(context, SoundsActivity.class).putExtra(SOUNDS, sounds.toString());
    }

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        setContentView(R.layout.sounds);
        state = findViewById(R.id.sound_state);
        findViewById(R.id.back)
                .setOnClickListener(
                        new View.OnClickListener() {
                            @Override
                            public void onClick(View view) {
                                finish();
                            }
                        });
        findViewById(R.id.sound_stop)
                .setOnClickListener(
                        new View.OnClickListener() {
                            @Override
                            public void onClick(View view) {
                                send("stop", new JSONObject(), getString(R.string.sound_stopped));
                            }
                        });
        try {
            JSONObject sounds = new JSONObject(getIntent().getStringExtra(SOUNDS));
            places = sounds.getJSONArray("places");
            showPlaces();
            showSounds(sounds.getJSONArray("groups"));
        } catch (JSONException error) {
            throw new IllegalStateException("The laptop and the app don't match", error);
        }
    }

    private void showPlaces() throws JSONException {
        RadioGroup group = findViewById(R.id.places);
        for (int i = 0; i < places.length(); i++) {
            RadioButton button = new RadioButton(this);
            button.setId(i + 1);
            button.setText(places.getJSONObject(i).getString("name"));
            button.setTextSize(16);
            button.setMinHeight(pixels(48));
            group.addView(button, new RadioGroup.LayoutParams(-1, -2));
        }
        group.check(1);
    }

    private void showSounds(JSONArray groups) throws JSONException {
        LinearLayout board = findViewById(R.id.board);
        for (int i = 0; i < groups.length(); i++) {
            TextView heading = new TextView(this, null, 0, R.style.Text_Heading);
            heading.setText(groups.getJSONObject(i).getString("name"));
            LinearLayout.LayoutParams above = new LinearLayout.LayoutParams(-1, -2);
            above.topMargin = pixels(24);
            above.bottomMargin = pixels(4);
            board.addView(heading, above);
            JSONArray sounds = groups.getJSONObject(i).getJSONArray("sounds");
            LinearLayout row = null;
            for (int j = 0; j < sounds.length(); j++) {
                if (j % COLUMNS == 0) {
                    row = new LinearLayout(this);
                    board.addView(row);
                }
                addSound(row, sounds.getJSONObject(j), j % COLUMNS > 0);
            }
        }
    }

    private void addSound(LinearLayout row, JSONObject sound, boolean gap) throws JSONException {
        final String id = sound.getString("id");
        final String name = sound.getString("name");
        Button button = new Button(this, null, 0, R.style.Button_Quiet);
        button.setText(name);
        button.setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View view) {
                        play(id, name);
                    }
                });
        LinearLayout.LayoutParams size = new LinearLayout.LayoutParams(0, pixels(64), 1);
        size.topMargin = pixels(8);
        size.setMarginStart(gap ? pixels(8) : 0);
        row.addView(button, size);
    }

    private void play(String sound, String name) {
        int chosen = this.<RadioGroup>findViewById(R.id.places).getCheckedRadioButtonId() - 1;
        try {
            JSONObject place = places.getJSONObject(chosen);
            JSONObject body = new JSONObject();
            body.put("sound", sound);
            body.put("place", place.getString("id"));
            state.setText(
                    chosen == 0
                            ? getString(R.string.sound_here, name)
                            : getString(R.string.sound_sent, name, place.getString("name")));
            send("play", body, "");
        } catch (JSONException error) {
            throw new IllegalStateException("The laptop and the app don't match", error);
        }
    }

    private void send(final String action, final JSONObject body, final String done) {
        final int number = ++newest;
        new Thread("sound") {
            @Override
            public void run() {
                String said = done;
                try {
                    Laptop.post(getApplicationContext(), "/v1/sounds/" + action, body, ANSWER_MS);
                } catch (Laptop.Refused refused) {
                    said = refused.getMessage();
                } catch (IOException error) {
                    said = getString(R.string.unreachable);
                }
                final String shown = said;
                main.post(
                        new Runnable() {
                            @Override
                            public void run() {
                                // Unless another button was pressed since
                                if (number == newest && !isDestroyed()) {
                                    state.setText(shown);
                                }
                            }
                        });
            }
        }.start();
    }

    private int pixels(int size) {
        return Math.round(size * getResources().getDisplayMetrics().density);
    }
}
