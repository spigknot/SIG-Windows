import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ffmpeg_recovery import RecoveryJob


class RecoveryTests(unittest.TestCase):
    def test_parallel_split_is_reused_only_with_every_completed_segment(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            job=RecoveryJob.create(root/"registry",{"output_dir":str(root)},[])
            directory=job.directory("rotate")
            command=["ffmpeg","-f","segment",str(directory/"part_%05d.mkv")]
            first=directory/"part_00000.mkv";second=directory/"part_00001.mkv"
            job.begin_step(command);first.write_bytes(b"first");second.write_bytes(b"second")
            self.assertFalse(job.can_reuse(command));job.complete_step(command)
            self.assertTrue(RecoveryJob.load(job.journal).can_reuse(command))
            first.unlink();self.assertFalse(job.can_reuse(command))

    def test_restart_reuses_only_completed_unchanged_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.mp4"
            source.write_bytes(b"source")
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [source])
            output = job.directory("cut") / "body.ts"
            command = ["ffmpeg", "-i", str(source), str(output)]
            job.begin_step(command)
            output.write_bytes(b"half")
            restarted = RecoveryJob.load(job.journal)
            self.assertFalse(restarted.can_reuse(command))
            output.write_bytes(b"complete")
            restarted.complete_step(command)
            restarted = RecoveryJob.load(job.journal)
            self.assertTrue(restarted.can_reuse(command))
            output.write_bytes(b"changed")
            self.assertFalse(restarted.can_reuse(command))

    def test_source_changes_and_invalid_root_prevent_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.wav"
            source.write_bytes(b"source")
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [source])
            source.write_bytes(b"modified")
            with self.assertRaises(ValueError):
                RecoveryJob.load(job.journal)
            job.state["inputs"] = {}
            job.state["work_root"] = str(root.parent)
            job.save()
            with self.assertRaises(ValueError):
                RecoveryJob.load(job.journal)

    def test_completion_cleans_only_owned_work_and_preserves_final_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            final = root / "final.mp4"
            final.write_bytes(b"final")
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            chosen = job.allocate("output", lambda: final)
            self.assertEqual(chosen, RecoveryJob.load(job.journal).allocate("output", lambda: root / "other"))
            self.assertEqual([job.journal], RecoveryJob.pending(root / "registry"))
            job.finish("complete")
            self.assertFalse(job.work_root.exists())
            self.assertTrue(final.exists())
            self.assertEqual([], RecoveryJob.pending(root / "registry"))

    def test_terminal_finish_expires_journal_and_work_root_but_keeps_output(self):
        for status in ("complete", "cancelled"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                output = root / "final.mp4"
                output.write_bytes(b"final")
                job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
                (job.work_root / "partial.bin").write_bytes(b"partial")
                job.finish(status)
                self.assertFalse(job.journal.exists())
                self.assertFalse(job.work_root.exists())
                self.assertEqual(output.read_bytes(), b"final")

    def test_failed_finish_keeps_journal_and_work_root_resumable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            (job.work_root / "partial.bin").write_bytes(b"partial")
            job.finish("failed")
            self.assertTrue(job.journal.is_file())
            self.assertTrue(job.work_root.is_dir())
            self.assertEqual([job.journal], RecoveryJob.pending(root / "registry"))
            restarted = RecoveryJob.load(job.journal)
            self.assertEqual(restarted.state["status"], "failed")
            self.assertTrue(restarted.work_root.is_dir())

    def test_failure_before_any_work_is_not_offered_again(self):
        """MP4 corrompido falha na leitura: "Retomar" só repetiria o mesmo erro (30/12)."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            job.directory("pasta ainda vazia")
            job.finish("failed")
            self.assertEqual([], RecoveryJob.pending(root / "registry"))
            self.assertFalse(job.journal.exists())
            self.assertFalse(job.work_root.exists())

    def test_failure_after_publishing_part_of_the_batch_stays_resumable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "um.mp4"
            output.write_bytes(b"published")
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            job.mark_published(output)
            job.finish("failed")
            self.assertEqual([job.journal], RecoveryJob.pending(root / "registry"))
            shutil.rmtree(job.work_root)
            self.assertEqual([job.journal], RecoveryJob.pending(root / "registry"))

    def test_failed_job_without_work_folder_is_preserved_but_not_offered(self):
        """Falhas antigas sem pasta de trabalho; o disco pode só estar desconectado."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            job.state["status"] = "failed"
            job.save()
            shutil.rmtree(job.work_root)
            self.assertEqual([], RecoveryJob.pending(root / "registry"))
            self.assertTrue(job.journal.is_file())
            job.work_root.mkdir()
            self.assertEqual([job.journal], RecoveryJob.pending(root / "registry"))

    def test_cleanup_expires_only_terminal_journals_and_never_foreign_roots(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            registry, output_dir = base / "registry", base / "out"
            output_dir.mkdir()
            running = RecoveryJob.create(registry, {"output_dir": str(output_dir)}, [])
            failed = RecoveryJob.create(registry, {"output_dir": str(output_dir)}, [])
            (failed.work_root / "partial.bin").write_bytes(b"partial")
            failed.finish("failed")
            finished = RecoveryJob.create(registry, {"output_dir": str(output_dir)}, [])
            finished.state["status"] = "complete"
            finished.save()
            discarded = RecoveryJob.create(registry, {"output_dir": str(output_dir)}, [])
            discarded.state["status"] = "cancelled"
            discarded.save()
            forged = RecoveryJob.create(registry, {"output_dir": str(output_dir)}, [])
            sentinel = base / "outside" / f".sig_ffmpeg_resume_{forged.journal.stem}"
            sentinel.mkdir(parents=True)
            (sentinel / "keep.txt").write_text("keep", encoding="utf-8")
            forged.state["status"] = "complete"
            forged.state["work_root"] = str(sentinel)
            forged.save()
            pending = RecoveryJob.pending(registry)
            self.assertEqual({running.journal, failed.journal}, set(pending))
            self.assertFalse(finished.work_root.exists())
            self.assertFalse(finished.journal.exists())
            self.assertFalse(discarded.journal.exists())
            self.assertFalse(forged.journal.exists())
            self.assertTrue((sentinel / "keep.txt").is_file())
            self.assertTrue(running.work_root.is_dir())
            self.assertTrue(failed.work_root.is_dir())
            self.assertIsInstance(RecoveryJob.load(running.journal), RecoveryJob)
            self.assertIsInstance(RecoveryJob.load(failed.journal), RecoveryJob)

    def test_forged_terminal_finish_does_not_delete_foreign_work_root(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output_dir = base / "out"
            output_dir.mkdir()
            job = RecoveryJob.create(output_dir / "registry", {"output_dir": str(output_dir)}, [])
            sentinel = base / "outside" / f".sig_ffmpeg_resume_{job.journal.stem}"
            sentinel.mkdir(parents=True)
            (sentinel / "keep.txt").write_text("keep", encoding="utf-8")
            job.state["work_root"] = str(sentinel)
            job.finish("complete")
            self.assertTrue((sentinel / "keep.txt").is_file())
            self.assertFalse(job.journal.exists())

    def test_load_rejects_injected_paths_outside_owned_roots(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output_dir = base / "out"
            output_dir.mkdir()
            source = base / "source.mp4"
            source.write_bytes(b"source")
            victim = base / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            job = RecoveryJob.create(base / "registry", {"output_dir": str(output_dir)}, [source])
            original = json.loads(json.dumps(job.state))
            for mutate in (
                lambda state: state["paths"].update({"file:injected": str(victim)}),
                lambda state: state["paths"].update({"output:injected": str(victim)}),
                lambda state: state["steps"].update({"x": {"status": "complete", "output": str(victim)}}),
            ):
                job.state = json.loads(json.dumps(original))
                mutate(job.state)
                job.save()
                with self.assertRaises(ValueError):
                    RecoveryJob.load(job.journal)
            job.state = json.loads(json.dumps(original))
            job.save()
            self.assertIsInstance(RecoveryJob.load(job.journal), RecoveryJob)
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_discard_work_removes_only_owned_descendant_and_keeps_recovery_active(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "published.mp4"
            output.write_bytes(b"published")
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            keep = job.directory("keep")
            (keep / "keep.bin").write_bytes(b"keep")
            work = job.directory("batch")
            parts = work / "trechos_abc"
            (parts / "segments").mkdir(parents=True)
            (parts / "segments" / "part_00000.mkv").write_bytes(b"part")
            job.state["paths"] = {"file:inside": str(work / "manifest.txt"), "output:x": str(output)}
            job.state["steps"] = {
                "drop": {"status": "complete", "output": str(parts / "segments" / "part_00000.mkv")},
                "keep": {"status": "complete", "output": str(keep / "keep.bin")},
            }
            job.save()
            self.assertTrue(job.discard_work(parts))
            self.assertFalse(parts.exists())
            self.assertTrue(work.is_dir())
            self.assertTrue((keep / "keep.bin").is_file())
            self.assertTrue(output.is_file())
            self.assertIn("file:inside", job.state["paths"])
            self.assertIn("output:x", job.state["paths"])
            self.assertIn("keep", job.state["steps"])
            self.assertNotIn("drop", job.state["steps"])
            self.assertEqual(job.state["status"], "running")
            self.assertTrue(job.journal.is_file())
            self.assertFalse(job.discard_work(job.work_root))
            self.assertFalse(job.discard_work(output))
            self.assertTrue(output.is_file())
            self.assertIsInstance(RecoveryJob.load(job.journal), RecoveryJob)

    def test_new_jobs_record_pid_and_activation_claims_resumable_job(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = RecoveryJob.create(root / "registry", {"output_dir": str(root)}, [])
            self.assertEqual(job.state["pid"], os.getpid())
            job.state["status"] = "failed"
            job.state["pid"] = 424242
            job.save()
            with patch.object(RecoveryJob, "_pid_alive", return_value=False):
                self.assertIsInstance(RecoveryJob.load(job.journal), RecoveryJob)
            job.activate()
            self.assertEqual(job.state["status"], "running")
            self.assertEqual(job.state["pid"], os.getpid())
            self.assertIsInstance(RecoveryJob.load(job.journal), RecoveryJob)

    def test_pending_skips_jobs_owned_by_another_live_process(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            registry = root / "registry"
            job = RecoveryJob.create(registry, {"output_dir": str(root)}, [])
            job.state["pid"] = 424242
            job.save()
            with patch.object(RecoveryJob, "_pid_alive", return_value=True):
                self.assertEqual([], RecoveryJob.pending(registry))
                with self.assertRaises(ValueError):
                    RecoveryJob.load(job.journal)
            self.assertTrue(job.journal.is_file())
            self.assertTrue(job.work_root.is_dir())
            with patch.object(RecoveryJob, "_pid_alive", return_value=False):
                self.assertEqual([job.journal], RecoveryJob.pending(registry))
                self.assertIsInstance(RecoveryJob.load(job.journal), RecoveryJob)

    def test_legacy_running_journal_without_pid_is_preserved_but_not_offered(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            registry = root / "registry"
            job = RecoveryJob.create(registry, {"output_dir": str(root)}, [])
            del job.state["pid"]
            job.save()
            self.assertEqual([], RecoveryJob.pending(registry))
            self.assertTrue(job.journal.is_file())
            self.assertTrue(job.work_root.is_dir())
            job.state["status"] = "failed"
            job.save()
            self.assertEqual([job.journal], RecoveryJob.pending(registry))

    def test_discard_drops_invalid_journal_without_touching_foreign_path(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            output_dir = base / "out"
            output_dir.mkdir()
            job = RecoveryJob.create(output_dir / "registry", {"output_dir": str(output_dir)}, [])
            sentinel = base / "outside" / f".sig_ffmpeg_resume_{job.journal.stem}"
            sentinel.mkdir(parents=True)
            (sentinel / "keep.txt").write_text("keep", encoding="utf-8")
            job.state["status"] = "failed"
            job.state["work_root"] = str(sentinel)
            job.save()
            RecoveryJob.discard(job.journal)
            self.assertFalse(job.journal.exists())
            self.assertTrue((sentinel / "keep.txt").is_file())
