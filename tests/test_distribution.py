"""No third-party packages or machine credentials are needed to check distribution archives."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / ".git").exists(), "requires Git tracked source files")
    def test_archives_only_ship_tracked_application_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            subprocess.run([sys.executable, str(ROOT / "packaging/build.py"), tmp], cwd=ROOT, check=True)
            hashes = (output / "SHA256SUMS.txt").read_text().splitlines()
            self.assertEqual(len(hashes), 2)
            for line in hashes:
                expected, filename = line.split()
                self.assertEqual(hashlib.sha256((output / filename).read_bytes()).hexdigest(), expected)
                with zipfile.ZipFile(output / filename) as archive:
                    self.assertIsNone(archive.testzip())
                    names = archive.namelist()
                    for path in ("LICENSE", "app.py", "sonalore_app/recovery_start.py", "static/index.html",
                                 "sharingnotes_local/package-lock.json", "scripts/check_environment.py"):
                        self.assertIn("SonaLore/" + path, names)
                    self.assertFalse(any(set(Path(name).parts) & {
                        "local-data", "restores", "library", "models", ".venv", "node_modules", ".env", ".git"
                    } for name in names))
                    if "macos" in filename:
                        self.assertTrue(archive.getinfo("SonaLore/Start SonaLore.command").external_attr >> 16 & 0o111)
                    else:
                        self.assertIn(b"\r\n", archive.read("SonaLore/Start SonaLore.cmd"))

    def test_platform_launcher_uses_per_user_data_and_honors_overrides(self):
        env = dict(os.environ)
        env.pop("SONALORE_DATA_DIR", None)
        if os.name == "nt":
            command = ["cmd.exe", "/d", "/c", "packaging\\sonalore.cmd", "data"]
            expected = Path(os.environ["LOCALAPPDATA"]) / "SonaLore"
        else:
            command = ["bash", "packaging/sonalore", "data"]
            expected = Path.home() / "Library/Application Support/SonaLore"
        for path in (expected, ROOT / "test data"):
            value = subprocess.check_output(command, cwd=ROOT, env=env, text=True).strip().strip('"')
            self.assertEqual(Path(value), path)
            env["SONALORE_DATA_DIR"] = str(ROOT / "test data")
