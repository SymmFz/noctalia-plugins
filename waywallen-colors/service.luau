--!nonstrict
-- Waywallen Colors: event-driven headless service supporting both native and
-- Flatpak Waywallen. Watches config.toml's directory via `inotifywait` (zero
-- polling wakeups), reads `last_wallpaper` in Luau to ignore unrelated writes,
-- invokes `extract_still.py` (stdlib + waywallen-switch + ffmpeg) only when the
-- active wallpaper changes, and hands the still to `noctalia.setWallpaper()`.

local STATUS_KEY = "waywallen-colors.status"
local SUSPEND_KEY = "waywallen-colors.suspend"
local SYNC_REQ_KEY = "waywallen-colors.sync-request"

local DEFAULT_FLATPAK_ID = "org.waywallen.waywallen"

local inFlight = false
local watchingDir = nil
local lastWallpaperId = nil
local lastConfigKey = nil
local lastStill = nil
local savedWallpaper = {}
local captureDone = false
local yielded = {}
local lastSyncReq = noctalia.state.get(SYNC_REQ_KEY) or 0
local status = {
	state = "waiting",
	suspended = false,
	wallpaper_id = "",
	name = "",
	type = "",
	source = "",
	still = "",
	width = 0,
	height = 0,
	display = "",
	cached = false,
	error = "",
}

local function cfgBool(key, fallback)
	local v = noctalia.getConfig(key)
	if type(v) == "boolean" then
		return v
	end
	return fallback
end

local function cfgNumber(key, fallback)
	local v = noctalia.getConfig(key)
	if type(v) == "number" then
		return v
	end
	return fallback
end

local function cfgString(key, fallback)
	local v = noctalia.getConfig(key)
	if type(v) == "string" and v ~= "" then
		return v
	end
	return fallback
end

local function shellQuote(value)
	return "'" .. tostring(value):gsub("'", "'\\''") .. "'"
end

local function flatpakId()
	return cfgString("flatpak_id", DEFAULT_FLATPAK_ID)
end

-- Extract `[global] last_wallpaper` directly from config.toml in Luau so
-- unrelated writes (volume, pause rules, etc.) never spawn a subprocess.
local function readGlobalWallpaperId(path)
	local content = noctalia.readFile(path)
	if type(content) ~= "string" then
		return nil
	end
	local inGlobal = false
	for line in content:gmatch("[^\r\n]+") do
		local section = line:match("^%s*%[([^%]]+)%]%s*$")
		if section then
			inGlobal = (section == "global")
		elseif inGlobal then
			local id = line:match("^%s*last_wallpaper%s*=%s*\"([^\"]+)\"")
				or line:match("^%s*last_wallpaper%s*=%s*(%d+)")
			if id and id ~= "" then
				return id
			end
		end
	end
	return nil
end

-- Auto-detect native or Flatpak Waywallen config unless explicitly overridden.
-- Prefers configs containing `last_wallpaper`, then newest mtime (avoids
-- stale leftover native configs shadowing an active Flatpak install).
local function configPath()
	local explicit = cfgString("config_path", "")
	if explicit ~= "" then
		return noctalia.expandPath(explicit)
	end
	local xdgConfig = noctalia.getenv("XDG_CONFIG_HOME")
	local nativeCfg
	if type(xdgConfig) == "string" and xdgConfig ~= "" then
		nativeCfg = xdgConfig .. "/waywallen/config.toml"
	else
		nativeCfg = noctalia.expandPath("~/.config/waywallen/config.toml")
	end
	local flatpakCfg = noctalia.expandPath("~/.var/app/" .. flatpakId() .. "/config/waywallen/config.toml")
	local bestPath = nil
	local bestHasWp = false
	local bestMtime = -1
	for _, candidate in ipairs({ nativeCfg, flatpakCfg }) do
		local info = noctalia.fileInfo(candidate)
		if type(info) == "table" then
			local hasWp = readGlobalWallpaperId(candidate) ~= nil
			local mtime = tonumber(info.mtime) or 0
			if bestPath == nil
				or (hasWp and not bestHasWp)
				or (hasWp == bestHasWp and mtime > bestMtime)
			then
				bestPath = candidate
				bestHasWp = hasWp
				bestMtime = mtime
			end
		end
	end
	return bestPath or nativeCfg
end

local function splitPath(path)
	local dir, file = path:match("^(.*)/([^/]+)$")
	if not dir or dir == "" then
		return "/", path
	end
	return dir, file
end

local function outputName()
	return cfgString("output_name", "")
end

local function videoSeekSeconds()
	local v = cfgNumber("video_seek_seconds", 1.0)
	if v < 0 then
		return 0
	end
	return v
end

local function yieldEnabled()
	return cfgBool("yield_wallpaper", false)
end

local function restoreOnDisable()
	return cfgBool("restore_on_disable", false)
end

local function isSuspended()
	return noctalia.state.get(SUSPEND_KEY) == true
end

local function publish()
	status.suspended = isSuspended()
	noctalia.state.set(STATUS_KEY, {
		state = status.state,
		suspended = status.suspended,
		wallpaper_id = status.wallpaper_id,
		name = status.name,
		type = status.type,
		source = status.source,
		still = status.still,
		width = status.width,
		height = status.height,
		display = status.display,
		cached = status.cached,
		error = status.error,
	})
end

local function yieldAll()
	if type(noctalia.setWallpaperEnabled) ~= "function" then
		return
	end
	for _, output in ipairs(noctalia.outputs()) do
		if not yielded[output.name] then
			noctalia.setWallpaperEnabled(output.name, false)
			yielded[output.name] = true
		end
	end
end

local function restoreYield()
	if type(noctalia.setWallpaperEnabled) ~= "function" then
		return
	end
	for name in pairs(yielded) do
		noctalia.setWallpaperEnabled(name, true)
		yielded[name] = nil
	end
end

local function captureSavedWallpaper()
	if captureDone or not restoreOnDisable() then
		return
	end
	if type(noctalia.wallpaperPath) ~= "function" then
		captureDone = true
		return
	end
	for _, output in ipairs(noctalia.outputs()) do
		local p = noctalia.wallpaperPath(output.name)
		if type(p) == "string" and p ~= "" then
			savedWallpaper[output.name] = p
		end
	end
	captureDone = true
end

local function restoreWallpaper()
	if not restoreOnDisable() then
		return
	end
	lastStill = nil
	for connector, path in pairs(savedWallpaper) do
		if type(path) == "string" and path ~= "" then
			noctalia.setWallpaper(connector, path)
		end
	end
end

local function settingsKey(path)
	return table.concat({
		path,
		flatpakId(),
		outputName(),
		tostring(videoSeekSeconds()),
	}, "|")
end

local function runSync(force)
	if isSuspended() then
		restoreYield()
		if force then
			restoreWallpaper()
		end
		status.state = "suspended"
		status.error = ""
		publish()
		return
	end

	if yieldEnabled() then
		yieldAll()
	else
		restoreYield()
	end

	local cfg = configPath()
	local cfgKey = settingsKey(cfg)
	local targetOut = outputName()
	local globalId = readGlobalWallpaperId(cfg)

	-- Fast skip when unrelated keys in config.toml changed (single-display mode).
	if not force and targetOut == "" and globalId ~= nil and lastWallpaperId == globalId and lastConfigKey == cfgKey then
		return
	end
	if inFlight then
		return
	end

	local pluginDir = noctalia.pluginDir()
	local dataDir = noctalia.pluginDataDir()
	if not pluginDir or not dataDir then
		status.state = "error"
		status.error = "pluginDir/pluginDataDir unavailable"
		publish()
		return
	end

	local script = pluginDir .. "/extract_still.py"
	local argv = {
		"python3",
		"-B",
		script,
		"--config",
		cfg,
		"--flatpak-id",
		flatpakId(),
		"--cache-dir",
		dataDir,
		"--seek",
		tostring(videoSeekSeconds()),
	}
	if targetOut ~= "" then
		table.insert(argv, "--output")
		table.insert(argv, targetOut)
	elseif globalId ~= nil then
		table.insert(argv, "--wallpaper-id")
		table.insert(argv, globalId)
	end

	inFlight = true
	lastConfigKey = cfgKey
	status.state = "syncing"
	status.error = ""
	publish()

	noctalia.runAsync(argv, function(result)
		inFlight = false
		if isSuspended() then
			status.state = "suspended"
			publish()
			return
		end
		if not result then
			status.state = "error"
			status.error = "no command result"
			publish()
			return
		end
		if result.timedOut then
			status.state = "error"
			status.error = "extractor timed out"
			publish()
			return
		end
		local out = noctalia.string.trim(result.stdout or "")
		if out == "" then
			status.state = "error"
			status.error = noctalia.string.trim(result.stderr or "")
			if status.error == "" then
				status.error = "empty output (exit " .. tostring(result.exitCode) .. ")"
			end
			publish()
			return
		end
		local data, err = noctalia.json.decode(out)
		if type(data) ~= "table" then
			status.state = "error"
			status.error = "invalid JSON: " .. tostring(err)
			publish()
			return
		end
		if not data.ok then
			status.state = "error"
			status.wallpaper_id = tostring(data.id or "")
			status.name = tostring(data.name or "")
			status.type = tostring(data.type or "")
			status.error = tostring(data.error or "unknown error")
			noctalia.log("waywallen-colors: " .. status.error)
			publish()
			return
		end

		local still = tostring(data.still or "")
		status.wallpaper_id = tostring(data.id or "")
		status.name = tostring(data.name or "")
		status.type = tostring(data.type or "")
		status.source = tostring(data.source or "")
		status.still = still
		status.width = 0
		status.height = 0
		status.display = tostring(data.display or "")
		status.cached = data.cached == true
		status.error = ""
		status.state = "synced"
		lastWallpaperId = status.wallpaper_id

		if still ~= "" and (force or still ~= lastStill) then
			lastStill = still
			noctalia.setWallpaper(still)
			noctalia.log("waywallen-colors: applied " .. still .. " (" .. status.source .. ")")
		end
		publish()
	end, 25000)
end

-- Event-driven watcher on config.toml's parent directory (handles atomic rename).
-- Noctalia terminates runStream children automatically on reload/disable/shutdown.
local function startWatcher()
	local dir, file = splitPath(configPath())
	if watchingDir == dir then
		return
	end
	if not noctalia.commandExists("inotifywait") then
		noctalia.log("waywallen-colors: inotifywait not found, falling back to 10s poll")
		noctalia.setUpdateInterval(10000)
		return
	end
	watchingDir = dir
	local cmd = "inotifywait -m -q -e close_write,moved_to --format '%f' " .. shellQuote(dir)
	noctalia.runStream(cmd, function(line)
		if noctalia.string.trim(line) == file then
			runSync(false)
		end
	end)
end

noctalia.state.watch(SUSPEND_KEY, function()
	if isSuspended() then
		restoreYield()
		restoreWallpaper()
		status.state = "suspended"
		status.error = ""
		publish()
	else
		lastWallpaperId = nil
		runSync(true)
	end
end)

noctalia.state.watch(SYNC_REQ_KEY, function(val)
	if type(val) == "number" and val > lastSyncReq then
		lastSyncReq = val
		lastWallpaperId = nil
		runSync(true)
	end
end)

-- Only used as fallback if `inotifywait` is unavailable.
function update()
	runSync(false)
end

function onOutputsChanged()
	captureDone = false
	captureSavedWallpaper()
	runSync(false)
end

function onConfigChanged()
	lastConfigKey = nil
	startWatcher()
	runSync(true)
end

function onEnable()
	captureSavedWallpaper()
	startWatcher()
	lastWallpaperId = nil
	runSync(true)
end

function onIpc(event, _payload)
	if event == "sync" then
		lastWallpaperId = nil
		runSync(true)
	elseif event == "refresh" then
		runSync(false)
	elseif event == "suspend" then
		noctalia.state.set(SUSPEND_KEY, true)
	elseif event == "resume" then
		noctalia.state.set(SUSPEND_KEY, false)
	elseif event == "toggle" then
		noctalia.state.set(SUSPEND_KEY, not isSuspended())
	elseif event == "status" then
		publish()
	end
end

function onExit(_signal, reason)
	if reason == "reload" then
		return
	end
	restoreYield()
	restoreWallpaper()
end

captureSavedWallpaper()
startWatcher()
runSync(false)
