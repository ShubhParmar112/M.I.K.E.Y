package app.mikey;

import android.service.voice.VoiceInteractionService;

/** The phone's assistant. Android keeps it running from the moment the phone starts. */
public final class AssistService extends VoiceInteractionService {
    @Override public void onReady() {
        super.onReady();
        ListenService.start(this, false);
    }
}
