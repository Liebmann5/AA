"""The application step engine runs on the standard library and pagecomp.

Its own modules may not pull in a third-party package or AA's configuration
module (which creates data folders when imported): the engine must work
from a flash drive, inside a future task kernel, or in another project,
with nothing but Python. Measured in a fresh interpreter so other tests'
imports cannot hide a regression.

What counts as standard library is decided by origin, not by name alone.
sys.stdlib_module_names is incomplete: CPython 3.15 generates
_missing_stdlib_info at build time on POSIX (its traceback module imports it)
and leaves it out of that list. So a module is standard library when it is
on the list, or when it was loaded from the interpreter's own stdlib or
platstdlib directory and not from a site-packages/dist-packages directory.
"""

from __future__ import annotations

import json
import subprocess
import sys

ENGINE_MODULES = (
    "auto_apply.application.services.form_engine",
    "auto_apply.application.services.form_actuator",
    "auto_apply.adapters.secondary.perception.pagecomp_form",
    "auto_apply.domain.applications.answers",
    "auto_apply.domain.applications.answer_review",
    "auto_apply.domain.applications.form_localization",
)

# Shared by the probe and its own pin; runs in a fresh interpreter.
_CLASSIFIER = r'''
import json, os, sys, sysconfig

def _real(path):
    return os.path.normcase(os.path.realpath(path))

_PATHS = sysconfig.get_paths()
_STD_DIRS = tuple({_real(_PATHS[key]) for key in ("stdlib", "platstdlib")})
_STD_NAMES = set(sys.stdlib_module_names)

def is_stdlib(top):
    if top in _STD_NAMES:
        return True
    origin = getattr(sys.modules.get(top), "__file__", None)
    if not origin:
        return False
    path = _real(origin)
    if {"site-packages", "dist-packages"} & set(path.replace("\\", "/").split("/")):
        return False
    return any(path.startswith(d + os.sep) for d in _STD_DIRS)
'''

_PROBE = _CLASSIFIER + "\nMODULES = " + repr(ENGINE_MODULES) + r'''
for m in MODULES:
    __import__(m)
own = ("auto_apply", "pagecomp")
skip = ("_sysconfigdata", "_virtualenv", "_distutils_hack", "__main__")
tops = {n.split(".")[0] for n in list(sys.modules)}
third = sorted(t for t in tops
               if not t.startswith(own) and not t.startswith(skip) and not is_stdlib(t))
print(json.dumps({"third": third, "config": "auto_apply.domain.config" in sys.modules}))
'''

_CLASSIFIER_PIN = _CLASSIFIER + r'''
import types
fakes = {
    "_aa_fake_generated": os.path.join(_PATHS["stdlib"], "_aa_fake_generated.py"),
    "_aa_fake_site": os.path.join(_PATHS["purelib"], "_aa_fake_site.py"),
}
for name, origin in fakes.items():
    module = types.ModuleType(name)
    module.__file__ = origin
    sys.modules[name] = module
print(json.dumps({n: is_stdlib(n) for n in ("_aa_fake_generated", "_aa_fake_site", "json", "os")}))
'''


def _run(source: str) -> dict:
    out = subprocess.run([sys.executable, "-c", source],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_the_engine_imports_no_third_party_package_and_not_aa_configuration() -> None:
    found = _run(_PROBE)
    assert found == {"third": [], "config": False}, found


def test_stdlib_is_judged_by_origin_not_by_the_name_list_alone() -> None:
    """Guard on the classifier above. A module loaded from the interpreter's
    stdlib directory but missing from sys.stdlib_module_names (as 3.15's
    generated _missing_stdlib_info is) counts as standard library; a module
    loaded from site-packages never does, so the probe cannot be fooled into
    passing a real third-party import."""
    assert _run(_CLASSIFIER_PIN) == {
        "_aa_fake_generated": True,
        "_aa_fake_site": False,
        "json": True,
        "os": True,
    }
