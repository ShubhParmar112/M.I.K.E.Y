package app.mikey;

import android.app.ActivityManager;
import android.content.Context;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.UUID;

/**
 * A small model on the phone, for questions while the computer is away. It only talks: nothing it
 * says is ever carried out. llama.cpp runs it as a program of its own, which only this app can
 * reach, started for the first question and stopped when there have been none for a while. The
 * model is a file that `mikey android --app --brain` puts there.
 */
final class Brain {
    /** Measured: it takes 1.3 GB, and the phone needs some of the rest to stay itself. */
    private static final long ROOM = 1_700L << 20;
    private static final int KEPT = 3; // exchanges it is reminded of

    private static final String WHO = "You are Mikey, a polite voice assistant. Address the user as sir. "
        + "Answer general questions, explain things, and give practical advice from your own knowledge, in one or two short factual "
        + "sentences. No lists, no markdown, no comparisons, no jokes unless asked for one. "
        + "If you do not recognise a name or are not sure of a fact, say only that you do not know it. "
        + "You cannot send, open, change or remember anything, and have no news. Asked for that, say that it needs the computer.";

    /** There is no room for it just now. */
    static final class Full extends IOException { }

    private final Context context;
    private final File model;
    private final ArrayDeque<String[]> before = new ArrayDeque<>();
    private Process running;
    private String at, key;

    Brain(Context context) {
        this.context = context;
        model = new File(context.getExternalFilesDir(null), "brain.gguf");
    }

    boolean there() { return model.isFile(); }

    private static boolean alive(Process p) { return p != null && p.isAlive(); }

    private void start() throws IOException, InterruptedException {
        if (alive(running)) return;
        ActivityManager.MemoryInfo memory = new ActivityManager.MemoryInfo();
        context.getSystemService(ActivityManager.class).getMemoryInfo(memory);
        if (memory.availMem < ROOM) throw new Full();
        int port;
        try (ServerSocket free = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) { port = free.getLocalPort(); }
        at = "http://127.0.0.1:" + port;
        key = UUID.randomUUID().toString(); // or any app on the phone could ask it things
        String here = context.getApplicationInfo().nativeLibraryDir;
        ProcessBuilder how = new ProcessBuilder(here + "/libllama-server.so", "-m", model.getPath(), "-t", "2", "-c", "2048", "-np", "1",
            "--host", "127.0.0.1", "--port", String.valueOf(port), "--no-webui", "--jinja", "--reasoning-budget", "0");
        how.environment().put("LD_LIBRARY_PATH", here);
        how.environment().put("LLAMA_API_KEY", key); // not on the command line
        how.directory(context.getCacheDir());
        how.redirectErrorStream(true).redirectOutput(new File(context.getCacheDir(), "brain.log"));
        running = how.start();
        for (int i = 0; i < 120; i++) {
            if (!running.isAlive()) throw new IOException("the model stopped with " + running.exitValue());
            try {
                call("/health", null, 2_000);
                Log.i("Mikey", "the phone's model is ready");
                return;
            } catch (IOException loading) {
                Thread.sleep(250);
            }
        }
        stop();
        throw new IOException("the model did not start");
    }

    private String call(String path, JSONObject body, int patience) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(at + path).openConnection();
        c.setConnectTimeout(2_000);
        c.setReadTimeout(patience);
        c.setRequestProperty("Authorization", "Bearer " + key);
        try {
            if (body != null) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                c.getOutputStream().write(body.toString().getBytes(StandardCharsets.UTF_8));
            }
            try (InputStream in = c.getInputStream()) {
                ByteArrayOutputStream kept = new ByteArrayOutputStream();
                byte[] some = new byte[8192];
                for (int n; (n = in.read(some)) > 0; ) kept.write(some, 0, n);
                return new String(kept.toByteArray(), StandardCharsets.UTF_8);
            }
        } finally {
            c.disconnect();
        }
    }

    /** One at a time, and slow: never on the main thread. */
    synchronized String ask(String said) throws IOException, JSONException {
        try {
            start();
        } catch (InterruptedException e) {
            throw new IOException(e);
        }
        JSONArray talk = new JSONArray().put(line("system", WHO));
        for (String[] one : before) talk.put(line("user", one[0])).put(line("assistant", one[1]));
        talk.put(line("user", said));
        JSONObject choice = new JSONObject(call("/v1/chat/completions", new JSONObject().put("messages", talk).put("max_tokens", 110)
            .put("temperature", 0.1).put("cache_prompt", true)
            .put("chat_template_kwargs", new JSONObject().put("enable_thinking", false)), 60_000))
            .getJSONArray("choices").getJSONObject(0);
        String text = choice.getJSONObject("message").optString("content").replaceAll("(?s)<think>.*?</think>", "")
            .replaceAll("[*_`#]+", "").replaceAll("\\s+", " ").trim();
        // Cut off in the middle of a sentence: up to the last whole one.
        if (choice.optString("finish_reason").equals("length")) text = text.replaceFirst("(?<=[.!?]) [^.!?]*$", "");
        if (text.isEmpty()) throw new IOException("the model said nothing");
        before.add(new String[] {said, text});
        if (before.size() > KEPT) before.poll();
        return text;
    }

    private static JSONObject line(String who, String what) throws JSONException {
        return new JSONObject().put("role", who).put("content", what);
    }

    /** Another conversation, which does not go on from the last. */
    synchronized void forget() { before.clear(); }

    synchronized void stop() {
        if (running != null) running.destroy();
        running = null;
    }
}
