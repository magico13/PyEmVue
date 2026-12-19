# PLAN — Simulator live-fidelity work

> **Temporary working plan.** Committed so this can be picked up on another
> machine. Safe to delete before merging to master.

## Goal

Make the FastAPI simulator (`simulator/`) match the real Emporia API's response
shapes for the routes and fields the library (`pyemvue/`) parses, so the
simulator is a faithful stand-in for live testing. Fix the
`command_acknowledged` and error-envelope divergences, add missing routes,
update docs, and add tests.

## Where things stand

- **Repo:** `magico13/PyEmVue`
- **Branch:** `feat/simulator-live-fidelity` (branched from master `4fe6283`)
- **State:** all changes committed on this branch (tests green, ruff clean).
  **Not pushed yet** — the maintainer pushes himself.
- **Tests:** `175 passed, 5 skipped` (172 baseline + 3 new). **Ruff clean.**

Changed files:

| File | What changed |
|------|--------------|
| `simulator/simulator_state.py` | peak-demand config state + getters/setters; `get_chart_usage`; `get_current_month_peak_demand`; `command_acknowledged=None`; device-list & status fidelity fields; enriched nested `evCharger` dict |
| `simulator/main.py` | `/AppAPI` dispatch on `apiMethod`; error envelope `{error_code, error_message, user_message}`; peak-demand GET/POST routes |
| `simulator/models.py` | `PeakDemandConfigRequest` |
| `tests/test_simulator_v1_e2e.py` | 401 + ack assertions updated; 3 new tests (peak-demand routes, AppAPI dispatch, status/device-list fidelity) |
| `api_docs.md` | added "Error responses"; plug-toggle ack-null + eventual-consistency notes |
| `docs/simulator.md` | coverage bullets + intentional-fidelity-difference note |

## Done

- `command_acknowledged` returns `null` on success (matches live).
- Error envelope matches live: `{"error_code": "OTHER", "error_message": ..., "user_message": null}`.
- Peak-demand routes: `GET /customers/peak-demand`, `GET/POST /customers/energy-monitor/peak-demand` (both `/v1/...` and legacy aliases). Config payload has **no** `enabled` key (matches live).
- `/AppAPI` dispatches on `apiMethod`: `getCurrentMonthPeakDemand`, `getChartUsage`, default device-list usages.
- Device-list fidelity fields: `utility_rate_gid`, `utility_rate_mods`, `buyback_rate_cents_per_kwh`, `net_metering`, `disabled_since`, `generation_only`, `combined_vue`, `primary_vue_device_id`, and the `evse_*` hardware fields.
- Status fidelity fields: `monitors` list, `thermostats`/`appliances`/`vehicles`, evse/outlet energy-management keys; dropped the `loads` key.
- Nested `evCharger` dict enriched with `evse_model`/`evse_branding`/`evse_power_source`/`evse_color`/`evse_gun_type`/`invite2charge_code`/`breaker_pin`/`primary_vehicle_brand`/`power_smart_*` so the library's nested-preferred parsing picks them up.
- **Vehicle routes removed** — user deprioritized vehicles (possibly deprecated in the Emporia API).

## Left to do (in priority order)

1. **Rigorous live-vs-simulator shape comparison.** The earlier comparison was
   only in working context and was never persisted. A first pass reported "0
   divergences" but was **too lenient**: it collapsed each list to its first
   element (so only the first device's shape was compared) and hardcoded
   `deviceGid=1000`. Needs a rigorous re-run that:
   - merges the **union of keys across all list elements** (a key on any
     element counts),
   - tracks the **set of types** per path (not just first type),
   - breaks device-list / status routes down **per `device_type`**,
   - uses **real live device gids** discovered from `/v1/customers/devices`
     (not hardcoded),
   - is **read-only** (GET only) and prints **shapes only, never values**
     (PII-safe: names, addresses, GIDs, circuit names, usage values).
   A scratch checker lived at `/tmp/compare_shapes.py` (machine-local; recreate
   if gone). Re-run against live with `keys.json` present.
2. **Fix any divergences** the rigorous comparison surfaces, so the simulator
   matches live where reasonable.
3. **Clean up** the `/tmp` probe scripts (`capture_schemas.py`, `probe2–6.py`,
   `dbg.py`, `verify_routes.py`, `compare_shapes.py`) — they are machine-local
   scratch and should not be committed.
4. **Confirm** `vehicles/v2/settings` is intentionally skipped (it only returns
   `{"status": ...}` live; vehicles deprioritized).
5. **Review the diff and push.** The maintainer pushes himself.

## Verified live-API facts (read-only, earlier this session)

- `command_acknowledged` is **null** on success.
- Error envelope: `{"error_code": "OTHER", "error_message": ..., "user_message": null}` (also used for 401).
- `/customers/energy-monitor/peak-demand` GET has **no `enabled` key** (only `device_id`, `demand_goal_kwatts`, `loads`).
- `/vehicles/v2/settings` returns only `{"status": ...}`.
- Live EVSE device-list values: `evse_model` "Classic", `evse_branding` "EMPORIA", `evse_power_source` "NEMA", `evse_color` "WHITE", `evse_gun_type` "J1772", `breaker_pin` present, `power_smart_upgraded` false, `invite2charge_code` null.
- Live 401 with a garbage token returns the same error envelope.

## Simulator quirks (cause of earlier test failures)

- Legacy `/customers/devices` returns the **old pydantic model** (no
  `device_type`); the V1 shape with `device_type` is at `/v1/customers/devices`.
- `SimulatorDevice.channels` is a **list** of `SimulatorChannel`
  (`channelNum`, `channelMultiplier`, `channelTypeGid`), **not** a dict keyed by
  channel num.
- Library `VueDevice.from_json_dictionary` parses `ev_charger` from the nested
  `js["evCharger"]` dict if present, **else** from the flat entry. The simulator
  emits both; the library reads the nested one, so flat `evse_*` fields are
  ignored unless also present in the nested dict (now fixed).
- `VueDeviceChannel` (library) has `.device_gid` and `.channel_num` (needed by
  `get_chart_usage`).
- The monitor's mains usage `1000_1,2,3` is seeded at module load
  (`set_channel_1min_watts(1000, "1,2,3", 85 * 240)` → 0.34 kWh/min).

## Environment & commands (machine-local; recreate on a new machine)

- `keys.json` (repo root, **gitignored**) holds live tokens for read-only
  testing. `vue.login(token_storage_file="keys.json")` refreshes them; a raw
  `requests` call with a stored `access_token` 401s once expired.
- Recreate the venv: `python -m venv /tmp/pev-venv && /tmp/pev-venv/bin/pip install -e . pytest ruff fastapi uvicorn httpx` (adjust to `pyproject.toml` extras).
- Tests: `/tmp/pev-venv/bin/python -m pytest tests/ -q -p no:warnings` → expect `175 passed, 5 skipped`.
- Lint: `/tmp/pev-venv/bin/python -m ruff check simulator/ tests/ pyemvue/`.
- Live tests (optional, credential-gated): see `docs/live-tests.md` and
  `tests/test_live_api.py` (`PYEMVUE_LIVE_TESTS=1` + token env vars).

## Standing constraints

- **No commits/pushes without explicit consent** (maintainer reviews and pushes).
- Prefer GitHub MCP for reads.
- **Live writes need one-by-one approval;** all reads are fine.
- **≥1s settle waits before re-reads apply to LIVE tests only,** never the simulator.
- **PII-safe output in committed files** — names, addresses, timezones, GIDs,
  and circuit names are sensitive; circuit names reveal info about a home.
- Vehicles are low priority / possibly deprecated — dropped.