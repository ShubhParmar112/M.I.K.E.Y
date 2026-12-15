import android.app.UiAutomation;
import android.view.accessibility.AccessibilityNodeInfo;

import com.android.uiautomator.core.AccessibilityNodeInfoDumper;
import com.android.uiautomator.core.UiAutomationShellWrapper;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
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
    private static volatile long asked = System.currentTimeMillis();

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
        while (in.readLine() != null) {
            asked = System.currentTimeMillis();
            file.delete();
            try {
                // A playing video never goes quiet; what is there is read anyway.
                try { ui.waitForIdle(400, 2_500); } catch (TimeoutException e) { /* read it as it is */ }
                AccessibilityNodeInfo root = ui.getRootInActiveWindow();
                if (root != null) {
                    AccessibilityNodeInfoDumper.dumpWindowToFile(root, file, 0, 100_000, 100_000);
                    System.out.write(Files.readAllBytes(file.toPath()));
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
