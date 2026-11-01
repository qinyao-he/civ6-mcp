"""Internal helpers — reduce boilerplate in Lua query/action builders."""

from __future__ import annotations

SENTINEL = "---END---"

# Item type → GameInfo table name (shared by produce + purchase builders)
_ITEM_TABLE_MAP: dict[str, str] = {
    "UNIT": "Units",
    "BUILDING": "Buildings",
    "DISTRICT": "Districts",
    "PROJECT": "Projects",
}

# Item type → CityOperationTypes param key (shared by produce + purchase builders)
_ITEM_PARAM_MAP: dict[str, str] = {
    "UNIT": "PARAM_UNIT_TYPE",
    "BUILDING": "PARAM_BUILDING_TYPE",
    "DISTRICT": "PARAM_DISTRICT_TYPE",
    "PROJECT": "PARAM_PROJECT_TYPE",
}


def lua_str(value: str) -> str:
    """Serialize a Python string as a quoted Lua string literal.

    Use for any free-form value (save names, user text) interpolated into
    generated Lua so quotes, backslashes and newlines stay data rather than
    changing the chunk's syntax. Non-ASCII text passes through as UTF-8.
    """
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ord(ch) < 32 or ord(ch) == 127:
            out.append(f"\\{ord(ch):03d}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _bail(msg: str) -> str:
    """Python-side helper that expands to the Lua bail pattern.

    Usage in f-strings: ``if cond then {_bail("ERR:REASON")} end``
    Generates: ``print("ERR:REASON"); print("---END---"); return``
    """
    return f'print("{msg}"); print("{SENTINEL}"); return'


def _bail_lua(lua_expr: str) -> str:
    """Like _bail but the argument is a raw Lua expression (for string concatenation).

    Usage in f-strings: ``if cond then {_bail_lua('"ERR:REASON|" .. luaVar')} end``
    Generates: ``print("ERR:REASON|" .. luaVar); print("---END---"); return``
    """
    return f'print({lua_expr}); print("{SENTINEL}"); return'


def _lua_close_diplo_session() -> str:
    """Lua snippet: close any open diplomacy session with ``target``, restore UI.

    Expects ``me`` and ``target`` to be defined in scope.
    """
    return (
        "for r = 1, 5 do "
        "sid = DiplomacyManager.FindOpenSessionID(me, target) "
        "if not sid or sid < 0 then break end "
        'DiplomacyManager.AddResponse(sid, me, "NEGATIVE") '
        "sid = DiplomacyManager.FindOpenSessionID(me, target) "
        "if not sid or sid < 0 then break end "
        "DiplomacyManager.CloseSession(sid) "
        "end "
        "LuaEvents.DiplomacyActionView_ShowIngameUI() "
        "pcall(function() Events.HideLeaderScreen() end)"
    )


def _lua_end_own_session() -> str:
    """Lua snippet: close a session WE opened (no NEGATIVE response), restore UI.

    Firaxis closes player-initiated sessions with a bare CloseSession
    (DiplomacyDealView.lua OnRefuseDeal "Else close the session",
    DiplomacyActionView.lua ExitConversationMode).  AddResponse("NEGATIVE") in a
    MAKE_DEAL session means "refuse the deal" (DiplomacyDealView.lua:622) and
    must never follow an ACCEPTED.  Expects ``me`` and ``target`` in scope.
    """
    return (
        "do local s = DiplomacyManager.FindOpenSessionID(me, target) "
        "if s and s >= 0 then DiplomacyManager.CloseSession(s) end end "
        "LuaEvents.DiplomacyActionView_ShowIngameUI() "
        "pcall(function() Events.HideLeaderScreen() end)"
    )


# Persistent recorder for the engine's ASYNC diplomacy replies.  The Firaxis UI
# never reads a deal/statement result in the same frame it sends a request: it
# learns the AI's answer from Events.DiplomacyIncomingDeal(eFrom, eTo, eAction)
# (DiplomacyDealView.lua:2805-2821) and Events.DiplomacyStatement(from, to,
# kVariants) (DiplomacyActionView.lua:2745-2760).  Same pattern as the WC voter
# (__civmcp_wc_handler): a global in the InGame state, re-installed after reload.
_LUA_DIPLO_HOOK = """\
if not __civmcp_diplo then
    __civmcp_diplo = {seq = 0, deal = {}, stmt = {}}
    Events.DiplomacyIncomingDeal.Add(function(eFrom, eTo, eAction)
        __civmcp_diplo.seq = __civmcp_diplo.seq + 1
        __civmcp_diplo.deal[eFrom] = {seq = __civmcp_diplo.seq, action = eAction}
    end)
    Events.DiplomacyStatement.Add(function(fromP, toP, kv)
        local other = (fromP == Game.GetLocalPlayer()) and toP or fromP
        __civmcp_diplo.seq = __civmcp_diplo.seq + 1
        __civmcp_diplo.stmt[other] = {
            seq = __civmcp_diplo.seq, sid = kv.SessionID, from = fromP,
            type = DiplomacyManager.GetKeyName(kv.StatementType) or "",
            sub = DiplomacyManager.GetKeyName(kv.StatementSubType) or "",
        }
    end)
end
-- AI partners answer a deal ONLY with a MAKE_DEAL statement carrying the
-- verdict in kv.DealAction (DiplomacyActionView.lua MakeDeal_ApplyStatement ->
-- DiploPopup_DealUpdated); DiplomacyIncomingDeal never fired in live play.
-- Separate flag so games hooked by an older build get this handler too.
if not __civmcp_diplo.dealStmt then
    __civmcp_diplo.dealStmt = true
    local bySub = {AI_ACCEPT_DEAL = DealProposalAction.ACCEPTED,
        AI_REFUSE_DEAL = DealProposalAction.REJECTED, POSITIVE = DealProposalAction.ADJUSTED}
    Events.DiplomacyStatement.Add(function(fromP, toP, kv)
        if fromP == Game.GetLocalPlayer() then return end
        if DiplomacyManager.GetKeyName(kv.StatementType) ~= "MAKE_DEAL" then return end
        local sub = DiplomacyManager.GetKeyName(kv.StatementSubType) or ""
        if sub == "NONE" or sub:find("^HUMAN_") then return end
        local action = kv.DealAction or bySub[sub]
        if action == nil or action == DealProposalAction.PENDING then return end
        __civmcp_diplo.seq = __civmcp_diplo.seq + 1
        __civmcp_diplo.deal[fromP] = {seq = __civmcp_diplo.seq, action = action}
    end)
end"""


def _lua_get_unit(unit_index: int) -> str:
    """Lua snippet: look up a unit in InGame context or bail."""
    return (
        f"local me = Game.GetLocalPlayer() "
        f"local unit = UnitManager.GetUnit(me, {unit_index}) "
        f"if unit == nil then {_bail('ERR:UNIT_NOT_FOUND')} end"
    )


def _lua_get_unit_gamecore(unit_index: int) -> str:
    """Lua snippet: look up a unit in GameCore context or bail."""
    return (
        f"local me = Game.GetLocalPlayer() "
        f"local unit = Players[me]:GetUnits():FindID({unit_index}) "
        f"if unit == nil then {_bail('ERR:UNIT_NOT_FOUND')} end"
    )


def _lua_get_city(city_id: int) -> str:
    """Lua snippet: look up a city in InGame context or bail."""
    return (
        f"local me = Game.GetLocalPlayer() "
        f"local pCity = CityManager.GetCity(me, {city_id} % 65536) "
        f"if pCity == nil then {_bail('ERR:CITY_NOT_FOUND')} end"
    )


# ---------------------------------------------------------------------------
# Parser helpers — reduce noise in pipe-delimited response parsers
# ---------------------------------------------------------------------------


def _int(s: str) -> int:
    """Parse a string that may be a float representation to int.

    Lua prints integers as floats (e.g. ``3.0``).  This avoids the
    ``int(float(x))`` pattern repeated across every parser.
    """
    return int(float(s))


# ---------------------------------------------------------------------------
# Shared Lua snippet constants — compose into builders via string concat.
# These are plain strings (NOT f-strings), so Lua braces are unescaped.
# Interpolate into f-string builders with {_LUA_RES_VISIBLE} etc.
# ---------------------------------------------------------------------------

# Resource visibility check — expects ``pTech`` in scope.
_LUA_RES_VISIBLE = """\
local function resVisible(resEntry)
    if not resEntry.PrereqTech then return true end
    local t = GameInfo.Technologies[resEntry.PrereqTech]
    return t and pTech:HasTech(t.Index)
end"""

# Victory-enabled check — prints VENABLED| lines for each enabled victory type.
# Yield label table + formatters for trade route yield display.
# fmtY: format array of {YieldIndex, Amount} objects (from GetOutgoingRoutes).
# fmtFlat/sumFlat: format/sum flat 6-element arrays (from Calculate* APIs).
# Both share the yN label table.
_LUA_YIELD_LABELS = 'local yN = {"F","P","G","S","C","A"}'

_LUA_FMT_Y = """\
local function fmtY(tbl)
    if not tbl then return "" end
    local s = ""
    for _, e in ipairs(tbl) do
        if e.Amount and e.Amount > 0 then
            local idx = e.YieldIndex + 1
            if idx >= 1 and idx <= 6 then
                local amt = e.Amount
                if amt == math.floor(amt) then amt = math.floor(amt) end
                s = s .. yN[idx] .. amt
            end
        end
    end
    return s
end"""

_LUA_FMT_FLAT = """\
local function sumFlat(...)
    local s = {0,0,0,0,0,0}
    for _, t in ipairs({...}) do
        if t then for j = 1, 6 do s[j] = s[j] + (t[j] or 0) end end
    end
    return s
end
local function fmtFlat(arr)
    if not arr then return "" end
    local s = ""
    for j = 1, 6 do
        local v = arr[j]
        if v and v > 0 then
            if v == math.floor(v) then v = math.floor(v) end
            s = s .. yN[j] .. v
        end
    end
    return s
end"""

# XP threshold calculation for unit promotions.
# Expects ``exp`` (unit:GetExperience()), ``promClass`` (PromotionClass string) in scope.
# Produces: xpPromoCount, xp, xpNeeded.
# Uses GetExperienceForNextLevel() directly — the game engine already
# accounts for current level when returning the threshold.
_LUA_XP_THRESHOLD = """\
local xpPromoCount = 0
if promClass ~= "" then
    for p in GameInfo.UnitPromotions() do
        if p.PromotionClass == promClass and exp:HasPromotion(p.Index) then
            xpPromoCount = xpPromoCount + 1
        end
    end
end
local xp = exp:GetExperiencePoints()
local xpNeeded = exp:GetExperienceForNextLevel()"""

_LUA_VICTORY_ENABLED = """\
local _vtypes = {"VICTORY_TECHNOLOGY","VICTORY_CULTURE","VICTORY_RELIGIOUS","VICTORY_DIPLOMATIC","VICTORY_CONQUEST"}
for _, vt in ipairs(_vtypes) do
    local row = GameInfo.Victories[vt]
    if row then
        local ok, en = pcall(function() return Game.IsVictoryEnabled(row.Index) end)
        if ok and en then print("VENABLED|" .. vt) end
    end
end"""
