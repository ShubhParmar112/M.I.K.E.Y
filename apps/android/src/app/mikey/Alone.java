package app.mikey;

import android.app.KeyguardManager;
import android.app.SearchManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.hardware.camera2.CameraAccessException;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.media.AudioManager;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Bundle;
import android.provider.AlarmClock;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.speech.tts.Voice;
import android.util.Log;
import android.view.KeyEvent;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.text.SimpleDateFormat;
import java.util.Calendar;
import java.util.Date;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * Mikey while the computer cannot be reached: what this phone can do by itself, with no key, in
 * a voice of its own. What is asked for in fixed words needs no model; other questions go to a
 * small one (Brain.java), if it is here. Nothing here deletes, sends or buys.
 */
final class Alone {
    private static final String NEEDS_IT = "I can’t reach your computer, sir, and that one needs it. On my own I can open apps, "
        + "set timers and alarms, check the weather, look somebody or something up, and control this phone.";
    /** The nearest this phone has to the computer's voice: a British man, made on the phone. */
    private static final String LIKE_HIS = "en-gb-x-rjs-local";

    static final class Reply {
        final String text;
        /** Something was put on the screen that he should not stand in front of. */
        final boolean opened;
        /** The small model's own words, which may be wrong. */
        final boolean guess;
        Reply(String text, boolean opened) { this(text, opened, false); }
        Reply(String text, boolean opened, boolean guess) {
            this.text = text;
            this.opened = opened;
            this.guess = guess;
        }
    }

    private final Context context;
    private final Brain brain;
    private boolean warned; // in this conversation
    private final TextToSpeech voice;
    private final CountDownLatch ready = new CountDownLatch(1);
    private volatile boolean speaks;

    Alone(Context context) {
        this.context = context;
        brain = new Brain(context);
        voice = new TextToSpeech(context, status -> {
            speaks = status == TextToSpeech.SUCCESS;
            ready.countDown();
        });
    }

    void end() {
        voice.shutdown();
        rest();
    }

    /** The model gives its memory back. */
    void rest() { new Thread(brain::stop).start(); }

    /** A new conversation. */
    void afresh() {
        warned = false;
        new Thread(brain::forget).start();
    }

    // --- doing it --------------------------------------------------------------

    Reply answer(String said) {
        Calendar now = Calendar.getInstance();
        Asked it = Asked.of(said, now.get(Calendar.HOUR_OF_DAY) * 60 + now.get(Calendar.MINUTE));
        if (it == null) return think(said, NEEDS_IT);
        try {
            switch (it.what) {
                case "open": case "youtube": case "search": return open(it);
                case "timer": case "alarm": return new Reply(clock(it), false);
                case "weather": return new Reply(weather(it.text, it.n), false);
                case "sum": return new Reply(it.n == Asked.NO_TIME ? "I would only be guessing at that sum, sir." : it.text + ", sir.", false);
                case "about": {
                    String found = null;
                    try {
                        found = about(it.text);
                    } catch (IOException e) {
                        Log.i("Mikey", "alone: " + e); // the model needs no internet
                    }
                    return found != null ? new Reply(found, false) : think(said, "I don’t know that one, sir. I’ll need your computer for it.");
                }
                default: return new Reply(control(it), false);
            }
        } catch (IOException | JSONException e) {
            Log.i("Mikey", "alone: " + e);
            return new Reply("I can’t look that up, sir. The internet is out of reach.", false);
        } catch (CameraAccessException | RuntimeException e) { // an app that refuses, a torch in use
            Log.w("Mikey", "alone", e);
            return new Reply("This phone would not let me do that, sir.", false);
        }
    }

    /** In the model's words, or `instead` where it is not the one to ask or is not here. */
    private Reply think(String said, String instead) {
        if (!brain.there() || !Asked.forTalk(said)) return new Reply(instead, false);
        try {
            String text = brain.ask(said);
            if (!warned) text += " That is from my own small memory, so do check it.";
            warned = true;
            return new Reply(text, false, true);
        } catch (Brain.Full e) {
            return new Reply("This phone is too full to think about that, sir. Closing an app or two would help.", false);
        } catch (IOException | JSONException e) {
            Log.w("Mikey", "the phone's model", e);
            return new Reply(instead, false);
        }
    }

    private String control(Asked it) throws CameraAccessException {
        AudioManager sound = context.getSystemService(AudioManager.class);
        int music = AudioManager.STREAM_MUSIC;
        switch (it.what) {
            case "time": return "It’s " + at(new Date()) + ", sir.";
            case "date": return "It’s " + new SimpleDateFormat("EEEE, d MMMM yyyy", Locale.ENGLISH).format(new Date()) + ", sir.";
            case "battery": {
                BatteryManager b = context.getSystemService(BatteryManager.class);
                return "This phone is at " + b.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) + " percent"
                    + (b.isCharging() ? " and charging, sir." : ", sir.");
            }
            case "torch_on": torch(true); return "Torch on, sir.";
            case "torch_off": torch(false); return "Torch off, sir.";
            case "volume":
                sound.setStreamVolume(music, Math.round(it.n / 100f * sound.getStreamMaxVolume(music)), 0);
                return "Volume at " + it.n + ", sir.";
            case "volume_up": case "volume_down": {
                boolean up = it.what.endsWith("up");
                for (int i = 0; i < 3; i++) sound.adjustStreamVolume(music, up ? AudioManager.ADJUST_RAISE : AudioManager.ADJUST_LOWER, 0);
                return up ? "Louder, sir." : "Quieter, sir.";
            }
            case "mute": sound.adjustStreamVolume(music, AudioManager.ADJUST_MUTE, 0); return "Muted, sir.";
            case "unmute": sound.adjustStreamVolume(music, AudioManager.ADJUST_UNMUTE, 0); return "Sound’s back, sir.";
            case "play": press(sound, KeyEvent.KEYCODE_MEDIA_PLAY); return "Done, sir.";
            case "pause": press(sound, KeyEvent.KEYCODE_MEDIA_PAUSE); return "Done, sir.";
            case "next": press(sound, KeyEvent.KEYCODE_MEDIA_NEXT); return "Next one, sir.";
            case "previous": press(sound, KeyEvent.KEYCODE_MEDIA_PREVIOUS); return "Going back, sir.";
            default: return NEEDS_IT;
        }
    }

    private static void press(AudioManager sound, int key) {
        sound.dispatchMediaKeyEvent(new KeyEvent(KeyEvent.ACTION_DOWN, key));
        sound.dispatchMediaKeyEvent(new KeyEvent(KeyEvent.ACTION_UP, key));
    }

    private void torch(boolean on) throws CameraAccessException {
        CameraManager cameras = context.getSystemService(CameraManager.class);
        for (String id : cameras.getCameraIdList())
            if (Boolean.TRUE.equals(cameras.getCameraCharacteristics(id).get(CameraCharacteristics.FLASH_INFO_AVAILABLE))) {
                cameras.setTorchMode(id, on);
                return;
            }
        throw new IllegalStateException("no torch");
    }

    private static String at(Date when) { return new SimpleDateFormat("h:mm a", Locale.ENGLISH).format(when); }

    private String clock(Asked it) {
        boolean timer = it.what.equals("timer");
        if (it.n == Asked.NO_TIME) return timer ? "For how long, sir?" : "For when, sir?";
        if (it.n == Asked.TOO_FAR) return "On my own I can only set that within the next day, sir.";
        Intent set = new Intent(timer ? AlarmClock.ACTION_SET_TIMER : AlarmClock.ACTION_SET_ALARM)
            .putExtra(AlarmClock.EXTRA_SKIP_UI, true).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        set.putExtra(AlarmClock.EXTRA_MESSAGE, !it.text.isEmpty() ? it.text : timer ? "Timer" : "Alarm");
        Calendar when = Calendar.getInstance();
        if (timer) {
            set.putExtra(AlarmClock.EXTRA_LENGTH, it.n);
            when.add(Calendar.SECOND, it.n);
        } else {
            set.putExtra(AlarmClock.EXTRA_HOUR, it.n / 60).putExtra(AlarmClock.EXTRA_MINUTES, it.n % 60);
            when.set(Calendar.HOUR_OF_DAY, it.n / 60);
            when.set(Calendar.MINUTE, it.n % 60);
        }
        context.startActivity(set);
        return (timer ? "Timer set, sir. It ends at " : "Alarm set, sir. It rings at ") + at(when.getTime())
            + (it.text.isEmpty() ? "." : ": " + it.text + ".");
    }

    private Reply open(Asked it) {
        if (context.getSystemService(KeyguardManager.class).isKeyguardLocked()) return new Reply("Unlock the phone first, sir.", false);
        Intent go;
        String name = it.text;
        if (it.what.equals("youtube")) {
            go = new Intent(Intent.ACTION_VIEW, Uri.parse("https://www.youtube.com/results?search_query=" + Uri.encode(it.text)));
            name = "YouTube for " + name;
        } else if (it.what.equals("search")) {
            go = new Intent(Intent.ACTION_WEB_SEARCH).putExtra(SearchManager.QUERY, it.text);
            name = "a search for " + name;
        } else {
            ResolveInfo app = app(it.text);
            if (app == null) return new Reply("I can’t find " + it.text + " on this phone, sir.", false);
            name = app.loadLabel(context.getPackageManager()).toString();
            go = context.getPackageManager().getLaunchIntentForPackage(app.activityInfo.packageName);
            if (go == null) return new Reply("I can’t open " + name + ", sir.", false);
        }
        context.startActivity(go.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        return new Reply("Opening " + name + ", sir.", true);
    }

    private static String plain(String s) { return s.toLowerCase(Locale.ROOT).replaceAll("[^\\p{L}\\p{N}]", ""); }

    /** The app of that name, or one whose name has it in it. */
    private ResolveInfo app(String name) {
        PackageManager all = context.getPackageManager();
        String wanted = plain(name);
        ResolveInfo close = null;
        for (ResolveInfo one : all.queryIntentActivities(new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)) {
            String has = plain(one.loadLabel(all).toString());
            if (has.equals(wanted)) return one;
            if (wanted.length() > 3 && has.contains(wanted)) close = one;
        }
        return close;
    }

    // --- looking it up ----------------------------------------------------------

    /** Given up after a few seconds: looking up a name with no name server takes twenty, and has no limit of its own. */
    private static String get(String url) throws IOException {
        FutureTask<String> asked = new FutureTask<>(() -> get((HttpURLConnection) new URL(url).openConnection()));
        new Thread(asked, "look up").start();
        try {
            return asked.get(7, TimeUnit.SECONDS);
        } catch (InterruptedException | ExecutionException | TimeoutException e) {
            throw new IOException(e);
        }
    }

    private static String get(HttpURLConnection c) throws IOException {
        c.setConnectTimeout(6_000);
        c.setReadTimeout(8_000);
        c.setRequestProperty("User-Agent", "voice-assistant/1.0"); // says nothing about this phone
        try (InputStream in = c.getInputStream()) {
            ByteArrayOutputStream kept = new ByteArrayOutputStream();
            byte[] some = new byte[8192];
            for (int n; (n = in.read(some)) > 0; ) kept.write(some, 0, n);
            return new String(kept.toByteArray(), StandardCharsets.UTF_8);
        } finally {
            c.disconnect();
        }
    }

    private String weather(String place, int day) throws IOException, JSONException {
        SharedPreferences kept = context.getSharedPreferences("alone", Context.MODE_PRIVATE);
        if (place.isEmpty()) place = kept.getString("place", "");
        if (place.isEmpty()) return "For which city, sir? Say “weather in” and its name, and I’ll remember it.";
        JSONArray found = new JSONObject(get("https://geocoding-api.open-meteo.com/v1/search?count=1&name=" + Uri.encode(place)))
            .optJSONArray("results");
        if (found == null || found.length() == 0) return "I don’t know a place called " + place + ", sir.";
        JSONObject there = found.getJSONObject(0);
        String name = there.getString("name");
        if (kept.getString("place", "").isEmpty()) kept.edit().putString("place", name).apply();
        JSONObject all = new JSONObject(get("https://api.open-meteo.com/v1/forecast?timezone=auto&forecast_days=2"
            + "&current=temperature_2m,weather_code&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"
            + "&latitude=" + there.getDouble("latitude") + "&longitude=" + there.getDouble("longitude")));
        JSONObject days = all.getJSONObject("daily"), now = all.getJSONObject("current");
        String rest = "Between " + Math.round(days.getJSONArray("temperature_2m_min").getDouble(day)) + " and "
            + Math.round(days.getJSONArray("temperature_2m_max").getDouble(day)) + " degrees, with a "
            + days.getJSONArray("precipitation_probability_max").optInt(day) + " percent chance of rain.";
        if (day == 1) return sky(days.getJSONArray("weather_code").getInt(1)) + " tomorrow in " + name + ", sir. " + rest;
        return Math.round(now.getDouble("temperature_2m")) + " degrees in " + name + ", sir. " + sky(now.getInt("weather_code")) + ". " + rest;
    }

    /** The World Meteorological Organization's numbers, as words. */
    private static String sky(int code) {
        return code == 0 ? "Clear" : code <= 2 ? "Partly cloudy" : code == 3 ? "Overcast" : code <= 48 ? "Fog" : code <= 57 ? "Drizzle"
            : code <= 67 ? "Rain" : code <= 77 ? "Snow" : code <= 82 ? "Showers" : code <= 86 ? "Snow showers" : "Thunderstorms";
    }

    /** Only the article of exactly that name, or null: the nearest one is often about something else, and would be said just as surely. */
    private String about(String what) throws IOException, JSONException {
        JSONArray titles = new JSONArray(get("https://en.wikipedia.org/w/api.php?action=opensearch&format=json&limit=5&search="
            + Uri.encode(what))).getJSONArray(1);
        for (int i = 0; i < titles.length(); i++) {
            String title = titles.getString(i);
            if (!plain(title).equals(plain(what))) continue;
            JSONObject page = new JSONObject(get("https://en.wikipedia.org/w/api.php?action=query&format=json&formatversion=2&redirects=1"
                + "&prop=extracts%7Cpageprops&ppprop=disambiguation&exintro=1&explaintext=1&exsentences=2&titles=" + Uri.encode(title)))
                .getJSONObject("query").getJSONArray("pages").getJSONObject(0);
            String text = page.optString("extract").replaceAll("\\s*\\([^()]*\\)", "").replaceAll("\\s+", " ").trim();
            return text.isEmpty() || page.has("pageprops") ? null : "From Wikipedia. " + text;
        }
        return null;
    }

    // --- his voice --------------------------------------------------------------

    /** The phone's own voice, as a sound file. Waits for it, so never on the main thread. */
    byte[] say(String text) throws IOException {
        File file = new File(context.getCacheDir(), "alone.wav");
        CountDownLatch done = new CountDownLatch(1);
        boolean[] made = {false};
        try {
            if (!ready.await(8, TimeUnit.SECONDS) || !speaks) throw new IOException("this phone has no voice");
            if (voice.setLanguage(Locale.UK) < TextToSpeech.LANG_AVAILABLE) voice.setLanguage(Locale.ENGLISH);
            Set<Voice> all = voice.getVoices();
            if (all != null) for (Voice one : all) if (one.getName().equals(LIKE_HIS)) voice.setVoice(one);
            voice.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                @Override public void onStart(String id) { }
                @Override public void onDone(String id) { made[0] = true; done.countDown(); }
                @Override public void onError(String id) { done.countDown(); }
            });
            if (voice.synthesizeToFile(text, new Bundle(), file, "answer") != TextToSpeech.SUCCESS
                || !done.await(20, TimeUnit.SECONDS) || !made[0]) throw new IOException("the phone’s voice failed");
        } catch (InterruptedException e) {
            throw new IOException(e);
        }
        return Files.readAllBytes(file.toPath());
    }
}
