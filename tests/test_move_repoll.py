"""Async move read-back: the unit often hasn't left yet on the first read.

Live T152 (Maya game): moves into a city-state we were suzerain of came back
"BLOCKED (city-state territory ...)" although the move went through a moment
later — the position was read in the same frame as the request.
"""

import asyncio

import pytest

from civ_mcp import game_state as gsmod
from civ_mcp.game_state import GameState


class SeqConn:
    def __init__(self, positions):
        self.positions = list(positions)
        self.reads = 0

    async def execute_write(self, lua, timeout=5.0):
        if "RequestOperation(unit, UnitOperationTypes.MOVE_TO" in lua:
            return ["OK:MOVING_TO|48,35|from:49,34"]
        return []

    async def execute_read(self, lua, timeout=5.0):
        if "POS|" in lua:
            self.reads += 1
            x, y = (
                self.positions.pop(0) if len(self.positions) > 1 else self.positions[0]
            )
            return [f"POS|{x}|{y}", "DIAG|BORDER_CS|city-state territory (Akkad)"]
        return []


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def _ns(*_a, **_k):
        return None

    monkeypatch.setattr(gsmod.asyncio, "sleep", _ns)


def test_late_move_is_not_reported_blocked():
    conn = SeqConn([(49, 34), (49, 34), (48, 35)])
    res = asyncio.run(GameState(conn).move_unit(5, 48, 35))
    assert "now_at:48,35" in res and "BLOCKED" not in res
    assert conn.reads == 3


def test_unit_that_never_moves_is_still_blocked():
    conn = SeqConn([(49, 34)])
    res = asyncio.run(GameState(conn).move_unit(5, 48, 35))
    assert "BLOCKED" in res
    assert conn.reads == 4  # first read + 3 re-checks
