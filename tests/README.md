# tests/

Off-line (out-of-game) verification that runs on any machine with Python — no
game needed.

## test_projection_mock.py

Loads the **real** `gamedata/scripts/sound_vision_projection.script` into an
embedded LuaJIT (via `lupa`), replaces the X-Ray globals (`device`, `vector`,
`game`, `level`, the log) with mocks, and checks the module against an
independently re-implemented reference of the engine's `world2ui` math
(xray-monolith, `level_script.cpp`).

What it pins down:

- **PC behavior does not change**: when `game.world2ui` answers, calibration
  locks onto it on the first probe and every on-screen coordinate matches the
  old implementation exactly (scenario A).
- **The mobile fallback is mathematically equivalent to the engine**: the
  manual Lua projection calibrated from `ui2world` rays (or from
  `device().fov` + aspect) reproduces the engine's own UI_BASE 1024×768
  coordinates to within rounding (scenarios B, C).
- Degradation is safe and honest: a dead projection path returns `nil`
  without crashing and says so in the log (scenario D); the sentinel
  `{-9999,0}` of `game.world2ui` is never mistaken for a point (E); a
  resolution change recalibrates the fov path (F).
- Edge pinning (left/right/up/behind-the-back sides, `ev.side` bookkeeping)
  is identical on every path.

Run:

```bash
pip install lupa
python3 tests/test_projection_mock.py
```

31 checks; a non-zero exit code means a failure. Regression rule: any change
to `sound_vision_projection.script` must keep this suite green — especially
scenario A, which is the contract that PC players' behavior never changes.
