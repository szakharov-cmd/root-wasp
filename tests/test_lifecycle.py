"""Lifecycle integration tests using a fake user systemd and upstream runtime."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MOCK_SYSTEMCTL = """#!/usr/bin/env python3
import os, pathlib, sys
args = sys.argv[1:]
assert args.pop(0) == '--user', args
d = pathlib.Path(os.environ['FAKE_ACTIVE'])
d.mkdir(exist_ok=True)
units = pathlib.Path(os.environ['XDG_CONFIG_HOME']) / 'systemd/user'
cmd, *args = args
def active(unit): return d / unit
if cmd == 'show-environment': pass
elif cmd == 'show':
    f = units / args[-1]
    if f.exists(): print(f)
elif cmd == 'is-active':
    sys.exit(0 if active(args[-1]).exists() else 3)
elif cmd in ('restart', 'start'):
    active(args[-1]).touch()
    if args[-1] == 'root-wasp.service':
        active('root-wasp-ollama.service').touch()
elif cmd == 'disable':
    active(args[-1]).unlink(missing_ok=True)
elif cmd in ('enable', 'daemon-reload'): pass
else: raise RuntimeError(args)
"""
MOCK_CURL = """#!/usr/bin/env python3
import os, sys, pathlib, shutil
args = sys.argv[1:]
if '-o' in args:
    assert any('https://ollama.com/download/' in arg for arg in args)
    shutil.copyfile(os.environ['FAKE_ARCHIVE'], args[args.index('-o')+1])
    with open(os.environ['FAKE_DOWNLOADS'], 'a') as f: f.write('download\\n')
else:
    assert any('http://127.0.0.1:' in arg for arg in args)
"""
MOCK_OLLAMA = """#!/usr/bin/env bash
set -eu
[[ "$1" == pull && "$OLLAMA_NO_CLOUD" == 1 && "$OLLAMA_HOST" == 127.0.0.1:11435 ]]
printf '%s\\n' "$2" >> "$FAKE_MODELS"
"""

@unittest.skipUnless(os.geteuid() and shutil.which("zstd") and shutil.which("tar"),
                     "requires regular Linux user, tar and zstd")
class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.app = base / "checkout with spaces"
        self.app.mkdir()
        for filename in ("install.sh", "uninstall.sh", "lifecycle.sh", "start.sh"):
            shutil.copy2(ROOT / filename, self.app)
        self.home = base / "home"
        self.home.mkdir()
        self.config = self.home / ".config"
        self.units = self.config / "systemd/user"
        self.commands = base / "bin"
        self.commands.mkdir()
        for name, content in (("systemctl", MOCK_SYSTEMCTL), ("curl", MOCK_CURL), ("bwrap", "#!/bin/sh\nexit 0\n")):
            p = self.commands / name
            p.write_text(content)
            p.chmod(0o755)
        upstream = base / "upstream"
        (upstream / "bin").mkdir(parents=True)
        ollama = upstream / "bin/ollama"
        ollama.write_text(MOCK_OLLAMA)
        ollama.chmod(0o755)
        archive = base / "ollama.tar.zst"
        subprocess.run(["tar", "--zstd", "-cf", str(archive), "-C", str(upstream), "bin"],
                       check=True, capture_output=True)
        self.downloads = base / "downloads"
        self.models = base / "pulls"
        self.env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.config),
                        PATH=f"{self.commands}:{os.environ['PATH']}",
                        FAKE_ACTIVE=str(base / "active"), FAKE_ARCHIVE=str(archive),
                        FAKE_DOWNLOADS=str(self.downloads), FAKE_MODELS=str(self.models))
        self.external = self.home / ".ollama/models"
        self.external.mkdir(parents=True)
        (self.external / "keep").touch()

    def run_script(self, script, *args, success=True, input_text=""):
        r = subprocess.run(["bash", str(self.app / script), *args], env=self.env,
                           input=input_text, text=True, capture_output=True, timeout=15)
        self.assertEqual(r.returncode == 0, success, r.stdout + r.stderr)
        return r

    def test_install_reinstall_uninstall_and_purge(self):
        self.run_script("install.sh", "--no-model")
        self.assertTrue((self.app / ".rootwasp/runtime/bin/ollama").exists())
        self.assertIn("OLLAMA_NO_CLOUD=1", (self.units / "root-wasp-ollama.service").read_text())
        self.assertIn("STUDIO_OLLAMA_PORT=11435", (self.units / "root-wasp.service").read_text())
        self.assertIn('Requires=root-wasp-ollama.service', (self.units / "root-wasp.service").read_text())
        (self.app / "data/studio.db").write_text("keep")
        (self.app / "data/models/model").touch()
        self.run_script("install.sh", "--no-model")
        self.assertEqual(self.downloads.read_text(), "download\n")
        self.run_script("install.sh", "--model", "qwen3:4b")
        self.assertEqual(self.models.read_text(), "qwen3:4b\n")
        self.run_script("uninstall.sh")
        self.assertFalse((self.app / ".rootwasp").exists())
        self.assertFalse((self.units / "root-wasp.service").exists())
        self.assertFalse((self.units / "root-wasp-ollama.service").exists())
        self.assertEqual((self.app / "data/studio.db").read_text(), "keep")
        self.assertTrue((self.app / "data/models/model").exists())
        self.assertTrue((self.external / "keep").exists())
        self.run_script("uninstall.sh", "--purge", success=False, input_text="no\n")
        self.assertTrue((self.app / "data/studio.db").exists())
        self.run_script("uninstall.sh", "--purge-models", "--yes")
        self.assertFalse((self.app / "data/models").exists())
        self.assertTrue((self.app / "data/studio.db").exists())
        self.run_script("uninstall.sh", "--purge", "--yes")
        self.assertFalse((self.app / "data").exists())
        self.assertTrue((self.external / "keep").exists())

    @unittest.skipUnless(shutil.which("systemd-analyze"), "requires real systemd parser")
    def test_generated_units_are_valid(self):
        self.run_script("install.sh", "--no-model")
        # A mocked systemctl cannot detect invalid unit syntax. Run the actual
        # systemd parser offline (the test environment lacks a user manager).
        result = subprocess.run(
            ["systemd-analyze", "verify", str(self.units / "root-wasp.service"),
             str(self.units / "root-wasp-ollama.service")],
            text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_recovers_old_invalid_units_without_downloading_again(self):
        self.run_script("install.sh", "--no-model")
        for unit in ("root-wasp.service", "root-wasp-ollama.service"):
            f = self.units / unit
            f.write_text(f.read_text().replace(f"WorkingDirectory={self.app}",
                                                f'WorkingDirectory="{self.app}"'))
        self.run_script("install.sh", "--no-model")
        for unit in ("root-wasp.service", "root-wasp-ollama.service"):
            self.assertIn(f"WorkingDirectory={self.app}\n", (self.units / unit).read_text())
        self.assertEqual(self.downloads.read_text(), "download\n")

    def test_foreign_unit_is_preserved(self):
        self.units.mkdir(parents=True)
        f = self.units / "root-wasp.service"
        f.write_text('WorkingDirectory="/another/checkout"\n')
        self.run_script("install.sh", "--no-model", success=False)
        self.run_script("uninstall.sh", "--purge", "--yes", success=False)
        self.assertEqual(f.read_text(), 'WorkingDirectory="/another/checkout"\n')
        self.assertFalse(self.downloads.exists())

    def test_symlink_runtime_is_refused(self):
        external = self.home / "external"
        external.mkdir()
        (external / "keep").touch()
        (self.app / ".rootwasp").symlink_to(external, target_is_directory=True)
        self.run_script("install.sh", "--no-model", success=False)
        self.run_script("uninstall.sh", "--purge", "--yes", success=False)
        self.assertTrue((external / "keep").exists())


if __name__ == "__main__":
    unittest.main()
