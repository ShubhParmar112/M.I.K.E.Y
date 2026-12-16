package app.mikey;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.provider.Settings;
import android.view.Gravity;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/** The app's own screen: whether he is listening, and the switch. */
public final class MainActivity extends Activity {
    private TextView says;
    private Button turn;

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
    }

    @Override protected void onResume() {
        super.onResume();
        LinearLayout all = new LinearLayout(this);
        all.setOrientation(LinearLayout.VERTICAL);
        all.setGravity(Gravity.CENTER);
        int edge = Math.round(24 * getResources().getDisplayMetrics().density);
        all.setPadding(edge, edge, edge, edge);
        all.setBackgroundColor(0xFF0B0C0E);
        says = new TextView(this);
        says.setTextSize(20);
        says.setTextColor(0xFFF2F4F8);
        says.setGravity(Gravity.CENTER);
        turn = new Button(this);
        turn.setAllCaps(false);
        turn.setTextSize(17);
        all.addView(says);
        LinearLayout.LayoutParams below = new LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        below.topMargin = edge;
        all.addView(turn, below);
        setContentView(all);
        boolean called = Intent.ACTION_ASSIST.equals(getIntent().getAction());
        if (allowed()) {
            if (ListenService.on == null || called) ListenService.start(this, called);
            if (called) {
                setIntent(new Intent());
                finish();
                return;
            }
        }
        all.postDelayed(this::show, 600);
        show();
    }

    private boolean allowed() {
        return checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
            && Settings.canDrawOverlays(this);
    }

    private void show() {
        boolean listening = ListenService.on != null;
        if (!new Gateway(this).paired()) {
            says.setText("Not connected to your computer yet.\nRun there:  uv run mikey android --app");
            turn.setVisibility(Button.GONE);
        } else if (!allowed()) {
            says.setText("Mikey needs the microphone, and to appear over other apps.");
            turn.setText("Give permission");
            turn.setOnClickListener(v -> {
                if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
                    requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, 1);
                else startActivity(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName())));
            });
        } else {
            says.setText(listening ? "Say \u201cHey Mikey\u201d" : "Not listening");
            turn.setText(listening ? "Stop listening" : "Start listening");
            turn.setOnClickListener(v -> {
                if (ListenService.on != null) stopService(new Intent(this, ListenService.class));
                else ListenService.start(this, false);
                says.postDelayed(this::show, 600);
            });
        }
    }
}
