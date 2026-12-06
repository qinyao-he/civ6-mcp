"""Replay live-play diplomacy bugs against a mocked ASYNC engine.

fixtures/mock_diplomacy_engine.lua queues every request made inside a chunk
and processes it between FireTuner round-trips (one engine "frame"), firing
Events.DiplomacyIncomingDeal / DiplomacyStatement like the real game and
copying INCOMING->OUTGOING while a deal session is open (DiplomacyDealView).
"""

import asyncio
import pathlib

import pytest

lua51 = pytest.importorskip("lupa.lua51")

from civ_mcp import game_state as gsmod  # noqa: E402
from civ_mcp.game_state import GameState  # noqa: E402

MOCK = (
    pathlib.Path(__file__).parent / "fixtures" / "mock_diplomacy_engine.lua"
).read_text()


class FakeConn:
    def __init__(self, sync_open: bool = False, reply_via: str = "statement"):
        self.rt = lua51.LuaRuntime(unpack_returned_tuples=True)
        self.out: list[str] = []
        self.rt.globals().print = lambda *a: self.out.append(
            "\t".join("nil" if x is None else str(x) for x in a)
        )
        self.rt.execute(MOCK)
        self.rt.globals().MOCK.sync_open = sync_open
        self.rt.globals().MOCK.reply_via = reply_via
        self._load = self.rt.eval(
            "function(s) local f, e = loadstring(s); return f, e end"
        )

    async def execute_write(self, lua: str, timeout: float = 5.0) -> list[str]:
        self.out = []
        f, err = self._load(lua)
        assert f is not None, err
        f()
        self.rt.globals().mock_advance()  # one engine frame per round-trip
        return [line for line in self.out if line != "---END---"]

    execute_read = execute_write

    @property
    def state(self):
        return self.rt.globals().MOCK.state

    def enacted(self) -> list[str]:
        e = self.rt.globals().MOCK.enacted
        return [e[i] for i in range(1, len(e) + 1)]

    def open_sessions(self) -> int:
        return self.rt.globals().mock_sessions()

    def view_locked(self) -> bool:
        return bool(self.rt.globals().mock_view_locked())


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def _ns(*_a, **_k):
        return None

    monkeypatch.setattr(gsmod.asyncio, "sleep", _ns)


SILK_FOR_GPT = (
    [{"type": "RESOURCE", "name": "RESOURCE_SILK", "amount": 1, "duration": 30}],
    [{"type": "GOLD", "amount": 3, "duration": 30}],
)


def _gold_for_ob(gold: int):
    return (
        [{"type": "GOLD", "amount": gold, "duration": 0}],
        [{"type": "AGREEMENT", "subtype": "OPEN_BORDERS"}],
    )


REPLY_PATHS = ["statement", "statement_bare", "event"]


@pytest.mark.parametrize("reply_via", REPLY_PATHS)
def test_test_then_send_commits_only_the_new_deal(reply_via):
    conn = FakeConn(reply_via=reply_via)
    gs = GameState(conn)
    out = asyncio.run(gs.test_trade(3, *SILK_FOR_GPT))
    assert "counter-offer" in out and "50 gold" in out  # fresh EQUALIZE reply
    assert conn.open_sessions() == 0  # test leaves nothing behind
    res = asyncio.run(gs.propose_trade(3, *_gold_for_ob(100)))
    assert res.startswith("ACCEPTED") and "100 gold" in res and "Silk" not in res
    assert conn.enacted() == ["1,0,100,0,-1,-1;3,3,0,0,-1,10"]
    assert conn.open_sessions() == 0


@pytest.mark.parametrize("reply_via", REPLY_PATHS)
def test_send_never_commits_a_rejected_deal(reply_via):
    conn = FakeConn(reply_via=reply_via)
    gs = GameState(conn)
    asyncio.run(gs.test_trade(3, *SILK_FOR_GPT))
    res = asyncio.run(gs.propose_trade(3, *_gold_for_ob(10)))
    assert res.startswith("REJECTED")
    assert conn.enacted() == []


def test_trades_release_the_diplomacy_view_lock():
    # T157/T158: hiding the view after a trade kept its engine lock, and the
    # next turn never started until the view was force-closed by hand.
    conn = FakeConn()
    gs = GameState(conn)
    asyncio.run(gs.test_trade(3, *SILK_FOR_GPT))
    assert not conn.view_locked()
    asyncio.run(gs.propose_trade(3, *_gold_for_ob(100)))
    assert not conn.view_locked()


def test_game_hooked_by_older_build_still_hears_deal_replies():
    # The recorder lives in the game's InGame state across MCP restarts; a game
    # hooked before the statement handler existed must still get it.
    conn = FakeConn()
    conn.rt.execute("__civmcp_diplo = {seq = 0, deal = {}, stmt = {}}")
    out = asyncio.run(GameState(conn).test_trade(3, *SILK_FOR_GPT))
    assert "counter-offer" in out and "timed out" not in out


@pytest.mark.parametrize("sync_open", [False, True])
def test_delegation_reports_real_outcome(sync_open):
    conn = FakeConn(sync_open)
    res = asyncio.run(
        GameState(conn).send_diplomatic_action(3, "DIPLOMATIC_DELEGATION")
    )
    assert res.startswith("ACCEPTED") and conn.state["del"] and conn.state.gold == 275
    assert conn.open_sessions() == 0


def test_refused_friendship_is_not_reported_as_accepted():
    conn = FakeConn(sync_open=True)
    res = asyncio.run(GameState(conn).send_diplomatic_action(3, "DECLARE_FRIENDSHIP"))
    assert res.startswith("REJECTED")


def test_surprise_war_is_confirmed():
    conn = FakeConn()
    res = asyncio.run(GameState(conn).send_diplomatic_action(3, "DECLARE_SURPRISE_WAR"))
    assert res.startswith("WAR_DECLARED") and conn.state.war


def test_stale_incoming_deal_not_shown_for_non_deal_session():
    conn = FakeConn()
    gs = GameState(conn)
    conn.rt.execute(
        """
        local d = DealManager.GetWorkingDeal(DealDirection.INCOMING)
        d:AddItemOfType(DealItemTypes.CITIES, 3):SetValueType(65536)
        d:AddItemOfType(DealItemTypes.AGREEMENTS, 3):SetSubType(DealAgreementTypes.MAKE_PEACE)
        """
    )
    asyncio.run(gs.get_diplomacy_sessions())  # installs the statement recorder
    conn.rt.execute(
        """
        DiplomacyManager.FindOpenSessionID = function(me, o) if o == 3 then return 900 end end
        DiplomacyManager.GetSessionInfo = function() return {FromPlayer = 3, ToPlayer = 0} end
        Events.DiplomacyStatement.Fire(3, 0, {SessionID = 900, StatementType = "DENOUNCE",
            StatementSubType = "NONE", FromPlayer = 3})
        """
    )
    sessions = asyncio.run(gs.get_diplomacy_sessions())
    assert [s.deal_summary for s in sessions] == [""]
    assert asyncio.run(gs.get_pending_deals()) == []
    # ...but a real AI peace offer is decoded, city name and peace item included
    conn.rt.execute(
        """
        Events.DiplomacyStatement.Fire(3, 0, {SessionID = 900, StatementType = "MAKE_DEAL",
            StatementSubType = "NONE", FromPlayer = 3})
        """
    )
    (deal,) = asyncio.run(gs.get_pending_deals())
    assert [i.name for i in deal.items_from_them] == [
        "City: LOC_CITY_CAIRO",
        "AGREEMENT_13",
    ]


# --- Maya game (T166): strategic resources in any quantity -------------------


def test_strategic_amount_is_sent_and_clipped_to_what_they_can_spare():
    conn = FakeConn()
    conn.rt.execute("MOCK.max_amount = { [7] = 5 }")  # they can spare 5 coal
    gs = GameState(conn)
    res = asyncio.run(
        gs.propose_trade(
            3,
            [{"type": "GOLD", "amount": 400, "duration": 0}],
            [
                {
                    "type": "RESOURCE",
                    "name": "RESOURCE_COAL",
                    "amount": 8,
                    "duration": 30,
                }
            ],
        )
    )
    assert res.startswith("Note: RESOURCE_COAL: asked for 8, only 5 available")
    assert "ACCEPTED" in res
    # coal item (type 2) from them (3) with amount 5, not the old hardcoded 1
    assert conn.enacted() == ["1,0,400,0,-1,-1;2,3,5,30,7,-1"]


def test_resource_quantity_syntax_parses():
    from civ_mcp.server import _parse_resource_amounts

    assert _parse_resource_amounts("RESOURCE_COAL:5, silk") == [
        ("RESOURCE_COAL", 5),
        ("RESOURCE_SILK", 1),
    ]
    with pytest.raises(ValueError):
        _parse_resource_amounts("RESOURCE_COAL:lots")
    with pytest.raises(ValueError):
        _parse_resource_amounts("RESOURCE_COAL:0")
