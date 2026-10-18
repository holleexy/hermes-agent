"""Import-safety tests for the Discord gateway adapter."""

import builtins
import importlib
import sys


class TestDiscordImportSafety:
    def test_module_imports_even_when_discord_dependency_is_missing(self, monkeypatch):
        original_import = builtins.__import__

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "discord" or name.startswith("discord."):
                raise ImportError("discord unavailable for test")
            return original_import(name, globals, locals, fromlist, level)

        # Purge the cached module so the import below actually re-runs the
        # module body with discord.py simulated-missing. Pop directly, NOT
        # via monkeypatch.delitem: monkeypatch teardown re-inserts the
        # poisoned module (DISCORD_AVAILABLE=False / discord=None), breaking
        # every later discord test's monkeypatch.setattr(adapter.discord, ...).
        sys.modules.pop("plugins.platforms.discord.adapter", None)
        monkeypatch.delitem(sys.modules, "plugins.platforms.discord", raising=False)
        monkeypatch.setattr(builtins, "__import__", fake_import)

        module = importlib.import_module("plugins.platforms.discord.adapter")

        assert module.DISCORD_AVAILABLE is False
        assert module.discord is None

        # Re-import the adapter with the real discord.py so the rest of the
        # session sees a healthy module (discord.py IS installed in the test
        # venv). Without this, later discord tests fail on
        # monkeypatch.setattr(adapter.discord, "File", ...).
        sys.modules.pop("plugins.platforms.discord.adapter", None)
        builtins.__import__ = original_import
        importlib.import_module("plugins.platforms.discord.adapter")
