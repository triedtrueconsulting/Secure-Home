package com.triedtrueconsulting.securehome;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Listens for alerts again after the phone restarts or the app is updated. */
public final class StartReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        AlertService.start(context);
    }
}
