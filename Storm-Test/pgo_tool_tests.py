"""File handling and training guard tests for the opt-in Linux build tool."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "Scripts" / "build_pgo.py"
spec = importlib.util.spec_from_file_location("pgo_tool", SCRIPT)
pgo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pgo)


class RecipeTests(unittest.TestCase):
    def test_make_safe_profile_path(self):
        self.assertTrue(pgo.make_safe_temp("/tmp/storm-pgo-ABC_46.2"))
        for path in ("relative/path", "/tmp/two words", "/tmp/(test)", "/tmp/é"):
            self.assertFalse(pgo.make_safe_temp(path))

    def test_publish_is_exclusive_and_preserves_execute_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src, dst = root / "source", root / "output"
            src.write_bytes(b"first"); src.chmod(0o755)
            pgo.publish(src, dst)
            self.assertEqual(dst.stat().st_mode & 0o777, 0o755)
            src.write_bytes(b"second")
            for target in (dst, root / "ordinary-link", root / "dangling"):
                if target.name == "ordinary-link":
                    target.symlink_to(dst)
                if target.name == "dangling":
                    target.symlink_to(root / "missing")
                with self.assertRaises(FileExistsError):
                    pgo.publish(src, target)
                result = subprocess.run([sys.executable, SCRIPT, "--output", target], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("output already exists", result.stderr)
            self.assertEqual(dst.read_bytes(), b"first")
            self.assertFalse((root / "missing").exists())

    def test_interrupted_copy_has_no_published_output(self):
        def fail(source, output):
            output.write(b"partial")
            raise OSError("interrupted copy")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src, dst = root / "source", root / "output"
            src.write_bytes(b"data")
            with patch.object(shutil, "copyfileobj", side_effect=fail), self.assertRaises(OSError):
                pgo.publish(src, dst)
            self.assertFalse(os.path.lexists(dst))
            self.assertEqual(sorted(root.iterdir()), [src])

    def test_training_rejects_missing_move(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = root / "fake-uci"
            engine.write_text("#!" + sys.executable + "\nimport sys\nfor line in sys.stdin:\n"
                              " cmd=line.strip()\n if cmd=='uci': print('uciok',flush=True)\n"
                              " if cmd=='isready': print('readyok',flush=True)\n"
                              " if cmd.startswith('go '): print('bestmove 0000',flush=True)\n")
            engine.chmod(0o755)
            with self.assertRaisesRegex(RuntimeError, "did not return a move"):
                pgo.train(engine, root)


if __name__ == "__main__":
    unittest.main()
