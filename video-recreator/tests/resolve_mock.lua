-- A stand-in for Resolve's API, run with Resolve's own fuscript. SCRIPT is the installed script.
-- It misbehaves the way Resolve can: number entries in lists, transitions listed as clips,
-- subtitles appended after the last clip, one LUT refused, `io` missing.
local real_io, log = io, {}
local function say(...) log[#log + 1] = table.concat({ ... }, " ") end
local function object(methods)
  local p = newproxy(true)
  getmetatable(p).__index = methods
  getmetatable(p).__newindex = function(_, k, v) methods[k] = v end
  return p
end
local function clip(name, start, dur, lut_ok)
  local lut = ""
  return object({
    GetType = function() return "video" end, GetStart = function() return start end,
    GetDuration = function() return dur end, GetName = function() return name end,
    GetMediaPoolItem = function()
      return object({ GetClipProperty = function() return "C:/x.mp4" end }) end,
    SetProperties = function(_, p) say("scaling", name, tostring(p.Scaling)); return true end,
    GetNodeGraph = function() return object({
      SetLUT = function(_, n, path) if lut_ok then lut = path end return lut_ok end,
      GetLUT = function() return lut end }) end,
    AddFusionComp = function()
      return object({
        FindTool = function(_, n) return object({ Output = n }) end,
        AddTool = function(_, id) say("tool", name, id); return object({ Output = id }) end,
        GetAttrs = function() return { COMPN_RenderStart = 0, COMPN_RenderEnd = dur - 1 } end,
        BezierSpline = function() return setmetatable({}, { __newindex = function(t, k, v)
          say("zoom", name, tostring(k), string.format("%.3f", v)); rawset(t, k, v) end }) end,
      }) end,
    AddTransition = function(_, o)
      if o.type == "Additive Dissolve" then return nil end
      say("transition", name, o.type, tostring(o.duration), o.position); return object({}) end,
  })
end
local v1 = { clip("a", 100, 60, true), clip("b", 160, 60, false), clip("c", 220, 60, true), 42 }
v1[#v1 + 1] = object({ GetType = function() return "transition" end,
                       GetStart = function() return 150 end, GetDuration = function() return 20 end })
local subs = {}
local function sub(at) return object({ at = at, GetStart = function(s) return s.at end,
                                       GetType = function() return "subtitle" end }) end
local timeline = object({
  GetName = function() return "t" end, GetStartFrame = function() return 100 end,
  GetEndFrame = function() return 280 end, GetTrackCount = function() return 1 end,
  GetMarkers = function() return { [0] = {}, [5] = {} } end,
  GetSetting = function() return "30" end,
  GetItemListInTrack = function(_, kind) return kind == "video" and v1 or subs end,
  MoveItems = function(_, items, pos)
    local by = pos.startFrame - items[1].at
    for _, s in ipairs(items) do s.at = s.at + by end
    say("moved subtitles to", tostring(items[1].at)); return true end,
  AddMarker = function(_, f, colour, name, note)
    if f == 0 then return false end
    say("marker", tostring(f), note); return true end,
  ExportFrame = function(_, f, o) say("frame", tostring(f), o.filePath:match("[^/\\]+$")); return { success = true } end,
  Export = function(_, path) say("exported"); return true end,
})
local pool = object({
  ImportTimelineFromFile = function(_, xml, o) say("name", o.timelineName); return timeline end,
  ImportMedia = function(_, files) return { object({}) } end,
  AppendToTimeline = function() subs = { sub(280), sub(300), 7 }; return subs end,
})
local project = object({ GetMediaPool = function() return pool end,
                         SetCurrentTimeline = function() return true end,
                         RefreshLUTList = function() return true end })
local resolve = object({
  SCALE_FILL = 3, SCALE_FIT = 2, EXPORT_FCP_7_XML = 1, EXPORT_NONE = 0,
  GetProductName = function() return "Mock" end, GetVersionString = function() return "1" end,
  GetProjectManager = function()
    return object({ GetCurrentProject = function() return project end }) end,
})
local fh = real_io.open(SCRIPT, "rb"); local code = fh:read("*a"); fh:close()
-- the menu sandbox has no file access and no clipboard
local env = setmetatable({ io = false, bmd = {}, resolve = resolve }, { __index = _G })
setfenv(assert(loadstring(code, "@script")), env)()
for _, line in ipairs(log) do print("LOG " .. line) end
