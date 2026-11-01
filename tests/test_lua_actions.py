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
