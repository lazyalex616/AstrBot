"""Load the plugin from any checkout name and isolate AstrBot's import-time state."""

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

import pytest

_root = TemporaryDirectory(prefix="astrweave-test-")
_env = pytest.MonkeyPatch()
_env.setenv("ASTRBOT_ROOT", _root.name)
_env.setenv("ASTRBOT_TEST_MODE", "true")
_env.setenv("TESTING", "true")

_package = ModuleType("astrbot_plugin_astrweave")
_package.__path__ = [str(Path(__file__).resolve().parents[1])]
_env.setitem(sys.modules, _package.__name__, _package)


def pytest_configure(config):
    config.add_cleanup(_root.cleanup)
    config.add_cleanup(_env.undo)


def pytest_sessionfinish():
    if core := sys.modules.get("astrbot.core"):
        asyncio.run(core.db_helper.engine.dispose())
