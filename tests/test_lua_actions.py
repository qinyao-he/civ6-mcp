"""Execute generated unit-action Lua against a mocked Civ VI API.

Civ VI scripts run on Lua 5.1; lupa's bundled lua51 runtime lets these tests
exercise the real generated chunks (control flow, rule checks, side effects)
offline. Each case reproduces a bug seen in live play.
"""

import pytest

lua51 = pytest.importorskip("lupa.lua51")

from civ_mcp import lua as lq

PRELUDE = r"""
printed = {}
function print(...)
  local t = {}
  for i = 1, select('#', ...) do t[#t+1] = tostring(select(i, ...)) end
  printed[#printed+1] = table.concat(t, "\t")
end
requests = {}
finished = false
Locale = { Lookup = function(s) return s end }
Game = { GetLocalPlayer = function() return 0 end }
UnitOperationTypes = { MOVE_TO="MOVE_TO", PARAM_X="X", PARAM_Y="Y", PARAM_MODIFIERS="MOD",
  RANGE_ATTACK="RANGE_ATTACK", AIR_ATTACK="AIR_ATTACK", FORTIFY="FORTIFY", ALERT="ALERT" }
UnitOperationMoveModifiers = { ATTACK = 1, MOVE_IGNORE_UNEXPLORED_DESTINATION = 4 }
revealed = setmetatable({}, { __index = function() return true end })
PlayersVisibility = setmetatable({}, { __index = function() return { IsRevealed = function(_, x, y) return revealed[x .. "," .. y] end } end })
DefenseTypes = { DISTRICT_GARRISON = 0, DISTRICT_OUTER = 1 }
canStart = {}
UnitManager = {
  CanStartOperation = function(u, op) return canStart[op] ~= false end,
  RequestOperation = function(u, op, params) requests[#requests+1] = {op=op, params=params} end,
  FinishMoves = function(u) u.moves = 0; finished = true end,
}
units = {}
function addUnit(t)
  t.moves = t.moves or 2; t.damage = t.damage or 0
  function t:GetOwner() return self.owner end
  function t:GetType() return self.utype end
  function t:GetX() return self.x end
  function t:GetY() return self.y end
  function t:GetMovesRemaining() return self.moves end
  function t:GetMaxDamage() return 100 end
  function t:GetDamage() return self.damage end
  function t:SetDamage(d) self.damage = d end
  function t:GetFortifyTurns() return 0 end
  function t:HasMovedIntoZOC() return false end
  units[#units+1] = t
  return t
end
UnitManager.GetUnit = function(owner, idx)
  for _, u in ipairs(units) do if u.owner == owner and u.idx == idx then return u end end
end
Map = {
  GetUnitsAt = function(x, y)
    return { Units = function()
      local list = {}
      for _, u in ipairs(units) do if u.x == x and u.y == y then list[#list+1] = u end end
      local i = 0
      return function() i = i + 1; return list[i] end
    end }
  end,
  GetPlotDistance = function(x1, y1, x2, y2) return math.max(math.abs(x1-x2), math.abs(y1-y2)) end,
}
atWar = {}
Players = setmetatable({}, { __index = function(_, pid)
  return {
    GetDiplomacy = function() return { IsAtWarWith = function(_, o) return atWar[o] == true end } end,
    GetUnits = function() return { FindID = function(_, idx) return UnitManager.GetUnit(pid, idx) end } end,
  }
end })
PlayerConfigurations = setmetatable({}, { __index = function()
  return { GetCivilizationDescription = function() return "CIV" end }
end })
districts = {}
CityManager = { GetDistrictAt = function(x, y) return districts[x .. "," .. y] end }
function addCity(x, y, owner, maxhp, dmg)
  local d = { owner = owner, dmg = dmg or 0 }
  function d:GetOwner() return self.owner end
  function d:GetMaxDamage(dt) if dt == DefenseTypes.DISTRICT_GARRISON then return maxhp end; return 0 end
  function d:GetDamage(dt) if dt == DefenseTypes.DISTRICT_GARRISON then return self.dmg end; error("needs DefenseTypes") end
  function d:GetType() return "DISTRICT_CITY_CENTER" end
  function d:GetCity() return { GetName = function() return "Rio" end } end
  districts[x .. "," .. y] = d
end
GameInfo = {
  Units = {
    UNIT_ARCHER = {UnitType="UNIT_ARCHER", FormationClass="FORMATION_CLASS_LAND_COMBAT", Combat=15, Range=2, Stackable=false, PromotionClass="PROMOTION_CLASS_RANGED"},
    UNIT_WARRIOR = {UnitType="UNIT_WARRIOR", FormationClass="FORMATION_CLASS_LAND_COMBAT", Combat=20, Stackable=false},
    UNIT_BATTERING_RAM = {UnitType="UNIT_BATTERING_RAM", FormationClass="FORMATION_CLASS_SUPPORT", Combat=0, Stackable=false},
    UNIT_BUILDER = {UnitType="UNIT_BUILDER", FormationClass="FORMATION_CLASS_CIVILIAN", Combat=0, Stackable=false},
    UNIT_FIGHTER = {UnitType="UNIT_FIGHTER", FormationClass="FORMATION_CLASS_AIR", Combat=100, Stackable=true},
  },
  UnitOperations = { UNITOPERATION_SLEEP = { Hash = "SLEEP" } },
  GlobalParameters = { EXPERIENCE_PROMOTE_HEALED = { Value = "50" } },
  Districts = { DISTRICT_CITY_CENTER = { DistrictType = "DISTRICT_CITY_CENTER" } },
}
"""

ARCHER = 'addUnit{owner=0, idx=1, utype="UNIT_ARCHER", x=5, y=5}\n'


def _run(code: str, setup: str = ""):
    rt = lua51.LuaRuntime(unpack_returned_tuples=True)
    rt.execute(PRELUDE)
    rt.execute(setup)
    rt.eval(
        "function(src) local f, err = loadstring(src); if not f then error(err) end; f() end"
    )(code)
    printed = rt.globals().printed
    return [printed[i] for i in range(1, len(printed) + 1)], rt


def _has(lines, prefix):
    return any(line.startswith(prefix) for line in lines)


# --- lua_str ----------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "0_MCP_0079",
        'a"b',
        "back\\slash",
        "new\nline",
        "x\x00y",
        "朝鲜 存档",
        'end"; os.exit() --',
    ],
)
def test_lua_str_round_trips(value):
    got = lua51.LuaRuntime().eval(lq.lua_str(value))
    assert (got.decode() if isinstance(got, bytes) else got) == value


# --- move: stacking + hostility ---------------------------------------------


@pytest.mark.parametrize(
    ("occupant", "conflict"),
    [
        ("UNIT_BATTERING_RAM", False),  # support + combat may share a tile
        ("UNIT_BUILDER", False),
        ("UNIT_WARRIOR", True),
    ],
)
def test_move_stacking_by_formation_class(occupant, conflict):
    lines, _ = _run(
        lq.build_move_unit(1, 6, 6),
        ARCHER + f'addUnit{{owner=0, idx=2, utype="{occupant}", x=6, y=6}}',
    )
    assert _has(lines, "ERR:STACKING_CONFLICT") is conflict


def test_move_allows_stackable_aircraft():
    lines, _ = _run(
        lq.build_move_unit(1, 6, 6),
        'addUnit{owner=0, idx=1, utype="UNIT_FIGHTER", x=5, y=5}\n'
        'addUnit{owner=0, idx=2, utype="UNIT_FIGHTER", x=6, y=6}',
    )
    assert _has(lines, "OK:MOVING_TO")


def test_move_onto_unit_at_peace_is_not_a_capture():
    lines, rt = _run(
        lq.build_move_unit(1, 6, 6),
        ARCHER + 'addUnit{owner=2, idx=9, utype="UNIT_BUILDER", x=6, y=6}',
    )
    assert _has(lines, "OK:MOVING_TO")
    assert rt.eval("requests[1].params.MOD") is None


def test_move_onto_enemy_civilian_is_a_capture():
    lines, rt = _run(
        lq.build_move_unit(1, 6, 6),
        ARCHER
        + 'atWar[2] = true\naddUnit{owner=2, idx=9, utype="UNIT_BUILDER", x=6, y=6}',
    )
    assert _has(lines, "OK:CAPTURE_MOVE")
    assert rt.eval("requests[1].params.MOD") == 1


def test_move_to_unexplored_tile_lets_pathfinder_accept_fog():
    lines, rt = _run(lq.build_move_unit(1, 9, 9), ARCHER + 'revealed["9,9"] = false')
    assert _has(lines, "OK:MOVING_TO")
    assert rt.eval("requests[1].params.MOD") == 4


# --- promote ----------------------------------------------------------------

PROMO_SETUP = r"""
local promo = { UnitPromotionType="PROMOTION_VOLLEY", Index=7, Name="Volley", PromotionClass="PROMOTION_CLASS_RANGED" }
GameInfo.UnitPromotions = setmetatable({ PROMOTION_VOLLEY = promo }, { __call = function()
  local done = false
  return function() if done then return nil end; done = true; return promo end
end })
promoted = addUnit{owner=0, idx=1, utype="UNIT_ARCHER", x=5, y=5, damage=DAMAGE}
local has, stored = {}, 1
local exp = {
  GetExperiencePoints = function() return 15 end,
  GetExperienceForNextLevel = function() return 15 end,
  CanPromote = function() return true end,
  HasPromotion = function(_, i) return has[i] == true end,
  SetPromotion = function(_, i) has[i] = true end,
  GetStoredPromotions = function() return stored end,
  ChangeStoredPromotions = function(_, n) stored = stored + n end,
}
function promoted:GetExperience() return exp end
"""


@pytest.mark.parametrize(("damage", "hp_after"), [(60, 90), (20, 100)])
def test_promotion_heals_50_and_ends_turn(damage, hp_after):
    lines, rt = _run(
        lq.build_promote_unit(1, "PROMOTION_VOLLEY"),
        PROMO_SETUP.replace("DAMAGE", str(damage)),
    )
    assert _has(lines, "OK:PROMOTED")
    assert 100 - rt.eval("promoted.damage") == hp_after
    assert rt.eval("promoted.moves") == 0


# --- attack: cities are the combatant on their tile -------------------------


def test_ranged_attack_on_undefended_city():
    lines, _ = _run(
        lq.build_attack_unit(1, 7, 5),
        ARCHER + "atWar[2] = true\naddCity(7, 5, 2, 200, 40)",
    )
    assert _has(lines, "OK:RANGE_ATTACK|target:DISTRICT_CITY_CENTER of Rio")
    assert "pre_hp:160/200" in lines[0]


def test_garrisoned_city_reports_city_hp_not_unit_hp():
    lines, _ = _run(
        lq.build_attack_unit(1, 7, 5),
        ARCHER
        + "atWar[2] = true\naddCity(7, 5, 2, 200, 40)\n"
        + 'addUnit{owner=2, idx=9, utype="UNIT_WARRIOR", x=7, y=5, damage=50}',
    )
    assert "target:DISTRICT_CITY_CENTER" in lines[0] and "pre_hp:160/200" in lines[0]


def test_city_of_civ_at_peace_is_not_attackable():
    lines, _ = _run(lq.build_attack_unit(1, 7, 5), ARCHER + "addCity(7, 5, 2, 200, 0)")
    assert _has(lines, "ERR:NOT_AT_WAR")


def test_melee_on_city_reads_district_hp():
    lines, _ = _run(
        lq.build_attack_unit(5, 7, 5),
        'addUnit{owner=0, idx=5, utype="UNIT_WARRIOR", x=6, y=5}\n'
        "canStart.RANGE_ATTACK = false\ncanStart.AIR_ATTACK = false\n"
        "atWar[2] = true\naddCity(7, 5, 2, 200, 120)",
    )
    assert _has(lines, "OK:MELEE_ATTACK") and "enemy HP:80 -> 80/200" in lines[0]


def test_attack_on_empty_tile_is_no_enemy():
    lines, _ = _run(lq.build_attack_unit(1, 7, 5), ARCHER)
    assert _has(lines, "ERR:NO_ENEMY")


# --- fortify ----------------------------------------------------------------


def test_fortify_falls_back_to_alert():
    lines, _ = _run(
        lq.build_fortify_unit(1),
        ARCHER + "canStart.FORTIFY = false\ncanStart.SLEEP = false",
    )
    assert _has(lines, "OK:ALERT")


def test_fortify_without_moves_says_to_skip():
    lines, _ = _run(
        lq.build_fortify_unit(1),
        'addUnit{owner=0, idx=1, utype="UNIT_ARCHER", x=5, y=5, moves=0}\n'
        "canStart.FORTIFY = false\ncanStart.SLEEP = false\ncanStart.ALERT = false",
    )
    assert _has(lines, "ERR:CANNOT_FORTIFY|Unit has no moves left")


def test_city_target_marker_survives_failed_name_lookup():
    lines, _ = _run(
        lq.build_attack_unit(1, 7, 5),
        ARCHER + "GameInfo.Districts = nil\natWar[2] = true\naddCity(7, 5, 2, 200, 40)",
    )
    assert _has(lines, "OK:RANGE_ATTACK|target:DISTRICT at (7,5)|pre_hp:160/200")


# --- every generated chunk must at least compile ----------------------------

_DUMMY = {"int": 1, "str": "X", "float": 1.0, "bool": True}


def _simple_builders():
    import inspect

    for name in sorted(n for n in dir(lq) if n.startswith("build_")):
        params = [
            p
            for p in inspect.signature(getattr(lq, name)).parameters.values()
            if p.default is inspect.Parameter.empty
        ]
        types = [str(p.annotation).split("|")[0].strip() for p in params]
        if all(t in _DUMMY for t in types):
            yield name, {p.name: _DUMMY[t] for p, t in zip(params, types)}


@pytest.mark.parametrize(("name", "kwargs"), list(_simple_builders()))
def test_generated_lua_compiles(name, kwargs):
    code = getattr(lq, name)(**kwargs)
    err = lua51.LuaRuntime().eval(
        "function(s) local f, err = loadstring(s); return f and 'ok' or err end"
    )(code)
    assert err == "ok", f"{name}: {err}"


# --- second live-play batch (T168-T179) --------------------------------------

SPY_ENV = r"""
UnitOperationResults = { FAILURE_REASONS = "FR", PLOTS = "PL" }
plots = {}
function plotAt(x, y, water, city)
  local p = { x = x, y = y, water = water, city = city }
  function p:GetX() return self.x end
  function p:GetY() return self.y end
  function p:IsWater() return self.water end
  function p:IsCity() return self.city ~= nil end
  function p:GetIndex() return self.y * 100 + self.x end
  plots[x .. "," .. y] = p
  return p
end
Map.GetPlot = function(x, y) return plots[x .. "," .. y] end
CityManager.GetCityAt = function(x, y)
  local p = plots[x .. "," .. y]
  if p and p.city then
    return { GetX = function() return x end, GetY = function() return y end,
             GetName = function() return p.city end }
  end
end
Cities = { GetPlotPurchaseCity = function() return nil end }
checks = {}
UnitManager.CanStartOperation = function(u, op, plot, a4, a5)
  checks[#checks+1] = { op = op, plot = plot, a4 = a4, a5 = a5 }
  if spyRefuses then return false, { FR = { "LOC_SPY_TOO_FAR" } } end
  return true, {}
end
GameInfo.Units.UNIT_SPY = { UnitType = "UNIT_SPY", FormationClass = "FORMATION_CLASS_CIVILIAN" }
plotAt(40, 4, false, "Gyeongju")
"""
SPY = 'addUnit{owner=0, idx=7, utype="UNIT_SPY", x=41, y=13}\n'


def test_spy_travel_uses_city_plot_and_unit_param_keys():
    # Live T174: travel to our own capital was refused as an "allied city"
    # because the request used the trade-route keys PARAM_X0/Y0 and no plot.
    lines, rt = _run(lq.build_spy_travel(7, 40, 4), SPY_ENV + SPY)
    assert _has(lines, "OK:SPY_TRAVEL") and "Gyeongju" in lines[0]
    req = rt.globals().requests[1]
    assert req.params["X"] == 40 and req.params["Y"] == 4
    assert rt.globals().checks[1].plot.x == 40


def test_spy_travel_refusal_reports_engine_reasons():
    lines, rt = _run(
        lq.build_spy_travel(7, 40, 4),
        SPY_ENV + SPY + "spyRefuses = true\nunits[1].moves = 0",
    )
    msg = next(line for line in lines if line.startswith("ERR:CANNOT_TRAVEL"))
    assert "LOC_SPY_TOO_FAR" in msg and "no moves left" in msg
    assert "Allied" not in msg
    assert len(rt.globals().requests) == 0


def test_spy_mission_uses_unit_param_keys():
    lines, rt = _run(lq.build_spy_mission(7, "COUNTERSPY", 40, 4), SPY_ENV + SPY)
    assert _has(lines, "OK:SPY_MISSION")
    params = rt.globals().requests[1].params
    assert params["X"] == 40 and params["Y"] == 4


GP_ENV = r"""
GameInfo.Units.UNIT_GREAT_ENGINEER = { UnitType = "UNIT_GREAT_ENGINEER", FormationClass = "FORMATION_CLASS_CIVILIAN", Domain = "DOMAIN_LAND" }
GameInfo.Units.UNIT_GREAT_ADMIRAL = { UnitType = "UNIT_GREAT_ADMIRAL", FormationClass = "FORMATION_CLASS_CIVILIAN", Domain = "DOMAIN_SEA" }
local gpRows = { { UnitType = "UNIT_GREAT_ENGINEER" }, { UnitType = "UNIT_GREAT_ADMIRAL" } }
GameInfo.GreatPersonClasses = function()
  local i = 0
  return function() i = i + 1; return gpRows[i] end
end
"""


@pytest.mark.parametrize(
    ("mover", "occupant", "conflict"),
    [
        ("UNIT_GREAT_ADMIRAL", "UNIT_GREAT_ENGINEER", False),  # live: 3 GPs on (40,4)
        ("UNIT_BUILDER", "UNIT_GREAT_ENGINEER", False),
        ("UNIT_BUILDER", "UNIT_BUILDER", True),
    ],
)
def test_great_people_do_not_block_stacking(mover, occupant, conflict):
    lines, _ = _run(
        lq.build_move_unit(1, 40, 4),
        GP_ENV
        + f'addUnit{{owner=0, idx=1, utype="{mover}", x=41, y=4}}\n'
        + f'addUnit{{owner=0, idx=2, utype="{occupant}", x=40, y=4}}',
    )
    assert _has(lines, "ERR:STACKING_CONFLICT") is conflict


PATH_ENV = (
    SPY_ENV
    + GP_ENV
    + r"""
UnitManager.GetMoveToPath = function() return {} end
UnitManager.GetReachableMovement = function() return {} end
plotAt(31, 22, false, nil)   -- land
plotAt(37, 24, true, nil)    -- water
addUnit{owner=0, idx=9, utype="UNIT_GREAT_ADMIRAL", x=41, y=4}
"""
)


@pytest.mark.parametrize(
    ("target", "expect"),
    [((31, 22), "is land"), ((37, 24), "no water route")],
)
def test_naval_pathing_explains_unreachable(target, expect):
    lines, _ = _run(lq.build_pathing_estimate_query(9, *target), PATH_ENV)
    est = lq.parse_pathing_estimate(lines)
    from civ_mcp.narrate import narrate_pathing_estimate

    text = narrate_pathing_estimate(est)
    assert est.turns == -1 and expect in text and "naval unit" in text
    assert "fog" not in text


def test_naval_blocked_move_diagnosis_is_not_embark():
    lines, _ = _run(
        lq.build_unit_position_query(9, 31, 22),
        PATH_ENV
        + "Players = setmetatable({}, { __index = function(_, pid) return { GetUnits = function() return { FindID = function(_, idx) return UnitManager.GetUnit(pid, idx) end } end } end })",
    )
    assert lq.parse_blocked_diagnostic(lines).startswith("land tile")


NOTIF_ENV = r"""
local entries = {
  [1] = { t = "NOTIFICATION_CHOOSE_CIVIC", m = "Choose a civic" },
  [2] = { t = "NOTIFICATION_CHOOSE_TECH", m = "Choose a tech" },
  [3] = { t = "NOTIFICATION_CITY_GREW", m = "City grew" },
}
NotificationManager = {
  GetList = function() return { 1, 2, 3 } end,
  Find = function(_, id)
    local e = entries[id]
    return { IsDismissed = function() return false end, GetTypeName = function() return e.t end,
      GetMessage = function() return e.m end, GetAddedTurn = function() return 170 end,
      GetLocation = function() return -1, -1 end }
  end,
}
Players = setmetatable({}, { __index = function() return {
  GetTechs = function() return { GetResearchingTech = function() return researching end } end,
  GetCulture = function() return { GetProgressingCivic = function() return civic end } end,
} end })
"""


@pytest.mark.parametrize(
    ("researching", "civic", "shown"),
    [
        (64, 57, {"NOTIFICATION_CITY_GREW"}),  # live T170: civic set, still "choose"
        (
            -1,
            -1,
            {
                "NOTIFICATION_CHOOSE_CIVIC",
                "NOTIFICATION_CHOOSE_TECH",
                "NOTIFICATION_CITY_GREW",
            },
        ),
    ],
)
def test_satisfied_choose_notifications_are_hidden(researching, civic, shown):
    lines, _ = _run(
        lq.build_notifications_query(),
        NOTIF_ENV + f"researching = {researching}\ncivic = {civic}",
    )
    assert {n.type_name for n in lq.parse_notifications_response(lines)} == shown


# --- third live-play batch (Maya game, T47-T176) ------------------------------

TECH_ENV = r"""
local rows = {
  { TechnologyType = "TECH_ROCKETRY", Index = 60, Repeatable = false },
  { TechnologyType = "TECH_FUTURE_TECH", Index = 77, Repeatable = true },
}
GameInfo.Technologies = setmetatable({}, { __call = function()
  local i = 0; return function() i = i + 1; return rows[i] end end })
PlayerOperations = { PARAM_TECH_TYPE = "TECH", RESEARCH = "RESEARCH" }
EndTurnBlockingTypes = { ENDTURN_BLOCKING_RESEARCH = 1 }
ops = {}
UI = { RequestPlayerOperation = function(pid, op, params) ops[#ops+1] = params["TECH"] end }
NotificationManager = { GetList = function() return {} end }
Players = setmetatable({}, { __index = function() return {
  GetTechs = function() return { HasTech = function(_, idx) return true end } end,
} end })
"""


@pytest.mark.parametrize(
    ("tech", "ok"),
    [("TECH_FUTURE_TECH", True), ("TECH_ROCKETRY", False)],
)
def test_repeatable_tech_can_be_researched_again(tech, ok):
    # T176: set_research refused TECH_FUTURE_TECH as "already completed"
    lines, rt = _run(lq.build_set_research(tech), TECH_ENV)
    if ok:
        assert _has(lines, "OK:RESEARCHING|TECH_FUTURE_TECH")
        assert rt.globals().ops[1] == 77
    else:
        assert _has(lines, "ERR:ALREADY_COMPLETED")
        assert len(rt.globals().ops) == 0


ABILITY_ENV = r"""
UnitCommandTypes = { PARAM_X = "CX", PARAM_Y = "CY" }
UnitCommandResults = { FAILURE_REASONS = "FR", PLOTS = "PL" }
UnitOperationResults = { FAILURE_REASONS = "FR", PLOTS = "PL" }
OperationResultsTypes = { NO_TARGETS = "NT" }
local cmdRows = {
  { CommandType = "UNITCOMMAND_COMPLETE_DISTRICT", Hash = 101, VisibleInUI = true, Description = "Labor" },
  { CommandType = "UNITCOMMAND_KILL_WEAKER_UNIT", Hash = 102, VisibleInUI = true, Description = "Slay" },
  { CommandType = "UNITCOMMAND_DELETE", Hash = 103, VisibleInUI = true, Description = "Delete" },
}
local opRows = {
  { OperationType = "UNITOPERATION_REMOVE_HERESY", Hash = 201, VisibleInUI = true, Description = "Remove heresy" },
}
local function gi(rows, key)
  local t = {}
  for _, r in ipairs(rows) do t[r[key]] = r end
  return setmetatable(t, { __call = function() local i = 0; return function() i = i + 1; return rows[i] end end })
end
GameInfo.UnitCommands = gi(cmdRows, "CommandType")
GameInfo.UnitOperations = gi(opRows, "OperationType")
GameInfo.Units.UNIT_HERO_HERCULES = { UnitType = "UNIT_HERO_HERCULES" }
Map.GetPlotByIndex = function(i) return { GetX = function() return i % 100 end, GetY = function() return math.floor(i / 100) end } end
allowed = { [101] = true, [201] = true }   -- KILL_WEAKER_UNIT only with a target
cmdCalls, opCalls = {}, {}
UnitManager.CanStartCommand = function(u, h, a3, a4)
  if type(a3) == "table" then return a3["CX"] == 7, {} end
  if a3 == true then return true end          -- loose (visible) check
  if allowed[h] then return true, {} end
  return false, { FR = { "LOC_NEEDS_TARGET" } }
end
UnitManager.GetCommandTargets = function(u, h) return { PL = { 307, 408 } } end
UnitManager.RequestCommand = function(u, h, params) cmdCalls[#cmdCalls+1] = { h = h, params = params } end
UnitManager.CanStartOperation = function(u, h, plot, a4, a5)
  if a4 == true then return true end
  return allowed[h] == true, {}
end
UnitManager.RequestOperation = function(u, h, params) opCalls[#opCalls+1] = h end
"""
HERO = 'addUnit{owner=0, idx=9, utype="UNIT_HERO_HERCULES", x=46, y=25}\n'


def test_hercules_labor_runs_complete_district():
    # T47/T170-173: no tool for Hercules' labor; it took hand-written Lua
    lines, rt = _run(lq.build_unit_ability(9, "complete_district"), ABILITY_ENV + HERO)
    assert _has(lines, "OK:ABILITY_REQUESTED|UNITCOMMAND_COMPLETE_DISTRICT")
    ok = next(line for line in lines if line.startswith("OK:"))
    assert "do not change that city's production" in ok
    assert rt.globals().cmdCalls[1].h == 101


def test_operation_ability_without_target():
    # T97/T99: Launch Inquisition / Remove Heresy needed raw Lua
    lines, rt = _run(lq.build_unit_ability(9, "REMOVE_HERESY"), ABILITY_ENV + HERO)
    assert _has(lines, "OK:ABILITY_REQUESTED|UNITOPERATION_REMOVE_HERESY")
    assert rt.globals().opCalls[1] == 201


def test_targeted_ability_refusal_lists_targets_then_works_with_target():
    lines, rt = _run(lq.build_unit_ability(9, "KILL_WEAKER_UNIT"), ABILITY_ENV + HERO)
    err = next(line for line in lines if line.startswith("ERR:CANNOT_USE"))
    assert "LOC_NEEDS_TARGET" in err and "(7,3) (8,4)" in err
    assert len(rt.globals().cmdCalls) == 0
    lines, rt = _run(
        lq.build_unit_ability(9, "KILL_WEAKER_UNIT", 7, 3), ABILITY_ENV + HERO
    )
    assert _has(lines, "OK:ABILITY_REQUESTED|UNITCOMMAND_KILL_WEAKER_UNIT on (7,3)")
    assert rt.globals().cmdCalls[1].params["CX"] == 7


def test_unknown_ability_is_rejected():
    lines, _ = _run(lq.build_unit_ability(9, "FLY"), ABILITY_ENV + HERO)
    assert _has(lines, "ERR:UNKNOWN_ABILITY|FLY")


def test_ability_listing_skips_basic_actions():
    lines, _ = _run(lq.build_list_unit_abilities(9), ABILITY_ENV + HERO)
    out = lq.parse_unit_abilities(lines)
    assert "COMPLETE_DISTRICT (command) — Labor [ready]" in out
    assert "KILL_WEAKER_UNIT (command) — Slay [not now]: LOC_NEEDS_TARGET" in out
    assert "REMOVE_HERESY (operation)" in out
    assert "DELETE" not in out
    assert out.startswith("UNIT_HERO_HERCULES at 46,25")


PROD_ENV = r"""
CityOperationTypes = { BUILD = "BUILD", PARAM_BUILDING_TYPE = "BT", PARAM_DISTRICT_TYPE = "DT",
  PARAM_X = "X", PARAM_Y = "Y", PARAM_INSERT_MODE = "MODE", VALUE_EXCLUSIVE = "EXCL" }
CityCommandResults = { FAILURE_REASONS = "FR" }
GameInfo.Buildings = { BUILDING_PYRAMIDS = { Hash = 55, Index = 5, IsWonder = true } }
GameInfo.Districts.DISTRICT_SPACEPORT = { Hash = 66, Index = 6, DistrictType = "DISTRICT_SPACEPORT" }
buildOps = {}
local bq = {
  CanProduce = function(_, h) return true, {} end,
  HasBeenPlaced = function(_, h) return placed end,
  GetTurnsLeft = function() return 4 end,
}
CityManager.GetCity = function() return {
  GetBuildQueue = function() return bq end,
  GetDistricts = function() return { Members = function() return function() return nil end end } end,
} end
CityManager.CanStartOperation = function(c, op, params)
  -- live T82/T129: a placed wonder is refused when its own tile is sent again
  if placed and params["X"] then return false, {} end
  return true, {}
end
CityManager.RequestOperation = function(c, op, params) buildOps[#buildOps+1] = params end
"""


@pytest.mark.parametrize(
    ("itype", "item", "xy"),
    [
        ("BUILDING", "BUILDING_PYRAMIDS", (None, None)),
        ("BUILDING", "BUILDING_PYRAMIDS", (48, 25)),
        ("DISTRICT", "DISTRICT_SPACEPORT", (None, None)),
    ],
)
def test_placed_wonder_or_district_resumes_without_coords(itype, item, xy):
    # T47/T82/T129: resuming a half-built wonder failed (SILENT_FAILURE);
    # T173: same for a half-built spaceport
    lines, rt = _run(
        lq.build_produce_item(1, itype, item, *xy), PROD_ENV + "placed = true"
    )
    assert _has(lines, f"OK:PRODUCING|{item}|4 turns (resumed at its placed tile)")
    params = rt.globals().buildOps[1]
    assert params["X"] is None and params["MODE"] == "EXCL"


@pytest.mark.parametrize(
    ("itype", "item"),
    [("BUILDING", "BUILDING_PYRAMIDS"), ("DISTRICT", "DISTRICT_SPACEPORT")],
)
def test_unplaced_wonder_or_district_still_needs_coords(itype, item):
    lines, rt = _run(lq.build_produce_item(1, itype, item), PROD_ENV + "placed = false")
    assert _has(lines, "ERR:MISSING_COORDS")
    assert len(rt.globals().buildOps) == 0
    lines, rt = _run(
        lq.build_produce_item(1, itype, item, 48, 25), PROD_ENV + "placed = false"
    )
    assert _has(lines, f"OK:PRODUCING|{item}|4 turns")
    assert rt.globals().buildOps[1]["X"] == 48


PILLAGE_ENV = r"""
local function members(list) return function() local i = 0; return function() i = i + 1; if list[i] then return i, list[i] end end end end
local function dist(t, pil) return { GetType = function() return t end, IsPillaged = function() return pil end } end
GameInfo.Districts = { DISTRICT_HARBOR = { DistrictType = "DISTRICT_HARBOR" }, DISTRICT_CAMPUS = { DistrictType = "DISTRICT_CAMPUS" } }
local bRows = { { BuildingType = "BUILDING_LIGHTHOUSE", Index = 1 }, { BuildingType = "BUILDING_LIBRARY", Index = 2 } }
GameInfo.Buildings = setmetatable({}, { __call = function() local i = 0; return function() i = i + 1; return bRows[i] end end })
GameInfo.Improvements = { [3] = { ImprovementType = "IMPROVEMENT_LUMBER_MILL" } }
local city = { GetID = function() return 65536 end, GetName = function() return "Palenque" end,
  GetX = function() return 10 end, GetY = function() return 10 end,
  GetDistricts = function() return { Members = members({ dist("DISTRICT_HARBOR", true), dist("DISTRICT_CAMPUS", false) }) } end,
  GetBuildings = function() return { HasBuilding = function(_, i) return true end, IsPillaged = function(_, i) return i == 1 end } end }
local clean = { GetID = function() return 2 end, GetName = function() return "Tikal" end,
  GetX = function() return 30 end, GetY = function() return 30 end,
  GetDistricts = function() return { Members = members({}) } end,
  GetBuildings = function() return { HasBuilding = function() return false end, IsPillaged = function() return false end } end }
Players = setmetatable({}, { __index = function() return { GetCities = function() return { Members = members({ city, clean }) } end } end })
Map.GetPlot = function(x, y)
  return { GetOwner = function() return 0 end,
    GetImprovementType = function() return (x == 11 and y == 9) and 3 or -1 end,
    IsImprovementPillaged = function() return true end }
end
Cities = { GetPlotPurchaseCity = function(plot) return city end }
"""


def test_pillage_scan_reports_flooded_harbor_lighthouse_and_tiles():
    # T80/T126/T145: flood/fire/sabotage damage sat unnoticed for turns
    lines, _ = _run(lq.build_pillage_scan_query(), PILLAGE_ENV)
    assert lq.parse_pillage_scan(lines) == [
        ("Palenque", ["DISTRICT_HARBOR"], ["BUILDING_LIGHTHOUSE"], ["LUMBER_MILL@11;9"])
    ]


POLICY_ENV = r"""
GameInfo.GovernmentSlots = { [0] = { GovernmentSlotType = "SLOT_ECONOMIC" } }
GameInfo.Policies = { POLICY_ECOMMERCE = { Index = 9, Hash = 909, GovernmentSlotType = "SLOT_ECONOMIC" } }
PlayerOperations = { UNLOCK_POLICIES = "UNLOCK" }
playerOps, changes = {}, {}
UI = { RequestPlayerOperation = function(pid, op) playerOps[#playerOps+1] = op end }
local culture = {
  GetNumPolicySlots = function() return 1 end,
  GetSlotType = function(_, s) return 0 end,
  GetSlotPolicy = function(_, s) return 3 end,           -- slot holds another card
  CanSlotPolicy = function() return true end,
  CivicCompletedThisTurn = function() return civicDone end,
  GetNumPolicySlotsOpen = function() return 0 end,
  PolicyChangeMade = function() return false end,
  GetCostToUnlockPolicies = function() return civicDone and 0 or 230 end,
  RequestPolicyChanges = function(_, clear, add) changes[#changes+1] = add end,
}
Players = setmetatable({}, { __index = function() return { GetCulture = function() return culture end } end })
"""


@pytest.mark.parametrize(
    ("civic_done", "pay", "ok", "unlocked"),
    [
        (True, False, True, False),  # free swap on civic completion: no payment
        (False, False, False, False),  # mid-civic: refuse and say the price
        (False, True, True, True),  # mid-civic, confirmed: pay then swap
    ],
)
def test_policy_swap_only_pays_gold_when_confirmed(civic_done, pay, ok, unlocked):
    # T119: every set_policies call sent UNLOCK_POLICIES, silently paying ~230g
    lines, rt = _run(
        lq.build_set_policies({0: "POLICY_ECOMMERCE"}, pay_gold=pay),
        POLICY_ENV + f"civicDone = {'true' if civic_done else 'false'}",
    )
    g = rt.globals()
    assert (len(g.playerOps) == 1) == unlocked
    if ok:
        assert _has(lines, "OK:POLICIES_SET")
        assert (
            "Paid 230 gold" in next(l for l in lines if l.startswith("OK:"))
        ) == unlocked
        assert g.changes[1][0] == 909
    else:
        assert _has(lines, "ERR:COSTS_GOLD|Changing policies now costs 230 gold")
        assert len(g.changes) == 0


SPREAD_ENV = r"""
UnitOperationResults = { FAILURE_REASONS = "FR" }
OperationResultsTypes = { NO_TARGETS = "NT" }
GameInfo.UnitOperations.UNITOPERATION_SPREAD_RELIGION = { Hash = 301 }
GameInfo.Units.UNIT_MISSIONARY = { UnitType = "UNIT_MISSIONARY" }
Map.GetPlot = function(x, y) return { x = x, y = y } end
Cities = { GetPlotPurchaseCity = function(plot)
  if plot.x == 20 then return { GetName = function() return "Chichen Itza" end } end
end }
spreadCalls = {}
UnitManager.CanStartOperation = function(u, h, plot, a4, a5)
  if a4 ~= false then return true end            -- a loose/param check would say yes
  if spreadOk then return true, {} end
  return false, { FR = { "LOC_ALREADY_MAJORITY" } }
end
UnitManager.RequestOperation = function(u, h, params) spreadCalls[#spreadCalls+1] = params == nil end
"""


def _missionary(x):
    return (
        f'm = addUnit{{owner=0, idx=4, utype="UNIT_MISSIONARY", x={x}, y=5}}\n'
        "function m:GetSpreadCharges() return 3 end\n"
        "function m:GetName() return 'Missionary' end\n"
    )


@pytest.mark.parametrize(
    ("x", "ok_flag", "expect"),
    [
        (21, True, "ERR:CANNOT_SPREAD|(21,5) belongs to no city"),  # live T84
        (
            20,
            False,
            "ERR:CANNOT_SPREAD|Cannot spread religion to Chichen Itza from (20,5): LOC_ALREADY_MAJORITY",
        ),
        (
            20,
            True,
            "OK:RELIGION_SPREAD|Missionary spreading religion into Chichen Itza",
        ),
    ],
)
def test_spread_religion_names_the_city_and_uses_the_real_check(x, ok_flag, expect):
    lines, rt = _run(
        lq.build_spread_religion(4),
        SPREAD_ENV + f"spreadOk = {'true' if ok_flag else 'false'}\n" + _missionary(x),
    )
    assert _has(lines, expect)
    calls = rt.globals().spreadCalls
    assert len(calls) == (1 if expect.startswith("OK:") else 0)


GOV_ENV = r"""
PlayerOperations = { APPOINT_GOVERNOR = "APPOINT", PARAM_GOVERNOR_TYPE = "GT" }
GameInfo.Governors = { GOVERNOR_THE_VOIDSINGER = { Index = 8, Hash = 808, Name = "Voidsinger", Title = "T" } }
appointed = {}
UI = { RequestPlayerOperation = function(pid, op, params) appointed[#appointed+1] = params["GT"] end }
Players = setmetatable({}, { __index = function() return { GetGovernors = function() return {
  CanAppoint = function() return true end,
  HasGovernor = function() return false end,
  CanEverAppointGovernor = function() return everOk end,
  GetGovernorPointsSpent = function() return 3 end,
} end } end })
"""


@pytest.mark.parametrize("ever_ok", [False, True])
def test_locked_secret_society_governor_is_refused_up_front(ever_ok):
    # T79: CanAppoint() was true and the tool said APPOINT_REQUESTED for a
    # society governor that could not be appointed
    lines, rt = _run(
        lq.build_appoint_governor("GOVERNOR_THE_VOIDSINGER"),
        GOV_ENV + f"everOk = {'true' if ever_ok else 'false'}",
    )
    if ever_ok:
        assert _has(lines, "OK:APPOINT_REQUESTED|Voidsinger")
        assert rt.globals().appointed[1] == 8
    else:
        assert _has(lines, "ERR:GOVERNOR_LOCKED|GOVERNOR_THE_VOIDSINGER")
        assert len(rt.globals().appointed) == 0
