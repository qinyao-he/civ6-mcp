-- Minimal async model of the Civ VI diplomacy/deal engine for offline replay.
-- Requests made inside a FireTuner chunk are QUEUED and processed by
-- mock_advance() between chunks (= engine frames between round-trips).
-- Verified-from-Firaxis behaviour modelled:
--   * AI deal replies arrive as a MAKE_DEAL DiplomacyStatement (DealAction =
--     verdict); seen live at T158. MOCK.reply_via = "event" models the
--     DiplomacyIncomingDeal path, "statement_bare" a statement without DealAction
--   * while a MAKE_DEAL session is open the deal screen copies INCOMING->OUTGOING
--     on every incoming deal (DiplomacyDealView.lua:2805-2813)
-- Assumed (unverified) behaviour, switchable:
--   MOCK.sync_open  : RequestSession opens the session in the same frame
--   human action applied only when the AI has decided (next frame) and the
--   session is still open at that point.

MOCK = MOCK or { sync_open = false }
local ME, AI = 0, 3
local queue, seqSid = {}, 100
local sessions = {}            -- other -> {sid=, type=, from=, decided=}
local enacted = {}             -- log of enacted deals
local state = { gold = 300, del = false, emb = false, stateIdx = 2, war = false }
MOCK.state, MOCK.enacted = state, enacted

local function newEvent()
  local hs = {}
  return { Add = function(f) table.insert(hs, f) end, Fire = function(...) for _, f in ipairs(hs) do f(...) end end }
end
Events = { DiplomacyIncomingDeal = newEvent(), DiplomacyStatement = newEvent(), DiplomacySessionClosed = newEvent() }
-- DiplomacyActionView: a session we open initializes it and takes an engine
-- lock (UI.ReferenceCurrentEvent); only its Close() releases the lock, and
-- OnForceClose (NaturalWonderPopup_Shown) skips the view while it is hidden.
local view = { open = false, hidden = true }
local function openView() view.open = true; view.hidden = false end
LuaEvents = { DiplomacyActionView_ShowIngameUI = function() end, NaturalWonderPopup_Closed = function() end,
  NaturalWonderPopup_Shown = function() if view.open and not view.hidden then view.open = false; view.hidden = true end end }
function mock_view_locked() return view.open end
Events.HideLeaderScreen = function() end
Locale = { Lookup = function(s) return s end }

DealItemTypes = { GOLD = 1, RESOURCES = 2, AGREEMENTS = 3, FAVOR = 4, CITIES = 5, GREATWORK = 6 }
DealAgreementTypes = { OPEN_BORDERS = 10, JOINT_WAR = 11, ALLIANCE = 12, MAKE_PEACE = 13 }
DealProposalAction = { PENDING = 0, PROPOSED = 1, ACCEPTED = 2, REJECTED = 3, ADJUSTED = 4, EQUALIZE = 5,
  EQUALIZE_FAILED = 6, INSPECT = 7, CLOSED = 8 }
DealDirection = { OUTGOING = 0, INCOMING = 1 }
GameInfo = { Resources = { RESOURCE_SILK = { Index = 5, Name = "Silk" }, [5] = { Index = 5, Name = "Silk" },
    RESOURCE_COAL = { Index = 7, Name = "Coal" }, [7] = { Index = 7, Name = "Coal" } },
  Civics = {}, DiplomaticActions = {} }

local function newItem(t, from)
  local it = { t = t, from = from, amount = 0, dur = 0, vt = -1, st = -1 }
  function it:GetType() return self.t end
  function it:GetFromPlayerID() return self.from end
  function it:SetAmount(a) self.amount = a end
  function it:SetDuration(d) self.dur = d end
  function it:SetValueType(v) self.vt = v end
  function it:SetSubType(v) self.st = v end
  function it:GetAmount() return self.amount end
  function it:GetDuration() return self.dur end
  function it:GetValueType() return self.vt end
  function it:GetSubType() return self.st end
  -- what the giver can spare (DiplomacyDealView clips SetAmount to this)
  function it:GetMaxAmount() return (MOCK.max_amount or {})[self.vt] or 99 end
  function it:GetValueTypeID() return tostring(self.vt) end
  function it:GetSubTypeID() return tostring(self.st) end
  function it:GetSubTypeNameID() return "AGREEMENT_" .. tostring(self.st) end
  function it:GetValueTypeNameID() return self.t == DealItemTypes.CITIES and "LOC_CITY_CAIRO" or nil end
  return it
end
local function newDeal(items)
  local d = { items = items or {} }
  function d:AddItemOfType(t, from) local it = newItem(t, from); table.insert(self.items, it); return it end
  function d:GetItemCount() return #self.items end
  function d:Items() local i = 0; return function() i = i + 1; return self.items[i] end end
  function d:Validate() return 0 end
  function d:IsValid() return #self.items > 0 end
  return d
end
local function copyDeal(d)
  local n = newDeal()
  for _, it in ipairs(d.items) do
    local c = newItem(it.t, it.from); c.amount, c.dur, c.vt, c.st = it.amount, it.dur, it.vt, it.st
    table.insert(n.items, c)
  end
  return n
end
local function sig(d)
  local p = {}
  for _, it in ipairs(d.items) do table.insert(p, table.concat({ it.t, it.from, it.amount, it.dur, it.vt, it.st }, ",")) end
  table.sort(p); return table.concat(p, ";")
end
local working = { [0] = newDeal(), [1] = newDeal() }
local pending = false
MOCK.working = working

DealManager = {
  GetWorkingDeal = function(dir) return working[dir] end,
  ClearWorkingDeal = function(dir) working[dir] = newDeal() end,
  HasPendingDeal = function() return pending end,
  AreWorkingDealsEqual = function() return sig(working[0]) == sig(working[1]) end,
  CopyIncomingToOutgoingWorkingDeal = function() working[0] = copyDeal(working[1]) end,
  SendWorkingDeal = function(action, me, target)
    table.insert(queue, { kind = "deal", action = action, deal = copyDeal(working[0]) })
    if action ~= DealProposalAction.CLOSED then pending = true end
  end,
}

DiplomacyManager = {
  RequestSession = function(me, target, typ)
    if MOCK.sync_open then
      seqSid = seqSid + 1; sessions[target] = { sid = seqSid, type = typ, from = me }; openView()
      table.insert(queue, { kind = "decide", target = target })
    else
      table.insert(queue, { kind = "open", target = target, type = typ })
    end
  end,
  FindOpenSessionID = function(me, other) local s = sessions[other]; return s and s.sid or nil end,
  GetSessionInfo = function(sid) for o, s in pairs(sessions) do if s.sid == sid then return { FromPlayer = s.from, ToPlayer = o } end end end,
  CloseSession = function(sid) for o, s in pairs(sessions) do if s.sid == sid then sessions[o] = nil end end end,
  AddResponse = function(sid, me, r) table.insert(queue, { kind = "resp", sid = sid, r = r }) end,
  GetKeyName = function(v) return v end,
}

ContextPtr = { LookUpControl = function(path)
  if path == "/InGame/DiplomacyActionView" or path == "/InGame/Diplomacy/DiplomacyActionView" then
    return { IsHidden = function() return view.hidden end, SetHide = function(_, b) view.hidden = b end }
  end
  if path == "/InGame/DiplomacyDealView" then
    local open = sessions[AI] and sessions[AI].type == "MAKE_DEAL"
    return { IsHidden = function() return not open end, SetHide = function() end }
  end
  return nil
end }

local function mkPlayer(id)
  local p = {}
  function p:IsAlive() return true end
  function p:IsMajor() return true end
  function p:GetDiplomacy()
    return {
      HasMet = function() return true end,
      IsAtWarWith = function() return state.war end,
      HasDelegationAt = function() return state.del end,
      HasEmbassyAt = function() return state.emb end,
      IsDiplomaticActionValid = function() return true, {} end,
      CanDeclareWarOn = function() return true end,
    }
  end
  function p:GetDiplomaticAI() return { GetDiplomaticStateIndex = function() return state.stateIdx end } end
  function p:GetTreasury() return { GetGoldBalance = function() return state.gold end } end
  function p:GetCulture() return { HasCivic = function() return false end } end
  return p
end
Players = { [0] = mkPlayer(0), [3] = mkPlayer(3) }
PlayerConfigurations = { [3] = { GetCivilizationShortDescription = function() return "Netherlands" end,
  GetLeaderName = function() return "Wilhelmina" end } }
Game = { GetLocalPlayer = function() return ME end, GetCurrentGameTurn = function() return 17 end }

-- AI policy: accepts any deal where it receives >= what it gives (gold-ish units);
-- EQUALIZE -> counter that asks 50 more gold from us.
local function value(d)
  local v = 0
  for _, it in ipairs(d.items) do
    local w = (it.t == DealItemTypes.GOLD) and (it.dur > 0 and it.amount * it.dur or it.amount) or 60
    v = v + ((it.from == ME) and w or -w)
  end
  return v
end

local function decide(target)
  local s = sessions[target]; if not s then return end   -- closed before AI decided -> request cancelled
  local accept = (s.type ~= "DECLARE_FRIEND") or MOCK.friend_ok
  if s.type == "DIPLOMATIC_DELEGATION" and accept then state.del = true; state.gold = state.gold - 25 end
  if s.type == "DECLARE_FRIEND" and accept then state.stateIdx = 1 end
  if s.type:find("_WAR") then state.war = true end
  local sub = (s.type == "MAKE_DEAL") and "NONE" or (accept and "AI_ACCEPT_DEAL" or "AI_REFUSE_DEAL")
  Events.DiplomacyStatement.Fire(target, ME, { SessionID = s.sid, StatementType = s.type, StatementSubType = sub, FromPlayer = target })
end

function mock_advance()
  local q = queue; queue = {}
  for _, m in ipairs(q) do
    if m.kind == "open" then
      if not sessions[m.target] then seqSid = seqSid + 1; sessions[m.target] = { sid = seqSid, type = m.type, from = ME }; openView() end
      decide(m.target)
    elseif m.kind == "decide" then
      decide(m.target)
    elseif m.kind == "deal" then
      pending = false
      local a = m.action
      local reply, rdeal = nil, nil
      if a == DealProposalAction.INSPECT or a == DealProposalAction.PROPOSED then
        reply = value(m.deal) >= 0 and DealProposalAction.ACCEPTED or DealProposalAction.REJECTED
        rdeal = m.deal
        if a == DealProposalAction.PROPOSED and reply == DealProposalAction.ACCEPTED then table.insert(enacted, sig(m.deal)) end
      elseif a == DealProposalAction.EQUALIZE then
        rdeal = copyDeal(m.deal); local g = rdeal:AddItemOfType(DealItemTypes.GOLD, ME); g:SetAmount(50)
        reply = DealProposalAction.ADJUSTED
      elseif a == DealProposalAction.ACCEPTED then
        -- engine enacts what both sides agreed: the AI's last offer on the table
        if MOCK.last_ai_offer and sig(MOCK.last_ai_offer) == sig(m.deal) then table.insert(enacted, sig(m.deal))
        else table.insert(enacted, "IGNORED_ACCEPT:" .. sig(m.deal)) end
      end
      if reply then
        working[1] = copyDeal(rdeal)
        if reply ~= DealProposalAction.REJECTED then MOCK.last_ai_offer = copyDeal(rdeal) end
        if MOCK.reply_via == "event" then
          Events.DiplomacyIncomingDeal.Fire(AI, ME, reply)
        else
          -- live play (T158): AI replies only as a MAKE_DEAL statement
          local subs = { [DealProposalAction.ACCEPTED] = "AI_ACCEPT_DEAL",
            [DealProposalAction.REJECTED] = "AI_REFUSE_DEAL", [DealProposalAction.ADJUSTED] = "POSITIVE" }
          Events.DiplomacyStatement.Fire(AI, ME, { SessionID = sessions[AI] and sessions[AI].sid,
            StatementType = "MAKE_DEAL", StatementSubType = subs[reply], FromPlayer = AI,
            DealAction = (MOCK.reply_via ~= "statement_bare") and reply or nil, RespondingToDealAction = a })
        end
        -- live Firaxis deal screen behaviour while a MAKE_DEAL session is open
        if sessions[AI] and sessions[AI].type == "MAKE_DEAL" then working[0] = copyDeal(working[1]) end
      end
    end
  end
end

function mock_sessions() local n = 0; for _ in pairs(sessions) do n = n + 1 end; return n end
