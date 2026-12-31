"""Gravação, sessões e transcrição ao vivo. Mensagens tratadas na thread Tk."""


def normal_record_done(self, message):
    self._draw_normal_live_mic_button()
    self._draw_live_pause_button()


def live_display(self, message):
    if len(message) > 2 and message[2] is not self.live_audio_session:
        return
    self.last_live_transcript_text = message[1]
    self.live_plain_transcript_text = message[1]
    self._set_live_text(message[1])


def live_timestamp_data(self, message):
    self._set_live_timestamp_data(message[1])


def live_payload(self, message):
    if len(message) > 4 and message[4] is not self.live_audio_session:
        return
    if len(message) <= 4 and self.live_refinement_available:
        self._invalidate_local_session()
    allow_timestamps = len(message) > 3 and bool(message[3])
    self._set_live_timestamp_payload(
        message[1], message[2], allow_timestamps
    )


def live_refinement_done(self, message):
    token, text, status = message[1:]
    if token is self.live_refinement_cancel and not token.is_set():
        if text:
            if not self.live_refined_text:
                self.live_original_plain_text = self.live_plain_transcript_text
                self.live_original_show_timestamps = self.live_timestamps_var.get()
            self.live_timestamps_var.set(False)
            self.live_refined_text = self.live_plain_transcript_text = text.strip()
            self._replace_live_text(self.live_refined_text)
        self._set_live_state("idle")
        self.status_var.set(status)


def live_display_2(self, message):
    if (len(message) > 2 and message[2] is not None
            and message[2] is not getattr(
                self, "live_secondary_session", None)):
        return
    self.last_live_transcript_text_2 = message[1]
    self._set_live_editor("transcript2", message[1])


def live_state(self, message):
    if len(message) > 2 and message[2] is not self.live_audio_session:
        return
    self._set_live_state(message[1])


def live_error(self, message):
    if len(message) > 2 and message[2] is not self.live_audio_session:
        return
    self.cancel_live_mic()
    self.status_var.set(message[1])
