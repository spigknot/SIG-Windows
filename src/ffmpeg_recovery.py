"""Checkpoints locais das ferramentas FFmpeg; reutiliza somente etapas concluídas."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat as stat_module
import threading
import uuid
from pathlib import Path


def fingerprint(path: Path) -> dict:
    stat = path.stat()
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


class RecoveryJob:
    VERSION = 1
    TERMINAL_STATUSES = {"complete", "cancelled"}

    def __init__(self, journal: Path, state: dict):
        self.journal, self.state = journal, state
        self.lock = threading.RLock()
        self.work_root = Path(state["work_root"])

    @staticmethod
    def _is_reparse_point(path: Path) -> bool:
        try:
            info = os.lstat(path)
        except OSError:
            return False
        if stat_module.S_ISLNK(info.st_mode):
            return True
        attributes = getattr(info, "st_file_attributes", 0)
        return bool(attributes & getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return False
        if pid == os.getpid():
            return True
        if os.name == "nt":
            try:
                import ctypes
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.OpenProcess.restype = ctypes.c_void_p
                kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
                kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
                kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
                handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                if not handle:
                    # ERROR_ACCESS_DENIED: existe, mas pertence a outro usuário.
                    return ctypes.get_last_error() == 5
                try:
                    code = ctypes.c_ulong()
                    if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                        return True
                    return code.value == 259  # STILL_ACTIVE
                finally:
                    kernel32.CloseHandle(handle)
            except Exception:
                return True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    @classmethod
    def _owned_by_other_live_process(cls, state: dict) -> bool:
        pid = state.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return False
        return pid != os.getpid() and cls._pid_alive(pid)

    @classmethod
    def _owned_work_root(cls, journal: Path, state: dict) -> Path | None:
        """A raiz precisa ser exatamente a pasta derivada do id do journal."""
        try:
            output_raw = state["request"]["output_dir"]
            work_raw = state["work_root"]
            if not isinstance(output_raw, str) or not isinstance(work_raw, str):
                return None
            output_dir = Path(output_raw).resolve()
            expected = output_dir / f".sig_ffmpeg_resume_{journal.stem}"
            raw_root = Path(work_raw)
            if cls._is_reparse_point(raw_root):
                return None
            resolved = raw_root.resolve(strict=False)
            if resolved != expected or resolved.parent != output_dir:
                return None
            if cls._is_reparse_point(resolved):
                return None
            return resolved
        except (KeyError, TypeError, ValueError, OSError, RuntimeError):
            return None

    @classmethod
    def _is_inside(cls, raw: object, base: Path, *, strict: bool = True) -> bool:
        try:
            if not isinstance(raw, (str, os.PathLike)):
                return False
            path = Path(raw)
            if cls._is_reparse_point(path):
                return False
            resolved = path.resolve(strict=False)
            base_resolved = base.resolve(strict=False)
            if strict and resolved == base_resolved:
                return False
            return resolved.is_relative_to(base_resolved)
        except (OSError, RuntimeError, TypeError, ValueError):
            return False

    @classmethod
    def _allowed_state_path(cls, key: str, raw: object, output_dir: Path, root: Path) -> bool:
        if key.startswith("file:"):
            return cls._is_inside(raw, root, strict=True)
        if key.startswith("output:"):
            return (cls._is_inside(raw, output_dir, strict=True)
                    and not cls._is_inside(raw, root, strict=False))
        return cls._is_inside(raw, output_dir, strict=True)

    @classmethod
    def _validate_state_paths(cls, journal: Path, state: dict) -> None:
        try:
            output_raw = state["request"]["output_dir"]
            if not isinstance(output_raw, str):
                raise ValueError
            output_dir = Path(output_raw).resolve()
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.") from exc
        root = cls._owned_work_root(journal, state)
        if root is None:
            raise ValueError("Diretório de retomada inválido.")
        paths = state.get("paths", {})
        if not isinstance(paths, dict):
            raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
        for key, raw in paths.items():
            if not isinstance(key, str) or not cls._allowed_state_path(key, raw, output_dir, root):
                raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
        steps = state.get("steps", {})
        if not isinstance(steps, dict):
            raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
        for record in steps.values():
            if not isinstance(record, dict):
                raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
            if "output" in record and not cls._is_inside(record["output"], output_dir, strict=True):
                raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
            outputs = record.get("outputs")
            if outputs is not None:
                if not isinstance(outputs, dict):
                    raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
                for raw in outputs:
                    if not cls._is_inside(raw, output_dir, strict=True):
                        raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
        published = state.get("published", {})
        if not isinstance(published, dict):
            raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")
        for raw in published:
            if (not cls._is_inside(raw, output_dir, strict=True)
                    or cls._is_inside(raw, root, strict=False)):
                raise ValueError("Checkpoint de FFmpeg com caminhos inválidos.")

    @classmethod
    def create(cls, registry: Path, request: dict, inputs: list[Path]) -> "RecoveryJob":
        registry.mkdir(parents=True, exist_ok=True)
        identifier = uuid.uuid4().hex
        work_root = Path(request["output_dir"]) / f".sig_ffmpeg_resume_{identifier}"
        work_root.mkdir(parents=True, exist_ok=True)
        state = {"version": cls.VERSION, "status": "running", "pid": os.getpid(),
                 "request": request,
                 "work_root": str(work_root), "inputs": {str(p.resolve()): fingerprint(p) for p in inputs},
                 "paths": {}, "steps": {}, "published": {}}
        job = cls(registry / f"{identifier}.json", state)
        job.save()
        return job

    @classmethod
    def load(cls, journal: Path) -> "RecoveryJob":
        state = json.loads(journal.read_text(encoding="utf-8"))
        if (not isinstance(state, dict) or state.get("version") != cls.VERSION
                or state.get("status") not in {"running", "failed"}):
            raise ValueError("Checkpoint de FFmpeg indisponível.")
        if cls._owned_by_other_live_process(state):
            raise ValueError("Checkpoint em uso por outra instância ativa.")
        job = cls(journal, state)
        if cls._owned_work_root(journal, state) is None:
            raise ValueError("Diretório de retomada inválido.")
        cls._validate_state_paths(journal, state)
        inputs = state.get("inputs")
        if not isinstance(inputs, dict):
            raise ValueError("Checkpoint de FFmpeg indisponível.")
        for raw, expected in inputs.items():
            if fingerprint(Path(raw)) != expected:
                raise ValueError("Um arquivo de entrada mudou; inicie uma nova tarefa.")
        return job

    @classmethod
    def cleanup(cls, registry: Path) -> None:
        """Expira somente journals terminais e work_roots próprios; preserva retomáveis."""
        try:
            journals = list(registry.glob("*.json"))
        except OSError:
            return
        for journal in journals:
            try:
                state = json.loads(journal.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(state, dict) or state.get("version") != cls.VERSION:
                continue
            if state.get("status") not in cls.TERMINAL_STATUSES:
                continue
            if cls._owned_by_other_live_process(state):
                continue
            root = cls._owned_work_root(journal, state)
            if root is not None:
                shutil.rmtree(root, ignore_errors=True)
            try:
                journal.unlink(missing_ok=True)
            except OSError:
                pass

    @classmethod
    def pending(cls, registry: Path) -> list[Path]:
        cls.cleanup(registry)
        found = []
        try:
            journals = list(registry.glob("*.json"))
        except OSError:
            return []
        for path in journals:
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(state, dict) or state.get("version") != cls.VERSION:
                continue
            status, pid = state.get("status"), state.get("pid")
            if status not in {"running", "failed"}:
                continue
            if status == "running" and (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0):
                # Legado sem PID pode pertencer a instância viva: preservar, mas não ofertar.
                continue
            if cls._owned_by_other_live_process(state):
                continue
            if status == "failed" and not state.get("published"):
                root = cls._owned_work_root(path, state)
                if root is not None and not root.exists():
                    # Nada a reaproveitar agora; preservar, pois o disco pode voltar.
                    continue
            found.append(path)
        try:
            return sorted(found, key=lambda path: path.stat().st_mtime_ns, reverse=True)
        except OSError:
            return found

    def save(self) -> None:
        with self.lock:
            temporary = self.journal.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, self.journal)

    def allocate(self, key: str, factory) -> Path:
        with self.lock:
            if key not in self.state["paths"]:
                candidate = str(factory())
                if not self._stored_path_allowed(key, candidate):
                    raise ValueError("Caminho de checkpoint inválido.")
                self.state["paths"][key] = candidate
                self.save()
            else:
                stored = self.state["paths"][key]
                if not self._stored_path_allowed(key, stored):
                    raise ValueError("Caminho de checkpoint inválido.")
            return Path(self.state["paths"][key])

    def _stored_path_allowed(self, key: str, raw: object) -> bool:
        try:
            output_raw = self.state["request"]["output_dir"]
            if not isinstance(output_raw, str):
                return False
            output_dir = Path(output_raw).resolve()
            root = self._owned_work_root(self.journal, self.state)
            if root is None:
                return False
        except (KeyError, TypeError, ValueError, OSError):
            return False
        return self._allowed_state_path(key, raw, output_dir, root)

    def directory(self, key: str) -> Path:
        name = hashlib.sha256(key.encode()).hexdigest()[:20]
        directory = self.work_root / name
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    @staticmethod
    def command_key(command: list[str]) -> str:
        return hashlib.sha256(json.dumps(command, ensure_ascii=False).encode()).hexdigest()

    def can_reuse(self, command: list[str]) -> bool:
        with self.lock:
            record = self.state["steps"].get(self.command_key(command))
            if not record or record.get("status") != "complete":
                return False
            try:
                if "outputs" in record:
                    return bool(record["outputs"]) and all(fingerprint(Path(path)) == expected
                                                          for path, expected in record["outputs"].items())
                return fingerprint(Path(record["output"])) == record["fingerprint"]
            except OSError:
                return False

    def begin_step(self, command: list[str]) -> None:
        with self.lock:
            self.state["steps"][self.command_key(command)] = {"status": "running"}
            self.save()

    def complete_step(self, command: list[str]) -> None:
        output = Path(command[-1])
        if "%" in output.name and output.is_absolute():
            expression = re.escape(output.name)
            expression = re.sub(r"%0?\d*d", lambda _: r"\d+", expression)
            outputs = [p for p in output.parent.iterdir() if re.fullmatch(expression, p.name) and p.is_file()]
            if not outputs or any(p.stat().st_size <= 0 for p in outputs):
                return
            with self.lock:
                self.state["steps"][self.command_key(command)] = {
                    "status": "complete", "outputs": {str(p): fingerprint(p) for p in outputs}}
                self.save()
            return
        if not output.is_absolute() or not output.is_file() or output.stat().st_size <= 0:
            return
        with self.lock:
            self.state["steps"][self.command_key(command)] = {
                "status": "complete", "output": str(output), "fingerprint": fingerprint(output)}
            self.save()

    def activate(self) -> None:
        with self.lock:
            self.state["status"] = "running"
            self.state["pid"] = os.getpid()
            self.save()

    def mark_published(self, output: Path) -> None:
        with self.lock:
            try:
                output_dir = Path(self.state["request"]["output_dir"]).resolve()
                root = self._owned_work_root(self.journal, self.state)
                if (root is None or not self._is_inside(output, output_dir, strict=True)
                        or self._is_inside(output, root, strict=False)):
                    return
                resolved = Path(output).resolve()
                expected = fingerprint(resolved)
            except (KeyError, TypeError, ValueError, OSError, RuntimeError):
                return
            published = self.state.get("published")
            if not isinstance(published, dict):
                published = self.state["published"] = {}
            published[str(resolved)] = expected
            self.save()

    def is_published(self, output: Path) -> bool:
        with self.lock:
            published = self.state.get("published")
            if not isinstance(published, dict):
                return False
            try:
                resolved = Path(output).resolve()
                expected = published.get(str(resolved))
                if not isinstance(expected, dict):
                    return False
                return fingerprint(resolved) == expected
            except OSError:
                return False

    def discard_work(self, directory: Path) -> bool:
        """Remove apenas um descendente próprio do work_root, sem encerrar o checkpoint."""
        with self.lock:
            if self.state.get("status") not in {"running", "failed"}:
                return False
            root = self._owned_work_root(self.journal, self.state)
            if root is None:
                return False
            target = Path(directory)
            if self._is_reparse_point(target):
                return False
            try:
                resolved = target.resolve(strict=False)
                if resolved == root or not resolved.is_relative_to(root):
                    return False
                if self._is_reparse_point(resolved):
                    return False
                shutil.rmtree(resolved, ignore_errors=True)
            except (OSError, RuntimeError, TypeError, ValueError):
                return False

            def under(raw: object) -> bool:
                try:
                    if not isinstance(raw, (str, os.PathLike)):
                        return False
                    return Path(raw).resolve(strict=False).is_relative_to(resolved)
                except (OSError, RuntimeError, TypeError, ValueError):
                    return False

            changed = False
            paths = self.state.get("paths")
            if isinstance(paths, dict):
                for key in list(paths):
                    if under(paths[key]):
                        paths.pop(key, None)
                        changed = True
            steps = self.state.get("steps")
            if isinstance(steps, dict):
                for key, record in list(steps.items()):
                    if not isinstance(record, dict):
                        continue
                    affected = "output" in record and under(record["output"])
                    outputs = record.get("outputs")
                    if isinstance(outputs, dict) and any(under(raw) for raw in outputs):
                        affected = True
                    if affected:
                        steps.pop(key, None)
                        changed = True
            if changed:
                self.save()
            return True

    @classmethod
    def discard(cls, journal: Path) -> bool:
        """Descarte explícito: remove só work_root próprio validado e o journal."""
        try:
            state = json.loads(journal.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = None
        if isinstance(state, dict) and state.get("version") == cls.VERSION:
            if cls._owned_by_other_live_process(state):
                return False
            root = cls._owned_work_root(journal, state)
            if root is not None:
                shutil.rmtree(root, ignore_errors=True)
        try:
            journal.unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def _has_work(self) -> bool:
        """Há algo que uma retomada aproveitaria? Na dúvida, preserva."""
        steps = self.state.get("steps")
        if self.state.get("published") or (isinstance(steps, dict) and any(
                isinstance(record, dict) and record.get("status") == "complete" for record in steps.values())):
            return True
        try:
            return any(path.is_file() for path in self.work_root.rglob("*"))
        except OSError:
            return True

    def finish(self, status: str) -> None:
        with self.lock:
            self.state["status"] = status
            self.save()
            # Falha antes de produzir algo (ex.: MP4 corrompido) não é retomável:
            # oferecer "Retomar" só repetiria o mesmo erro.
            if status in self.TERMINAL_STATUSES or (status == "failed" and not self._has_work()):
                root = self._owned_work_root(self.journal, self.state)
                if root is not None:
                    shutil.rmtree(root, ignore_errors=True)
                try:
                    self.journal.unlink(missing_ok=True)
                except OSError:
                    pass

    def publish(self, staged: Path, output: Path) -> None:
        """Mantém o checkpoint sem duplicar o vídeo quando o volume suporta links."""
        if output.exists():
            if staged.samefile(output):
                return
            raise RuntimeError("O nome da saída de retomada já está ocupado; preserve esse arquivo e escolha outra pasta.")
        try:
            os.link(staged, output)
        except OSError:
            staged.replace(output)
