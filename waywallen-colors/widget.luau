--!nonstrict
-- Waywallen Colors bar widget: displays sync status, toggles pause on left
-- click, forces immediate re-sync on right click, opens plugin settings on
-- middle click.

local STATUS_KEY = "waywallen-colors.status"
local SUSPEND_KEY = "waywallen-colors.suspend"
local SYNC_REQ_KEY = "waywallen-colors.sync-request"

local function glyphName()
	local configured = noctalia.getConfig("glyph")
	if type(configured) == "string" and configured ~= "" then
		return configured
	end
	return "palette"
end

local function formatTooltip(status)
	if type(status) ~= "table" then
		return "Waywallen Colors: waiting for service"
	end
	local lines = {}
	if status.suspended then
		table.insert(lines, "Waywallen Colors: paused")
	elseif status.state == "syncing" then
		table.insert(lines, "Waywallen Colors: syncing...")
	elseif status.state == "error" then
		table.insert(lines, "Waywallen Colors: error")
		if type(status.error) == "string" and status.error ~= "" then
			table.insert(lines, status.error)
		end
	elseif status.state == "synced" then
		local title = (type(status.name) == "string" and status.name ~= "") and status.name or ("#" .. tostring(status.wallpaper_id or "?"))
		table.insert(lines, "Waywallen Colors: " .. title)
		local meta = {}
		if type(status.type) == "string" and status.type ~= "" then
			table.insert(meta, status.type)
		end
		if type(status.source) == "string" and status.source ~= "" then
			table.insert(meta, status.source)
		end
		if (tonumber(status.width) or 0) > 0 and (tonumber(status.height) or 0) > 0 then
			table.insert(meta, tostring(status.width) .. "x" .. tostring(status.height))
		end
		if #meta > 0 then
			table.insert(lines, table.concat(meta, " | "))
		end
	else
		table.insert(lines, "Waywallen Colors: waiting")
	end
	table.insert(lines, "L-click: pause/resume | R-click: sync | M-click: settings")
	return table.concat(lines, "\n")
end

local function refresh(status)
	barWidget.setGlyph(glyphName())
	barWidget.setTooltip(formatTooltip(status))

	if type(status) ~= "table" then
		barWidget.setColor("on_surface")
		return
	end

	if status.suspended or status.state == "error" then
		barWidget.setColor("error")
	elseif status.state == "syncing" then
		barWidget.setColor("secondary")
	elseif status.state == "synced" then
		barWidget.setColor("primary")
	else
		barWidget.setColor("on_surface")
	end
end

function onClick()
	local paused = noctalia.state.get(SUSPEND_KEY) == true
	noctalia.state.set(SUSPEND_KEY, not paused)
end

function onRightClick()
	if noctalia.state.get(SUSPEND_KEY) == true then
		noctalia.state.set(SUSPEND_KEY, false)
	else
		local seq = tonumber(noctalia.state.get(SYNC_REQ_KEY)) or 0
		noctalia.state.set(SYNC_REQ_KEY, seq + 1)
	end
end

function onMiddleClick()
	if type(noctalia.openSettings) == "function" then
		noctalia.openSettings()
	end
end

noctalia.state.watch(STATUS_KEY, refresh)
refresh(noctalia.state.get(STATUS_KEY))
