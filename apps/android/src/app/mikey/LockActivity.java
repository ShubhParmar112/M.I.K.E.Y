package app.mikey;

import android.app.Activity;
import android.os.Bundle;
import android.view.ViewGroup;
import android.widget.FrameLayout;

/** The same face, over the lock screen. */
public final class LockActivity extends Activity {
    private FrameLayout frame;

    @Override protected void onCreate(Bundle kept) {
        super.onCreate(kept);
        frame = new FrameLayout(this);
        frame.setBackgroundColor(0xFF050608);
        setContentView(frame);
        ListenService.wholeScreen(getWindow().getDecorView(), getWindow().getAttributes(), true);
        ListenService service = ListenService.on;
        if (service == null) finish();
        else service.faceOn(this);
    }

    void hold(Face face) {
        frame.addView(face, new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    void empty() { frame.removeAllViews(); }

    void let(Face face) {
        frame.removeView(face);
        finish();
    }

    /** Unlocked, or sent away: the face goes on over whatever is there now. */
    @Override protected void onStop() {
        ListenService service = ListenService.on;
        if (service != null) service.faceOff(this);
        super.onStop();
        if (!isFinishing()) finish();
    }
}
