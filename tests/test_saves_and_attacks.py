"""Save-name handling, heartbeat writes and city-attack reporting.

Covers GitHub #16 (save list names carry the .Civ6Save extension),
#25 (save names must stay Lua string data), #28 (heartbeat temp files) and
the city-attack misreports seen in live play.
"""

import asyncio
import json
import sys

import pytest

from civ_mcp import game_lifecycle, heartbeat
from civ_mcp.game_state import GameState


class _RecordingConn:
    def __init__(self, replies):
        self.sent: list[str] = []
        self._replies = list(replies)
        self.gamecore_index = 1

    async def execute_write(self, lua):
        self.sent.append(lua)
        return self._replies.pop(0) if self._replies else ["PENDING"]


# --- load_game_save ---------------------------------------------------------


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_load_game_save_uses_lua_tier_and_matches_extension(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    conn = _RecordingConn([["QUERY_SENT"], ["RESULT|FOUND"]])

    result = asyncio.run(game_lifecycle.load_game_save(conn, "0_MCP_0079.Civ6Save"))

    # Linux words it "Load requested for save: ..." after checking the session
    assert "save: 0_MCP_0079." in result and not result.startswith("Error")
    assert 's.Name == "0_MCP_0079" or s.Name == "0_MCP_0079.Civ6Save"' in conn.sent[0]


def test_load_game_save_quotes_stay_data(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    conn = _RecordingConn([["QUERY_SENT"], ["RESULT|FOUND"]])
    asyncio.run(game_lifecycle.load_game_save(conn, 'x" then os.exit() end --'))
    assert 's.Name == "x\\" then os.exit() end --"' in conn.sent[0]
    lua51 = pytest.importorskip("lupa.lua51")
    ok = lua51.LuaRuntime().eval("function(s) return loadstring(s) ~= nil end")
    assert ok(conn.sent[0])


@pytest.mark.parametrize("name", ["../secret", "a/b", "a\\b", "", ".."])
def test_load_game_save_rejects_path_like_names(name):
    conn = _RecordingConn([])
    result = asyncio.run(game_lifecycle.load_game_save(conn, name))
    assert result.startswith("Error:") and "save name" in result
    assert conn.sent == []


def test_save_game_escapes_name():
    conn = _RecordingConn([['OK|a"b']])
    asyncio.run(game_lifecycle.save_game(conn, 'a"b'))
    assert 'gf.Name = "a\\"b";' in conn.sent[0]


async def _no_sleep(_seconds):
    return None


class _LoadingConn(_RecordingConn):
    """InGame state vanishes after the first poll, as Network.LoadGame does."""

    async def execute_write(self, lua):
        self.sent.append(lua)
        if len(self.sent) == 1:
            return ["QUERY_SENT"]
        if len(self.sent) == 2:
            return ["PENDING"]
        if self.raise_on_poll:
            raise ConnectionError("state gone")
        return []


@pytest.mark.parametrize("raise_on_poll", [False, True])
def test_load_in_progress_is_not_mistaken_for_failure(monkeypatch, raise_on_poll):
    from civ_mcp import game_launcher

    async def _must_not_restart(_name):
        raise AssertionError("restart_and_load called while the save was loading")

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(game_launcher, "restart_and_load", _must_not_restart)
    conn = _LoadingConn([])
    conn.raise_on_poll = raise_on_poll

    result = asyncio.run(game_lifecycle.load_game_save(conn, "0_MCP_0158"))

    assert result.startswith("Loading save: 0_MCP_0158.")


def test_restart_and_load_keeps_game_alive_without_gui_deps(monkeypatch):
    from civ_mcp import game_launcher

    killed = []

    def _no_deps():
        raise RuntimeError("Game launcher requires pyobjc GUI dependencies")

    async def _kill():
        killed.append(True)
        return "killed"

    monkeypatch.setattr(game_launcher, "_require_gui_deps", _no_deps)
    monkeypatch.setattr(game_launcher, "kill_game", _kill)

    result = asyncio.run(game_launcher.restart_and_load("0_MCP_0158"))

    assert result.startswith("ABORTED")
    assert "load_game_save('0_MCP_0158')" in result
    assert killed == []


# --- heartbeat --------------------------------------------------------------


def test_heartbeat_write_is_atomic_and_leaves_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "heartbeat.json"
    monkeypatch.setattr(heartbeat, "HEARTBEAT_PATH", target)
    heartbeat.write("playing", turn=12)
    assert json.loads(target.read_text())["turn"] == 12
    assert list(tmp_path.glob("*.tmp")) == []


def test_heartbeat_does_not_follow_planted_temp_symlink(tmp_path, monkeypatch):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (tmp_path / "heartbeat.tmp").symlink_to(victim)
    monkeypatch.setattr(heartbeat, "HEARTBEAT_PATH", tmp_path / "heartbeat.json")
    heartbeat.write("playing", turn=1)
    assert victim.read_text() == "keep me"


# --- attack reporting on cities ---------------------------------------------


def _attack_gs(attack_line, followup):
    gs = GameState.__new__(GameState)
    gs._local_player_id = 0
    # estimate query, attack, followup
    gs.conn = _RecordingConn(
        [["ERR:NO_ENEMY|none"], [attack_line, "---END---"], followup]
    )

    async def _no_popup():
        return ""

    gs.dismiss_popup = _no_popup
    return gs


def test_ranged_hit_on_empty_city_is_damage_not_kill(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    gs = _attack_gs(
        "OK:RANGE_ATTACK|target:DISTRICT_CITY_CENTER of Rio at (7,5)|pre_hp:160/200|your HP:100",
        ["CITY_DEF|wall:0/0|garrison:130/200|owner:2", "EMPTY"],
    )
    result = asyncio.run(gs.attack_unit(1, 7, 5))
    assert "damage dealt:30" in result
    assert "killed" not in result and "eliminated" not in result


def test_city_captured_is_reported_as_capture(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    gs = _attack_gs(
        "OK:MELEE_ATTACK|target:DISTRICT_CITY_CENTER of Rio at (7,5)|enemy HP:10 -> 10/200|your HP:80 -> 80 CS:36",
        [
            "UNIT|UNIT_SWORDSMAN|70/100|owner:0",
            "CITY_DEF|wall:0/0|garrison:100/200|owner:0",
        ],
    )
    result = asyncio.run(gs.attack_unit(1, 7, 5))
    assert "city captured" in result
