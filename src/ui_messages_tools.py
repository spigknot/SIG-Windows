"""Preferências, modelos locais, IMEI e QR Code. Mensagens tratadas na thread Tk."""
import time

from imei_lookup import format_imei_model
from settings_store import save_settings


def settings_key(self, message):
    # Persistência pedida por um worker (ex.: vocabulary_id da
    # Alibaba criado no loop ao vivo): grava na UI thread, que é
    # quem mexe no settings.json.
    self.settings[message[1]] = message[2]
    self.settings = save_settings(self.settings)


def local_text_model_changed(self, message):
    refresh = getattr(self, "_refresh_local_text_model_labels", None)
    if refresh:
        refresh()


def local_granite_model_changed(self, message):
    refresh = getattr(self, "_refresh_local_granite_model_labels", None)
    if refresh:
        refresh()


def imei_result(self, message):
    generation, imei, record = message[1:]
    if generation == self.imei_generation and imei == self.imei_last_processed:
        self.imei_model_var.set(format_imei_model(record))
        self.imei_status_var.set("")
        self.refresh_imei_history()


def imei_error(self, message):
    generation, imei, detail = message[1:]
    if generation == self.imei_generation and imei == self.imei_last_processed:
        self.imei_model_var.set(detail)
        self.imei_status_var.set("")


def qrcode_shortened(self, message):
    short = str(message[1])
    self._finish_activity_step(
        "qrcode:shorten",
        time.perf_counter()
        - getattr(self, "qrcode_shorten_started", time.perf_counter()),
    )
    self._complete_qrcode_shorten(short)


def qrcode_shorten_error(self, message):
    detail = str(message[1])
    self._finish_activity_step(
        "qrcode:shorten",
        time.perf_counter()
        - getattr(self, "qrcode_shorten_started", time.perf_counter()),
        error=detail,
    )
    self.qrcode_shorten_busy = False
    self.qrcode_shorten_request = None
    self.qrcode_generate_button.configure(state="normal")
