-- Two profiles, one local checkpoint and one QEngine process.
-- The installer puts this file in <root>/releases/<version>/bin/lua.
local release = zarya.dir:match("^(.*)[/\\]bin[/\\]lua[/\\]?$")
local root = release and release:match("^(.*)[/\\]releases[/\\][^/\\]+$")
if not root then
  -- A standalone source build uses ZARYA_URL unless explicitly attached to
  -- a managed installation. Never guess a local drive or a release.
  root = os.getenv("ZARYA_INSTALL")
  if not root or root == "" then return end
  local tag = os.getenv("ZARYA_RELEASE") or "local"
  if not tag:match("^[%w_%-][%w_%.%-]*$") then error("Invalid ZARYA_RELEASE") end
  release = root .. [[\releases\]] .. tag
end
local engine = release .. [[\engine]]
local scripts = root .. [[\python\Scripts]]
local python = scripts .. [[\python.exe]]
local state = root .. [[\state]]
local pid = state .. [[\server.pid]]
local model = root .. [[\models\packed-int4]]
local vector = root .. [[\models\vectors\muse-project.gguf]]
local meta = release .. [[\muse-project.json]]
local program = engine .. [[\tools\zarya_glimmer.py]]
local efforts = { "low", "medium", "high", "xhigh" }
local function muse(id, title, names, steering)
  return {
    id = id, name = title, names = names, efforts = efforts, effort = "xhigh", context = 262144,
    more = { temperature = 1, top_p = 0.95, top_k = 64, steering = steering },
  }
end

local bench = os.getenv("ZARYA_BENCH_ROOT")
local pause = { root .. [[\PAUSE]] }
if bench and bench ~= "" then
  for _, suffix in ipairs({ [[\PAUSE]], [[\benchmarks\harnesses\PAUSE]],
                          [[\inference\muse15\PAUSE]], [[\inference\muse15\m3b\PAUSE]] }) do
    pause[#pause + 1] = bench .. suffix
  end
end
zarya.server {
  managed = "qengine",
  address = "127.0.0.1:18089/v1",
  models = {
    muse("muse-sm86", "Muse", { "muse", "glimmer" }, false),
    muse("muse-sm86-uncensored", "Muse Uncensored", { "muse-uncensored", "museu" }, "muse-project"),
  },
  unless = pause,
  needs = { python, program, engine .. [[\build\qglimmer.dll]], model .. [[\tokenizer.json]],
            model .. [[-assistant\model.safetensors]], vector, meta },
  hint = "Check the managed QEngine installation or set ZARYA_URL to your local server.",
  start = {
    program = python, cwd = engine, log = state .. [[\startup.log]], pid = pid,
    args = { "-B", "-u", "-X", "utf8", program, "--managed", "--model", model,
             "--vector", vector, "--meta", meta, "--port", "18089" },
    env = { PYTHONUTF8 = "1", PYTHONNOUSERSITE = "1", PYTHONPATH = "", HF_HUB_OFFLINE = "1" },
  },
  stop = { pid = pid, inside = scripts },
}
