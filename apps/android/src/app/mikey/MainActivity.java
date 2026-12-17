package app.mikey;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.provider.Settings;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.net.InetAddress;
import java.net.UnknownHostException;

/** The app's own screen (assets/home.html): whether he is listening, what he can reach, and the switch. */
public final class MainActivity extends Activity {
    private static final String LOOKING = "Checking";

    private WebView page;
    private boolean ready, seen;
    private volatile int look; // goes up with every look at what can be reached
    private JSONArray reached = new JSONArray();

    @SuppressLint("SetJavaScriptEnabled")
    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(0xFF050608);
        getWindow().setNavigationBarColor(0xFF050608);
        page = new WebView(this);
        page.setBackgroundColor(0xFF050608);
        page.getSettings().setJavaScriptEnabled(true); // our own page, from inside the app
        page.getSettings().setBlockNetworkLoads(true);
        page.setWebViewClient(new WebViewClient() {
            @Override public void onPageFinished(WebView view, String url) {
                ready = true;
                show();
            }
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest to) {
                String what = to.getUrl().toString();
                if (what.equals("mikey:talk")) ListenService.start(MainActivity.this, true);
                else if (what.equals("mikey:do")) pressed();
                return true; // it never goes anywhere else
            }
        });
        page.loadUrl("file:///android_asset/home.html");
        setContentView(page);
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
    }

    @Override protected void onResume() {
        super.onResume();
        boolean called = Intent.ACTION_ASSIST.equals(getIntent().getAction());
        if (allowed()) {
            if (ListenService.on == null || called) ListenService.start(this, called);
            if (called) {
                setIntent(new Intent());
                finish();
                return;
            }
        }
        seen = true;
        page.onResume();
        page.postDelayed(this::show, 600); // once the service has started
        show();
        look();
    }

    @Override protected void onPause() {
        super.onPause();
        seen = false;
        look++;
        page.onPause(); // the light costs battery, and nobody sees it
    }

    @Override protected void onDestroy() {
        super.onDestroy();
        page.destroy();
        page = null;
    }

    private boolean heard() { return checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED; }

    private boolean allowed() { return heard() && Settings.canDrawOverlays(this); }

    private void pressed() {
        if (!heard()) {
            requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, 1);
        } else if (!allowed()) {
            startActivity(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName())));
        } else {
            if (ListenService.on != null) stopService(new Intent(this, ListenService.class));
            else ListenService.start(this, false);
            page.postDelayed(this::show, 600);
        }
    }

    private static JSONArray row(String name, String value, String how, String help) {
        return new JSONArray().put(name).put(value).put(how).put(help);
    }

    /** What he can reach, which takes a moment to find out, again every fifteen seconds. */
    private void look() {
        int mine = ++look;
        boolean first = reached.length() == 0;
        JSONArray looking = row("Internet", LOOKING, "", "");
        if (first) reached = new JSONArray().put(row("Computer", LOOKING, "", "")).put(looking);
        new Thread(() -> {
            Gateway to = new Gateway(this);
            JSONArray now = new JSONArray();
            now.put(!to.paired() ? row("Computer", "Not connected yet", "warn", "On your computer, run: uv run mikey android --app")
                : to.there() ? row("Computer", "Connected", "ok", "")
                : row("Computer", "Out of reach", "warn", "He goes on alone until it is back."));
            // Not being able to look up a name takes twenty seconds to find out.
            if (first) {
                JSONArray soFar = new JSONArray().put(now.opt(0)).put(looking);
                runOnUiThread(() -> {
                    if (mine != look || page == null) return;
                    reached = soFar;
                    show();
                });
            }
            now.put(internet());
            now.put(new Brain(this).there() ? row("On his own", "Ready", "ok", "")
                : row("On his own", "Timers and apps only", "warn", "For questions too, run: uv run mikey android --app --brain"));
            runOnUiThread(() -> {
                if (mine != look || page == null) return;
                reached = now;
                show();
                page.postDelayed(() -> { if (mine == look && seen) look(); }, 15_000);
            });
        }, "look").start();
    }

    /** The internet can work and still no website be found: on a hotspot, with no name server set in Tailscale. */
    private static JSONArray internet() {
        try {
            InetAddress.getByName("en.wikipedia.org");
            return row("Internet", "Connected", "ok", "");
        } catch (UnknownHostException e) {
            return row("Internet", "Websites not found", "warn", "If other apps fail too, add a nameserver under DNS in Tailscale’s admin page.");
        }
    }

    private void show() {
        if (!ready || page == null) return;
        boolean on = ListenService.on != null, may = allowed();
        try {
            JSONObject it = new JSONObject().put("lit", on && may)
                .put("title", !may ? "Let him hear you" : on ? "Say “Hey Mikey”" : "Not listening")
                .put("more", !may ? "He needs the microphone, and to appear over other apps." : on ? "Or touch the light to talk." : "He will not hear his name.")
                .put("button", !may ? "Give permission" : on ? "Stop listening" : "Start listening")
                .put("main", !may || !on)
                .put("rows", may ? reached : new JSONArray());
            page.evaluateJavascript("show(" + it + ")", null);
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }
}
