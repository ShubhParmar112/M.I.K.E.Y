package app.mikey;

import android.annotation.SuppressLint;
import android.content.Context;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewConfiguration;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONObject;

/**
 * What is seen of him: the voice view of the web page (assets/face.html), over the whole
 * screen. Only what needs a yes is drawn by Android itself, which can tell a finger from
 * something drawn on top of the button.
 */
@SuppressLint({"SetJavaScriptEnabled", "ViewConstructor"})
final class Face extends FrameLayout {
    interface Answer { void is(boolean allowed); }

    private final WebView room;
    private final TextView asks;
    private final LinearLayout card;
    private final Button allow, deny;
    private final Runnable stop;
    private boolean ready, small;
    private String words = "words('', '', '', false)", shape = "shape(true, false, false)";

    Face(Context context, Runnable stop) {
        super(context);
        this.stop = stop;
        room = new WebView(context);
        room.getSettings().setJavaScriptEnabled(true); // our own page, from inside the app
        room.getSettings().setBlockNetworkLoads(true);
        room.setBackgroundColor(Color.TRANSPARENT);
        room.setVerticalScrollBarEnabled(false);
        room.setWebViewClient(new WebViewClient() {
            @Override public void onPageFinished(WebView view, String url) {
                ready = true;
                run(words);
                run(shape);
            }
        });
        room.loadUrl("file:///android_asset/face.html");
        room.setContentDescription("Mikey. Tap to stop.");
        int slip = ViewConfiguration.get(context).getScaledTouchSlop();
        float[] from = {0, 0};
        room.setOnTouchListener((v, e) -> { // a tap stops him; a drag is somebody reading, and is the page's
            if (e.getAction() == MotionEvent.ACTION_DOWN) {
                from[0] = e.getX();
                from[1] = e.getY();
            } else if (e.getAction() == MotionEvent.ACTION_UP
                && Math.hypot(e.getX() - from[0], e.getY() - from[1]) < slip) stop.run();
            return false;
        });
        addView(room, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT));

        asks = new TextView(context);
        asks.setTextSize(17);
        asks.setLineSpacing(0, 1.2f);
        asks.setTextColor(0xFFECEEF1);
        ScrollView all = new ScrollView(context);
        all.addView(asks);
        deny = button("Deny", 0xFF1B1E24, 0xFFECEEF1);
        allow = button("Allow", 0xFFECEEF1, 0xFF050608);
        allow.setFilterTouchesWhenObscured(true); // not through something drawn on top of it
        LinearLayout row = new LinearLayout(context);
        row.addView(deny, new LinearLayout.LayoutParams(0, dp(56), 1));
        LinearLayout.LayoutParams right = new LinearLayout.LayoutParams(0, dp(56), 1);
        right.leftMargin = dp(12);
        row.addView(allow, right);
        card = new LinearLayout(context);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(24), dp(24), dp(24), dp(40));
        card.addView(all, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1));
        LinearLayout.LayoutParams under = new LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        under.topMargin = dp(16);
        card.addView(row, under);
        card.setVisibility(GONE);
        addView(card);
        setFocusableInTouchMode(true);
    }

    private int dp(float n) {
        return Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, n, getResources().getDisplayMetrics()));
    }

    private Button button(String name, int back, int front) {
        Button b = new Button(getContext());
        b.setText(name);
        b.setAllCaps(false);
        b.setTextSize(17);
        b.setTextColor(front);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(back);
        shape.setCornerRadius(dp(8));
        b.setBackground(shape);
        b.setStateListAnimator(null);
        return b;
    }

    private void run(String script) { if (ready) room.evaluateJavascript(script, null); }

    private void shape(boolean up) {
        shape = "shape(" + up + "," + small + "," + (card.getVisibility() == VISIBLE) + ")";
        run(shape);
    }

    /** Small: only the light, out of the way while he uses the phone himself. */
    void small(boolean small) {
        this.small = small;
        shape(true);
    }

    /** Fades in when it comes up. The window goes when it has faded out. */
    void leave() { shape(false); }

    void light(String name, double level) { run("show('" + name + "'," + Math.min(1, level) + ")"); }

    /** `soon`: the answer is about to be spoken as well. */
    void words(String now, String said, String reply, boolean soon) {
        words = "words(" + JSONObject.quote(now) + "," + JSONObject.quote(said) + "," + JSONObject.quote(reply) + "," + soon + ")";
        run(words);
    }

    /** The voice begins, and the words light up with it. 0: there is none, so all of them at once. */
    void speaks(int ms) {
        words = words.replaceFirst("true\\)$", "false)"); // for a page that is still loading
        run("speaks(" + ms + ")");
    }

    void state(String now) { run("put('voice-state'," + JSONObject.quote(now) + ")"); }

    /** Something that cannot be undone. Only a finger answers it, never a voice. */
    void ask(String what, Answer answered) {
        card.setVisibility(what == null ? GONE : VISIBLE);
        shape(true);
        if (what == null) return;
        LayoutParams below = new LayoutParams(LayoutParams.MATCH_PARENT, Math.round(
            getResources().getDisplayMetrics().heightPixels * 0.42f), Gravity.BOTTOM);
        card.setLayoutParams(below);
        asks.setText(what);
        allow.setOnClickListener((View v) -> answered.is(true));
        deny.setOnClickListener((View v) -> answered.is(false));
    }

    @Override public boolean dispatchKeyEvent(KeyEvent e) {
        if (e.getKeyCode() != KeyEvent.KEYCODE_BACK) return super.dispatchKeyEvent(e);
        if (e.getAction() == KeyEvent.ACTION_UP) stop.run();
        return true;
    }

    void end() { room.destroy(); }
}
