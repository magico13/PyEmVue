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
- **State:** shape-fidelity work **complete** (uncommitted — the maintainer
  reviews and pushes himself). Live-vs-simulator divergences reduced from
  **410 → 76 → 53 → 31**. Every remaining line is VEHICLE (no simulator
  vehicle; SmartCar deprecated), DEFERRED (nested-Vue topology the simulator
  doesn't model), INTENTIONAL STATE (active EVSE session / configured solar
  window the simulator seeds), or a SAMPLING ARTIFACT. See
  `TRIAGE-simulator-shape-divergences.md` for the per-row resolution record and
  the "Realistic-data fidelity wave (v11 → v12)" section.
- **Tests:** `176 passed, 5 skipped`. **Ruff check clean** (`ruff format`
  diffs are pre-existing at baseline — deliberately not reformatted).
- **PR #131** (open, `lucienve`, docs-only on `readme.md`) was fetched and
  its diff applied onto this working tree — it applies cleanly on top of the
  vehicle deprecation warning (no hunk overlap) and is complementary: it fixes
  the vehicle-status example (`get_vehicle_status(vehicle.vehicle_gid)` +
  `None` guard) and the `stream.listen()` async-iterator example. Both fixes
  verified against the code (`stream.listen` is an async generator;
  `get_vehicle_status` takes an int gid). If #131 merges to master first,
  this branch's readme changes still merge cleanly.

Changed files (this branch, across both work waves):

| File | What changed |
|------|--------------|
| `simulator/simulator_state.py` | peak-demand config state + getters/setters; `get_chart_usage`; `get_current_month_peak_demand`; `command_acknowledged=None`; device-list & status fidelity fields; legacy `/customers/devices/status` rebuilt to live's camelCase shape (`batteries`/`devicesConnected`/`evChargers`/`loads`/`outlets`) while V1 status stays snake_case-only; V1 device list trimmed to live's flat key set (nested `evCharger`/`ev_charger` dicts dropped, `channel_num` off channels); evses/outlets payloads rebuilt to live's key set (`_parent_channel_num_to_int` helper, `energy_managements_configured: []`); usages/timeseries key sets aligned (`attribute`/`percentage`/`raw_usage`/`included_in_total_usage`); evse/control nested-only with `local_pcs_status` + `status.subtext_type`; `unavailable` monitor flag drives `unavailable_monitors` |
| `simulator/main.py` | `/AppAPI` dispatch on `apiMethod`; error envelope `{error_code, error_message, user_message}`; peak-demand GET/POST routes; legacy vs V1 status route split; seeds a second monitor (Gid 1006, `unavailable=True`) |
| `simulator/models.py` | `PeakDemandConfigRequest`; `SimulatorCustomer.actor`; `SimulatorChannel.channelId`/`mergedChannelId`; `SimulatorDevice.combinedVue`/`primaryVueGid`/`unavailable` (excluded from serialization); `SimulatorLocationInformation.primaryVehicle`/`primaryVehicleBrand` (dropped `hotTub`/`swimmingPool`); `SimulatorLocationProperties.utilityRateMods` (dropped `zipCode`); `StatusResponse` removed |
| `tests/test_simulator_v1_e2e.py` | 401 + ack assertions; peak-demand/AppAPI/fidelity tests; status URL switched to `/v1/customers/devices/status`; EVSE flat-fallback expectations (`max_charging_rate == 48`); monitor/device-count updates for the seeded Garage monitor |
| `tests/test_v1_evse_session.py` | flat vs nested EVSE parse coverage (nested `evCharger` still wins when present) |
| `api_docs.md` | added "Error responses"; plug-toggle ack-null + eventual-consistency notes; vehicle-endpoint deprecation warning (SmartCar discontinued Feb 2024) at the top of the Legacy API section + cross-ref on the `device_gid: 0` note |
| `readme.md` | vehicle-section deprecation warning; PR #131's doc fixes applied on top (vehicle-status example passes `vehicle.vehicle_gid` + guards `None`; `stream.listen()` shown as an async iterator) |
| `docs/simulator.md` | coverage bullets + fidelity notes |

## Done

Wave 1 (earlier):

- `command_acknowledged` returns `null` on success (matches live).
- Error envelope matches live: `{"error_code": "OTHER", "error_message": ..., "user_message": null}`.
- Peak-demand routes: `GET /customers/peak-demand`, `GET/POST /customers/energy-monitor/peak-demand` (both `/v1/...` and legacy aliases). Config payload has **no** `enabled` key (matches live).
- `/AppAPI` dispatches on `apiMethod`: `getCurrentMonthPeakDemand`, `getChartUsage`, default device-list usages.
- **Vehicle routes removed** — user deprioritized vehicles; later **confirmed**
  deprecated: Emporia discontinued the SmartCar EV integration in Feb 2024
  (help article 13297125), so the vehicle API surface is legacy-only.

Wave 2 (shape-fidelity, per triage; V1 endpoints first, legacy second):

- Legacy `/customers/devices/status` rebuilt as its own route with live's
  camelCase shape (`batteries`, `devicesConnected`, `evChargers` UI fields,
  `loads`, `outlets`); V1 `/v1/customers/devices/status` stays snake_case-only
  (no camelCase aliases, no `loads`).
- Legacy `/customers/devices` keys corrected: `combinedVue`/`primaryVueGid`,
  channel `channelId`/`mergedChannelId`, `utilityRateMods` replacing
  `zipCode`, `primaryVehicle`/`primaryVehicleBrand` replacing
  `hotTub`/`swimmingPool`.
- V1 device list: nested `evCharger`/`ev_charger` dicts dropped (flat
  `load_gid` + `evse_*` hardware fields only, matching live); `channel_num`
  removed from channels; `energy_managements_configured: []`.
- `/v1/devices/evses` and `/v1/devices/outlets` rebuilt to live's key set with
  the `{success, error}` envelope; `parent_channel_num` normalized to int.
- V1 usages/timeseries key sets aligned with live (`attribute`, `percentage`,
  `raw_usage`, `included_in_total_usage` on timeseries points).
- `/v1/customers/evse/control`: flat mirrors and `device_id` removed (live is
  nested-only); `local_pcs_status` and `status.subtext_type` added.
- `/v1/customers/devices/channels`: `linked_devices: []` added.
- `/v1/customers/excess-generation`: one seeded monitor (Gid 1006,
  `unavailable=True`, excluded from serialization) appears in
  `unavailable_monitors`, matching live's str-element list.
- `/customers` carries the `actor` envelope.
- Library flat-EVSE fallback covered by parse tests (nested `evCharger` still
  wins when present).

Wave 3 (realistic-data fidelity, v11 → v12; 53 → 31 divergences):

- Read-only value probes (`/tmp/probe_values*.py`) captured live ground truth;
  the simulator's *values* (not just shapes) were aligned to it:
  `peakDemandDollarPerKw: null`; `locationInformation` populated on monitors /
  most plugs / EVSEs and `null` on the offline plug (with `primaryVehicle`
  keys omitted on non-EVSEs); `combinedVue: "None"` on monitors; net metering
  (`NET_METERING` + `buyback_rate_cents_per_kwh: 4.2`) on devices/sites and
  `primary_vehicle_brand: "TESLA"` on EVSEs; sites carry `timezone` only.
- One offline plug (1003) and the unavailable monitor (1006) exercise the
  offline branch: `offlineSince`/`offline_since` rendered as **prose** in the
  legacy `devicesConnected` and V1 `devices_connected` list, **ISO 8601** in
  the V1 `outlets`/`evses`/`monitors` lists (`_format_prose_time` + a
  `field_serializer`).
- Nested channel `sub_type` (`Smart Outlet` / `EV Charger`); usages
  `raw_usage: null` on nested channels and monitor Mains/TotalUsage/Balance,
  offline device `usage: null` + `percentage: 0.0`; timeseries `attribute`
  `null` for normal points and `"MISSING"` for no-data points.

## Left to do (in priority order)

1. ~~**Rigorous live-vs-simulator shape comparison.**~~ **DONE** — see
   `TRIAGE-simulator-shape-divergences.md` (410 raw divergences classified
   FIX/DATA/VEHICLE/UNVERIFIABLE/ACCEPT, with a suggested work order).
   Original notes kept below for context. The earlier comparison was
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
2. ~~**Fix any divergences** the rigorous comparison surfaces.~~ **DONE** —
   all FIX rows resolved (comparator v10: 76 lines) and the realistic-data
   fidelity wave applied (v12: 31 lines). Remaining lines are VEHICLE,
   DEFERRED (nested-Vue topology), INTENTIONAL STATE (active EVSE session /
   configured solar window), or a SAMPLING ARTIFACT — none are simulator bugs.
3. **Clean up** the `/tmp` probe scripts (`capture_schemas.py`, `probe2–6.py`,
   `dbg.py`, `verify_routes.py`, `compare_shapes.py`) — they are machine-local
   scratch and should not be committed.
4. ~~**Confirm** `vehicles/v2/settings` is intentionally skipped.~~ **DONE** —
   dedicated read-only probe captured all three vehicle shapes (see
   `TRIAGE-simulator-shape-divergences.md` → "Vehicle endpoint shapes"). Live
   `vehicles/v2/settings` returns only `{"status": "Unavailable"}` — SmartCar
   was discontinued Feb 2024, so the populated `settings` shape is permanently
   unverifiable. Decision: **no vehicle routes in the simulator**; the library
   keeps `get_vehicles`/`get_vehicle_status` for existing SmartCar users only.
5. **Add a nested-Vue device (deferred — next fidelity pass).** The live
   account nests a second Vue monitor under the root monitor's Mains channel
   (monitor-in-monitor); the simulator has no nested Vue, which is the source
   of the two remaining `/v1/customers/devices/channels` divergences
   (`nested_devices[].channels[].sub_type` / `...parent_channel_id`). Seed a
   Vue parented under the root's Mains channel with its own `Mains*` channels
   (`sub_type: null`, `parent_channel_id: "Mains"`) and nest the EVSE/plugs
   under it. Full topology details and rationale in
   `TRIAGE-simulator-shape-divergences.md` → "To-add next time".
6. **Review the diff and push.** The maintainer pushes himself.

## Verified live-API facts (read-only, earlier this session)

- `command_acknowledged` is **null** on success. Re-verified live 2026-12-19
  with an approved MyPlug toggle experiment: the key exists (null) in both
  `GET /v1/customers/devices/status` snapshots and `PUT
  /v1/customers/devices/settings` responses; the plug was restored to its
  original state. It is a real Emporia field, not a local invention — but it
  is never `true`. `set_outlet_state` (sync + async) previously coerced it
  with `bool()`, so the ack element was always `False`; it now passes the
  raw value through (`true`/`false`/`null`, typed `Optional[bool]`). The
  `outlets` snapshot remains the source of truth for the new state.
- Error envelope: `{"error_code": "OTHER", "error_message": ..., "user_message": null}` (also used for 401).
- `/customers/energy-monitor/peak-demand` GET has **no `enabled` key** (only `device_id`, `demand_goal_kwatts`, `loads`).
- **SmartCar (Emporia's EV integration) was discontinued February 2024** (app
  3.8.0): existing EVs added before Feb 6, 2024 keep access, no new EVs can be
  added (source: help.emporiaenergy.com article 13297125). This explains the
  `{"status": "Unavailable"}` vehicle-status response — the feed is sunset, so
  the populated `settings` shape is unobservable on any account. Vehicle API
  surface is deprecated; simulator will not add vehicle routes.
- `/vehicles/v2/settings?vehicleGid={gid}` returns only `{"status": "Unavailable"}`
  for this account's SmartCar vehicle (no `settings` object); `customers/vehicles`
  is a bare list with camelCase keys (`vehicleGid`, `vendor`, `apiId`,
  `displayName`, `make`, `model`, `year`, `loadGid`, plus null
  `latitudeLongitude`/`parentChannelNum`/`parentDeviceGid`/`timeZone`/
  `utilityRateGid`/`utilityRateMods`). Full capture in the TRIAGE doc.
- Live EVSE device-list values: `evse_model` "Classic", `evse_branding` "EMPORIA", `evse_power_source` "NEMA", `evse_color` "WHITE", `evse_gun_type` "J1772", `breaker_pin` present, `power_smart_upgraded` false, `invite2charge_code` null.
- Live 401 with a garbage token returns the same error envelope.

## Simulator quirks (cause of earlier test failures)

- Legacy `/customers/devices` returns the **old pydantic model** (no
  `device_type`); the V1 shape with `device_type` is at `/v1/customers/devices`.
- `SimulatorDevice.channels` is a **list** of `SimulatorChannel`
  (`channelNum`, `channelMultiplier`, `channelTypeGid`), **not** a dict keyed by
  channel num.
- Library `VueDevice.from_json_dictionary` parses `ev_charger` from the nested
  `js["evCharger"]` dict if present, **else** from the flat entry. The V1
  device list now emits **only** the flat entry (matching live); the flat
  fallback defaults `charger_on=True`, `max_charging_rate=48`, rates 0, and is
  covered by `tests/test_v1_evse_session.py` (which also confirms a populated
  nested dict still wins when present).
- `VueDeviceChannel` (library) has `.device_gid` and `.channel_num` (needed by
  `get_chart_usage`).
- The monitor's mains usage `1000_1,2,3` is seeded at module load
  (`set_channel_1min_watts(1000, "1,2,3", 85 * 240)` → 0.34 kWh/min).

## Environment & commands (machine-local; recreate on a new machine)

- `keys.json` (repo root, **gitignored**) holds live tokens for read-only
  testing. `vue.login(token_storage_file="keys.json")` refreshes them; a raw
  `requests` call with a stored `access_token` 401s once expired.
- Recreate the venv: `python -m venv /tmp/pev-venv && /tmp/pev-venv/bin/pip install -e . pytest ruff fastapi uvicorn httpx` (adjust to `pyproject.toml` extras).
- Tests: `/tmp/pev-venv/bin/python -m pytest tests/ -q -p no:warnings` → expect `176 passed, 5 skipped`.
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