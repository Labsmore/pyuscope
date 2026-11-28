#!/usr/bin/env -S uv run
"""
Layered .j5 config files: include, path variables, merge rules

Run with:
    ./test/unit/test_config_layers.py
"""

import json
import os
import shutil
import tempfile
import unittest

from uscope import config_layers as cl
from uscope.config import list_microscopes, load_microscope_j5


def plain(j):
    return json.loads(json.dumps(j))


class MergeTestCase(unittest.TestCase):
    def test_rules(self):
        base = {
            "keep": 1,
            "dict": {
                "a": 1,
                "b": {
                    "c": 2
                }
            },
            "list": [1, 2, 3],
            "gone": {
                "x": 1
            },
        }
        cl.merge(
            base, {
                "dict": {
                    "b": {
                        "d": 3
                    },
                    "a": None
                },
                "list": [4],
                "gone": None,
                "missing": None,
                "new": {
                    "e": None,
                    "f": 5
                },
            })
        self.assertEqual(
            plain(base), {
                "keep": 1,
                "dict": {
                    "b": {
                        "c": 2,
                        "d": 3
                    }
                },
                "list": [4],
                "new": {
                    "f": 5
                },
            })

    def test_no_aliasing(self):
        delta = {"list": [[1]]}
        base = cl.merge({}, delta)
        base["list"][0].append(2)
        self.assertEqual(delta, {"list": [[1]]})

    def test_check_patch(self):
        cl.check_patch({"motion": {"damper": 0.5}})
        with self.assertRaises(cl.ConfigError):
            cl.check_patch({"motion": {"x:$": {"damper": 0.5}}})


class IncludeTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pyuscope-test-config-layers-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.variables = {"config": self.dir}

    def write(self, name, text):
        fn = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(fn), exist_ok=True)
        with open(fn, "w") as f:
            f.write(text)
        return fn

    def load(self, fn):
        return plain(cl.load(fn, self.variables))

    def test_layers(self):
        self.write(
            "motion/stage.j5", """{
            "meta": {"label": "Stage"},
            //comment
            "motion": {"backlash": 0.1, "grbl": {"settings": {"$100": 500, "$112": 960}}},
        }""")
        self.write(
            "motion/option.j5", """{
            "meta": {"label": "Option"},
            "motion": {"grbl": {"settings": {"$112": 1920}}},
        }""")
        fn = self.write(
            "microscope/m/microscope.j5", """{
            "include": ["$config/motion/stage.j5", "$config/motion/option.j5"],
            "motion": {"backlash": 0.2},
        }""")
        self.assertEqual(
            self.load(fn), {
                "motion": {
                    "backlash": 0.2,
                    "grbl": {
                        "settings": {
                            "$100": 500,
                            "$112": 1920
                        }
                    }
                }
            })

    def test_nested(self):
        self.write("a.j5", '{"include": ["$config/b.j5"], "a": 1}')
        self.write("b.j5", '{"b": 2}')
        fn = self.write("c.j5", '{"include": ["$config/a.j5"], "c": 3}')
        self.assertEqual(self.load(fn), {"a": 1, "b": 2, "c": 3})

    def test_bad_paths(self):
        for path in ("motion/stage.j5", "../stage.j5", "/etc/stage.j5",
                     "$nope/stage.j5", "$config/../stage.j5"):
            with self.subTest(path=path):
                fn = self.write("m.j5", '{"include": ["%s"]}' % path)
                with self.assertRaises(cl.ConfigError):
                    self.load(fn)

    def test_not_list(self):
        fn = self.write("m.j5", '{"include": "$config/a.j5"}')
        with self.assertRaises(cl.ConfigError):
            self.load(fn)

    def test_missing(self):
        fn = self.write("m.j5", '{"include": ["$config/nope.j5"]}')
        with self.assertRaisesRegex(cl.ConfigError, "not found"):
            self.load(fn)

    def test_cycle(self):
        self.write("a.j5", '{"include": ["$config/b.j5"]}')
        fn = self.write("b.j5", '{"include": ["$config/a.j5"]}')
        with self.assertRaisesRegex(cl.ConfigError, "cycle"):
            self.load(fn)


class RepoConfigsTestCase(unittest.TestCase):
    def test_all_load(self):
        names = list_microscopes()
        self.assertIn("lip-vm1", names)
        for name in names:
            with self.subTest(name=name):
                j = load_microscope_j5(
                    os.path.join(
                        os.path.dirname(__file__), "..", "..", "configs",
                        "microscope", name, "microscope.j5"))
                self.assertNotIn("include", j)
                self.assertNotIn("meta", j)

    def test_wm3020_gearbox(self):
        def motion(name):
            return load_microscope_j5(
                os.path.join(
                    os.path.dirname(__file__), "..", "..", "configs",
                    "microscope", name, "microscope.j5"))["motion"]

        x1 = motion("lip-x1")
        a2 = motion("lip-a2")
        self.assertEqual(x1["scalars"]["z"], 16.0)
        self.assertEqual(a2["scalars"]["z"], 1.6)
        self.assertEqual(x1["grbl"]["settings"]["$132"], 960.0)
        self.assertEqual(a2["grbl"]["settings"]["$132"], 96.0)
        self.assertEqual(x1["soft_limits"], a2["soft_limits"])
        vm1 = motion("lip-vm1")
        vm2 = motion("lip-vm2")
        self.assertEqual(vm2["grbl"]["settings"]["$22"], 1)
        self.assertIn("T1", vm2["grbl"]["rc_post_home"])
        self.assertIn("T1", vm1["grbl"]["rc_post_home"])
        self.assertEqual(vm2["soft_limits"]["zmin"], -48.5)
        self.assertEqual(vm2["soft_limits"]["zmax"],
                         vm1["soft_limits"]["zmax"])
        self.assertEqual(vm2["grbl"]["settings"]["$132"], 153.6)


if __name__ == "__main__":
    unittest.main()
