package app.mikey;

import android.content.Context;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.util.Log;

import org.json.JSONException;
import org.json.JSONObject;
import org.vosk.Model;
import org.vosk.Recognizer;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayDeque;
import java.util.Arrays;
import java.util.regex.Pattern;

/** The microphone: waits for his name with a small offline model, then records one request. */
final class Ear extends Thread {
    /** Tenths of a second he waits for somebody to begin: after his name, and after an answer. */
    static final int WAIT_FIRST = 70, WAIT_NEXT = 60;

    private static final String TAG = "Mikey";
    private static final int RATE = 16_000, CHUNK = RATE / 10; // a tenth of a second
    /** The pause that ends a request, and the longest one, in tenths of a second. */
    private static final int PAUSE = 8, LONGEST = 300;
    /** The rest are there to be heard instead of his name by what only sounds a bit like it. */
    private static final String NAMES = "[\"hey mikey\", \"mikey\", \"hi mikey\", \"okay mikey\", \"hey mickey\", \"hey mike\", \"hey\", \"mike\", \"my key\", "
        + "\"make it\", \"hey man\", \"my\", \"the\", \"a\", \"okay\", \"hi\", \"hey monkey\", \"hey maggie\", \"[unk]\"]";
    /** The name alone counts when it is all that was said, and not inside a sentence about him. */
    private static final Pattern CALLED = Pattern.compile(
        "\\b(?:hey|hi|okay) (?:mikey|mickey)\\b|\\bhey mike$|^(?:(?:the|a|my) )?mikey$");

    volatile boolean running = true;
    private volatile boolean fresh;
    private volatile int wait = WAIT_FIRST;
    private final ListenService him;
    private final Object using = new Object();
    private Model model; // only with `using` held: closed under somebody, it takes the app down

    Ear(ListenService him) {
        super("ear");
        this.him = him;
    }

    /** Begin a new recording. */
    void begin(int tenths) {
        wait = tenths;
        fresh = true;
    }

    @Override public void run() {
        Recognizer name;
        try {
            Model read = new Model(unpacked(him).getPath());
            synchronized (using) { model = read; }
            name = new Recognizer(read, RATE, NAMES);
        } catch (IOException e) {
            Log.e(TAG, "cannot listen for the name", e);
            him.stopSelf();
            return;
        }
        int room = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord mic = null;
        try {
            mic = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, Math.max(room, CHUNK * 2 * 10));
            mic.startRecording();
            Log.i(TAG, "listening");
            listen(mic, name);
        } catch (IllegalStateException | SecurityException e) {
            Log.e(TAG, "no microphone", e);
            him.stopSelf();
        } finally {
            if (mic != null) mic.release();
            name.close();
            synchronized (using) {
                model.close();
                model = null;
            }
        }
    }

    private void listen(AudioRecord mic, Recognizer name) {
        short[] now = new short[CHUNK];
        ArrayDeque<short[]> before = new ArrayDeque<>(); // the start of a word is quieter than its middle
        double near = 0;
        double floor = 60, peak = 0, most = 0;
        long ticks = 0;
        String last = "";
        int quiet = 0, heard = 0, loudRun = 0, loud = 0, silence = 0;
        boolean began = false;
        ByteArrayOutputStream said = new ByteArrayOutputStream();
        ArrayDeque<byte[]> lead = new ArrayDeque<>();
        while (running) {
            for (int got = 0; got < CHUNK; ) {
                int n = mic.read(now, got, CHUNK - got);
                if (n <= 0) {
                    Log.w(TAG, "microphone: " + n);
                    him.stopSelf();
                    return;
                }
                got += n;
            }
            double level = level(now);
            // `adb shell setprop log.tag.Mikey DEBUG` shows what the microphone gets.
            most = Math.max(most, level);
            if (++ticks % 20 == 0) {
                if (Log.isLoggable(TAG, Log.DEBUG)) Log.d(TAG, "loudest " + (int) most + ", floor " + (int) floor + ", " + him.mode + ", " + last);
                most = 0;
            }
            if (him.mode != ListenService.Mode.LISTENING) {
                if (level < floor * 1.6) floor = Math.max(25, floor * 0.97 + level * 0.03);
                else floor = Math.min(floor * 1.002, 2500); // a room that got louder for good
                if (him.mode == ListenService.Mode.SPEAKING) him.look("speaking", shine(level, floor));
                // There is nothing to make out in silence, and that is what most of the day is.
                quiet = level > floor * 1.5 ? 0 : quiet + 1;
                if (quiet >= 15) {
                    if (quiet == 15) name.reset();
                    before.add(now.clone());
                    if (before.size() > 5) before.poll();
                    continue;
                }
                // Somebody across the room comes in too faint for the model: turned up, as ears do.
                near = Math.max(level, near * 0.93);
                double up = Math.max(1, Math.min(16, 3000 / near));
                while (!before.isEmpty()) name.acceptWaveForm(turnedUp(before.poll(), up), CHUNK);
                String words = words(name.acceptWaveForm(turnedUp(now, up), CHUNK) ? name.getResult() : name.getPartialResult());
                if (!words.isEmpty()) last = words;
                if (CALLED.matcher(words).find()) {
                    Log.i(TAG, "called: " + words + ", level " + (int) level + ", floor " + (int) floor);
                    name.reset();
                    him.called();
                }
                continue;
            }
            if (fresh) {
                fresh = began = false;
                said.reset();
                lead.clear();
                heard = loudRun = loud = silence = 0;
                peak = 0;
            }
            heard++;
            him.look("listening", shine(level, floor));
            // Against the room's noise to begin, and then also against the voice itself, so that
            // what goes on quietly behind somebody does not keep him waiting.
            boolean isLoud = level > Math.max(Math.max(floor * 2.2, 90), peak * 0.07);
            peak = Math.max(peak, level);
            byte[] bytes = bytes(now);
            if (!began) {
                lead.add(bytes);
                if (lead.size() > 6) lead.poll();
                loudRun = isLoud && heard > 3 ? loudRun + 1 : 0; // the end of his name is still in the air at first
                if (loudRun >= 2) {
                    began = true;
                    loud = loudRun;
                    for (byte[] b : lead) said.write(b, 0, b.length);
                } else if (heard > wait) {
                    Log.i(TAG, "nobody spoke: peak " + (int) peak + ", floor " + (int) floor);
                    him.unheard();
                }
                continue;
            }
            said.write(bytes, 0, bytes.length);
            silence = isLoud ? 0 : silence + 1;
            if (isLoud) loud++;
            if (silence < PAUSE && said.size() < LONGEST * CHUNK * 2) continue;
            if (loud < 3) { // a knock, not a word
                fresh = true;
                continue;
            }
            Log.i(TAG, "heard " + said.size() / CHUNK / 2 + " tenths, peak " + (int) peak + ", floor " + (int) floor);
            him.said(wav(louder(said.toByteArray())));
        }
    }

    /** What was said, made out on the phone: rougher than the computer's hearing, and English only. */
    String words(byte[] wav) throws IOException {
        synchronized (using) {
            if (model == null) throw new IOException("not listening");
            try (Recognizer any = new Recognizer(model, RATE)) {
                byte[] sound = Arrays.copyOfRange(wav, 44, wav.length); // after the header wav() puts there
                any.acceptWaveForm(sound, sound.length);
                return words(any.getFinalResult());
            }
        }
    }

    private static String words(String json) {
        try {
            JSONObject o = new JSONObject(json);
            return o.optString("partial", o.optString("text"));
        } catch (JSONException e) {
            return "";
        }
    }

    /** How bright the light burns: nothing at the room's noise, all of it thirty times above. */
    private static double shine(double level, double floor) {
        return Math.max(0, Math.log(level / floor) / Math.log(30));
    }

    private static short[] turnedUp(short[] some, double by) {
        short[] loud = new short[some.length];
        for (int i = 0; i < some.length; i++) loud[i] = (short) Math.max(-32768, Math.min(32767, some[i] * by));
        return loud;
    }

    /** As loud as it can be without breaking up: a quiet phone is hard to make out otherwise. */
    private static byte[] louder(byte[] sound) {
        ByteBuffer b = ByteBuffer.wrap(sound).order(ByteOrder.LITTLE_ENDIAN);
        int most = 1;
        for (int i = 0; i < sound.length; i += 2) most = Math.max(most, Math.abs((int) b.getShort(i)));
        double by = Math.min(40, 24_000.0 / most);
        for (int i = 0; i < sound.length; i += 2) b.putShort(i, (short) (b.getShort(i) * by));
        return sound;
    }

    private static double level(short[] some) {
        double sum = 0;
        for (short s : some) sum += (double) s * s;
        return Math.sqrt(sum / some.length);
    }

    private static byte[] bytes(short[] some) {
        ByteBuffer b = ByteBuffer.allocate(some.length * 2).order(ByteOrder.LITTLE_ENDIAN);
        b.asShortBuffer().put(some);
        return b.array();
    }

    private static byte[] wav(byte[] sound) {
        return ByteBuffer.allocate(44 + sound.length).order(ByteOrder.LITTLE_ENDIAN)
            .put("RIFF".getBytes()).putInt(36 + sound.length).put("WAVEfmt ".getBytes()).putInt(16)
            .putShort((short) 1).putShort((short) 1).putInt(RATE).putInt(RATE * 2)
            .putShort((short) 2).putShort((short) 16)
            .put("data".getBytes()).putInt(sound.length).put(sound).array();
    }

    /** The voice model, out of the app and into a folder, which is how the library wants it. */
    private static File unpacked(Context context) throws IOException {
        File there = new File(context.getFilesDir(), "model-1"), part = new File(context.getFilesDir(), "model.part");
        if (there.isDirectory()) return there;
        remove(part);
        copy(context, "model", part);
        if (!part.renameTo(there)) throw new IOException("the voice model could not be put in place");
        return there;
    }

    private static void remove(File file) {
        File[] inside = file.listFiles();
        if (inside != null) for (File f : inside) remove(f);
        file.delete();
    }

    private static void copy(Context context, String from, File to) throws IOException {
        String[] inside = context.getAssets().list(from);
        if (inside != null && inside.length > 0) {
            if (!to.mkdirs()) throw new IOException("no room for " + to);
            for (String one : inside) copy(context, from + "/" + one, new File(to, one));
            return;
        }
        try (InputStream in = context.getAssets().open(from); OutputStream out = new FileOutputStream(to)) {
            byte[] some = new byte[65536];
            for (int n; (n = in.read(some)) > 0; ) out.write(some, 0, n);
        }
    }
}
