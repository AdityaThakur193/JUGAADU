-- Run inside DaVinci Resolve: Workspace > Scripts > vrec_import_latest
-- (`vrec resolve-script` and the vrec web page install it under that name).
--
-- Lua twin of vrec_check_import.py. Resolve runs Lua scripts with its built-in Lua, so this
-- works even when Resolve can't find a Python install it supports (it then lists no Python
-- scripts at all). It imports the newest vrec timeline.xml into the current project and
-- reports what Resolve built, so `vrec check-resolve <job>` can compare it with what vrec
-- wrote. It only adds one timeline (and its clips) to the current project.
--
-- Resolve 21 runs scripts in a sandbox without file access (no `io`, `dofile`, or
-- `bmd.readfile`). So `vrec resolve-script` writes the timeline path into XML_PATH below,
-- and the report goes out three ways: a file when `io` exists, the clipboard (as one line
-- starting with VREC_REPORT) when `bmd.setclipboard` exists, and the console.

print("vrec: check script starting")

local function home()
  return os.getenv("USERPROFILE") or os.getenv("HOME") or "."
end

local SEP = os.getenv("USERPROFILE") and "\\" or "/"
local INFO = home() .. SEP .. ".vrec" .. SEP .. "last_export.json"
local TITLE = nil -- @VREC_TITLE@
local SUBS = nil -- @VREC_SUBS@ (captions.srt and where its first line belongs)
local CLIPS = {} -- @VREC_CLIPS@ (V1 clip number -> colour LUT, zoom, fit)
local TRANSITIONS = {} -- @VREC_TRANSITIONS@
local PROOF = nil -- @VREC_PROOF@ (folder for check frames and the timeline exported back)
local XML_PATH = nil -- @VREC_XML_PATH@ (filled in by `vrec resolve-script`)

-- File access only where Resolve allows it (not in Resolve 21's sandbox).
local function read_file(path)
  if io and io.open then
    local fh = io.open(path, "rb")
    if not fh then return nil end
    local text = fh:read("*a")
    fh:close()
    return text
  end
  return nil
end

local function write_file(path, text)
  if io and io.open then
    local fh = io.open(path, "wb")
    if not fh then return false end
    fh:write(text)
    fh:close()
    return true
  end
  return false
end

-- Just enough JSON for last_export.json: the string value of a top-level key.
local function json_string(text, key)
  local raw = text:match('"' .. key .. '"%s*:%s*"(.-[^\\])"')
  if not raw then return nil end
  raw = raw:gsub('\\"', '"'):gsub("\\/", "/"):gsub("\\\\", "\\")
  return raw
end

local function json_escape(s)
  s = tostring(s)
  s = s:gsub("\\", "\\\\"):gsub('"', '\\"'):gsub("\n", "\\n"):gsub("\r", "\\r")
  s = s:gsub("\t", "\\t")
  return '"' .. s .. '"'
end

local function to_json(value, indent)
  indent = indent or ""
  local t = type(value)
  if t == "table" then
    local is_list = (#value > 0) or (next(value) == nil and value.__list)
    local inner = indent .. "  "
    local parts = {}
    if is_list then
      for _, v in ipairs(value) do parts[#parts + 1] = inner .. to_json(v, inner) end
      if #parts == 0 then return "[]" end
      return "[\n" .. table.concat(parts, ",\n") .. "\n" .. indent .. "]"
    end
    local keys = {}
    for k in pairs(value) do if k ~= "__list" then keys[#keys + 1] = k end end
    table.sort(keys)
    for _, k in ipairs(keys) do
      parts[#parts + 1] = inner .. json_escape(k) .. ": " .. to_json(value[k], inner)
    end
    if #parts == 0 then return "{}" end
    return "{\n" .. table.concat(parts, ",\n") .. "\n" .. indent .. "}"
  elseif t == "number" then
    return tostring(value)
  elseif t == "boolean" then
    return value and "true" or "false"
  elseif value == nil then
    return "null"
  end
  return json_escape(value)
end

local function dirname(path)
  return path:match("^(.*)[/\\][^/\\]*$") or "."
end

local function count_keys(tbl)
  local n = 0
  for _ in pairs(tbl or {}) do n = n + 1 end
  return n
end

-- Resolve's lists also carry a plain number entry, and tracks list transitions as items.
local function clips_in(list)
  local out = {}
  for _, item in pairs(list or {}) do
    if type(item) == "userdata" then
      local got, kind = pcall(function() return item:GetType() end)
      if not (got and kind == "transition") then out[#out + 1] = item end
    end
  end
  table.sort(out, function(x, y) return x:GetStart() < y:GetStart() end)
  return out
end

-- Run one optional step; a failure is reported, never fatal. Returns true if it worked.
local function try(errors, what, fn)
  local good, res = pcall(fn)
  if good and res then return true end
  errors[#errors + 1] = what .. (good and " refused" or (": " .. tostring(res)))
  return false
end

-- A smooth scale ramp. Resolve's API can't keyframe the Edit page zoom, so this uses a
-- Transform in the clip's own Fusion composition. It never goes below 1, so no edges show.
-- Fades from and to black work the same way, with the gain of a BrightnessContrast tool.
local function add_motion(item, zoom, fade_in, fade_out)
  local comp = item:AddFusionComp()
  local src, dst = comp:FindTool("MediaIn1"), comp:FindTool("MediaOut1")
  if not (src and dst) then error("no MediaIn/MediaOut") end
  local attrs = comp:GetAttrs()
  local first, last = attrs.COMPN_RenderStart, attrs.COMPN_RenderEnd
  local link, good = src.Output, true
  if zoom then
    local tf = comp:AddTool("Transform", 1, 0)
    tf.Input = link
    link = tf.Output
    tf.Size = comp:BezierSpline({})
    tf.Size[first] = zoom < 1 and 1 / zoom or 1
    tf.Size[last] = zoom < 1 and 1 or zoom
    good = math.abs(tf.Size[first] - tf.Size[last]) > 0.001
  end
  if fade_in or fade_out then
    local bc = comp:AddTool("BrightnessContrast", 2, 0)
    bc.Input = link
    link = bc.Output
    -- the composition may count in the clip's own frames, the fade is in timeline frames
    local k = (last - first) / math.max(1, item:GetDuration() - 1)
    bc.Gain = comp:BezierSpline({})
    if fade_in then
      bc.Gain[first] = 0
      bc.Gain[first + fade_in * k] = 1
    end
    if fade_out then
      bc.Gain[last - fade_out * k] = 1
      bc.Gain[last] = 0
    end
    good = good and bc.Gain[fade_in and first or last] == 0
  end
  dst.Input = link
  return good
end

-- Names as Resolve lists them, best first.
local TRANSITION_NAMES = {
  ["dissolve"] = { "Cross Dissolve" },
  ["dip-black"] = { "Dip To Color Dissolve", "Cross Dissolve" },
  ["dip-white"] = { "Additive Dissolve", "Cross Dissolve" },
}

local report = { ok = false, checked_at = os.date("%Y-%m-%d %H:%M:%S"),
                 script = "lua" }
local out_path = home() .. SEP .. ".vrec" .. SEP .. "resolve_import_report.json"

local ok, err = pcall(function()
  local xml = XML_PATH
  if not xml then
    local text = read_file(INFO)
    if not text then
      error("No timeline path: run `vrec resolve-script` again after exporting (it writes "
            .. "the path into this script).")
    end
    xml = json_string(text, "xml")
    if not xml then error("No \"xml\" entry in " .. INFO) end
  end
  out_path = dirname(xml) .. SEP .. "resolve_import_report.json"
  report.xml = xml

  local app = resolve or (Resolve and Resolve())
  if not app then error("No Resolve scripting object (run this from Resolve's Workspace > Scripts menu).") end
  report.product = tostring(app:GetProductName()) .. " " .. tostring(app:GetVersionString())
  local project = app:GetProjectManager():GetCurrentProject()
  if not project then error("No project is open in Resolve. Open or create one first.") end
  local pool = project:GetMediaPool()
  -- Resolve refuses some characters in timeline names (| # and friends): keep it plain.
  -- (vrec already cleaned the title; bytes above 127 are other scripts and stay.)
  local label = TITLE and TITLE:gsub("[|#<>:/\\?*%%&\"]", ""):gsub("%s+", " ")
  local name = ((label and label ~= "") and ("vrec " .. label) or "vrec check")
               .. " " .. os.date("%H%M%S")
  local timeline = pool:ImportTimelineFromFile(xml, { timelineName = name,
                                                     importSourceClips = true })
  if not timeline then  -- try again with Resolve's own naming
    timeline = pool:ImportTimelineFromFile(xml, { importSourceClips = true })
  end
  if not timeline then error("Resolve refused the XML (ImportTimelineFromFile returned nil).") end
  report.timeline = timeline:GetName()
  report.start_frame = timeline:GetStartFrame()
  report.end_frame = timeline:GetEndFrame()
  report.video_tracks = timeline:GetTrackCount("video")
  report.audio_tracks = timeline:GetTrackCount("audio")
  local clips = clips_in(timeline:GetItemListInTrack("video", 1))
  report.markers = count_keys(timeline:GetMarkers())
  report.fps = timeline:GetSetting("timelineFrameRate")
  report.width = timeline:GetSetting("timelineResolutionWidth")
  report.height = timeline:GetSetting("timelineResolutionHeight")
  local offline = { __list = true }
  local total = 0
  for _, item in ipairs(clips) do
    total = total + (item:GetDuration() or 0)
    local mpi = item:GetMediaPoolItem()
    local path = mpi and mpi:GetClipProperty("File Path")
    if not path or path == "" then offline[#offline + 1] = item:GetName() end
  end
  report.v1_clips = #clips
  report.v1_total_frames = total
  report.offline_clips = offline

  -- The style. Every step is optional; what worked goes into a "vrec style" marker.
  local errors, done = { __list = true }, {}
  local start = timeline:GetStartFrame()
  pcall(function() project:SetCurrentTimeline(timeline) end)
  pcall(function() project:RefreshLUTList() end)
  local count = { filled = 0, zoom = 0, zooms = 0, fade = 0, fades = 0, lut = 0, luts = 0 }
  for i, item in ipairs(clips) do
    local want = CLIPS[i] or {}
    if want.fit then
      local mode = want.fit == "fit" and app.SCALE_FIT or app.SCALE_FILL
      if try(errors, "scale " .. i, function()
        return item:SetProperties({ Scaling = mode })
      end) then count.filled = count.filled + 1 end
    end
    if want.lut then
      count.luts = count.luts + 1
      if try(errors, "LUT " .. i, function()
        local graph = item:GetNodeGraph()
        if not (graph:SetLUT(1, want.rel) or graph:SetLUT(1, want.lut)) then return false end
        return (graph:GetLUT(1) or "") ~= ""
      end) then count.lut = count.lut + 1 end
    end
    if want.zoom or want.fade_in or want.fade_out then
      local z, f = want.zoom and 1 or 0, (want.fade_in or want.fade_out) and 1 or 0
      count.zooms, count.fades = count.zooms + z, count.fades + f
      if try(errors, (z == 1 and "zoom " or "fade ") .. i, function()
        return add_motion(item, want.zoom, want.fade_in, want.fade_out)
      end) then
        count.zoom, count.fade = count.zoom + z, count.fade + f
      end
    end
  end
  if count.zooms > 0 then done[#done + 1] = count.zoom .. "/" .. count.zooms .. " zooms" end
  if count.fades > 0 then done[#done + 1] = count.fade .. "/" .. count.fades .. " fades" end
  if count.luts > 0 then done[#done + 1] = count.lut .. "/" .. count.luts .. " colour LUTs" end

  local made = 0
  for _, t in ipairs(TRANSITIONS) do
    if clips[t.clip] and try(errors, "transition " .. t.clip, function()
      for _, name in ipairs(TRANSITION_NAMES[t.kind]) do
        local good, got = pcall(function()
          return clips[t.clip]:AddTransition({ type = name, category = "simple",
            position = "start", alignment = "center", duration = t.frames })
        end)
        if good and got then return true end
      end
      return false
    end) then made = made + 1 end
  end
  if #TRANSITIONS > 0 then done[#done + 1] = made .. "/" .. #TRANSITIONS .. " transitions" end

  if SUBS then
    local function lines() return clips_in(timeline:GetItemListInTrack("subtitle", 1)) end
    try(errors, "subtitles", function()
      local got = pool:ImportMedia({ { FilePath = SUBS.path } })
      local srt = got and got[1]
      if not srt then
        got = pool:ImportMedia({ SUBS.path })
        srt = got and got[1]
      end
      if not srt then error("Resolve did not import captions.srt") end
      pool:AppendToTimeline({ { mediaPoolItem = srt, recordFrame = start } })
      if #lines() == 0 then pool:AppendToTimeline({ srt }) end
      return #lines() > 0
    end)
    -- An append may land after the last clip: check the first line and move them if needed.
    local subs = lines()
    if #subs > 0 then
      local wanted = start + SUBS.first
      if math.abs(subs[1]:GetStart() - wanted) > 2 then
        try(errors, "moving subtitles", function()
          return timeline:MoveItems(subs, { startFrame = wanted })
        end)
        subs = lines()
      end
      report.subtitle_offset = subs[1]:GetStart() - wanted
    end
    report.subtitles = #subs
    local late = report.subtitle_offset and math.abs(report.subtitle_offset) > 2
    done[#done + 1] = #subs .. "/" .. SUBS.count .. " subtitle lines"
      .. (late and (" (" .. report.subtitle_offset .. " frames off)") or "")
  end

  report.transitions, report.zooms, report.luts = made, count.zoom, count.lut
  report.fades = count.fade
  report.style_errors = errors
  if #done > 0 then
    local note = table.concat(done, ", ")
    if #errors > 0 then note = note .. " | " .. table.concat(errors, "; ") end
    report.style = note
    for f = 0, 60 do
      local good, added = pcall(function()
        return timeline:AddMarker(f, "Yellow", "vrec style", note, 1)
      end)
      if good and added then break end
    end
  end
  -- Scripts can't write files here, but Resolve can: leave proof next to the timeline.
  if PROOF then
    local saved = 0
    for _, f in ipairs(PROOF.frames) do
      local good, got = pcall(function()
        return timeline:ExportFrame(f, { outputType = "file", maxDimension = 640,
          filePath = PROOF.dir .. SEP .. string.format("frame_%06d.jpg", f) })
      end)
      if good and got and (type(got) ~= "table" or got.success) then saved = saved + 1 end
    end
    report.proof_frames = saved
    -- Subtitles show up in neither the frames nor the exported XML, and scripts can't write
    -- text files here, so the result goes into the name of one more exported frame.
    pcall(function()
      timeline:ExportFrame(0, { outputType = "file", maxDimension = 64,
        filePath = PROOF.dir .. SEP .. string.format(
          "result_zooms%d_luts%d_transitions%d_subtitles%d_offset%d_errors%d.jpg", count.zoom,
          count.lut, made, report.subtitles or 0, report.subtitle_offset or 0, #errors) })
    end)
    pcall(function()
      timeline:Export(PROOF.dir .. SEP .. "timeline_from_resolve.xml", app.EXPORT_FCP_7_XML,
                      app.EXPORT_NONE)
    end)
  end
  report.ok = true
end)

if not ok then report.error = tostring(err) end
local line = "VREC_REPORT " .. to_json(report):gsub("\n%s*", " ")
if write_file(out_path, to_json(report) .. "\n") then
  print("vrec: wrote " .. out_path)
end
if bmd and bmd.setclipboard and pcall(bmd.setclipboard, line) then
  print("vrec: report copied to the clipboard. Now run:  vrec check-resolve <job>")
else
  print("vrec: copy the VREC_REPORT line below, then run:  vrec check-resolve <job>")
end
print(line)
