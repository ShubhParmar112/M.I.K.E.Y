package app.mikey;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.app.KeyguardManager;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Bitmap;
import android.graphics.Path;
import android.graphics.Rect;
import android.net.Uri;
import android.os.Bundle;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Base64;
import android.util.DisplayMetrics;
import android.util.Log;
import android.view.Display;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Mikey's eyes and fingers on this phone: what core/reach/android.py does over adb, without adb, so
 * that it goes on working after the phone restarts. It asks the paired computer what to do next and
 * gives back what came of it. Nothing can call it from outside: it opens no port, and only the
 * computer that holds its key is asked. What needs a yes is decided there, before it gets here.
 */
public final class Hands extends AccessibilityService {
    private static final int SHORT = 648;
    /** Android allows one picture a second. */
    private static final long BETWEEN = 1_050;

    private volatile boolean running;
    private volatile long stirred;
    private volatile String front = "";
    private long pictured;

    @Override protected void onServiceConnected() {
        running = true;
        new Thread(this::work, "hands").start();
        // The phone has just been started: he listens again, which Android lets only a screen begin.
        if (SystemClock.elapsedRealtime() < 5 * 60_000 && ListenService.on == null)
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
    }

    @Override public boolean onUnbind(Intent intent) {
        running = false;
        return super.onUnbind(intent);
    }

    @Override public void onDestroy() {
        running = false;
        super.onDestroy();
    }

    @Override public void onInterrupt() { }

    @Override public void onAccessibilityEvent(AccessibilityEvent e) {
        stirred = SystemClock.uptimeMillis();
        if (e.getEventType() == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED && e.getPackageName() != null
            && e.getClassName() != null && !getPackageName().contentEquals(e.getPackageName()))
            front = e.getPackageName() + "/" + e.getClassName();
    }

    // --- the computer ----------------------------------------------------------

    private void work() {
        JSONObject came = new JSONObject();
        long rest = 2_000;
        while (running) {
            try {
                JSONObject next = new Gateway(this).hands(came);
                rest = 2_000;
                came = new JSONObject();
                if (!next.has("do")) continue;
                came.put("id", next.optString("id"));
                try {
                    came.put("said", act(next));
                } catch (Exception e) { // said to the computer, which says it to him
                    Log.w("Mikey", "hands", e);
                    came.put("error", String.valueOf(e.getMessage()));
                }
            } catch (IOException | JSONException e) {
                came = new JSONObject(); // asked for again if it is still wanted
                SystemClock.sleep(rest);
                rest = Math.min(rest * 2, 60_000);
            }
        }
    }

    private String act(JSONObject it) throws Exception {
        switch (it.getString("do")) {
            case "look": return look();
            case "window": return "mCurrentFocus=" + front;
            case "picture": return picture(it.optBoolean("now"));
            case "awake": {
                boolean on = getSystemService(PowerManager.class).isInteractive();
                boolean locked = getSystemService(KeyguardManager.class).isKeyguardLocked();
                return (on ? "mWakefulness=Awake" : "mWakefulness=Asleep") + (locked ? " mDreamingLockscreen=true" : "");
            }
            case "wake": wake(); return "";
            case "swipe": swipe(it.getInt("x"), it.getInt("y"), it.getInt("to_x"), it.getInt("to_y"), it.getInt("ms")); return "";
            case "back": global(GLOBAL_ACTION_BACK); return "";
            case "home": global(GLOBAL_ACTION_HOME); return "";
            case "notifications": global(GLOBAL_ACTION_NOTIFICATIONS); return "";
            case "enter":
                if (!field().performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.getId()))
                    throw new IOException("there is no Enter there");
                return "";
            case "clear": write(""); return "";
            case "type": {
                AccessibilityNodeInfo box = field();
                CharSequence has = box.isShowingHintText() ? null : box.getText();
                write((has == null ? "" : has) + it.getString("text"));
                return "";
            }
            case "apps": return apps();
            case "start": {
                Intent go = it.has("link") ? new Intent(Intent.ACTION_VIEW, Uri.parse(it.getString("link")))
                    : getPackageManager().getLaunchIntentForPackage(it.getString("app"));
                if (go == null) throw new IOException("that app cannot be opened");
                startActivity(go.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                return "";
            }
            default: throw new IOException("this version of the app cannot do that: install it again");
        }
    }

    // --- fingers -----------------------------------------------------------------

    private void global(int action) throws IOException {
        if (!performGlobalAction(action)) throw new IOException("the phone did not do that");
    }

    @SuppressWarnings("deprecation") // what replaces it needs a window of ours
    private void wake() {
        PowerManager.WakeLock on = getSystemService(PowerManager.class).newWakeLock(
            PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP, "mikey:hands");
        on.acquire(3_000);
        SystemClock.sleep(500);
        // Only a lock without a PIN gives way to a swipe. With one, the person is asked.
        if (getSystemService(KeyguardManager.class).isKeyguardLocked()) {
            DisplayMetrics all = size();
            try {
                swipe(all.widthPixels / 2, all.heightPixels * 8 / 10, all.widthPixels / 2, all.heightPixels * 2 / 10, 250);
            } catch (Exception e) { /* said as locked */ }
        }
    }

    private void swipe(int x, int y, int toX, int toY, int ms) throws Exception {
        Path way = new Path();
        way.moveTo(x, y);
        if (x != toX || y != toY) way.lineTo(toX, toY);
        CountDownLatch done = new CountDownLatch(1);
        boolean[] did = {false};
        boolean taken = dispatchGesture(new GestureDescription.Builder()
            .addStroke(new GestureDescription.StrokeDescription(way, 0, Math.max(1, ms))).build(), new GestureResultCallback() {
                @Override public void onCompleted(GestureDescription g) { did[0] = true; done.countDown(); }
                @Override public void onCancelled(GestureDescription g) { done.countDown(); }
            }, null);
        if (!taken || !done.await(ms + 3_000L, TimeUnit.MILLISECONDS) || !did[0]) throw new IOException("the press was interrupted");
    }

    private AccessibilityNodeInfo field() throws IOException {
        AccessibilityNodeInfo box = findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
        if (box == null || !box.isEditable()) throw new IOException("no text box is open");
        if (box.isPassword()) throw new IOException("that is a password box: the person types passwords themselves");
        return box;
    }

    private void write(String text) throws IOException {
        Bundle with = new Bundle();
        with.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        if (!field().performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, with)) throw new IOException("the text box did not take it");
    }

    private String apps() {
        StringBuilder all = new StringBuilder();
        for (ResolveInfo one : getPackageManager().queryIntentActivities(
            new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0))
            all.append("  ").append(one.activityInfo.packageName).append('/').append(one.activityInfo.name).append('\n');
        return all.toString();
    }

    // --- eyes ----------------------------------------------------------------------

    @SuppressWarnings("deprecation")
    private DisplayMetrics size() {
        DisplayMetrics all = new DisplayMetrics();
        getSystemService(WindowManager.class).getDefaultDisplay().getRealMetrics(all);
        return all;
    }

    /** The same words `uiautomator dump` has for a screen, which the computer reads already. */
    private String look() {
        long ends = SystemClock.uptimeMillis() + 1_300;
        while (SystemClock.uptimeMillis() - stirred < 250 && SystemClock.uptimeMillis() < ends) SystemClock.sleep(50);
        AccessibilityNodeInfo root = getRootInActiveWindow();
        for (int i = 0; root == null && i < 5; i++) {
            SystemClock.sleep(200);
            root = getRootInActiveWindow();
        }
        if (root == null) return "";
        DisplayMetrics all = size();
        String name = String.valueOf(root.getPackageName());
        StringBuilder x = new StringBuilder("<?xml version='1.0'?><hierarchy rotation='0'><node package=\"").append(name)
            .append("\" bounds=\"[0,0][").append(all.widthPixels).append(',').append(all.heightPixels).append("]\">");
        node(x, root, 0);
        x.append("</node></hierarchy>\ngame=").append(isGame(name));
        // The window that told of itself last, unless that was another app's.
        return x.append("\nmCurrentFocus=").append(front.startsWith(name + "/") ? front : name + "/").append('\n').toString();
    }

    private static void node(StringBuilder x, AccessibilityNodeInfo n, int deep) {
        if (n == null || !n.isVisibleToUser() || deep > 60) return;
        Rect box = new Rect();
        n.getBoundsInScreen(box);
        x.append("<node");
        put(x, "text", n.isPassword() || n.isShowingHintText() ? "" : n.getText());
        put(x, "content-desc", n.getContentDescription() != null ? n.getContentDescription() : n.isShowingHintText() ? n.getText() : "");
        put(x, "resource-id", n.getViewIdResourceName());
        put(x, "class", n.getClassName());
        put(x, "package", n.getPackageName());
        put(x, "clickable", String.valueOf(n.isClickable()));
        put(x, "long-clickable", String.valueOf(n.isLongClickable()));
        put(x, "checkable", String.valueOf(n.isCheckable()));
        put(x, "checked", String.valueOf(n.isChecked()));
        put(x, "focused", String.valueOf(n.isFocused()));
        put(x, "password", String.valueOf(n.isPassword()));
        put(x, "bounds", "[" + box.left + "," + box.top + "][" + box.right + "," + box.bottom + "]");
        x.append('>');
        for (int i = 0; i < n.getChildCount(); i++) node(x, n.getChild(i), deep + 1);
        x.append("</node>");
    }

    private static void put(StringBuilder x, String name, CharSequence value) {
        x.append(' ').append(name).append("=\"");
        for (int i = 0; value != null && i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '&') x.append("&amp;");
            else if (c == '<') x.append("&lt;");
            else if (c == '>') x.append("&gt;");
            else if (c == '"') x.append("&quot;");
            else if (c >= ' ' && c != 0xFFFE && c != 0xFFFF && !Character.isSurrogate(c)) x.append(c);
            else x.append(' ');
        }
        x.append('"');
    }

    private boolean isGame(String name) {
        try {
            return getPackageManager().getApplicationInfo(name, 0).category == ApplicationInfo.CATEGORY_GAME;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    /** Small enough to send quickly, once nothing moves any more, or `now`. "" where an app forbids it. */
    private String picture(boolean now) throws Exception {
        long ends = SystemClock.uptimeMillis() + 5_000;
        int[] before = null;
        while (true) {
            Bitmap shot = shot();
            if (shot == null) return "";
            int[] points = new int[60 * 120];
            Bitmap.createScaledBitmap(shot, 60, 120, true).getPixels(points, 0, 60, 0, 0, 60, 120);
            int moved = 0;
            for (int i = 0; before != null && i < points.length; i++) {
                int d = 0;
                for (int s = 0; s <= 16; s += 8) d += Math.abs((points[i] >> s & 255) - (before[i] >> s & 255));
                if (d > 60) moved++;
            }
            if (now || before != null && moved < 130 || SystemClock.uptimeMillis() > ends) {
                double by = Math.min(1, (double) SHORT / Math.min(shot.getWidth(), shot.getHeight()));
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                Bitmap.createScaledBitmap(shot, (int) Math.round(shot.getWidth() * by), (int) Math.round(shot.getHeight() * by), true)
                    .compress(Bitmap.CompressFormat.JPEG, 85, out);
                return Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP);
            }
            before = points;
        }
    }

    private Bitmap shot() throws InterruptedException {
        SystemClock.sleep(Math.max(0, pictured + BETWEEN - SystemClock.uptimeMillis()));
        pictured = SystemClock.uptimeMillis();
        CountDownLatch done = new CountDownLatch(1);
        Bitmap[] got = {null};
        takeScreenshot(Display.DEFAULT_DISPLAY, getMainExecutor(), new TakeScreenshotCallback() {
            @Override public void onSuccess(ScreenshotResult r) {
                Bitmap hard = Bitmap.wrapHardwareBuffer(r.getHardwareBuffer(), r.getColorSpace());
                if (hard != null) got[0] = hard.copy(Bitmap.Config.ARGB_8888, false);
                r.getHardwareBuffer().close();
                done.countDown();
            }
            @Override public void onFailure(int why) { done.countDown(); }
        });
        done.await(4, TimeUnit.SECONDS);
        return got[0];
    }
}
