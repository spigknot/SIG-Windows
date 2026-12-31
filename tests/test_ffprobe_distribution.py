"""FFprobe via componente interno compatível com o sync antigo."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from release import copy_runtime_assets
from sync_r2 import snapshot
from release_validation import runtime_asset_fingerprint, ValidationError, validate_runtime_assets
import json
from app_env import ffprobe_path


class FfprobeDistributionTests(unittest.TestCase):
    def test_prefers_managed_probe_and_supports_legacy_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            legacy = base / 'ffprobe.exe'
            legacy.write_bytes(b'old')
            self.assertEqual(ffprobe_path(base), legacy)
            managed = base / '_internal/tools/ffprobe.exe'
            managed.parent.mkdir(parents=True)
            managed.write_bytes(b'new')
            self.assertEqual(ffprobe_path(base), managed)

    def test_release_delivers_probe_in_known_sync_component(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            package = Path(directory) / "package"
            runtime.mkdir()
            package.mkdir()
            (runtime / "vad_deps").mkdir()
            for name in ("ffmpeg.exe", "ffplay.exe", "ffprobe.exe", "SigUpdater.exe"):
                (runtime / name).write_bytes(name.encode())
            copy_runtime_assets(runtime, package)
            self.assertFalse((package / 'ffprobe.exe').exists())
            files = snapshot(package)
            self.assertNotIn("ffprobe.exe", files)
            self.assertIn("_internal/tools/ffprobe.exe", files)
            self.assertEqual((package / "_internal/tools/ffprobe.exe").read_bytes(),
                             (runtime / "ffprobe.exe").read_bytes())
            metadata = Path(directory) / 'runtime.json'
            metadata.write_text(json.dumps(runtime_asset_fingerprint(runtime)), encoding='utf8')
            validate_runtime_assets(package, metadata)
            (package / '_internal/tools/ffprobe.exe').write_bytes(b'altered')
            with self.assertRaises(ValidationError):
                validate_runtime_assets(package, metadata)
