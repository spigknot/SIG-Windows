"""Sinalização de cancelamento, relatório parcial e progresso do lote sem Tk."""
import threading
import time
from pathlib import Path

from domain_models import AudioJob
from log_formatting import format_duration
from reporting import jobs_with_material, write_html_report


# Tempo máximo que o worker espera a resposta do aviso "gerar relatório parcial?"
# depois do cancelamento (o usuário pode demorar; o limite só evita travar para
# sempre se a janela morrer — regra do usuário, 13/09).
PARTIAL_REPORT_WAIT_SECONDS = 600.0


def cancel_batch(self):
    self.cancel_event.set()
    self.normal_record_cancel_event.set()
    self.normal_record_stop_event.set()
    if self.uploader:
        self.uploader.cancel()
    for uploader in self.uploaders:
        if uploader:
            uploader.cancel()
    with self.process_lock:
        processes = list(self.active_processes)
    for process in processes:
        try:
            process.terminate()
        except Exception:
            pass


def _offer_partial_report(
    self,
    jobs: list[AudioJob],
    mode: str,
    settings: dict,
    process_started: float,
    send_zip: bool,
    zip_level: str,
    temp_dir: Path,
) -> None:
    """Oferece o relatório parcial do que já foi transcrito (regra do usuário, 13/09).

    O aviso é mostrado pela UI (o worker só espera a resposta); o HTML sai no
    MESMO caminho e formato do relatório normal, só com o material existente:
    os arquivos que nem começaram a ser transcritos não entram.
    """
    if jobs:
        # O histórico é independente da oferta opcional de HTML: recusar
        # a exportação não pode perder os resultados da tarefa cancelada.
        try:
            history_stats = self._batch_report_stats(
                jobs, mode, settings, process_started, send_zip, zip_level, None
            )
        except Exception:
            history_stats = [("Arquivos", str(len(jobs))), ("Estado", "Cancelado")]
        self._record_transcription_history(jobs, history_stats, partial=True)
    if getattr(self, "_app_closing", False):
        return
    model_count = 1
    if settings.get("_multi_transcription"):
        model_count = max(1, len(settings.get("_multi_transcription_models") or []) or 1)
    parciais = jobs_with_material(jobs, model_count)
    if not parciais:
        # Nada transcrito ainda: não há o que oferecer.
        return
    decisao: list[bool] = [False]
    pronto = threading.Event()
    self._queue("partial_report_offer", decisao, pronto)
    if not pronto.wait(timeout=PARTIAL_REPORT_WAIT_SECONDS):
        return
    if not decisao[0]:
        return
    html_path = temp_dir / "transcricoes.html"
    try:
        stats = self._batch_report_stats(
            parciais, mode, settings, process_started, send_zip, zip_level, None
        )
        write_html_report(parciais, html_path, stats)
    except Exception as exc:
        self._queue("status", f"Falha ao gerar o relatório parcial: {exc}")
        return
    self._queue("html_ready", str(html_path))
    self._queue("status", f"Relatório parcial gerado em {html_path}")
    self._queue("show_folder")


def _queue_phase_progress(
    self,
    label: str,
    done: int,
    total: int,
    phase_key: str | None = None,
    started: float | None = None,
    *,
    update_progress: bool = True,
):
    """Linha viva de fase (log) + barra de status, no padrão do lote.

    `update_progress=False` para quem tem o PRÓPRIO esquema de barra (o ZIP
    mapeia a criação para 0-30% e o resto para 35-98%): a linha viva do log
    e a barra de status continuam iguais, só o valor da barra de progresso
    não é sobrescrito.
    """
    percent = int((done / max(total, 1) * 100) + 0.5)
    if update_progress:
        self._queue("progress", percent)
    now = time.perf_counter()
    throttles = getattr(self, "_phase_throttle", None)
    if throttles is None:
        throttles = {}
        self._phase_throttle = throttles
    if done < total and phase_key and now - throttles.get(phase_key, 0.0) < 0.1:
        return
    if phase_key:
        throttles[phase_key] = now
    if done >= total and started is not None:
        elapsed = time.perf_counter() - started
        message = f"{label}: {done}/{total} ({format_duration(elapsed)})"
        tag = "vad_total"
    else:
        message = f"{label}: {done}/{total} ({percent}%)"
        tag = None
    if phase_key:
        self._queue("activity_line", phase_key, message, tag)
        # Atualiza a barra de status sem repetir a linha no log (a linha viva
        # do log já mostra o progresso).
        self._queue("status_silent", message)
    else:
        self._queue("status", message)


def _queue_pipeline_progress(
    self,
    converted_done: int,
    convert_total: int,
    transcribed_done: int,
    transcribe_total: int,
    convert_started: float,
    transcribe_started: float,
):
    """Linhas do modo pipeline (conversão e transcrição ao mesmo tempo).

    Cada linha tem o SEU total: os dois caem conforme arquivos saem da fila
    (falha de conversão sai das duas; arquivo já pronto sai só da conversão,
    porque continua sendo transcrito) — regra do usuário, 13/09.
    """
    convert_percent = int((converted_done / max(convert_total, 1) * 100) + 0.5)
    transcribe_percent = int((transcribed_done / max(transcribe_total, 1) * 100) + 0.5)
    current_percent = convert_percent if converted_done < convert_total else transcribe_percent
    self._queue("progress", current_percent)
    if converted_done >= convert_total:
        self._queue("activity_line", "convert", f"Convertendo arquivos: {converted_done}/{convert_total} ({format_duration(time.perf_counter() - convert_started)})", "vad_total")
    else:
        self._queue("activity_line", "convert", f"Convertendo arquivos: {converted_done}/{convert_total} ({convert_percent}%)", None)
    if transcribed_done >= transcribe_total:
        self._queue("activity_line", "transcribe", f"Transcrevendo arquivos: {transcribed_done}/{transcribe_total} ({format_duration(time.perf_counter() - transcribe_started)})", "vad_total")
    else:
        self._queue("activity_line", "transcribe", f"Transcrevendo arquivos: {transcribed_done}/{transcribe_total} ({transcribe_percent}%)", None)
