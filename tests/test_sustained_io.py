"""Exercise the actual fio command, completion checks and skip paths without disk I/O."""
import importlib.util
import json
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("hw", pathlib.Path(__file__).resolve().parents[1] / "bin/hw-bench.py")
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)
GIB = hw.GIB
DISK = {"mount": {"source": "/dev/vda"}, "ram": False}


class SustainedIO(unittest.TestCase):
    def test_uses_the_lowest_hard_limit_including_parents(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "self").mkdir()
            (root / "self/cgroup").write_text("0::/team/job\n")
            (root / "team/job").mkdir(parents=True)
            (root / "team/job/memory.max").write_text("max")
            (root / "team/memory.max").write_text(str(8 * GIB))
            self.assertEqual(hw.runner_memory_bytes(16 * GIB, root, root), 8 * GIB)
            (root / "team/memory.max").write_text("max")
            self.assertEqual(hw.runner_memory_bytes(16 * GIB, root, root), 16 * GIB)
            (root / "self/cgroup").write_text("4:memory:/\n")
            (root / "memory").mkdir()
            (root / "memory/memory.limit_in_bytes").write_text(str(4 * GIB))
            self.assertEqual(hw.runner_memory_bytes(16 * GIB, root, root), 4 * GIB)

    def measure(self, memory, free, jobs, backing=DISK):
        space = SimpleNamespace(total=free, free=free)
        with patch.object(hw, "mem_total_bytes", return_value=memory), \
             patch.object(hw, "runner_memory_bytes", return_value=memory), \
             patch.object(hw.shutil, "disk_usage", return_value=space), \
             patch.object(hw, "sh", side_effect=jobs) as fio:
            result = hw.sustained_io(backing)
        return result, [call.args[0] for call in fio.call_args_list]

    @staticmethod
    def job(direction, amount, error=0):
        job = {direction: {"io_bytes": amount}, "job_runtime": 2000, "error": error}
        return json.dumps({"jobs": [job]})

    def test_reads_back_the_same_file_once_at_each_runner_size(self):
        for mem, target in [(GIB // 2, 1), (8 * GIB, 12), (16 * GIB, 24),
                            (16 * GIB + 1024, 25), (32 * GIB, 48), (128 * GIB, 192)]:
            size = target * GIB
            jobs = [self.job("write", size), self.job("read", size)]
            out, (write, read) = self.measure(mem, size + 4 * GIB, jobs)
            for cmd in (write, read):
                self.assertIn(f"--size={size}", cmd)
                self.assertIn("--filename=sustained.bin", cmd)
                self.assertIn("--direct=1", cmd)
                self.assertNotIn("--time_based", cmd)
            self.assertIn("--end_fsync=1", write)
            self.assertIn("--readonly", read)
            self.assertIn("--allow_file_create=0", read)
            self.assertEqual(out["sustainedWrite"]["memoryBytes"], mem)
            self.assertEqual(out["sustainedWrite"]["writtenBytes"], size)
            self.assertEqual(out["sustainedWrite"]["fits"], 1)
            self.assertEqual(out["sustainedRead"]["readBytes"], size)
            self.assertEqual(out["sustainedWrite"]["MiBps"], target * 512)
            self.assertEqual(out["sustainedRead"]["MiBps"], target * 512)

    def test_one_missing_block_or_an_io_error_prevents_a_rate_and_a_read(self):
        size = 24 * GIB
        for job in (self.job("write", size - 2**20), self.job("write", size, error=5)):
            out, calls = self.measure(16 * GIB, 28 * GIB, [job])
            self.assertEqual(len(calls), 1)
            self.assertEqual(out["sustainedWrite"]["fits"], 0)
            self.assertNotIn("MiBps", out["sustainedWrite"])
            self.assertNotIn("sustainedRead", out)

    def test_bad_read_preserves_the_complete_write(self):
        size = 24 * GIB
        for read in (self.job("read", size - 2**20), self.job("read", size, error=5),
                     hw.subprocess.TimeoutExpired("fio", 300)):
            out, _ = self.measure(16 * GIB, 28 * GIB, [self.job("write", size), read])
            self.assertEqual(out["sustainedWrite"]["MiBps"], 24 * 512)
            self.assertIn("skipped", out["sustainedRead"])
            self.assertNotIn("MiBps", out["sustainedRead"])

    def test_no_io_when_memory_is_missing_space_is_short_or_workspace_may_be_ram(self):
        for mem, free, backing in [(0, 96 * GIB, DISK), (16 * GIB, 28 * GIB - 1, DISK),
                                   (16 * GIB, 40 * GIB, {"ram": True}), (16 * GIB, 15 * GIB, None)]:
            out, calls = self.measure(mem, free, [], backing)
            self.assertTrue(out["sustainedWrite"]["skipped"])
            self.assertEqual(out["sustainedWrite"]["fits"], 0)
            self.assertEqual(calls, [])
