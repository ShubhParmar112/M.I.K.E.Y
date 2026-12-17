package app.mikey;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Mikey himself, on the computer. All the thinking, hearing and speaking is done there, and
 * Alone.java does what it can when there is no reaching it.
 */
final class Gateway {
    interface Events { void on(JSONObject event) throws JSONException; }

    private final String url, token;
    private volatile HttpURLConnection open;

    Gateway(Context context) {
        SharedPreferences kept = context.getSharedPreferences("mikey", Context.MODE_PRIVATE);
        url = kept.getString("url", "");
        token = kept.getString("token", "");
    }

    boolean paired() { return !url.isEmpty(); }

    private HttpURLConnection post(String path, String type, byte[] body, int patience) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url + path).openConnection();
        open = c;
        c.setConnectTimeout(5_000); // a computer that is off never answers at all
        c.setReadTimeout(patience);
        c.setRequestMethod("POST");
        c.setDoOutput(true);
        c.setRequestProperty("Authorization", "Bearer " + token);
        c.setRequestProperty("Content-Type", type);
        c.setFixedLengthStreamingMode(body.length);
        c.getOutputStream().write(body);
        if (c.getResponseCode() != 200) throw new IOException("the computer answered " + c.getResponseCode());
        return c;
    }

    private static byte[] all(InputStream in) throws IOException {
        ByteArrayOutputStream kept = new ByteArrayOutputStream();
        byte[] some = new byte[8192];
        for (int n; (n = in.read(some)) > 0; ) kept.write(some, 0, n);
        return kept.toByteArray();
    }

    private static byte[] bytes(JSONObject o) { return o.toString().getBytes(StandardCharsets.UTF_8); }

    /** Whether the computer can be reached at all, and quickly: nothing there has to start for this. */
    boolean there() {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(url + "/app/icon.svg").openConnection();
            c.setConnectTimeout(5_000);
            c.setReadTimeout(5_000);
            int code = c.getResponseCode();
            c.disconnect();
            return code == 200;
        } catch (IOException e) {
            return false;
        }
    }

    /** Somebody is about to ask something: what is slow to start on the computer starts now. */
    void ready() throws IOException {
        all(post("/v1/ready?voice=true&phone=true", "application/json", new byte[0], 60_000).getInputStream());
    }

    /** What came of the last thing done on this phone, for the next one. Waits until there is one. */
    JSONObject hands(JSONObject came) throws IOException, JSONException {
        return new JSONObject(new String(all(post("/v1/hands", "application/json", bytes(came), 60_000).getInputStream()), StandardCharsets.UTF_8));
    }

    /** What was said, as {text, language}. */
    JSONObject hear(byte[] wav) throws IOException, JSONException {
        return new JSONObject(new String(all(post("/v1/voice/hear", "audio/wav", wav, 60_000).getInputStream()), StandardCharsets.UTF_8));
    }

    /** One request, and everything that happens until it is answered. */
    void turn(String session, String said, String language, Events events) throws IOException, JSONException {
        JSONObject ask = new JSONObject().put("session_id", session).put("input", said)
            .put("spoken_language", language).put("surface", "android");
        HttpURLConnection c = post("/v1/turns", "application/json", bytes(ask), 0);
        try (BufferedReader in = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8))) {
            for (String line; (line = in.readLine()) != null; )
                if (line.startsWith("data:")) events.on(new JSONObject(line.substring(5)));
        }
    }

    /** The answer in the voice he has on the computer. */
    byte[] say(JSONObject answer) throws IOException, JSONException {
        JSONObject ask = new JSONObject();
        for (String k : new String[] {"text", "spoken", "spoken_language", "tier"})
            if (answer.has(k) && !answer.isNull(k)) ask.put(k, answer.get(k));
        return all(post("/v1/voice/say", "application/json", bytes(ask), 60_000).getInputStream());
    }

    void decide(String approval, boolean allowed) throws IOException, JSONException {
        HttpURLConnection waiting = open; // the turn, which goes on
        post("/v1/approvals/" + approval, "application/json",
            bytes(new JSONObject().put("approved", allowed).put("scope", "once")), 15_000).disconnect();
        open = waiting;
    }

    void hangUp() {
        HttpURLConnection c = open;
        if (c != null) new Thread(c::disconnect).start();
    }
}
