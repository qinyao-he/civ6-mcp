"""Offline end_turn flow tests against a fake engine.

Each case reproduces a live-play failure: hard blockers bypassed into a
~10 min poll, stale in-flight markers producing phantom advances or double
end-turns, the turn high-water mark leaking across games, and upgrades /
queue swaps misreported as kills / completions.
"""

import asyncio
import types

import pytest

import civ_mcp.autosave as autosave
import civ_mcp.end_turn as et
from civ_mcp import lua as lq
from civ_mcp.game_state import GameState

_TURN_Q = 'print(Game.GetCurrentGameTurn()); print("---END---")'


class FakeGame:
    def __init__(self, turn, blockers=(), can_end=True, refuse_when_blocked=True):
        self.turn = turn
        self.sent = 0
        self.blockers = list(blockers)
        self.can_end = can_end
        self.refuse_when_blocked = refuse_when_blocked
        self.on_endturn = None  # optional hook
        self.turn_polls = 0
        self.on_turn_poll = None
        self.active = True  # Players[me]:IsTurnActive()

    def handle(self, code, ctx):
        if "UI.RequestAction(ActionTypes.ACTION_ENDTURN)" in code:
            self.sent += 1
            if self.on_endturn:
                self.on_endturn(self)
            elif not (self.blockers and self.refuse_when_blocked):
                self.turn += 1
            return ["OK:TURN_ENDED"]
        if code == _TURN_Q:
            self.turn_polls += 1
            if self.on_turn_poll:
                self.on_turn_poll(self)
            return [str(self.turn)]
        if "IsTurnActive()" in code:
            return ["true" if self.active else "false"]
        if "GetFirstEndTurnBlocking" in code and "UI.CanEndTurn()" in code:
            return ["CANNOT_END" if self.blockers else "CAN_END"]
        if "local seen = {}" in code:  # build_end_turn_blocking_query
            return [f"BLOCKING|{b}|" for b in self.blockers] or ["NONE"]
        if "UI.CanEndTurn()" in code:
            return ["CAN_END" if self.can_end else "CANNOT_END"]
        if "UNITS_NEED_ORDERS" in code:
            return ["UNITS_NEED_ORDERS"]
        return []


class FakeConn:
    def __init__(self, game):
        self.game = game

    async def execute_read(self, code):
        return self.game.handle(code, "gc")

    async def execute_write(self, code):
        return self.game.handle(code, "ig")


def _snap(turn, units=None, cities=None):
    return lq.TurnSnapshot(
        turn=turn,
        units=units or {},
        cities=cities or {},
        current_research="R",
        current_civic="C",
    )


def make_gs(game, monkeypatch, sessions=None):
    gs = GameState(FakeConn(game))

    async def none(*a, **k):
        return None

    async def empty(*a, **k):
        return []

    async def snap(*a, **k):
        return _snap(game.turn)

    async def wc():
        return types.SimpleNamespace(
            turns_until_next=5, is_in_session=False, resolutions=[], favor=0
        )

    async def popup():
        return "No popups to dismiss."

    gs.check_game_over = none
    gs.get_diplomacy_sessions = sessions or empty
    gs.get_pending_deals = empty
    gs.dismiss_popup = popup
    gs.get_world_congress = wc
    gs._take_snapshot = snap

    async def no_events(*a, **k):
        return []

    async def no_warnings(*a, **k):
        return [], None

    monkeypatch.setattr(et, "_check_victory_proximity", no_events)
    monkeypatch.setattr(et, "_check_empire_warnings", no_warnings)
    monkeypatch.setattr(autosave, "saves_work_on_this_platform", lambda: False)
    return gs


@pytest.fixture
def slept(monkeypatch):
    """Make asyncio.sleep instant; record requested seconds."""
    total = []
    real_sleep = asyncio.sleep

    async def fake_sleep(d, *a, **k):
        total.append(d)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return total


# ---------------------------------------------------------------- item 1
def test_marker_one_turn_later_reports_with_note_then_clears(monkeypatch, slept):
    """Korea T10->11 / T60->61 / T68->69: marker from=10, game already on 11.
    Never silently swallow T11: report the completed advance explicitly, drop
    the marker, and let the next call really end T11."""
    game = FakeGame(turn=11)
    gs = make_gs(game, monkeypatch)
    gs._pending_end_turn, gs._pending_end_turn_from = True, 10
    gs._last_snapshot = _snap(10)
    first = asyncio.run(et.execute_end_turn(gs))
    assert first.startswith("Turn 10 -> 11") and "Turn 11 has NOT been ended" in first
    assert game.sent == 0 and gs._pending_end_turn is False
    second = asyncio.run(et.execute_end_turn(gs))
    assert second.startswith("Turn 11 -> 12") and game.sent == 1


def test_marker_two_turns_stale_is_dropped(monkeypatch, slept):
    game = FakeGame(turn=12)  # manual run_lua advanced 10 -> 12
    gs = make_gs(game, monkeypatch)
    gs._pending_end_turn, gs._pending_end_turn_from = True, 10
    result = asyncio.run(et.execute_end_turn(gs))
    assert result.startswith("Turn 12 -> 13") and game.sent == 1


def test_marker_same_turn_refused_or_reloaded_is_dropped(monkeypatch, slept):
    """Same turn and our turn is active again (request refused/consumed, or the
    save for that turn was reloaded): re-send instead of a 10-min poll + HANG."""
    game = FakeGame(turn=68)
    gs = make_gs(game, monkeypatch)
    gs._pending_end_turn, gs._pending_end_turn_from = True, 68
    result = asyncio.run(et.execute_end_turn(gs))
    assert result.startswith("Turn 68 -> 69") and game.sent == 1


def test_marker_same_turn_in_flight_polls_without_sending(monkeypatch, slept):
    game = FakeGame(turn=37)
    game.active = False  # AI processing / paused on diplomacy
    game.on_turn_poll = lambda g: (
        (setattr(g, "turn", 38), setattr(g, "active", True))
        if g.turn_polls > 5
        else None
    )
    gs = make_gs(game, monkeypatch)
    gs._pending_end_turn, gs._pending_end_turn_from = True, 37
    result = asyncio.run(et.execute_end_turn(gs))
    assert result.startswith("Turn 37 -> 38") and game.sent == 0


def test_no_second_request_when_turn_already_ended(monkeypatch, slept):
    """No marker, but our turn already ended (manual run_lua ACTION_ENDTURN):
    must not queue a second request (double advance)."""
    game = FakeGame(turn=58)
    game.active = False
    game.on_turn_poll = lambda g: (
        (setattr(g, "turn", 59), setattr(g, "active", True))
        if g.turn_polls > 5
        else None
    )
    gs = make_gs(game, monkeypatch)
    result = asyncio.run(et.execute_end_turn(gs))
    assert result.startswith("Turn 58 -> 59") and game.sent == 0


def test_external_advance_during_blocker_check_not_double_sent(monkeypatch, slept):
    game = FakeGame(turn=58, blockers=["ENDTURN_BLOCKING_RESEARCH"])

    def poll(g):
        if g.turn_polls == 2:  # advanced while we were checking blockers
            g.turn, g.blockers = 59, []

    game.on_turn_poll = poll
    gs = make_gs(game, monkeypatch)
    result = asyncio.run(et.execute_end_turn(gs))
    print(result.splitlines()[0], game.sent)
    assert result.startswith("Turn 58 -> 59") and game.sent == 0


def test_refused_request_reported_fast(monkeypatch, slept):
    """Pre-check sees nothing, engine refuses ACTION_ENDTURN anyway (blocker
    appears on request). Report within ~10s, not after ~10 minutes."""
    game = FakeGame(turn=10)

    def on_end(g):
        g.blockers = ["ENDTURN_BLOCKING_UNITS"]  # refused; turn stays active

    game.on_endturn = on_end
    gs = make_gs(game, monkeypatch)
    result = asyncio.run(et.execute_end_turn(gs))
    print(result.splitlines()[0], "wait=%ss" % sum(slept))
    assert result.startswith("Cannot end turn (turn 10)") and "Units" in result
    assert sum(slept) <= 15 and gs._pending_end_turn is False


def test_war_only_diplomacy_advance_reports_real_turn(monkeypatch, slept):
    """Byzantium 'Turn 32 -> 32' / Aztec 'Turn 31 -> 31': _check_mid_turn_diplomacy
    returns advanced=True but the caller keeps its stale turn_after."""
    game = FakeGame(turn=32)
    game.on_endturn = lambda g: None  # AI is slow; turn does not move yet
    war = lq.DiplomacySession(
        session_id=1,
        other_player_id=1,
        other_civ_name="Sumer",
        other_leader_name="Gilgamesh",
        choices=[],
        dialogue_text="...",
        is_at_war=True,
    )
    state = {"dismissed": False}

    async def sessions():
        # session only opens during AI processing (after ACTION_ENDTURN)
        return [war] if game.sent and not state["dismissed"] else []

    gs = make_gs(game, monkeypatch, sessions=sessions)
    real_handle = game.handle

    def handle(code, ctx):
        if '"EXIT"' in code or "EXIT" in code and "DiplomacyManager" in code:
            state["dismissed"] = True
            game.turn += 1  # AI turn completes right after dismissal
            return ["OK:SESSION_CLOSED"]
        return real_handle(code, ctx)

    game.handle = handle
    result = asyncio.run(et.execute_end_turn(gs))
    print(result.splitlines()[0])
    assert result.startswith("Turn 32 -> 33")


# ---------------------------------------------------------------- item 2
def test_high_water_mark_reset_on_new_game(monkeypatch):
    game = FakeGame(turn=1)
    gs = make_gs(game, monkeypatch)
    ids = iter(
        [
            "GAMESEED|CIVILIZATION_MALI|-866437632",
            "GAMESEED|CIVILIZATION_BYZANTIUM|758922112",
        ]
    )

    async def ew(code):
        return [next(ids), "---END---"]

    gs.conn.execute_write = ew
    asyncio.run(gs.get_game_identity())
    gs._high_water_turn = 33
    asyncio.run(gs.get_game_identity())
    assert gs._high_water_turn == 0


def test_regression_warning_is_one_shot(monkeypatch, slept):
    game = FakeGame(turn=2)
    gs = make_gs(game, monkeypatch)
    gs._high_water_turn = 33
    first = asyncio.run(et.execute_end_turn(gs))
    second = asyncio.run(et.execute_end_turn(gs))
    print(first.splitlines()[0])
    print(second.splitlines()[0])
    assert not second.startswith("CRITICAL"), "regression warning repeats every turn"


# ---------------------------------------------------------------- item 3
def test_hard_blocker_reported_without_sending(monkeypatch, slept):
    """Korea T10: ENDTURN_BLOCKING_UNITS with an automated scout that still has
    moves. UI.CanEndTurn() is true despite the blocker (seen live: 'canEnd true
    / blocking ENDTURN_BLOCKING_UNITS'), so the hard-blocker report is bypassed."""
    game = FakeGame(turn=10, blockers=["ENDTURN_BLOCKING_UNITS"], can_end=True)
    gs = make_gs(game, monkeypatch)
    result = asyncio.run(et.execute_end_turn(gs))
    print(
        result.splitlines()[0],
        "| sent:",
        game.sent,
        "| simulated wait: %ds" % sum(slept),
    )
    assert game.sent == 0
    assert result.startswith("Cannot end turn")


# ---------------------------------------------------------------- item 4
def _u(uid, utype, x, y):
    return lq.UnitInfo(uid, uid % 65536, utype, utype, x, y, 2, 2, 100, 100)


def test_upgrade_is_not_reported_as_killed():
    before = _snap(60, units={655363: _u(655363, "UNIT_ARCHER", 36, 6)})
    after = _snap(61, units={1638412: _u(1638412, "UNIT_CROSSBOWMAN", 36, 6)})
    msgs = [e.message for e in GameState._diff_snapshots(before, after)]
    print(msgs)
    assert not any("killed" in m for m in msgs)


def test_obsolete_queue_swap_is_not_reported_as_finished():
    city = lambda b: lq.CitySnapshot(1, "Gwangju", 3, b)  # noqa: E731
    before = _snap(20, cities={1: city("UNIT_SLINGER")})
    after = _snap(21, cities={1: city("UNIT_ARCHER")})
    msgs = [e.message for e in GameState._diff_snapshots(before, after)]
    print(msgs)
    assert not any("finished building UNIT_SLINGER" in m for m in msgs)


def test_war_dismissal_without_advance_does_not_double_send(monkeypatch, slept):
    """'Turn did not advance — call end_turn again' after a war session: if the
    AI then finishes on its own, the next call must not end the new turn too."""
    game = FakeGame(turn=58)

    def on_end(g):
        g.active = False  # accepted; AI is slow

    game.on_endturn = on_end
    war = lq.DiplomacySession(
        1, 1, "Sumer", "Gilgamesh", [], dialogue_text="!", is_at_war=True
    )
    state = {"dismissed": False}

    async def sessions():
        return [war] if game.sent and not state["dismissed"] else []

    gs = make_gs(game, monkeypatch, sessions=sessions)
    real = game.handle

    def handle(code, ctx):
        if "EXIT" in code and "DiplomacyManager" in code:
            state["dismissed"] = True
            return ["OK:SESSION_CLOSED"]
        return real(code, ctx)

    game.handle = handle
    first = asyncio.run(et.execute_end_turn(gs))
    assert "Turn did not advance" in first
    game.turn, game.active = 59, True  # AI finishes after we returned
    second = asyncio.run(et.execute_end_turn(gs))
    print(first.splitlines()[0], "|", second.splitlines()[0], "| sent:", game.sent)
    assert second.startswith("Turn 58 -> 59") and game.sent == 1


def _city(building: str, have: set[str] | None):
    return lq.CitySnapshot(
        1,
        "Wak Kab'nal",
        7,
        building,
        buildings=None if have is None else frozenset(have),
    )


def test_wonder_lost_to_a_rival_is_not_reported_as_built():
    # Maya T52/T77: Russia completed Stonehenge / the Great Library first; the
    # wonder dropped out of our queue and end_turn said "finished building".
    before = _snap(52, cities={1: _city("BUILDING_STONEHENGE", {"MONUMENT"})})
    after = _snap(53, cities={1: _city("DISTRICT_HOLY_SITE", {"MONUMENT"})})
    msgs = [e.message for e in GameState._diff_snapshots(before, after)]
    print(msgs)
    assert not any("finished building BUILDING_STONEHENGE" in m for m in msgs)
    assert any(
        "did NOT complete BUILDING_STONEHENGE" in m and "another civ" in m for m in msgs
    )


def test_completed_wonder_is_still_reported_as_built():
    before = _snap(78, cities={1: _city("BUILDING_ETEMENANKI", {"MONUMENT"})})
    after = _snap(
        79, cities={1: _city("BUILDING_GREAT_BATH", {"MONUMENT", "ETEMENANKI"})}
    )
    msgs = [e.message for e in GameState._diff_snapshots(before, after)]
    assert any("finished building BUILDING_ETEMENANKI" in m for m in msgs)


def test_snapshot_without_building_data_keeps_old_behaviour():
    before = _snap(10, cities={1: _city("BUILDING_MONUMENT", None)})
    after = _snap(11, cities={1: _city("UNIT_SETTLER", None)})
    msgs = [e.message for e in GameState._diff_snapshots(before, after)]
    assert any("finished building BUILDING_MONUMENT" in m for m in msgs)
