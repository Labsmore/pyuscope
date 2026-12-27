"""Run the installer without touching system packages, git or the network."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from utils import uv_system_bindings


ROOT = Path(__file__).resolve().parents[2]


class TestInstall(unittest.TestCase):
    def test_environment_abi(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp)
            (env / "bin").mkdir()
            (env / "bin/python").symlink_to(sys.executable)
            with patch.object(uv_system_bindings.sysconfig, "get_config_var",
                              return_value="another-abi"):
                with self.assertRaisesRegex(SystemExit, "another-abi"):
                    uv_system_bindings.environment_site_packages(env)

    def test_source_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configs").mkdir()
            plugin = root / "gst-plugin-toupcam"
            sdk = plugin / "toupcamsdk"
            sdk.mkdir(parents=True)
            commands = root / "bin"
            commands.mkdir()
            for name in ("cut", "xargs", "dirname", "sh", "grep", "echo"):
                (commands / name).symlink_to("/usr/bin/" + name)

            def script(path, body):
                path.write_text("#!/bin/sh\n" + body + "\n")
                path.chmod(0o755)

            for name in ("sudo", "curl", "git"):
                script(commands / name, "exit 0")
            for name in ("dpkg-query", "gst-inspect-1.0"):
                script(commands / name, "exit 1")
            script(commands / "lsb_release", "echo 'Description: Ubuntu'")
            (root / "utils").mkdir()
            (root / "utils/uv_system_bindings.py").touch()
            uv = root / ".local/bin/uv"
            uv.parent.mkdir(parents=True)
            script(uv, 'echo "uv $*"')
            script(plugin / "install.sh", 'test "$UV_NO_PROJECT" = 1 && uv plugin')

            def install(*args):
                return subprocess.run(
                    ["/bin/bash", ROOT / "install.sh", *args], cwd=root,
                    env=dict(HOME=tmp, PATH=str(commands)), text=True,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            result = install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Continuing without Toupcam", result.stderr)
            self.assertIn("uv venv --allow-existing --python /usr/bin/python3",
                          result.stdout)
            self.assertIn("uv sync --python /usr/bin/python3", result.stdout)
            forced = install("--force-toupcam")
            self.assertNotEqual(forced.returncode, 0)
            self.assertIn("Toupcam SDK missing", forced.stderr)
            (sdk / "toupcamsdk_1.zip").touch()
            result = install("--force-toupcam")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("uv plugin", result.stdout)
