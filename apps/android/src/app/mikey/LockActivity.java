package app.mikey;

import android.app.Activity;
import android.os.Bundle;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.FrameLayout;

/** The same face, over the lock screen. */
public final class LockActivity extends Activity {
    private FrameLayout frame;

    @Override protected void onCreate(Bundle kept) {
        super.onCreate(kept);
        frame = new FrameLayout(this);
        setContentView(frame);
        ListenService service = ListenService.on;
        if (service == null) finish();
        else service.faceOn(this);
    }

    void hold(Face face) {
        frame.addView(face, new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM));
    }

    void empty() { frame.removeAllViews(); }

    void let(Face face) {
        frame.removeView(face);
        finish();
    }

    @Override protected void onDestroy() {
        ListenService service = ListenService.on;
        if (service != null) service.faceOff(this);
        super.onDestroy();
    }
}
