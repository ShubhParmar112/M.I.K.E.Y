package app.mikey;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Told by the computer, over adb, where it is and what this phone's own key is. */
public final class PairReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        String url = intent.getStringExtra("url"), token = intent.getStringExtra("token");
        if (url == null || token == null || !url.startsWith("https://")) return;
        context.getSharedPreferences("mikey", Context.MODE_PRIVATE).edit()
            .putString("url", url).putString("token", token).commit();
        setResultCode(1);
    }
}
