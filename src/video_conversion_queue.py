"""Motor de fila de conversão, independente de FFmpeg e da interface."""

from collections import deque
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import TypeVar

from domain_models import Cancelled

T = TypeVar("T")
R = TypeVar("R")
_CANCEL_POLL_SECONDS = 0.05


def run_adaptive_queue(
    items: Iterable[T],
    *,
    workers: int,
    cancel_check: Callable[[], bool],
    attempt: Callable[[T, int, int], R],
    retryable: Callable[[T, Exception], bool],
    on_retry: Callable[[T, Exception, int, int], None],
    on_done: Callable[[T, R], None],
    on_failed: Callable[[T, Exception], None],
) -> int:
    """Execute o lote e retorne seu limite global de paralelismo final.

    Só ``attempt(item, limite_no_lançamento, número_da_tentativa)`` roda no
    pool. O coordenador classifica falhas, repõe os retries no fim da fila e
    notifica pelos callbacks. ``on_retry`` recebe os limites globais antes e
    depois da decisão (iguais se não houve redução). A terceira tentativa é
    sempre exclusiva, mesmo quando não muda o limite global.

    Cancelamento ou exceção de callback propaga depois de cancelar futuros
    ainda não iniciados e aguardar as tentativas em execução. A interrupção
    de uma tentativa já iniciada é responsabilidade de ``attempt``.
    """
    def check_cancelled() -> None:
        if cancel_check():
            raise Cancelled()

    check_cancelled()
    pending = deque((item, 1) for item in items)
    active: dict[Future[R], tuple[T, int, int]] = {}
    limit = max(1, workers)
    serial_active = False
    pool = ThreadPoolExecutor(max_workers=limit)
    try:
        while pending or active:
            while pending and not serial_active:
                item, number = pending[0]
                # A terceira tentativa é serial, mesmo quando a segunda
                # falhou numa geração obsoleta e não mudou o limite global.
                launch_limit = 1 if number == 3 else limit
                if len(active) >= launch_limit:
                    break
                check_cancelled()
                pending.popleft()
                active[pool.submit(attempt, item, launch_limit, number)] = item, number, launch_limit
                serial_active = number == 3

            completed, _ = wait(active, timeout=_CANCEL_POLL_SECONDS, return_when=FIRST_COMPLETED)
            check_cancelled()
            for future in completed:
                check_cancelled()
                item, number, launch_limit = active.pop(future)
                if number == 3:
                    serial_active = False
                try:
                    result = future.result()
                except Cancelled:
                    raise
                except Exception as exc:
                    can_retry = number == 1 or (number == 2 and launch_limit > 1)
                    eligible = can_retry and retryable(item, exc)
                    check_cancelled()
                    if eligible:
                        old_limit = limit
                        if launch_limit == limit:
                            limit = max(1, limit // 2) if number == 1 else 1
                        pending.append((item, number + 1))
                        on_retry(item, exc, old_limit, limit)
                    else:
                        on_failed(item, exc)
                else:
                    on_done(item, result)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    return limit
