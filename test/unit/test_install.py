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
