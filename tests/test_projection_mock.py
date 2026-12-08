#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mock test for gamedata/scripts/sound_vision_projection.script (v2.9.4).

Runs the real projection module in an embedded Lua (LuaJIT 5.1 via `lupa`)
against mock X-Ray globals and an independently re-implemented reference of
the engine's world->UI math. Verifies the projection path chain:

    game.world2ui (PC path, must stay untouched)
      -> level.world2ui / world2ui_with_depth (namespace fallback)
      -> manual Lua projection (ui2world rays calibration, then fov)

Scenarios:
    A - PC: game.world2ui answers immediately (bit-for-bit old behavior)
    B - mobile port: every world2ui returns nil, level.ui2world works
        -> manual calibration by rays; in-frame output must equal the
        engine's own formula exactly
    C - mobile port: no ui2world, device().fov/width/height available
        -> manual calibration by fov
    D - everything dead: no projection path -> nil, no crash, clear log
    E - game.world2ui returns the {-9999,0} sentinel, level.world2ui works
    F - resolution change after an fov calibration -> aspect recalculated

Run:  pip install lupa && python3 tests/test_projection_mock.py
(31 checks; exits non-zero on failure.)
"""
import math
import os
import sys
import lupa

MOD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "gamedata", "scripts", "sound_vision_projection.script")

# ---------------- reference math (Python, independent of the module) --------
def norm(x, y, z):
    l = math.sqrt(x * x + y * y + z * z)
    return x / l, y / l, z / l

fx, fy, fz = norm(0.3, 0.1, 1.0)
hl = math.sqrt(fx * fx + fz * fz)
rx, ry, rz = fz / hl, 0.0, -fx / hl          # camera "right" (same as pin math)
ux = fy * rz - fz * ry                        # cross(F, R) -> "up"
uy = fz * rx - fx * rz
uz = fx * ry - fy * rx
FOV_V = 75.0
W0, H0 = 2400.0, 1080.0
TANV = math.tan(math.radians(FOV_V / 2))
ASPECT0 = W0 / H0
TANH0 = TANV * ASPECT0
CAM = (100.0, 200.0, 300.0)

def w2ui_ref(px, py, pz, tanh=TANH0):
    """Engine contract (xray-monolith level_script.cpp): NDC from the full
    transform, sentinel {-9999,0} for behind-camera / out-of-frame, output
    in UI_BASE space 1024x768, top-left origin: x=(1+ndc.x)*512, y=(1-ndc.y)*384."""
    dx, dy, dz = px - CAM[0], py - CAM[1], pz - CAM[2]
    zf = dx * fx + dy * fy + dz * fz
    if zf <= 0.001:
        return None
    u = dx * rx + dz * rz
    v = dx * ux + dy * uy + dz * uz
    nx, ny = (u / zf) / tanh, (v / zf) / TANV
    if abs(nx) > 1 or abs(ny) > 1:
        return None
    return (1 + nx) * 512, (1 - ny) * 384

P_CENTER = tuple(CAM[i] + (fx, fy, fz)[i] * 10 for i in range(3))
P_RIGHT = tuple(CAM[i] + (fx, fy, fz)[i] * 10 + (rx, ry, rz)[i] * 1.5 for i in range(3))
P_OFFR = tuple(CAM[i] + (fx, fy, fz)[i] * 10 + (rx, ry, rz)[i] * 20 for i in range(3))
P_OFFL = tuple(CAM[i] + (fx, fy, fz)[i] * 10 - (rx, ry, rz)[i] * 20 for i in range(3))
P_UP = tuple(CAM[i] + (fx, fy, fz)[i] * 10 + (ux, uy, uz)[i] * 15 for i in range(3))
P_BEHIND = tuple(CAM[i] - (fx, fy, fz)[i] * 10 for i in range(3))

# pin expectations (screen 1024x768, margin 40)
HW, HH = 512 - 40, 384 - 40
EXP_OFFR = (512 + 20 * (HW / 20), 384.0, True)          # X=20, Y=0
EXP_OFFL = (512 - 20 * (HW / 20), 384.0, True)          # X=-20
EXP_UP = (512.0, 384 - 15 * (HH / 15), True)            # X=0, Y=15
EXP_BEHIND = (512 + 1.0 * (HW / 1.0), 384.0, True)      # X = s*side = 1

FAILS = []

def check(name, got, want, tol=0.5):
    if isinstance(want, tuple):
        ok = (got is not None and len(got) == len(want) and all(
            (abs(g - w) <= tol) if isinstance(w, float) and g is not None else g == w
            for g, w in zip(got, want)))
    else:
        ok = got is not None and abs(got - want) <= tol
    status = "OK " if ok else "FAIL"
    if not ok:
        FAILS.append((name, got, want))
    print(f"  [{status}] {name}: got={got} want={want}")

def log_has(lua, pattern):
    text = lua.eval('table.concat(logs, "\\n")')
    ok = pattern in text
    status = "OK " if ok else "FAIL"
    if not ok:
        FAILS.append((f"log:{pattern}", "<absent>", pattern))
    print(f"  [{status}] log ~ '{pattern}'")

# ---------------- Lua prelude: mock X-Ray environment ----------------
PRELUDE = """
logs = {}
-- журнал пишется только при включённой отладке (mc.debug_logs, как в MCM)
_G.sound_vision_config = { mc = { debug_logs = true } }
_G.sound_vision_log = {
    force = function(tag, fmt, ...)
        local args = {...}
        local ok, msg = pcall(string.format, fmt, unpack(args))
        if not ok then msg = "FMT-ERR: " .. tostring(fmt) end
        logs[#logs + 1] = tostring(msg)
    end,
    rate = function(key, ms) return true end,
}
function mkvec() return { x = 0, y = 0, z = 0,
    set = function(self, a, b, c) self.x = a; self.y = b; self.z = c; return self end }
end
function vector() return mkvec() end
function vector2() return { x = 0, y = 0,
    set = function(self, a, b) self.x = a; self.y = b; return self end }
end
tg_now = 0
function time_global() return tg_now end
"""

# engine mock: world point -> UI 1024x768 (the xray-monolith contract)
ENGINE_LUA = """
CAM = mkvec():set(100, 200, 300)
function eng_w2ui(p)
    local dx, dy, dz = p.x - CAM.x, p.y - CAM.y, p.z - CAM.z
    local zf = dx*{fx} + dy*{fy} + dz*{fz}
    if zf <= 0.001 then return {{ x = -9999, y = 0 }} end
    local u = dx*{rx} + dz*{rz}
    local v = dx*{ux} + dy*{uy} + dz*{uz}
    local nx = (u/zf)/{tanh}
    local ny = (v/zf)/{tanv}
    if math.abs(nx) > 1 or math.abs(ny) > 1 then return {{ x = -9999, y = 0 }} end
    return {{ x = (1+nx)*512, y = (1-ny)*384 }}
end
function eng_ui2world(ux, uy)
    local nx = ux/512 - 1
    local ny = 1 - uy/384
    local dx = {fx} + {rx}*nx*{tanh} + {ux}*ny*{tanv}
    local dy = {fy} + 0*nx*{tanh} + {uy}*ny*{tanv}
    local dz = {fz} + {rz}*nx*{tanh} + {uz}*ny*{tanv}
    return {{ x = CAM.x + dx*20, y = CAM.y + dy*20, z = CAM.z + dz*20 }}, 0
end
""".format(fx=repr(fx), fy=repr(fy), fz=repr(fz), rx=repr(rx), rz=repr(rz),
           ux=repr(ux), uy=repr(uy), uz=repr(uz), tanh=repr(TANH0), tanv=repr(TANV))

DEV_PLAIN = 'DEV = { cam_pos = mkvec():set(100, 200, 300), cam_dir = mkvec():set(%r, %r, %r) }\nfunction device() return DEV end\n' % (fx, fy, fz)
DEV_FULL = DEV_PLAIN + 'DEV.fov = 75; DEV.width = 2400; DEV.height = 1080\n'

SETUP_A = ENGINE_LUA + DEV_PLAIN + """
game = { world2ui = function(v, a, b) return eng_w2ui(v) end }
level = nil
"""
SETUP_B = ENGINE_LUA + DEV_PLAIN + """
game = { world2ui = function(v, a, b) return nil end }
level = { world2ui = function(v, a, b) return nil end,
    ui2world = function(p) return eng_ui2world(p.x, p.y) end }
"""
SETUP_C = ENGINE_LUA + DEV_FULL + """
game = { world2ui = function(v, a, b) return nil end }
level = nil
"""
SETUP_D = ENGINE_LUA + DEV_PLAIN + """
game = { world2ui = function(v, a, b) return nil end }
level = nil
"""
SETUP_E = ENGINE_LUA + DEV_PLAIN + """
game = { world2ui = function(v, a, b) return { x = -9999, y = 0 } end }
level = { world2ui = function(v, a, b) return eng_w2ui(v) end }
"""

def make_lua():
    for pkg in ("lupa.luajit20", "lupa.lua51"):
        try:
            mod = __import__(pkg, fromlist=["LuaRuntime"])
            return mod.LuaRuntime(), pkg
        except ImportError:
            continue
    return lupa.LuaRuntime(), "lua5.5"

def run(name, setup):
    lua, pkg = make_lua()
    print(f"== {name} (runtime: {pkg}) ==")
    lua.execute(PRELUDE)
    lua.execute(setup)
    lua.execute(open(MOD, encoding="utf-8").read())
    proj = lua.globals().sound_vision_projection
    proj.probe()
    return lua, proj

def to_s(proj, p, ev=None):
    return proj.to_screen(p[0], p[1], p[2], ev)

# ---------------- scenario A: PC ----------------
lua, proj = run("A: PC (game.world2ui works)", SETUP_A)
check("A center", to_s(proj, P_CENTER), (*w2ui_ref(*P_CENTER), False))
check("A right in-frame", to_s(proj, P_RIGHT), (*w2ui_ref(*P_RIGHT), False))
check("A pin right", to_s(proj, P_OFFR), EXP_OFFR)
check("A pin left", to_s(proj, P_OFFL), EXP_OFFL)
check("A pin up", to_s(proj, P_UP), EXP_UP)
check("A pin behind", to_s(proj, P_BEHIND), EXP_BEHIND)
cx, cy = proj.screen_bounds()
check("A bounds cx", cx, 512)
check("A bounds cy", cy, 384)
log_has(lua, "engine cal ok (game.world2ui): cx=512.0 cy=384.0 s=1")
ev = lua.eval("{}")
to_s(proj, P_OFFR, ev)
check("A ev.side right", float(ev["side"]), 1.0)
ev2 = lua.eval("{}")
to_s(proj, P_OFFL, ev2)
check("A ev.side left", float(ev2["side"]), -1.0)

# ---------------- scenario B: mobile port, manual rays calibration ----------------
lua, proj = run("B: port (world2ui nil, ui2world alive)", SETUP_B)
check("B right in-frame (equals engine!)", to_s(proj, P_RIGHT), (*w2ui_ref(*P_RIGHT), False))
log_has(lua, "manual cal ok via ui2world: kx=1.71 ky=0.77")
check("B pin right", to_s(proj, P_OFFR), EXP_OFFR)
check("B pin behind", to_s(proj, P_BEHIND), EXP_BEHIND)
log_has(lua, "dump: level.ui2world(vector2) -> point ok")

# ---------------- scenario C: mobile port, manual fov calibration ----------------
lua, proj = run("C: port (fov calibration)", SETUP_C)
check("C right in-frame", to_s(proj, P_RIGHT), (*w2ui_ref(*P_RIGHT), False))
log_has(lua, "manual cal ok via fov: fov=75 aspect=2.22 kx=1.71 ky=0.77")
check("C pin up", to_s(proj, P_UP), EXP_UP)

# ---------------- scenario D: everything dead ----------------
lua, proj = run("D: nothing works", SETUP_D)
r = to_s(proj, P_RIGHT)
if isinstance(r, tuple) and all(v is None for v in r):
    r = None
status = "OK " if r is None else "FAIL"
if r is not None:
    FAILS.append(("D to_screen", r, None))
print(f"  [{status}] D to_screen -> nil: got={r}")
log_has(lua, "manual cal fov fail")
log_has(lua, "все пути проекции недоступны")

# ---------------- scenario E: sentinel from game.*, level.* alive ----------------
lua, proj = run("E: game.world2ui gives sentinel, level.world2ui alive", SETUP_E)
check("E center", to_s(proj, P_CENTER), (*w2ui_ref(*P_CENTER), False))
log_has(lua, "engine cal ok (level.world2ui)")

# ---------------- scenario F: resolution change (fov path re-reads aspect) ------
lua, proj = run("F: reset + new aspect", SETUP_C)
to_s(proj, P_RIGHT)                       # calibration with the original aspect
lua.execute("tg_now = 10000; DEV.width = 1920; DEV.height = 1080")
proj.reset()
tan_h2 = TANV * (1920.0 / 1080.0)
check("F right after reset (new aspect)", to_s(proj, P_RIGHT), (*w2ui_ref(*P_RIGHT, tanh=tan_h2), False))
log_has(lua, "manual cal ok via fov: fov=75 aspect=1.78")

print()
if FAILS:
    print(f"TOTAL: {len(FAILS)} FAILURES")
    for name, got, want in FAILS:
        print(f"  - {name}: got={got} want={want}")
    sys.exit(1)
print("TOTAL: all checks passed")
