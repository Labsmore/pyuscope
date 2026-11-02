"""
Layered .j5 configuration files

A file can pull in shared files with "include", a list of paths
Paths must start with a variable:
    $config: the configs/ directory
    $microscope: the microscope's own config directory
Ex: "include": ["$config/motion/wm3020/stage.j5"]

Includes are merged in order, then the including file is merged on top
Merge rules (also used for ~/.pyuscope dconfig patches):
-dicts merge recursively
-lists and plain values replace
-null deletes the key

"meta" describes the file itself (ex: label for microforge) and is dropped
"""

import copy
import os
import re
from collections import OrderedDict

import json5

INCLUDE_RE = re.compile(r"^\$([a-z_]+)/(.+)$")


class ConfigError(Exception):
    pass


def merge(base, delta):
    """Merge delta into base (modified in place), returning base"""
    for k, v in delta.items():
        if v is None:
            base.pop(k, None)
        elif isinstance(v, dict):
            if not isinstance(base.get(k), dict):
                base[k] = OrderedDict()
            merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def resolve_include(path, variables, fn="config"):
    m = INCLUDE_RE.match(path)
    if not m:
        raise ConfigError(
            "%s: include %r must start with one of: %s" %
            (fn, path, ", ".join("$" + k for k in sorted(variables))))
    name, rest = m.groups()
    if name not in variables:
        raise ConfigError("%s: include %r: unknown variable $%s (have: %s)" %
                          (fn, path, name, ", ".join(
                              "$" + k for k in sorted(variables))))
    if ".." in rest.split("/"):
        raise ConfigError("%s: include %r: .. not allowed" % (fn, path))
    return os.path.join(variables[name], rest)


def load(fn, variables, _stack=()):
    """
    Load fn with its includes resolved
    variables: {"config": dir, ...} => usable as $config/... in includes
    """
    fn = os.path.realpath(fn)
    if fn in _stack:
        raise ConfigError("include cycle: " + " => ".join(_stack + (fn, )))
    try:
        with open(fn) as f:
            j = json5.load(f, object_pairs_hook=OrderedDict)
    except FileNotFoundError:
        if _stack:
            raise ConfigError("%s: included file not found: %s" %
                              (_stack[-1], fn))
        raise
    except ValueError as e:
        raise ConfigError("%s: %s" % (fn, e))
    if not isinstance(j, dict):
        raise ConfigError("%s: expected an object" % (fn, ))
    includes = j.pop("include", [])
    j.pop("meta", None)
    if not isinstance(includes, list):
        raise ConfigError("%s: include must be a list" % (fn, ))
    ret = OrderedDict()
    for path in includes:
        merge(ret,
              load(resolve_include(path, variables, fn), variables,
                   _stack + (fn, )))
    return merge(ret, j)


def check_patch(j, where="dconfig"):
    """Reject the old jsond "key:op" syntax so it doesn't silently do nothing"""
    if not isinstance(j, dict):
        raise ConfigError("%s: expected an object" % (where, ))
    for k, v in j.items():
        if ":" in k:
            raise ConfigError(
                "%s: key %r uses old dconfig syntax. "
                "Use nested objects instead (dicts merge, null deletes)" %
                (where, k))
        if isinstance(v, dict):
            check_patch(v, where)
