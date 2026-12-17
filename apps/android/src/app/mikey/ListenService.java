package app.mikey;

import android.app.KeyguardManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.PixelFormat;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/**
 * Talks with whoever says "Hey Mikey".
 *
 * Waiting for the name (Ear.java) happens on the phone and nothing leaves it. Once called,
 * what is said until a pause goes to the person's own computer, which hears, thinks and
 * answers in the voice it always has. Then he listens for a few seconds more, so that a
 * conversation needs his name only once. While the computer is off or out of reach, the
 * phone does what it can by itself (Alone.java).
 */
public final class ListenService extends Service {
    static volatile ListenService on;

    private static final String TAG = "Mikey", STOP = "stop";
    private static final Pattern NAME_FIRST = Pattern.compile(
        "^\\W*(?:(?:hey|hi|hello|ok|okay|i'm|a)\\W+)?(?:mikey|mickey|micky|miki|mike|mykey)\\b[\\s,.!?-]*",
        Pattern.CASE_INSENSITIVE);
    private static final Pattern ENOUGH = Pattern.compile(
        "^\\W*(?:stop(?: it)?|bye|goodbye|good ?night|never ?mind|nothing|cancel|go to sleep|"
        + "that(?:'|’)?s (?:all|it)|thanks?|thank you)(?:[\\s,]+mikey)?\\W*$", Pattern.CASE_INSENSITIVE);

    enum Mode { ASLEEP, LISTENING, BUSY, SPEAKING }

    private final Handler main = new Handler(Looper.getMainLooper());
    volatile Mode mode = Mode.ASLEEP;
    private volatile int turn; // goes up when he is stopped or called again, and what was going on gives up
    private volatile Gateway gateway;
    private volatile boolean away; // the computer, when it was last tried
    private volatile CountDownLatch known; // open once it has been tried for this call
    private Alone alone;
    private String session = "";
    private long lastUsed;

    private Ear ear;
    private Face face;
    private boolean shown, small, usingPhone;
    private LockActivity lock;
    private MediaPlayer player;
    private AudioFocusRequest focus;
    private PowerManager.WakeLock awake, lit;

    static void start(Context context, boolean listen) {
        context.startForegroundService(new Intent(context, ListenService.class).putExtra("listen", listen));
    }

    // --- the service -----------------------------------------------------------

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public void onCreate() {
        super.onCreate();
        getSystemService(NotificationManager.class).createNotificationChannel(
            new NotificationChannel("ear", "Listening", NotificationManager.IMPORTANCE_LOW));
        PendingIntent stop = PendingIntent.getService(this, 0,
            new Intent(this, ListenService.class).setAction(STOP), PendingIntent.FLAG_IMMUTABLE);
        PendingIntent open = PendingIntent.getActivity(this, 0,
            new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        startForeground(1, new Notification.Builder(this, "ear").setSmallIcon(R.drawable.mark)
            .setContentTitle("Say “Hey Mikey”").setContentIntent(open).setOngoing(true)
            .addAction(new Notification.Action.Builder(null, "Stop listening", stop).build()).build(),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
        PowerManager power = getSystemService(PowerManager.class);
        awake = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mikey:ear");
        awake.acquire();
        lit = power.newWakeLock(PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP, "mikey:face");
        lit.setReferenceCounted(false);
        on = this;
        ear = new Ear(this);
        ear.start();
    }

    @Override public int onStartCommand(Intent intent, int flags, int id) {
        if (intent != null && STOP.equals(intent.getAction())) stopSelf();
        else if (intent != null && intent.getBooleanExtra("listen", false)) called();
        return START_STICKY;
    }

    @Override public void onDestroy() {
        on = null;
        ear.running = false;
        turn++;
        mode = Mode.ASLEEP;
        quietNow();
        hide();
        if (face != null) face.end();
        main.removeCallbacks(rest);
        synchronized (this) { if (alone != null) alone.end(); }
        awake.release();
        super.onDestroy();
    }

    // --- the conversation ------------------------------------------------------

    /** On to the next thing, unless he was stopped or called again in the meantime. */
    private synchronized boolean enter(int mine, Mode next) {
        if (mine != turn) return false;
        mode = next;
        return true;
    }

    private synchronized boolean listenFor(int mine, int tenths) {
        if (mine != turn) return false;
        ear.begin(tenths);
        mode = Mode.LISTENING;
        return true;
    }

    /** By name, by the assistant gesture, or while he was busy: whatever it was, he listens now. */
    synchronized void called() {
        Gateway was = gateway;
        if (was != null && mode == Mode.BUSY) was.hangUp();
        turn++;
        listenFor(turn, Ear.WAIT_FIRST);
        main.post(this::quietNow);
        gateway = new Gateway(this);
        CountDownLatch looked = known = new CountDownLatch(1);
        int mine = turn;
        new Thread(() -> {
            boolean there = new Gateway(this).there();
            if (mine == turn) away = !there;
            looked.countDown();
            if (!there) {
                // Tailscale may only have been put to sleep: for the next question, or this one.
                sendBroadcast(new Intent("com.tailscale.ipn.CONNECT_VPN").setClassName("com.tailscale.ipn", "com.tailscale.ipn.IPNReceiver"));
                alone(); // his voice takes a moment to start
                return;
            }
            try {
                new Gateway(this).ready();
            } catch (IOException e) {
                Log.i(TAG, "not ready: " + e); // and said, if there is a question
            }
        }).start();
        if (System.currentTimeMillis() - lastUsed > 10 * 60_000) {
            session = "android-" + System.currentTimeMillis();
            if (alone != null) alone.afresh();
        }
        lastUsed = System.currentTimeMillis();
        getSystemService(Vibrator.class).vibrate(VibrationEffect.createOneShot(35, VibrationEffect.DEFAULT_AMPLITUDE));
        main.post(() -> {
            usingPhone = false;
            show(false);
            say("Listening", "", "");
            face.ask(null, null);
        });
    }

    /** Nobody said anything. */
    synchronized void unheard() { if (mode == Mode.LISTENING) sleep(); }

    private synchronized void sleep() {
        turn++;
        mode = Mode.ASLEEP;
        int mine = turn;
        main.post(() -> {
            quietNow();
            if (face != null) face.leave();
        });
        main.postDelayed(() -> { if (mine == turn) hide(); }, 280); // once it has faded
    }

    private void stopNow() {
        Gateway was = gateway;
        if (was != null && mode == Mode.BUSY) was.hangUp();
        sleep();
    }

    /** The ear has a whole request. */
    synchronized void said(byte[] wav) {
        if (mode != Mode.LISTENING) return;
        mode = Mode.BUSY;
        int mine = turn;
        new Thread(() -> talk(wav, mine), "talk").start();
    }

    private void talk(byte[] wav, int mine) {
        Gateway to = gateway;
        String said = "", language = "en";
        try {
            look("hearing", 0);
            tell(mine, "Making out what you said", "", "");
            // Away the last time: not waited for again, and if it is back that is known by now.
            if (!away) known.await(6, TimeUnit.SECONDS);
            if (!away) try {
                JSONObject heard = to.hear(wav);
                said = heard.optString("text");
                language = heard.optString("language", "en");
            } catch (IOException e) {
                if (mine != turn) return; // hung up on purpose
                Log.i(TAG, "by himself: " + e);
                away = true;
            }
            if (away) said = ear.words(wav);
            if (mine != turn) return;
            said = NAME_FIRST.matcher(said.trim()).replaceFirst("").trim();
            if (said.isEmpty()) { // only his name, or nothing he could make out
                tell(mine, "Listening", "", "");
                listenFor(mine, Ear.WAIT_NEXT);
                return;
            }
            if (ENOUGH.matcher(said).matches()) { sleep(); return; }
            if (away && said.indexOf(' ') < 0 && Asked.of(said, 0) == null) { // a "yeah" to somebody else in the room
                tell(mine, "Listening", "", "");
                listenFor(mine, Ear.WAIT_NEXT);
                return;
            }
            String request = said;
            Log.i(TAG, "understood");
            look("thinking", 0);
            tell(mine, "Thinking", request, "");
            if (away) {
                byHimself(request, mine);
                return;
            }
            JSONObject[] answer = {null};
            to.turn(session, said, language,
                e -> { if (mine == turn) happened(e, request, mine, answer); });
            if (mine != turn) return;
            lastUsed = System.currentTimeMillis();
            if (answer[0] == null) throw new IOException("no answer came");
            String text = answer[0].optString("text").replaceAll("[*_`#]+", "");
            Log.i(TAG, "answered");
            tell(mine, "", request, text); // to read while his voice is made
            byte[] voice;
            try {
                voice = to.say(answer[0]);
            } catch (IOException e) {
                if (mine != turn) return;
                Log.i(TAG, "in the phone's voice: " + e);
                try {
                    voice = alone().say(text);
                } catch (IOException none) {
                    later(mine); // the answer itself is there to read
                    return;
                }
            }
            if (mine != turn) return;
            speak(voice, mine);
        } catch (IOException | JSONException | InterruptedException e) {
            if (mine != turn) return; // hung up on purpose
            Log.w(TAG, "the computer", e);
            tell(mine, "", said, away ? "I could not make that out on my own, and your computer is out of reach."
                : "I lost your computer before it had finished. Part of it may be done already.");
            later(mine);
        }
    }

    private final Runnable rest = () -> { if (alone != null) alone.rest(); };

    private synchronized Alone alone() {
        if (alone == null) alone = new Alone(this);
        return alone;
    }

    /** Without the computer. */
    private void byHimself(String request, int mine) {
        Alone.Reply reply = alone().answer(request);
        if (mine != turn) return;
        lastUsed = System.currentTimeMillis();
        Log.i(TAG, reply.guess ? "answered alone, by the model" : "answered alone");
        main.removeCallbacks(rest);
        main.postDelayed(rest, 5 * 60_000);
        if (reply.opened) main.post(() -> { if (mine == turn) { usingPhone = true; show(true); } });
        tell(mine, reply.guess ? "From the small model on this phone" : "On my own, without your computer", request, reply.text);
        try {
            byte[] voice = alone().say(reply.text);
            if (mine == turn) speak(voice, mine);
        } catch (IOException e) {
            Log.w(TAG, "no voice", e);
            later(mine); // it can still be read
        }
    }

    /** This is read, not heard. */
    private void later(int mine) {
        look("asleep", 0);
        main.post(() -> { if (mine == turn && face != null) face.speaks(0); });
        main.postDelayed(() -> { if (mine == turn) sleep(); }, 6000);
    }

    private void happened(JSONObject e, String request, int mine, JSONObject[] answer) throws JSONException {
        String kind = e.optString("kind"), tool = e.optString("tool");
        if (kind.equals("final")) {
            answer[0] = e;
        } else if (kind.equals("error")) {
            answer[0] = new JSONObject().put("text", "Sorry, that did not work. " + e.optString("message"));
        } else if (kind.equals("action")) {
            boolean here = tool.equals("android");
            if (here) main.post(() -> { if (mine == turn) { usingPhone = true; show(true); } });
            tell(mine, here ? "Using this phone"
                : tool.equals("screen") || tool.equals("open") ? "Using your computer"
                : tool.startsWith("web") ? "Looking it up"
                : tool.startsWith("memory") ? "Remembering" : "Working", request, "");
        } else if (kind.equals("approval_request")) {
            String what = wanted(e), id = e.optString("approval_id");
            main.post(() -> {
                if (mine != turn) return;
                show(false);
                say("Needs your OK", request, "");
                KeyguardManager guard = getSystemService(KeyguardManager.class);
                face.ask(what, allowed -> {
                    if (!allowed || !guard.isDeviceLocked()) decided(id, allowed);
                    else if (lock != null) guard.requestDismissKeyguard(lock, new KeyguardManager.KeyguardDismissCallback() {
                        // Whoever picks up a locked phone is not its owner until they have unlocked it.
                        @Override public void onDismissSucceeded() { decided(id, true); }
                    });
                });
            });
        } else if (kind.equals("action_result")) {
            main.post(() -> {
                if (mine != turn) return;
                face.ask(null, null); // answered, perhaps on another screen
                if (usingPhone) show(true);
            });
        }
    }

    private void decided(String id, boolean allowed) {
        face.ask(null, null);
        if (usingPhone) show(true);
        new Thread(() -> {
            try {
                gateway.decide(id, allowed);
            } catch (IOException | JSONException e) {
                Log.w(TAG, "approval", e);
            }
        }).start();
    }

    /** What exactly is being agreed to, in words. */
    private static String wanted(JSONObject e) {
        JSONObject args = e.optJSONObject("args");
        if (args == null) args = new JSONObject();
        StringBuilder s = new StringBuilder();
        if (!args.optString("presses").isEmpty()) {
            s.append("Press “").append(args.optString("presses")).append("” in ")
                .append(args.optString("window", args.optString("app"))).append('?');
            if (!args.optString("typed").isEmpty()) s.append("\n\nTyped there: ").append(args.optString("typed"));
            if (!args.optString("screen").isEmpty()) s.append("\n\nOn the screen: ").append(args.optString("screen"));
        } else {
            JSONObject preview = e.optJSONObject("preview");
            String tool = e.optString("tool"), sum = preview == null ? "" : preview.optString("summary").replace("`", "");
            s.append(tool.equals("run_command") ? "Run a command on your computer?"
                : tool.equals("git") ? "Change your git repository?"
                : tool.equals("memory_forget") ? "Forget something for good?" : "Allow " + tool + "?");
            s.append("\n\n").append(sum.isEmpty() ? args.toString() : sum);
        }
        return s.length() > 600 ? s.substring(0, 600) + "…" : s.toString();
    }

    private void speak(byte[] voice, int mine) throws IOException {
        File file = new File(getCacheDir(), "answer");
        try (FileOutputStream out = new FileOutputStream(file)) {
            out.write(voice);
        }
        main.post(() -> {
            if (mine != turn) return;
            try {
                AudioAttributes as = new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build();
                focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                    .setAudioAttributes(as).build();
                getSystemService(AudioManager.class).requestAudioFocus(focus);
                player = new MediaPlayer();
                player.setAudioAttributes(as);
                player.setDataSource(file.getPath());
                player.setOnCompletionListener(p -> {
                    if (mine != turn) return;
                    quietNow();
                    if (face != null) face.state("Listening");
                    listenFor(mine, Ear.WAIT_NEXT); // and go on without his name
                });
                player.prepare();
                if (enter(mine, Mode.SPEAKING)) {
                    player.start();
                    if (face != null) face.speaks(player.getDuration());
                    Log.i(TAG, "speaking");
                } else {
                    quietNow();
                }
            } catch (IOException | IllegalStateException e) {
                Log.w(TAG, "cannot play the answer", e);
                later(mine);
            }
        });
    }

    private void quietNow() {
        if (player != null) {
            player.release();
            player = null;
        }
        if (focus != null) {
            getSystemService(AudioManager.class).abandonAudioFocusRequest(focus);
            focus = null;
        }
    }

    // --- what is seen ----------------------------------------------------------

    private void tell(int mine, String now, String heard, String answer) {
        main.post(() -> { if (mine == turn) say(now, heard, answer); });
    }

    private void say(String now, String heard, String answer) {
        if (face != null) face.words(now, heard, answer, !answer.isEmpty());
    }

    void look(String name, double level) {
        main.post(() -> { if (face != null && (shown || lock != null)) face.light(name, level); });
    }

    private WindowManager windows() { return getSystemService(WindowManager.class); }

    /** Tiny while he uses the phone himself, so that he does not cover what he presses. */
    private void show(boolean tiny) {
        if (face == null) face = new Face(this, this::stopNow);
        lit.acquire(10 * 60_000);
        if (tiny && lock != null) {
            lock.let(face);
            lock = null;
        }
        if (!tiny && lock == null && getSystemService(KeyguardManager.class).isKeyguardLocked()) {
            if (shown) windows().removeView(face);
            shown = small = false;
            face.small(false);
            startActivity(new Intent(this, LockActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            return;
        }
        if (lock != null || (shown && tiny == small)) return;
        float dp = getResources().getDisplayMetrics().density;
        int side = tiny ? Math.round(104 * dp) : WindowManager.LayoutParams.MATCH_PARENT;
        WindowManager.LayoutParams place = new WindowManager.LayoutParams(side, side,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY, WindowManager.LayoutParams.FLAG_HARDWARE_ACCELERATED
                | (tiny ? WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                    : WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS),
            PixelFormat.TRANSLUCENT);
        place.gravity = Gravity.TOP | Gravity.END;
        if (tiny) {
            place.y = Math.round(36 * dp);
            place.alpha = 0.75f; // above 0.8 Android drops the presses made underneath it
        }
        wholeScreen(face, place, !tiny);
        place.setTitle("Mikey");
        face.small(tiny);
        if (shown) windows().updateViewLayout(face, place);
        else windows().addView(face, place);
        shown = true;
        small = tiny;
    }

    /** Behind the camera's hole and without the phone's own bars, or with them. */
    @SuppressWarnings("deprecation") // the newer way does nothing in a window of this kind
    static void wholeScreen(View view, WindowManager.LayoutParams place, boolean whole) {
        place.layoutInDisplayCutoutMode = whole
            ? WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            : WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_DEFAULT;
        view.setSystemUiVisibility(!whole ? 0 : View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
            | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    /** The lock screen's window is ready for it. */
    void faceOn(LockActivity activity) {
        if (face == null || shown || mode == Mode.ASLEEP) {
            activity.finish();
            return;
        }
        lock = activity;
        activity.hold(face);
    }

    /** The lock screen's window is gone: swiped away, or the phone unlocked. */
    void faceOff(LockActivity activity) {
        if (lock != activity) return;
        activity.empty();
        lock = null;
        if (mode == Mode.ASLEEP) return;
        if (getSystemService(KeyguardManager.class).isKeyguardLocked()) stopNow(); // never there unseen
        else show(usingPhone);
    }

    private void hide() {
        if (shown) windows().removeView(face);
        shown = small = false;
        if (lock != null) {
            LockActivity was = lock;
            lock = null;
            was.let(face);
        }
        if (lit.isHeld()) lit.release();
    }
}
