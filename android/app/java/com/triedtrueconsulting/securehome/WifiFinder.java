package com.triedtrueconsulting.securehome;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Finds the Wi-Fi network and keeps the app on it. The laptop's network may have no
 * internet, and Android would then send everything over cellular.
 */
class WifiFinder extends ConnectivityManager.NetworkCallback {
    private static final int WAIT_SECONDS = 3;

    private final ConnectivityManager manager;
    private final CountDownLatch found = new CountDownLatch(1);

    WifiFinder(Context context) {
        manager = context.getSystemService(ConnectivityManager.class);
        NetworkRequest wifi =
                new NetworkRequest.Builder()
                        .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                        .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                        .build();
        manager.requestNetwork(wifi, this);
    }

    @Override
    public void onAvailable(Network network) {
        Laptop.wifi = network;
        Laptop.viaAway = false; // perhaps back at the farm
        found.countDown();
    }

    @Override
    public void onLost(Network network) {
        if (network.equals(Laptop.wifi)) {
            Laptop.wifi = null;
        }
    }

    /** Give Android a moment. Without Wi-Fi, the attempt that follows says what is wrong. */
    void await() {
        try {
            found.await(WAIT_SECONDS, TimeUnit.SECONDS);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }

    void close() {
        manager.unregisterNetworkCallback(this);
    }
}
