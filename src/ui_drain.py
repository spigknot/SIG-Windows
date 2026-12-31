"""Drenagem limitada da fila Tk. Só estados intermediários podem ser substituídos."""
from queue import Empty
import time


def _key(message):
    if not message:
        return None
    kind = message[0]
    if kind == 'progress' and len(message) == 2 and isinstance(message[1], (int, float)) and 0 < message[1] < 100:
        return kind
    if len(message) < 3:
        return None
    if kind == 'tree_size':
        return kind, message[1]
    if kind == 'job' and message[2] in ('Convertendo', 'Aplicando VAD', 'Enviando', 'Transcrevendo'):
        return kind, message[1]
    if kind == 'activity_line' and (len(message) == 3 or message[3] is None):
        return kind, message[1]
    return None


def _fill(source, pending):
    # Mantém a ordem da última ocorrência. Uma ação não substituível é barreira:
    # nenhum estado atravessa texto, erro, conclusão ou troca de execução.
    states = {}
    for _ in range(256):
        try:
            message = source.get_nowait()
        except Empty:
            break
        try:
            key = _key(message)
            if key is not None:
                states.pop(key, None)
                states[key] = message
                continue
        except (IndexError, TypeError, KeyError):
            pass  # mensagem malformada: deixar o despachante diagnosticá-la
        pending.extend(states.values())
        states.clear()
        pending.append(message)
    pending.extend(states.values())


def drain(source, pending, budget=0.012):
    deadline = time.perf_counter() + budget
    while True:
        if not pending:
            _fill(source, pending)
            if not pending:
                return
        yield pending.popleft()
        if time.perf_counter() >= deadline:
            return
