"""Tests for HANG recovery and post-load civ verification.

Tests the autosave cleanup logic and GameState hang guard field.
"""

import os

from civ_mcp import game_lifecycle
from civ_mcp.game_lifecycle import cleanup_old_autosaves


def _owned(monkeypatch, names):
    """Mark saves as written by this run (cleanup only touches those)."""
    monkeypatch.setattr(game_lifecycle, "_saved_this_run", set(names))


# ---------------------------------------------------------------------------
# cleanup_old_autosaves
# ---------------------------------------------------------------------------


class TestCleanupAutosaves:
    def test_keeps_n_most_recent(self, tmp_path, monkeypatch):
        """With 12 saves and keep=8, the 4 oldest are deleted."""
        monkeypatch.setattr("civ_mcp.game_launcher.SINGLE_SAVE_DIR", str(tmp_path))
        # Create 12 fake saves with staggered mtimes
        _owned(monkeypatch, (f"0_MCP_{i:04d}" for i in range(12)))
        for i in range(12):
            p = tmp_path / f"0_MCP_{i:04d}.Civ6Save"
            p.write_text("x")
            os.utime(p, (1000 + i, 1000 + i))

        cleanup_old_autosaves(keep=8)

        remaining = sorted(p.name for p in tmp_path.glob("0_MCP_*.Civ6Save"))
        assert len(remaining) == 8
        # The 8 newest (highest mtime) should survive
        expected = sorted(f"0_MCP_{i:04d}.Civ6Save" for i in range(4, 12))
        assert remaining == expected

    def test_no_delete_when_under_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr("civ_mcp.game_launcher.SINGLE_SAVE_DIR", str(tmp_path))
        _owned(monkeypatch, (f"0_MCP_{i:04d}" for i in range(5)))
        for i in range(5):
            (tmp_path / f"0_MCP_{i:04d}.Civ6Save").write_text("x")

        cleanup_old_autosaves(keep=8)
        assert len(list(tmp_path.glob("0_MCP_*.Civ6Save"))) == 5

    def test_exactly_at_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr("civ_mcp.game_launcher.SINGLE_SAVE_DIR", str(tmp_path))
        _owned(monkeypatch, (f"0_MCP_{i:04d}" for i in range(8)))
        for i in range(8):
            (tmp_path / f"0_MCP_{i:04d}.Civ6Save").write_text("x")

        cleanup_old_autosaves(keep=8)
        assert len(list(tmp_path.glob("0_MCP_*.Civ6Save"))) == 8

    def test_saves_from_earlier_runs_are_kept(self, tmp_path, monkeypatch):
        """Only this run's saves rotate; an earlier game's saves survive."""
        monkeypatch.setattr("civ_mcp.game_launcher.SINGLE_SAVE_DIR", str(tmp_path))
        for i in range(40, 50):  # previous game, older mtimes
            p = tmp_path / f"0_MCP_{i:04d}.Civ6Save"
            p.write_text("x")
            os.utime(p, (1000 + i, 1000 + i))
        _owned(monkeypatch, (f"0_MCP_{i:04d}" for i in range(1, 11)))
        for i in range(1, 11):
            p = tmp_path / f"0_MCP_{i:04d}.Civ6Save"
            p.write_text("x")
            os.utime(p, (2000 + i, 2000 + i))

        cleanup_old_autosaves(keep=8)

        names = {p.name for p in tmp_path.glob("0_MCP_*.Civ6Save")}
        assert all(f"0_MCP_{i:04d}.Civ6Save" in names for i in range(40, 50))
        assert "0_MCP_0001.Civ6Save" not in names and "0_MCP_0003.Civ6Save" in names


# ---------------------------------------------------------------------------
# GameState._hang_retry_active guard
# ---------------------------------------------------------------------------


class TestHangRetryGuard:
    def test_initial_state(self):
        """GameState starts with _hang_retry_active = False."""
        from unittest.mock import MagicMock

        from civ_mcp.game_state import GameState

        conn = MagicMock()
        gs = GameState(conn)
        assert gs._hang_retry_active is False
