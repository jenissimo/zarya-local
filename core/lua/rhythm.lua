-- SPDX-License-Identifier: Apache-2.0
-- The radio and the F8 views sample one clock. No text, file paths or audio.
local clamp, share = zarya.clamp, zarya.share
local exp, min, max = math.exp, math.min, math.max
local rhythm = {}
share.rhythm = rhythm
local f
local function reset()
  f = { level = 0.10, pulse = 0, speed = 0, phase = "idle", success = 0, error = 0 }
end
reset()
zarya.on("task", reset)
zarya.on("new", reset)
local function accent(ok)
  f.success, f.error = ok and 1 or 0, ok and 0 or 1
  f.accent = zarya.app.now or 0
end
zarya.on("test_passed", function() accent(true) end)
zarya.on("result", function(result)
  if result.bad then accent(false) end
end)

function rhythm.phase(a)
  if a.phase == "ask" or (a.reading and not a.active) then return "hold" end
  if not a.active then return a.phase == "done" and "done" or "idle" end
  if a.loading then return "wait" end
  if a.phase == "fold" then return "fold" end
  if a.phase == "act" then
    if not a.tool or a.tool.mode ~= "run" then return "wait" end
    return "tool"
  end
  if a.phase == "draft" then
    if a.draft == "write" or a.draft == "edit" then return "code" end
    return "answer"
  end
  if a.phase == "think" then return "think" end
  if a.phase == "write" then return "answer" end
  return "wait"
end

local still = { idle = .10, done = .10, hold = .045, wait = .12, fold = .16, tool = .035 }
function rhythm.sample(a)
  local now, phase = a.now or 0, rhythm.phase(a)
  if f.at == now and f.phase == phase then return f end
  local dt = min(1200, max(0, now - (f.at or now)))
  local changed = phase ~= f.phase
  if changed then
    f.phase, f.since, f.speed, f.pulse, f.last = phase, now, 0, 0, nil
  end
  -- live_tokens resets at a reply boundary. The cumulative final TPS and
  -- the rate of text fragments are not signs that a decoder is still running.
  local count, pieces = a.live_tokens or 0, a.pieces or 0
  local measured = count > 0
  local delta = measured and count - (f.count or 0) or pieces - (f.pieces or 0)
  if delta < 0 or f.measured ~= measured then
    -- A delayed first counter can cover several seconds of earlier output.
    delta = 0
    f.speed, f.pulse, f.last = 0, 0, nil
  end
  f.at, f.count, f.pieces, f.measured = now, count, pieces, measured
  local target = still[phase]
  if target then
    f.speed, f.pulse = 0, 0
  else
    -- Low-pass the increments before mapping the speed. DFlash can emit
    -- a whole burst at once. Keep the faster onset separate from the flow.
    local elapsed = max(8, dt)
    local instant = max(0, delta) * 1000 / elapsed
    local scale = measured and 200 or 40
    local strength = clamp((instant - f.speed * .72) / scale)
    f.pulse = max(f.pulse * exp(-dt / 105), strength)
    f.speed = f.speed + (min(instant, 4 * scale) - f.speed) * (1 - exp(-elapsed / 245))
    if delta > 0 then f.last = now end
    local live = f.last and clamp(1 - (now - f.last - 240) / 400) or 0
    local flow = f.speed / (f.speed + scale * .7)
    if phase == "code" then target = .62 + .38 * flow
    elseif phase == "think" then target = .19 + .35 * flow + .12 * clamp((now - f.since) / 8500)
    else target = .26 + .41 * flow end
    target = .12 + (target - .12) * live
  end
  local tau = still[phase] and 145 or (target > f.level and 205 or 330)
  f.level = f.level + (target - f.level) * (1 - exp(-dt / tau))
  if f.accent then
    local envelope = clamp(1 - (now - f.accent) / 1450)
    if f.success > 0 then f.success = envelope else f.error = envelope end
    if envelope == 0 then f.accent = nil end
  end
  return f
end
