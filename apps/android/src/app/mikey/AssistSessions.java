package app.mikey;

import android.content.Context;
import android.os.Bundle;
import android.service.voice.VoiceInteractionSession;
import android.service.voice.VoiceInteractionSessionService;

/** The assistant gesture or button: the same as being called by name. */
public final class AssistSessions extends VoiceInteractionSessionService {
    @Override public VoiceInteractionSession onNewSession(Bundle args) {
        final Context context = this;
        return new VoiceInteractionSession(context) {
            @Override public void onShow(Bundle why, int flags) {
                super.onShow(why, flags);
                ListenService.start(context, true);
                hide();
            }
        };
    }
}
