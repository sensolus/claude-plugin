#!/usr/bin/env python3
"""
Bulk-fetch location histories for a Sensolus organisation or specific devices.

Uses the multi-device endpoint POST /api/v2/devices/data/aggregated/location
which returns data for many devices in a single request. The API may return
devices as `skipped` (not processed — re-request them in a follow-up batch)
or `truncated` (only partial data returned — slide the time window forward
and fetch the remainder).

Usage — org-wide:
    python3 fetch_org_locations.py \
        --api-key "YOUR_KEY" \
        --org-id 1234 \
        --from-date "2026-02-20" \
        --to-date "2026-03-22" \
        --output /tmp/locations_output \
        --batch-size 50

Usage — specific devices:
    python3 fetch_org_locations.py \
        --api-key "YOUR_KEY" \
        --serials ABC123 DEF456 GHI789 \
        --from-date "2026-03-01" \
        --to-date "2026-03-22" \
        --output /tmp/locations_output

Outputs:
    <output>/devices.json     — all devices in the org (only when using --org-id)
    <output>/locations.json   — {serial: [location_point, ...]} for all devices with history
    <output>/summary.json     — quick stats for context window (device counts, location totals, etc.)
"""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone


def api_call(method: str, url: str, body: str = None, timeout: int = 60) -> dict | list:
    """Make an API call via curl and return parsed JSON."""
    cmd = ['curl', '-s', '--max-time', str(timeout)]
    if method == 'POST':
        cmd += ['-X', 'POST', url, '-H', 'Content-Type: application/json']
        if body:
            cmd += ['-d', body]
    else:
        cmd.append(url)

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"curl failed (exit {result.returncode}): {result.stderr}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"Invalid JSON response: {result.stdout[:500]}")


def fetch_devices(api_key: str, org_id: str, base_url: str) -> list:
    """Fetch all devices in an org using byFilter with ORGANISATION filter, handling pagination."""
    url = f"{base_url}/api/v2/devices/byFilter?apiKey={api_key}"
    all_devices = []
    start_index = 0
    batch_size = 500

    while True:
        payload = json.dumps({
            "maxResults": batch_size,
            "startIndex": start_index,
            "filter": {
                "type": "ORGANISATION",
                "ids": [str(org_id)]
            }
        })
        data = api_call('POST', url, payload)
        batch = data if isinstance(data, list) else data.get('data', [])
        if not isinstance(batch, list):
            print(f"  ERROR: Unexpected response type: {type(batch)}", file=sys.stderr)
            break

        all_devices.extend(batch)
        print(f"  Devices: fetched {len(all_devices)} (batch={len(batch)}, startIndex={start_index})", flush=True)

        if len(batch) < batch_size:
            break
        start_index += batch_size

    return all_devices


def fetch_locations_batch(api_key: str, serials: list, from_iso: str, to_iso: str,
                          base_url: str, limit: int = 1000,
                          per_device_from: dict = None) -> tuple:
    """
    Fetch location history for a batch of devices using
    POST /api/v2/devices/data/aggregated/location.

    Returns:
        (results, skipped_serials, truncated_info)
        - results: dict {serial: [location_points]}
        - skipped_serials: list of serials the API skipped entirely
        - truncated_info: dict {serial: last_time_received} for devices with truncated data
    """
    if per_device_from is None:
        per_device_from = {}

    url = (f"{base_url}/api/v2/devices/data/aggregated/location"
           f"?apiKey={api_key}&timeFilter=byMessageTime&limit={limit}")

    body = []
    for s in serials:
        entry = {"serial": s, "to": to_iso}
        entry["from"] = per_device_from.get(s, from_iso)
        body.append(entry)

    data = api_call('POST', url, json.dumps(body), timeout=120)

    results = {}
    skipped_serials = []
    truncated_info = {}

    for item in data:
        serial = item.get('serial')
        if not serial:
            continue

        if item.get('skipped'):
            skipped_serials.append(serial)
            continue

        points = item.get('data') or []
        if points:
            results[serial] = points

            # Detect truncation: either via the explicit flag, or when the
            # API returns exactly `limit` points (a strong signal that the
            # response was cut short and there is more data to fetch).
            is_truncated = item.get('truncated') or len(points) >= limit
            if is_truncated:
                last_time = points[-1].get('time', '')
                truncated_info[serial] = last_time

    return results, skipped_serials, truncated_info


def fetch_all_locations(api_key: str, serials: list, from_iso: str, to_iso: str,
                        base_url: str, batch_size: int = 50, limit: int = 1000) -> dict:
    """
    Fetch location history for all given serials, handling skipped and truncated
    responses automatically.

    Returns: dict {serial: [all_location_points]}
    """
    all_locations = {}
    remaining = list(serials)
    per_device_from = {}
    round_num = 0
    max_rounds = 500  # safety limit to avoid infinite loops

    while remaining and round_num < max_rounds:
        round_num += 1
        batch = remaining[:batch_size]
        remaining = remaining[batch_size:]

        results, skipped, truncated = fetch_locations_batch(
            api_key, batch, from_iso, to_iso, base_url, limit, per_device_from
        )

        # Merge results
        for serial, points in results.items():
            if serial in all_locations:
                all_locations[serial].extend(points)
            else:
                all_locations[serial] = points

        # Re-queue skipped devices at the front
        if skipped:
            remaining = skipped + remaining

        # Re-queue truncated devices with slid time window
        for serial, last_time in truncated.items():
            try:
                dt = datetime.fromisoformat(last_time.replace('+0000', '+00:00'))
                new_from = (dt + timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
            except (ValueError, AttributeError):
                new_from = last_time

            per_device_from[serial] = new_from
            remaining = [serial] + remaining

        total_with_data = len(all_locations)
        total_points = sum(len(pts) for pts in all_locations.values())

        print(f"  Round {round_num}: {total_with_data} devices with data, "
              f"{total_points} total points, {len(remaining)} remaining"
              f"{f' (skipped {len(skipped)}, truncated {len(truncated)})' if skipped or truncated else ''}",
              flush=True)

    return all_locations


def build_summary(devices: list, locations: dict) -> dict:
    """Build a compact summary suitable for printing to context window."""
    installed = [d for d in devices if d.get('status') != 'READY_FOR_USE']
    status_counts = dict(Counter(d.get('status') for d in devices))

    with_history = sum(1 for locs in locations.values() if locs)
    total_points = sum(len(locs) for locs in locations.values())

    source_counts = dict(Counter(d.get('lastLocationSource') for d in installed if d.get('lastLocationSource')))
    activity_counts = dict(Counter(d.get('lastActivity') for d in installed if d.get('lastActivity')))

    return {
        "total_devices": len(devices),
        "installed_devices": len(installed),
        "status_breakdown": status_counts,
        "devices_with_location_history": with_history,
        "devices_without_location_history": len(installed) - with_history,
        "total_location_points": total_points,
        "location_source_breakdown": source_counts,
        "activity_breakdown": activity_counts,
    }


def build_summary_serials_only(locations: dict) -> dict:
    """Build a compact summary when only serials were provided (no device objects)."""
    total_points = sum(len(locs) for locs in locations.values())

    source_counts = Counter()
    for pts in locations.values():
        for pt in pts:
            src = pt.get('source')
            if src:
                source_counts[src] += 1

    return {
        "serials_queried": len(locations),
        "devices_with_location_history": sum(1 for locs in locations.values() if locs),
        "total_location_points": total_points,
        "location_source_breakdown": dict(source_counts.most_common()),
    }


def resolve_serials(args) -> tuple:
    """Resolve device serials from --org-id or --serials. Returns (serials, devices_or_None)."""
    if args.org_id:
        print(f"Fetching devices for org {args.org_id}...")
        devices = fetch_devices(args.api_key, args.org_id, args.base_url)
        print(f"  Total: {len(devices)} devices")

        if args.installed_only:
            target = [d for d in devices if d.get('status') != 'READY_FOR_USE']
            print(f"  Using {len(target)} installed devices "
                  f"(skipping {len(devices) - len(target)} READY_FOR_USE)")
        else:
            target = devices

        return [d['serial'] for d in target], devices
    else:
        print(f"Using {len(args.serials)} specified serial(s): {', '.join(args.serials)}")
        return args.serials, None


def main():
    parser = argparse.ArgumentParser(description="Bulk-fetch Sensolus device locations")

    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--org-id", help="Organisation ID — fetch for all devices in this org")
    source.add_argument("--serials", nargs='+', help="Specific device serial(s)")

    parser.add_argument("--api-key", required=True, help="Sensolus API key or JWT token")
    parser.add_argument("--from-date", required=True, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--to-date", required=True, help="End date (YYYY-MM-DD)")
    parser.add_argument("--output", required=True, help="Output directory path")
    parser.add_argument("--batch-size", type=int, default=50,
                        help="Devices per API batch (default: 50). Lower if you see many skipped devices.")
    parser.add_argument("--limit", type=int, default=1000,
                        help="Max location points per device per request (API max: 1000)")
    parser.add_argument("--base-url", default="https://cloud.sensolus.com/rest", help="API base URL")
    parser.add_argument("--installed-only", action="store_true", default=True,
                        help="Only fetch locations for installed devices (skip READY_FOR_USE)")
    args = parser.parse_args()

    os.makedirs(args.output, exist_ok=True)

    from_iso = f"{args.from_date}T00:00:00Z"
    to_iso = f"{args.to_date}T23:59:59Z"

    serials, devices = resolve_serials(args)

    if devices:
        devices_path = os.path.join(args.output, "devices.json")
        with open(devices_path, 'w') as f:
            json.dump(devices, f)
        print(f"  Saved to {devices_path}")

    print(f"\nFetching locations for {len(serials)} devices "
          f"({args.from_date} to {args.to_date})...")

    all_locations = fetch_all_locations(
        args.api_key, serials, from_iso, to_iso,
        args.base_url, batch_size=args.batch_size, limit=args.limit
    )

    locations_path = os.path.join(args.output, "locations.json")
    with open(locations_path, 'w') as f:
        json.dump(all_locations, f)
    print(f"  Saved to {locations_path}")

    # Build and save summary
    if devices:
        summary = build_summary(devices, all_locations)
        summary["org_id"] = args.org_id
    else:
        summary = build_summary_serials_only(all_locations)
        summary["serials"] = serials

    summary["date_range"] = {"from": args.from_date, "to": args.to_date}

    summary_path = os.path.join(args.output, "summary.json")
    with open(summary_path, 'w') as f:
        json.dump(summary, f, indent=2)

    print(f"\n{'='*50}")
    print(f"SUMMARY")
    print(f"{'='*50}")
    print(json.dumps(summary, indent=2))
    print(f"\nAll data saved to: {args.output}/")
    if devices:
        print(f"  devices.json   — {len(devices)} devices")
    print(f"  locations.json  — {len(all_locations)} devices with location history, "
          f"{summary.get('total_location_points', 0)} total points")
    print(f"  summary.json    — compact stats")


if __name__ == "__main__":
    main()
