package com.triedtrueconsulting.securehome;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Network;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.util.Locale;
import javax.crypto.Mac;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.PBEKeySpec;
import javax.crypto.spec.SecretKeySpec;
import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSession;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * The connection to the laptop. The laptop makes its own certificate, so the app remembers
 * exactly that one when it is connected with a code, and talks to nothing else.
 *
 * <p>The other side is usb-os/secure_home/phones.py.
 */
final class Laptop {
    /** What the laptop calls itself on the Wi-Fi it makes for the cameras. */
    static final String USUAL_ADDRESS = "10.42.0.1";

    static final int CODE_LENGTH = 12;
    private static final int PORT = 8790;
    private static final int ROUNDS = 100000;
    private static final int CONNECT_MS = 8000;

    /** The Wi-Fi network. Android would otherwise use cellular when it has no internet. */
    static volatile Network wifi;

    /** Whether the address for away from the farm was the last one that worked. */
    static volatile boolean viaAway;

    private static SSLSocketFactory pinned;
    private static String pinnedTo;

    /** The laptop answered, but with a refusal that can be shown. */
    static final class Refused extends IOException {
        final int code;

        Refused(int code, String reason) {
            super(reason);
            this.code = code;
        }
    }

    /** Something answered that doesn't know the code. */
    static final class NotTheLaptop extends IOException {}

    private Laptop() {}

    static SharedPreferences saved(Context context) {
        return context.getSharedPreferences("laptop", Context.MODE_PRIVATE);
    }

    static boolean isPaired(Context context) {
        return saved(context).contains("token");
    }

    static void forget(Context context) {
        String address = saved(context).getString("address", USUAL_ADDRESS);
        saved(context).edit().clear().putString("address", address).commit();
    }

    /** Ask for something. Throws Refused unless the laptop agrees. */
    static HttpURLConnection open(Context context, String path, int readMs) throws IOException {
        return open(context, path, null, readMs);
    }

    private static HttpURLConnection open(
            Context context, String path, JSONObject question, int readMs) throws IOException {
        HttpsURLConnection connection = reach(context, path, question != null, readMs);
        boolean good = false;
        try {
            if (question != null) {
                try (OutputStream body = connection.getOutputStream()) {
                    body.write(question.toString().getBytes(StandardCharsets.UTF_8));
                }
            }
            int code = connection.getResponseCode();
            if (code != 200) {
                throw new Refused(code, reason(connection));
            }
            good = true;
            return connection;
        } finally {
            if (!good) {
                connection.disconnect();
            }
        }
    }

    /**
     * Connect at the farm's own address, or through Tailscale at the other one. The one that
     * worked last comes first, because a wrong one takes seconds to fail. Nothing has been
     * asked yet when it fails, so nothing is ever asked twice.
     */
    private static HttpsURLConnection reach(
            Context context, String path, boolean post, int readMs) throws IOException {
        SharedPreferences saved = saved(context);
        String home = saved.getString("address", USUAL_ADDRESS);
        String away = saved.getString("away", home);
        if (away.equals(home)) {
            return reachAt(saved, home, path, post, readMs);
        }
        boolean awayFirst = viaAway || wifi == null;
        try {
            HttpsURLConnection connection =
                    reachAt(saved, awayFirst ? away : home, path, post, readMs);
            viaAway = awayFirst;
            return connection;
        } catch (IOException first) {
            HttpsURLConnection connection =
                    reachAt(saved, awayFirst ? home : away, path, post, readMs);
            viaAway = !awayFirst;
            return connection;
        }
    }

    private static HttpsURLConnection reachAt(
            SharedPreferences saved, String address, String path, boolean post, int readMs)
            throws IOException {
        HttpsURLConnection connection =
                connect(address, path, factory(saved.getString("fingerprint", "")));
        connection.setReadTimeout(readMs);
        connection.setRequestProperty("Authorization", "Bearer " + saved.getString("token", ""));
        if (post) {
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
        }
        boolean good = false;
        try {
            connection.connect();
            good = true;
            return connection;
        } finally {
            if (!good) {
                connection.disconnect();
            }
        }
    }

    /** Tailscale's own addresses, 100.64.0.0 to 100.127.255.255. */
    static boolean isTailscale(String address) {
        return address.matches("100\\.(6[4-9]|[7-9]\\d|1[01]\\d|12[0-7])\\.\\d+\\.\\d+");
    }

    static JSONObject getJson(Context context, String path) throws IOException, JSONException {
        HttpURLConnection connection = open(context, path, 30000);
        try (InputStream body = connection.getInputStream()) {
            return new JSONObject(text(body));
        }
    }

    /** Ask the laptop to do something. Returns when it is done, or throws Refused. */
    static void post(Context context, String path, JSONObject body, int readMs)
            throws IOException {
        open(context, path, body, readMs).disconnect();
    }

    /**
     * Connect this phone with the code on the laptop's screen. Neither side sends the code.
     * Each proves that it knows it, together with the certificate it uses, so somebody in
     * between is noticed.
     */
    static void pair(Context context, String address, String code, String phoneName)
            throws IOException, JSONException, GeneralSecurityException {
        Remembering seen = new Remembering();
        HttpsURLConnection connection = connect(address, "/v1/pair", factoryFor(seen));
        try {
            connection.setReadTimeout(20000);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.connect();

            byte[] random = new byte[16];
            new SecureRandom().nextBytes(random);
            String nonce = hex(random);
            byte[] key = key(code, nonce);
            JSONObject question = new JSONObject();
            question.put("name", phoneName);
            question.put("nonce", nonce);
            question.put("proof", proof(key, "phone", nonce, seen.fingerprint));
            try (OutputStream body = connection.getOutputStream()) {
                body.write(question.toString().getBytes(StandardCharsets.UTF_8));
            }
            if (connection.getResponseCode() != 200) {
                throw new Refused(connection.getResponseCode(), reason(connection));
            }
            JSONObject answer;
            try (InputStream body = connection.getInputStream()) {
                answer = new JSONObject(text(body));
            }
            byte[] expected =
                    proof(key, "laptop", nonce, seen.fingerprint)
                            .getBytes(StandardCharsets.US_ASCII);
            byte[] given = answer.getString("proof").getBytes(StandardCharsets.US_ASCII);
            if (!MessageDigest.isEqual(expected, given)) {
                throw new NotTheLaptop();
            }
            saved(context)
                    .edit()
                    .putString("address", address)
                    .putString("fingerprint", seen.fingerprint)
                    .putString("token", answer.getString("token"))
                    .putLong("newest", answer.getLong("newest"))
                    .commit();
        } finally {
            connection.disconnect();
        }
    }

    static String plainCode(String typed) {
        return typed.replaceAll("[^A-Za-z0-9]", "").toUpperCase(Locale.ROOT);
    }

    private static byte[] key(String code, String nonce) throws GeneralSecurityException {
        PBEKeySpec spec =
                new PBEKeySpec(
                        plainCode(code).toCharArray(),
                        nonce.getBytes(StandardCharsets.US_ASCII),
                        ROUNDS,
                        256);
        return SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
                .generateSecret(spec)
                .getEncoded();
    }

    private static String proof(byte[] key, String side, String nonce, String fingerprint)
            throws GeneralSecurityException {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        String text = side + "|" + nonce + "|" + fingerprint;
        return hex(mac.doFinal(text.getBytes(StandardCharsets.UTF_8)));
    }

    private static HttpsURLConnection connect(String address, String path, SSLSocketFactory factory)
            throws IOException {
        URL url = new URL("https", address, PORT, path);
        // Tailscale is a VPN, which a connection tied to the Wi-Fi would go around.
        Network network = isTailscale(address) ? null : wifi;
        HttpsURLConnection connection =
                (HttpsURLConnection)
                        (network == null
                                ? url.openConnection(Proxy.NO_PROXY)
                                : network.openConnection(url, Proxy.NO_PROXY));
        connection.setSSLSocketFactory(factory);
        // The certificate is checked itself, and has no name because addresses change.
        connection.setHostnameVerifier(
                new HostnameVerifier() {
                    @Override
                    public boolean verify(String name, SSLSession session) {
                        return true;
                    }
                });
        connection.setConnectTimeout(CONNECT_MS);
        connection.setUseCaches(false);
        connection.setInstanceFollowRedirects(false);
        return connection;
    }

    private static synchronized SSLSocketFactory factory(String fingerprint) throws IOException {
        if (pinned == null || !fingerprint.equals(pinnedTo)) {
            Remembering only = new Remembering();
            only.fingerprint = fingerprint;
            pinned = factoryFor(only);
            pinnedTo = fingerprint;
        }
        return pinned;
    }

    private static SSLSocketFactory factoryFor(X509TrustManager trust) throws IOException {
        try {
            SSLContext context = SSLContext.getInstance("TLS");
            context.init(null, new TrustManager[] {trust}, null);
            return context.getSocketFactory();
        } catch (GeneralSecurityException error) {
            throw new IOException(error);
        }
    }

    /** Accepts one certificate: the one it was given, or else the first it sees. */
    private static final class Remembering implements X509TrustManager {
        volatile String fingerprint;

        @Override
        public synchronized void checkServerTrusted(X509Certificate[] chain, String type)
                throws CertificateException {
            String shown;
            try {
                MessageDigest digest = MessageDigest.getInstance("SHA-256");
                shown = hex(digest.digest(chain[0].getEncoded()));
            } catch (GeneralSecurityException error) {
                throw new CertificateException(error);
            }
            if (fingerprint == null) {
                fingerprint = shown;
            } else if (!fingerprint.equals(shown)) {
                throw new CertificateException("This is not the laptop that was connected");
            }
        }

        @Override
        public void checkClientTrusted(X509Certificate[] chain, String type)
                throws CertificateException {
            throw new CertificateException("Not used");
        }

        @Override
        public X509Certificate[] getAcceptedIssuers() {
            return new X509Certificate[0];
        }
    }

    private static String reason(HttpURLConnection connection) throws IOException {
        try (InputStream body = connection.getErrorStream()) {
            if (body != null) {
                return new JSONObject(text(body)).optString("error");
            }
        } catch (JSONException ignored) {
            // Not from the laptop's own page, so there is nothing to show
        }
        return "";
    }

    private static String text(InputStream body) throws IOException {
        ByteArrayOutputStream all = new ByteArrayOutputStream();
        copy(body, all);
        return all.toString("UTF-8");
    }

    static void copy(InputStream from, OutputStream to) throws IOException {
        byte[] part = new byte[16384];
        int count;
        while ((count = from.read(part)) != -1) {
            to.write(part, 0, count);
        }
    }

    private static String hex(byte[] bytes) {
        StringBuilder text = new StringBuilder();
        for (byte one : bytes) {
            text.append(Character.forDigit((one >> 4) & 15, 16));
            text.append(Character.forDigit(one & 15, 16));
        }
        return text.toString();
    }
}
