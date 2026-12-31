"""Supervisão dos processos VAD, sem dependência de Tk."""
import json
import os
import queue
import subprocess
import sys
import threading
from contextlib import ExitStack, suppress
from pathlib import Path

from domain_models import Cancelled
from vad_process import bind_worker


def _stop(process):
    with suppress(OSError):
        process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)


def _read(process, events, errors, *, stderr=False):
    try:
        for line in (process.stderr if stderr else process.stdout):
            if stderr:
                errors.append(line)
            else:
                events.put((errors, line))
    except (ValueError, OSError) as exc:
        errors.append(f'Falha lendo saída do VAD: {exc}')
        with suppress(OSError):
            process.terminate()
    finally:
        if not stderr:
            events.put((errors, None))


def run_workers(groups, base, engine, level, owner, accept):
    """Entrega resultados em tempo real e devolve diagnósticos por entrada."""
    frozen = getattr(sys, 'frozen', False)
    script = Path(__file__).with_name('vad_worker.py')
    command = [sys.executable, '--vad-worker' if frozen else str(script)]
    deps = base / 'vad_deps'
    if not frozen and not deps.is_dir():
        deps = base / 'dist' / 'vad_deps'
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1')
    events = queue.Queue()
    diagnostics = {}
    processes = []

    def cleanup(process, threads):
        try:
            if owner.cancel_event.is_set() or process.returncode is None:
                _stop(process)
        finally:
            with owner.process_lock:
                owner.active_processes.discard(process)
            for thread in threads:
                thread.join(timeout=1)
            for stream in (process.stdin, process.stdout, process.stderr):
                if hasattr(stream, 'close'):
                    with suppress(OSError, ValueError):
                        stream.close()

    with ExitStack() as stack:
        for group in groups:
            if owner.cancel_event.is_set():
                raise Cancelled()
            errors = []
            files = [{'input': str(j.converted_path), 'output': str(j.vad_output_path)} for j in group]
            for item in files:
                diagnostics[item['input']] = errors
            payload = dict(vad_type=engine, level=level, vad_deps=str(deps), files=files)
            try:
                process = subprocess.Popen(
                    command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding='utf-8', env=env,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                )
                threads = []
                stack.callback(cleanup, process, threads)
                stack.callback(bind_worker(process).close)
            except OSError as exc:
                errors.append(f'Falha ao iniciar VAD: {exc}')
                continue
            with owner.process_lock:
                owner.active_processes.add(process)
            processes.append((process, errors))
            for stderr in (True, False):
                thread = threading.Thread(target=_read, args=(process, events, errors),
                                          kwargs={'stderr': stderr}, daemon=True)
                thread.start()
                threads.append(thread)
            try:
                process.stdin.write(json.dumps(payload, ensure_ascii=False))
                process.stdin.close()
            except (OSError, ValueError) as exc:
                errors.append(f'Falha enviando dados ao VAD: {exc}')
                _stop(process)

        remaining = len(processes)
        while remaining:
            if owner.cancel_event.is_set():
                raise Cancelled()
            try:
                errors, line = events.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                remaining -= 1
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                errors.append(line)
                continue
            if isinstance(item, dict) and diagnostics.get(str(item.get('input'))) is errors:
                try:
                    accept(item)
                except (TypeError, ValueError, OverflowError) as exc:
                    errors.append(f'Resposta inválida do VAD: {exc}')
        for process, errors in processes:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                _stop(process)
            if process.returncode and not errors:
                errors.append(f'worker encerrado com código {process.returncode}')
        if owner.cancel_event.is_set():
            raise Cancelled()
    return diagnostics
