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
            self.assertEqual(len(hashes), 3)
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
                    if "windows" not in filename:
                        suffix, actions = ((".command", ("Start", "Stop", "Prepare")) if "macos" in filename
                                           else (".sh", ("Start", "Stop")))
                        for action in actions:
                            self.assertTrue(archive.getinfo(f"SonaLore/{action} SonaLore{suffix}").external_attr >> 16 & 0o111)
                        self.assertFalse([name for name in names if name.endswith((".ps1", ".bat", ".cmd"))])
                    else:
                        for action in ("Start", "Stop", "Prepare"):
                            self.assertIn(b"\r\n", archive.read(f"SonaLore/{action} SonaLore.cmd"))

    @unittest.skipUnless((ROOT / ".git").exists(), "requires Git tracked source files")
    def test_release_names_carry_the_version_and_reject_anything_else(self):
        script = str(ROOT / "packaging/build.py")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, script, tmp, "--version", "2026.12.23"], cwd=ROOT, check=True)
            self.assertEqual(sorted(path.name for path in Path(tmp).glob("*.zip")), [
                f"SonaLore-{platform}-2026.12.23.zip" for platform in ("linux-x64", "macos-arm64", "windows-x64")])
            result = subprocess.run([sys.executable, script, tmp, "--version", "../escape"], cwd=ROOT, capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_platform_launcher_uses_per_user_data_and_honors_overrides(self):
        env = dict(os.environ)
        env.pop("SONALORE_DATA_DIR", None)
        env.pop("XDG_DATA_HOME", None)
        if os.name == "nt":
            command = ["cmd.exe", "/d", "/c", "packaging\\sonalore.cmd", "data"]
            expected = Path(os.environ["LOCALAPPDATA"]) / "SonaLore"
        else:
            command = ["bash", "packaging/sonalore", "data"]
            expected = Path.home() / ("Library/Application Support/SonaLore" if sys.platform == "darwin"
                                      else ".local/share/SonaLore")
        for path in (expected, ROOT / "test data"):
            value = subprocess.check_output(command, cwd=ROOT, env=env, text=True).strip().strip('"')
            self.assertEqual(Path(value), path)
            env["SONALORE_DATA_DIR"] = str(ROOT / "test data")

    def test_package_managers_pin_the_same_source(self):
        import json
        import re
        formula = (ROOT / "Formula/sonalore.rb").read_text(encoding="utf-8")
        manifest = json.loads((ROOT / "bucket/sonalore.json").read_text(encoding="utf-8"))
        pin = re.search(r'revision: "([a-f0-9]{40})"', formula).group(1)
        self.assertIn(f'version "{manifest["version"]}"', formula)
        self.assertIn(f"$revision = '{pin}'", manifest["pre_install"])
        self.assertIn("rev-parse HEAD", "\n".join(manifest["pre_install"]))
        license_file = manifest["architecture"]["64bit"]
        self.assertIn(f"/{pin}/LICENSE#", license_file["url"])
        license_bytes = (ROOT / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(license_file["hash"], hashlib.sha256(license_bytes).hexdigest())
        if shutil.which("ruby"):
            subprocess.run(["ruby", "-c", "Formula/sonalore.rb"], cwd=ROOT, check=True)
        if os.name == "nt" and (ROOT / ".git").exists():
            # Exercise the installer against a local checkout, even in shallow PR builds.
            with tempfile.TemporaryDirectory(prefix="test scoop ") as tmp:
                local = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
                script = "\n".join(manifest["pre_install"]).replace(pin, local)
                remote = manifest["homepage"] + ".git"
                self.assertIn(remote, script)
                script = script.replace(remote, "$env:LOCAL_SOURCE")
                subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                "$dir = $env:STAGING\n" + script],
                               env=dict(os.environ, LOCAL_SOURCE=ROOT.as_uri(), STAGING=tmp), check=True)
                self.assertTrue((Path(tmp) / manifest["bin"]).is_file())

    def test_prepare_uses_the_packaged_model_directory_without_a_download(self):
        import venv
        with tempfile.TemporaryDirectory(prefix="test model ") as tmp:
            app = Path(tmp).resolve() / "app"
            data = Path(tmp).resolve() / "user data"
            shutil.copytree(ROOT / "packaging", app / "packaging")
            venv.EnvBuilder(with_pip=False).create(app / ".venv")
            target = app / "sonalore_app"
            target.mkdir()
            # A stand-in model module reports the arguments without importing any downloader.
            (target / "model_setup.py").write_text(
                'import os, sys\nassert sys.argv[1:] == ["prepare"]\nprint(os.environ["SONALORE_MODEL_PATH"])\n',
                encoding="utf-8")
            env = dict(os.environ, SONALORE_DATA_DIR=str(data), PYTHONUTF8="1")
            env.pop("SONALORE_MODEL_PATH", None)
            env.pop("PYTHONPATH", None)
            if os.name == "nt":
                command = ["cmd.exe", "/d", "/c", r"packaging\sonalore.cmd", "prepare"]
                model = "Qwen3-ASR-1.7B"
            else:
                command = ["bash", "packaging/sonalore", "prepare"]
                model = "Qwen3-ASR-1.7B-MLX-bf16" if sys.platform == "darwin" else "Qwen3-ASR-1.7B"
            for path in (data / "models" / model, data / "custom model"):
                result = subprocess.check_output(command, cwd=app, env=env, text=True, encoding="utf-8")
                self.assertEqual(Path(result.strip()), path)
                env["SONALORE_MODEL_PATH"] = str(data / "custom model")
