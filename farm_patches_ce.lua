--==============================================================================
--  farm_patches_ce.lua  --  runtime (RAM-only) version of the two farm patches
--
--  Applies, to the RUNNING game only (the SOVIET64.exe file is NOT touched):
--    [area]      Building.fMineQualityOfSource = field area x100
--                (one 2-byte operand tweak: reads [field+0xE30] instead of +0xDF8)
--    [fertility] Building.fCurrentProduction   = field fertility fraction
--                (detour + allocated code cave calling the game's own
--                 GetFieldFertility; non-FIELD buildings keep the original value)
--
--  Both are located by unique byte signatures, so this survives most game
--  updates (or fails loudly instead of patching the wrong place).
--  Everything vanishes when the game exits -- re-run after each launch.
--
--  HOW TO USE (Cheat Engine 7.x):
--    1. Start the game, start Cheat Engine.
--    2. In CE: Memory View -> Tools -> Lua Engine (or main menu Table ->
--       Show Cheat Table Lua Script).
--    3. Paste this whole file into the Lua Engine and press Execute.
--       It attaches to SOVIET64.exe and applies both patches.
--    4. In game, run the farm_area_exact script on an open farm window.
--
--  Manual controls (type in the Lua Engine after loading once):
--    farm_apply()     -- apply both patches
--    farm_restore()   -- undo both patches (RAM back to vanilla)
--    farm_status()    -- report what state the game memory is in
--
--  NOTE: if you (or farm_patches.py) already patched the exe FILE, the
--  vanilla signatures won't be found and this script will tell you so --
--  the values are then already exposed and there is nothing to do.
--==============================================================================

local PROCESS = "SOVIET64.exe"

-- signatures (identical to farm_patches.py) ---------------------------------
local SIG_AREA_VANILLA = "8B 89 F8 0D 00 00 89 08"                          -- mov ecx,[rcx+DF8]; mov [rax],ecx
local SIG_AREA_PATCHED = "8B 89 30 0E 00 00 89 08"                          -- mov ecx,[rcx+E30]; mov [rax],ecx
local SIG_FERT_VANILLA = "48 8B 8C 24 98 00 00 00 8B 89 DC 0D 00 00 89 08" -- mov rcx,[rsp+98]; mov ecx,[rcx+DDC]; mov [rax],ecx
local SIG_FERT_CAVE    = "48 8B 94 24 98 00 00 00 50 48 8B 82 18 03 00 00" -- first bytes of our cave (present when patched)

-- auto-assembler scripts -----------------------------------------------------
-- [area] swap the source offset of fMineQualityOfSource: 0xDF8 -> 0xE30
local AA_AREA = [[
[ENABLE]
aobscanmodule(areaSite, SOVIET64.exe, 8B 89 F8 0D 00 00 89 08)
registersymbol(areaSite)
areaSite:
  db 8B 89 30 0E 00 00 89 08

[DISABLE]
areaSite:
  db 8B 89 F8 0D 00 00 89 08
unregistersymbol(areaSite)
]]

-- [fertility] detour the fCurrentProduction fill into a cave that, for FIELDs
-- (type [[bld+318]+360] == 8), calls GetFieldFertility(field, useFertilizer=1)
-- and stores the returned fraction; anything else keeps the original value.
local AA_FERT = [[
[ENABLE]
aobscanmodule(fertSite, SOVIET64.exe, 48 8B 8C 24 98 00 00 00 8B 89 DC 0D 00 00 89 08)
aobscanmodule(fertFn,   SOVIET64.exe, 48 8B C4 48 89 48 08 48 81 EC A8 00 00 00)
alloc(cave, 256, fertSite)
label(notField)
label(store)
label(returnHere)
registersymbol(fertSite)

cave:
  mov rdx,[rsp+98]            // the building object (same slot the original code read)
  push rax                    // rax = destination float slot; keep it across the call
  mov rax,[rdx+318]
  test rax,rax
  je notField
  cmp dword ptr [rax+360],8   // building type 8 = FIELD
  jne notField
  sub rsp,28                  // shadow space (push above keeps 16-byte alignment)
  xor ecx,ecx                 // arg1 unused
  mov r8d,1                   // useFertilizer = 1
  call fertFn                 // -> xmm0 = fertility fraction (1.0 = 100%)
  add rsp,28
  jmp store
notField:
  movss xmm0,[rdx+0DDC]       // original source of fCurrentProduction
store:
  pop rax
  movss [rax],xmm0
  jmp returnHere

fertSite:
  jmp cave
  db 90 90 90 90 90 90 90 90 90 90 90   // pad the remaining 11 of 16 bytes

returnHere:

[DISABLE]
fertSite:
  db 48 8B 8C 24 98 00 00 00 8B 89 DC 0D 00 00 89 08
unregistersymbol(fertSite)
dealloc(cave)
]]

--==============================================================================

FARM_PATCH_STATE = FARM_PATCH_STATE or { area = nil, fert = nil }

local function attach()
  local pid = getProcessIDFromProcessName(PROCESS)
  if pid == nil then
    print("[!] " .. PROCESS .. " is not running -- start the game first.")
    return false
  end
  if getOpenedProcessID() ~= pid then
    if not openProcess(PROCESS) then
      print("[!] could not attach to " .. PROCESS)
      return false
    end
  end
  return true
end

-- count occurrences of a byte pattern anywhere in the attached process
local function sigCount(aob)
  local res = AOBScan(aob)
  if res == nil then return 0 end
  local n = res.Count
  res.destroy()
  return n
end

local function applyOne(name, src)
  if FARM_PATCH_STATE[name] then
    print("[" .. name .. "] already applied in this session -- skipped")
    return
  end
  local ok, disableInfo = autoAssemble(src)
  if ok then
    FARM_PATCH_STATE[name] = disableInfo
    print("[" .. name .. "] applied")
  else
    print("[" .. name .. "] FAILED -- vanilla signature not found.")
  end
end

local function restoreOne(name, src)
  if not FARM_PATCH_STATE[name] then
    print("[" .. name .. "] was not applied by this session -- nothing to undo")
    return
  end
  local ok = autoAssemble(src, FARM_PATCH_STATE[name])
  if ok then
    FARM_PATCH_STATE[name] = nil
    print("[" .. name .. "] restored to vanilla")
  else
    print("[" .. name .. "] restore FAILED (?) -- restart the game to be safe")
  end
end

function farm_status()
  if not attach() then return end
  local function report(name, vanilla, patched)
    local v, p = sigCount(vanilla), sigCount(patched)
    if v == 1 and p == 0 then print("[" .. name .. "] vanilla (not applied)")
    elseif v == 0 and p >= 1 then print("[" .. name .. "] PATCHED (this script, or the exe file was patched)")
    else print("[" .. name .. "] UNRECOGNISED (vanilla sig x" .. v .. ", patched sig x" .. p .. ") -- game update? do not patch")
    end
  end
  report("area",      SIG_AREA_VANILLA, SIG_AREA_PATCHED)
  report("fertility", SIG_FERT_VANILLA, SIG_FERT_CAVE)
end

function farm_apply()
  if not attach() then return end
  -- refuse anything ambiguous before touching memory
  if sigCount(SIG_AREA_VANILLA) > 1 or sigCount(SIG_FERT_VANILLA) > 1 then
    print("[!] a signature matched more than once -- new game build? aborting.")
    return
  end
  applyOne("area", AA_AREA)
  applyOne("fert", AA_FERT)
  print("done. In game: open a farm window and run the farm area script.")
  print("(patches live in RAM only -- gone on game exit, exe file untouched)")
end

function farm_restore()
  if not attach() then return end
  restoreOne("fert", AA_FERT)
  restoreOne("area", AA_AREA)
end

-- run on load ----------------------------------------------------------------
print("=== farm patches (RAM-only) ===")
farm_status()
farm_apply()
