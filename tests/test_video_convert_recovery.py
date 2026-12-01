"""Classificação e recuperação de falhas de recursos no Converter do SIG."""

import errno
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import video_convert_tab as tab


class ConversionFailureTests(unittest.TestCase):
    def test_exhausted_sessions_decoder_memory_and_benchmark_crash_can_be_retried(self):
        retryable = (
            RuntimeError("[h264_nvenc] OpenEncodeSessionEx failed: out of memory (10)"),
            RuntimeError("InitializeEncoder failed: session limit reached"),
            RuntimeError("Error initializing filter threads: Resource temporarily unavailable"),
            RuntimeError("Error submitting a packet to the decoder: Cannot allocate memory"),
            OSError(errno.EAGAIN, "recursos indisponíveis"),
            tab._ConversionProcessError(3221225477, ""),  # 0xC0000005 medido no benchmark
        )
        for error in retryable:
            with self.subTest(error=str(error)):
                self.assertTrue(tab._is_retryable_conversion_failure(error))

    def test_bad_media_output_paths_and_invalid_options_do_not_reduce_concurrency(self):
        terminal = (
            RuntimeError("Invalid data found when processing input"),
            RuntimeError("Could not open output: No space left on device\nResource temporarily unavailable"),
            RuntimeError("Could not open file 'out of memory.mp4': No such file or directory"),
            RuntimeError("[libx265] invalid frame thread count"),
            OSError(errno.EACCES, "Permission denied"),
            tab._ConversionProcessError(1, "Conversion failed!"),
        )
        for error in terminal:
            with self.subTest(error=str(error)):
                self.assertFalse(tab._is_retryable_conversion_failure(error))

    def test_root_error_not_replaced_by_muxer_cascade_in_status(self):
        diagnostics = (
            "[h264_nvenc] OpenEncodeSessionEx failed: out of memory (10)\n"
            "[out#0/mp4] Nothing was written into output file\nConversion failed!"
        )
        error = tab._ConversionProcessError(1, diagnostics)
        self.assertIn("OpenEncodeSessionEx", str(error).splitlines()[0])
        self.assertTrue(tab._is_retryable_conversion_failure(error))
        self.assertIn("Nothing was written", error.diagnostics)


if __name__ == "__main__":
    unittest.main()
