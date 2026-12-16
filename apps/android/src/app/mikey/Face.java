package app.mikey;

import android.annotation.SuppressLint;
import android.content.Context;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.webkit.WebView;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/** What is seen of him: the arc reactor, what was heard, the answer, and what needs a yes. */
@SuppressLint({"SetJavaScriptEnabled", "ViewConstructor"})
final class Face extends LinearLayout {
    private final WebView light;
    private final TextView state, heard, answer, asks;
    private final LinearLayout card;
    private final ScrollView words;
    private final Button allow, deny;

    Face(Context context, Runnable stop) {
        super(context);
        setOrientation(VERTICAL);
        setGravity(Gravity.CENTER_HORIZONTAL);
        light = new WebView(context);
        light.getSettings().setJavaScriptEnabled(true); // our own page, from inside the app
        light.getSettings().setBlockNetworkLoads(true);
        light.setBackgroundColor(Color.TRANSPARENT);
        light.loadUrl("file:///android_asset/face.html");
        light.setContentDescription("Mikey. Tap to stop.");
        light.setOnTouchListener((v, e) -> {
            if (e.getAction() == android.view.MotionEvent.ACTION_UP) stop.run();
            return true;
        });
        state = text(14, 0xFF9AA3B2);
        heard = text(16, 0xFF9AA3B2);
        answer = text(18, 0xFFF2F4F8);
        asks = text(16, 0xFFF2F4F8);
        words = new ScrollView(context);
        words.addView(answer);
        card = new LinearLayout(context);
        card.setOrientation(VERTICAL);
        allow = button("Allow", 0xFF8AB4FF, 0xFF0B0C0E);
        deny = button("Deny", 0xFF262A31, 0xFFF2F4F8);
        LinearLayout row = new LinearLayout(context);
        row.addView(deny, new LayoutParams(0, dp(52), 1));
        LayoutParams right = new LayoutParams(0, dp(52), 1);
        right.leftMargin = dp(12);
        row.addView(allow, right);
        card.addView(asks);
        card.addView(row, across(dp(12)));
        small(false);
    }

    private int dp(float n) {
        return Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, n, getResources().getDisplayMetrics()));
    }

    private LayoutParams across(int above) {
        LayoutParams p = new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT);
        p.topMargin = above;
        return p;
    }

    private TextView text(int size, int colour) {
        TextView t = new TextView(getContext());
        t.setTextSize(size);
        t.setTextColor(colour);
        t.setGravity(Gravity.CENTER_HORIZONTAL);
        return t;
    }

    private Button button(String name, int back, int front) {
        Button b = new Button(getContext());
        b.setText(name);
        b.setAllCaps(false);
        b.setTextSize(17);
        b.setTextColor(front);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(back);
        shape.setCornerRadius(dp(12));
        b.setBackground(shape);
        b.setStateListAnimator(null);
        return b;
    }

    /** Small: only the light, out of the way while he uses the phone himself. */
    void small(boolean small) {
        removeAllViews();
        if (small) {
            setPadding(0, 0, 0, 0);
            GradientDrawable round = new GradientDrawable();
            round.setShape(GradientDrawable.OVAL);
            round.setColor(0xFF0B0C0E); // or the light is lost on a bright app
            setBackground(round);
            addView(light, new LayoutParams(dp(92), dp(92)));
            return;
        }
        setPadding(dp(20), dp(12), dp(20), dp(28));
        GradientDrawable back = new GradientDrawable();
        back.setColor(0xF50B0C0E);
        float r = dp(28);
        back.setCornerRadii(new float[] {r, r, r, r, 0, 0, 0, 0});
        setBackground(back);
        addView(light, new LayoutParams(dp(250), dp(250)));
        addView(state, across(0));
        addView(heard, across(dp(8)));
        addView(words, across(dp(8)));
        addView(card, across(dp(12)));
    }

    void light(String name, double level) {
        light.evaluateJavascript("window.show && show('" + name + "'," + Math.min(1, level) + ")", null);
    }

    void state(String now) { put(state, now); }

    void words(String now, String said, String reply) {
        put(state, now);
        put(heard, said);
        put(answer, reply);
        words.setVisibility(reply.isEmpty() ? GONE : VISIBLE);
        LayoutParams p = (LayoutParams) words.getLayoutParams();
        if (p != null) {
            p.height = reply.length() > 260 ? dp(170) : LayoutParams.WRAP_CONTENT;
            words.setLayoutParams(p);
        }
    }

    private static void put(TextView view, String text) {
        if (!TextUtils.equals(view.getText(), text)) view.setText(text);
        view.setVisibility(text.isEmpty() ? GONE : VISIBLE);
    }

    /** Something that cannot be undone. Only a finger answers it, never a voice. */
    void ask(String what, Answer answered) {
        card.setVisibility(what == null ? GONE : VISIBLE);
        if (what == null) return;
        asks.setText(what);
        allow.setFilterTouchesWhenObscured(true); // not through something drawn on top of it
        allow.setOnClickListener((View v) -> answered.is(true));
        deny.setOnClickListener((View v) -> answered.is(false));
    }

    interface Answer { void is(boolean allowed); }

    void end() { light.destroy(); }
}
