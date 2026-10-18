"""LSP install staging must emit checkout-relative bin symlinks."""

from pathlib import Path

from agent.lsp.install import _relative_symlink, hermes_lsp_bin_dir


def test_lsp_bin_symlinks_are_relative(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    staging = tmp_path / "lsp"
    nm_bin = staging / "node_modules" / ".bin"
    nm_bin.mkdir(parents=True)
    target = nm_bin / "bash-language-server"
    target.write_text("#!/bin/sh\necho ok\n")
    target.chmod(0o755)

    link = hermes_lsp_bin_dir() / "bash-language-server"
    _relative_symlink(link, target)

    assert link.is_symlink()
    assert str(link.readlink()) == "../node_modules/.bin/bash-language-server"
    assert not str(link.readlink()).startswith("/")
    assert link.resolve() == target.resolve()
