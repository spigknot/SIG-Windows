"""Sequência do lote de transcrição: preparação, etapas e relatório final.

O worker usa os serviços do lote recebidos em self. Mensagens para a janela
passam pela fila; este módulo não importa a aplicação nem manipula widgets.
"""
import time
from pathlib import Path

from app_env import app_base_dir
from domain_models import AudioJob, Cancelled
from log_formatting import safe_stems
from media_files import is_video_file
from providers import is_local_asr_offline_server, selected_transcription_server
from reporting import write_html_report
from stt_clients import is_grok_transcription


def _workflow(
    self,
    paths: list[Path],
    mode: str,
    convert_only: bool,
    vad_only: bool,
    vad_mode: str,
    transcribe_after_convert: bool,
    send_zip: bool,
    zip_level: str,
    settings: dict,
):
    concat = bool(settings.get("_concatenate_audio"))
    if concat:
        mode, vad_mode, send_zip, convert_only, vad_only, transcribe_after_convert = "ready", "Off", False, False, False, False
    process_started = time.perf_counter()
    temp_dir = app_base_dir() / "temp"
    raw_dir = temp_dir / "raw"
    log_dir = temp_dir / "logs"
    audio_dir = temp_dir / "audios"
    txt_dir = temp_dir / "txt"
    temp_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    txt_dir.mkdir(parents=True, exist_ok=True)

    # Arquivos menores entram primeiro para a fila começar a avançar rapidamente.
    if not concat:
        paths = sorted(paths, key=lambda p: p.stat().st_size)
    stems = safe_stems(paths)
    jobs = []
    primary_server = selected_transcription_server(settings)
    selected_model_names = list(settings.get("_multi_transcription_models") or [])
    if settings.get("_multi_transcription") and len(selected_model_names) >= 2:
        transcription_model_names = selected_model_names
    else:
        transcription_model_names = [primary_server["name"]]
    multi_transcription = len(transcription_model_names) >= 2
    use_vad = vad_mode != "Off" and not convert_only
    for path in paths:
        stem = stems[path]
        job = AudioJob(
            original_path=path,
            original_name=path.name,
            stem=stem,
            mode=mode,
            txt_path=txt_dir / f"{stem}.txt",
            raw_path=raw_dir / f"{stem}.json",
            log_path=log_dir / f"{stem}.ffmpeg.log",
            model_name=transcription_model_names[0],
            concat_source=concat,
            model_names=transcription_model_names[1:],
            txt_paths=(
                [txt_dir / f"{stem}.modelo_{i}.txt" for i in range(2, len(transcription_model_names) + 1)]
                if multi_transcription
                else []
            ),
            raw_paths=(
                [raw_dir / f"{stem}.modelo_{i}.json" for i in range(2, len(transcription_model_names) + 1)]
                if multi_transcription
                else []
            ),
        )
        if use_vad or vad_only:
            # Todo VAD recebe exatamente WAV PCM 16 kHz, mono e 16-bit.
            job.mode = "ready"
            job.converted_path = audio_dir / f"{stem}.vad_entrada.wav"
            job.vad_output_path = audio_dir / f"{stem}.vad.wav"
        elif is_video_file(path):
            job.mode = "ready"
            job.converted_path = audio_dir / f"{stem}.wav"
        elif mode == "ready":
            job.converted_path = audio_dir / f"{stem}.wav"
        elif mode == "compact":
            job.converted_path = audio_dir / f"{stem}.ogg"
        else:
            job.upload_path = path
        jobs.append(job)

    # Lote com mais de um arquivo na aba Transcrição: não poluir o log com
    # cada comando FFmpeg nem com o resumo de cada arquivo — a linha viva
    # "Convertendo arquivos: N/M" já informa o progresso (regra do usuário).
    self._suppress_ffmpeg_command_log = len(jobs) > 1
    # Total da fila: a linha "N/M arquivos já estavam prontos" usa este M.
    self._batch_job_total = len(jobs)
    self._queue("activity_step_finish", "prepare", time.perf_counter() - getattr(self, "_prepare_started", time.perf_counter()))

    try:
        zip_stats = None
        # Estado do poller do servidor Granite NAR (linha viva + resumo final).
        progresso_servidor: dict | None = None
        needs_conversion = any(job.converted_path for job in jobs)
        if (
            needs_conversion
            and transcribe_after_convert
            and not convert_only
            and not send_zip
            and not use_vad
            and not is_grok_transcription(settings)
            and not settings.get("_multi_transcription")
            and not settings.get("_automatic_gemini_concat")
            and not any(is_local_asr_offline_server(m) for m in transcription_model_names)
        ):
            # No pipeline a transcrição começa JUNTO com a conversão: o
            # marcador do envio sai antes das linhas vivas do lote (os
            # números do resumo são medidos no fim, quando a conversão já
            # terminou).
            self._queue("activity", "Iniciando envio:", "vad_total")
            self._run_pipelined_conversions_and_transcriptions(jobs, settings)
        elif needs_conversion:
            self._run_conversions(jobs, settings, next_stage_vad=(use_vad or vad_only))
            if self.cancel_event.is_set():
                raise Cancelled()
            if use_vad or vad_only:
                self._run_vad_on_jobs(jobs, vad_mode, settings)
                if self.cancel_event.is_set():
                    raise Cancelled()
            if convert_only and not vad_only:
                self._queue("status_silent", "Convertido.")
                self._queue("progress", 100)
                self._queue("show_folder")
                return
            if vad_only:
                failed = sum(bool(job.vad_error or job.error) for job in jobs)
                self._queue("status", f"VAD: {failed} arquivo(s) com falha." if failed else "VAD concluído.")
                self._queue("progress", 100)
                self._queue("show_folder")
                return
            # "Iniciando envio:" marca o começo do envio; o bloco de resumo
            # fecha o log no fim (pedido do usuário, 16/09).
            self._begin_batch_send(jobs)
            progresso_servidor = self._start_server_progress(settings, self._batch_totals[0])
            try:
                if send_zip:
                    zip_stats = self._run_zip_transcription(jobs, settings, temp_dir, raw_dir, zip_level)
                else:
                    self._run_transcriptions(jobs, settings)
            finally:
                self._finish_server_progress(progresso_servidor)
        else:
            if self.cancel_event.is_set():
                raise Cancelled()
            if convert_only and not vad_only:
                self._queue("status", "Nada para converter no modo Enviar como está.")
                return
            if vad_only:
                self._queue("status", "VAD concluído.")
                self._queue("progress", 100)
                self._queue("show_folder")
                return
            self._begin_batch_send(jobs)
            progresso_servidor = self._start_server_progress(settings, self._batch_totals[0])
            try:
                if send_zip:
                    zip_stats = self._run_zip_transcription(jobs, settings, temp_dir, raw_dir, zip_level)
                else:
                    self._run_transcriptions(jobs, settings)
            finally:
                self._finish_server_progress(progresso_servidor)
        if self.cancel_event.is_set():
            raise Cancelled()
        html_path = temp_dir / "transcricoes.html"
        stats = self._batch_report_stats(jobs, mode, settings, process_started, send_zip, zip_level, zip_stats)
        write_html_report(jobs, html_path, stats)
        self._record_transcription_history(jobs, stats)
        self._queue("html_ready", str(html_path))
        # Bloco final (separador + estatísticas + separador) ANTES do
        # "Concluído" (pedido do usuário, 16/09).
        self._report_batch_summary(
            jobs,
            elapsed=time.perf_counter() - getattr(self, "_prepare_started", process_started),
            server=(progresso_servidor or {}).get("resumo"),
        )
        # Sem o caminho no log (pedido do usuário, 27/09): a pasta já é a
        # do temp e polui a leitura da linha final. O `html_ready` acima
        # continua guardando o caminho para o botão "Salvar HTML".
        self._queue("status", "Concluído. HTML gerado.")
        self._queue("progress", 100)
        self._queue("show_folder")
    except Cancelled:
        for job in jobs:
            if not job.transcription and not job.error:
                # NÃO marca job.error: o relatório parcial sai só com o que já
                # foi transcrito — o que nem começou não é "problema".
                if job.txt_path:
                    job.txt_path.write_text("Cancelado pelo usuário.", encoding="utf-8")
                self._queue("job", job.original_path, "Cancelado")
        self._queue("status", "Cancelado.")
        self._offer_partial_report(jobs, mode, settings, process_started, send_zip, zip_level, temp_dir)
    except Exception as exc:
        self._queue("status", f"Erro: {exc}")
    finally:
        self._queue("done")
