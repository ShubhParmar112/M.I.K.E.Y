import android.app.UiAutomation;
import android.content.pm.ApplicationInfo;
import android.graphics.Bitmap;
import android.util.Base64;
import android.view.accessibility.AccessibilityNodeInfo;

import com.android.uiautomator.core.AccessibilityNodeInfoDumper;
import com.android.uiautomator.core.UiAutomationShellWrapper;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStreamReader;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.util.concurrent.TimeoutException;

/**
 * What `uiautomator dump` does, without starting it again for every look: a line in, the
 * screen out. It speaks only over the adb session that started it and opens no port, so
 * nothing else can use it, and it ends with that session or after two idle minutes.
 *
 * Build: see build.sh beside this file.
 */
public final class Reader {
    static final String END = "--mikey-end--";
    private static final int SHORT = 648; // the shorter side of a picture: on its side it is as sharp
    /** Of the 7200 points compared: an idle board changed up to 100, a swap 400 to 800. */
    private static final int TWINKLE = 130;
    private static volatile long asked = System.currentTimeMillis();

    /** The screen, small enough to send quickly, once it has stopped moving: a game's falling
     *  tiles are over, though something may always twinkle. Moving for good, it is taken anyway.
     *  Or `now`, whatever moves. */
    private static String picture(UiAutomation ui, boolean now_) throws Exception {
        long ends = System.currentTimeMillis() + 4_500;
        int[] before = null;
        for (int still = 0; ; ) {
            Bitmap shot = ui.takeScreenshot();
            if (shot == null) return "";
            Bitmap plain = shot.copy(Bitmap.Config.ARGB_8888, false);
            int[] now = new int[60 * 120];
            Bitmap.createScaledBitmap(plain, 60, 120, true).getPixels(now, 0, 60, 0, 0, 60, 120);
            int moved = 0;
            for (int i = 0; before != null && i < now.length; i++) {
                int d = 0;
                for (int s = 0; s <= 16; s += 8) d += Math.abs((now[i] >> s & 255) - (before[i] >> s & 255));
                if (d > 60) moved++;
            }
            still = before != null && moved < TWINKLE ? still + 1 : 0;
            before = now;
            if (now_ || still >= 3 || System.currentTimeMillis() > ends) {
                double by = Math.min(1, (double) SHORT / Math.min(plain.getWidth(), plain.getHeight()));
                Bitmap small = Bitmap.createScaledBitmap(
                    plain, (int) Math.round(plain.getWidth() * by), (int) Math.round(plain.getHeight() * by), true);
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                small.compress(Bitmap.CompressFormat.JPEG, 85, out);
                return Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP);
            }
            Thread.sleep(200);
        }
    }

    /** Whether Android has this app down as a game. */
    private static boolean isGame(String name) {
        try {
            Object packages = Class.forName("android.app.AppGlobals").getMethod("getPackageManager").invoke(null);
            for (Method m : Class.forName("android.content.pm.IPackageManager").getMethods()) {
                if (!m.getName().equals("getApplicationInfo")) continue;
                boolean wide = m.getParameterTypes()[1] == long.class; // since Android 13
                Object info = wide ? m.invoke(packages, name, 0L, 0) : m.invoke(packages, name, 0, 0);
                return info != null && ((ApplicationInfo) info).category == ApplicationInfo.CATEGORY_GAME;
            }
        } catch (Exception e) { /* not known to be one */ }
        return false;
    }

    public static void main(String[] args) throws Exception {
        Thread idle = new Thread(() -> {
            while (System.currentTimeMillis() - asked < 120_000) {
                try { Thread.sleep(5_000); } catch (InterruptedException e) { break; }
            }
            System.exit(0);
        });
        idle.setDaemon(true);
        idle.start();
        UiAutomationShellWrapper shell = new UiAutomationShellWrapper();
        shell.connect();
        UiAutomation ui = shell.getUiAutomation();
        File file = new File("/data/local/tmp/mikey-screen.xml");
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
        for (String line; (line = in.readLine()) != null; ) {
            asked = System.currentTimeMillis();
            if (line.startsWith("picture")) {
                try { System.out.print(picture(ui, line.endsWith("now"))); } catch (Exception e) { /* no picture */ }
                System.out.println("\n" + END);
                System.out.flush();
                continue;
            }
            file.delete();
            try {
                // A playing video never goes quiet; what is there is read anyway.
                try { ui.waitForIdle(300, 1_300); } catch (TimeoutException e) { /* read it as it is */ }
                AccessibilityNodeInfo root = ui.getRootInActiveWindow();
                if (root != null) {
                    AccessibilityNodeInfoDumper.dumpWindowToFile(root, file, 0, 100_000, 100_000);
                    System.out.write(Files.readAllBytes(file.toPath()));
                    System.out.print("\ngame=" + isGame(String.valueOf(root.getPackageName())));
                }
            } catch (Exception e) {
                System.out.print("ERROR: " + e);
            }
            file.delete();
            System.out.println("\n" + END);
            System.out.flush();
        }
        System.exit(0);
    }
}
