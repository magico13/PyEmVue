"""Interactive outlet control test.

Lists the outlets on the account and requires an explicit selection before
any outlet is toggled, so outlets that are not safe to control are never
touched by accident.
"""

import sys

from pyemvue.pyemvue import PyEmVue


def main() -> None:
    vue = PyEmVue()
    logged_in = vue.login(token_storage_file="keys.json")
    print("Logged in?", logged_in)
    print()

    if not logged_in:
        raise SystemExit("Login failed")

    devices = vue.get_devices()
    outlets, chargers = vue.get_devices_status(devices)

    for device in devices:
        print(device.device_gid, device.manufacturer_id, device.model, device.firmware)
        if device.outlet:
            print("Found an outlet! On?", device.outlet.outlet_on)
        if device.ev_charger:
            print(
                f"Found an EV Charger! On? {device.ev_charger.charger_on} "
                f"Charge rate: {device.ev_charger.charging_rate}A/"
                f"{device.ev_charger.max_charging_rate}A"
            )
        for chan in device.channels:
            print(
                "\t",
                chan.device_gid,
                chan.name,
                chan.channel_num,
                chan.channel_multiplier,
            )

    if not outlets:
        print("No outlets discovered.")
        return

    print(f"\nDiscovered {len(outlets)} outlets:")
    for outlet in outlets:
        state = "on" if outlet.outlet_on else "off"
        print(f"  gid {outlet.device_gid}  (currently {state})")

    print("\nSelect outlets to toggle by gid (comma-separated), or 'q' to quit.")
    selection = input("> ").strip()
    if selection.lower() == "q":
        return

    try:
        selected_gids = {int(gid) for gid in selection.split(",") if gid.strip()}
    except ValueError:
        raise SystemExit("Invalid selection; gids must be numbers.")

    selected = [o for o in outlets if o.device_gid in selected_gids]
    unknown = selected_gids - {o.device_gid for o in outlets}
    if unknown:
        raise SystemExit(f"Unknown outlet gids: {', '.join(map(str, sorted(unknown)))}")
    if not selected:
        raise SystemExit("No outlets selected.")

    print("\nAbout to toggle these outlets:")
    for outlet in selected:
        print(
            f"  gid {outlet.device_gid}  "
            f"({'on' if outlet.outlet_on else 'off'} -> "
            f"{'off' if outlet.outlet_on else 'on'})"
        )
    confirm = input("Type 'yes' to proceed: ").strip().lower()
    if confirm != "yes":
        print("Aborted; no outlets were changed.")
        return

    originals = {outlet.device_gid: outlet.outlet_on for outlet in selected}
    try:
        for outlet in selected:
            print(f"Toggling gid {outlet.device_gid}...")
            vue.update_outlet(outlet, on=not outlet.outlet_on)
    finally:
        print("\nRestoring original states...")
        for outlet in selected:
            vue.update_outlet(outlet, on=originals[outlet.device_gid])
            print(f"  gid {outlet.device_gid} restored to {originals[outlet.device_gid]}")

    # Verify against a fresh status fetch.
    fresh_outlets, _ = vue.get_devices_status(devices)
    fresh_by_gid = {o.device_gid: o.outlet_on for o in fresh_outlets}
    ok = all(fresh_by_gid.get(gid) == state for gid, state in originals.items())
    print(
        "\nVerification:",
        "all outlets match their original states" if ok else "MISMATCH!",
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
