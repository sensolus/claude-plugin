#!/usr/bin/env python3
"""
Bulk-fetch shock events for a Sensolus organisation or specific devices.

Shock events capture physical impacts detected by the device's accelerometer,
including the force magnitude, duration, and axis of the shock.

Uses POST /api/v2/devices/data/aggregated/shock_event which returns data
for many devices in a single request.

Usage — org-wide:
    python3 fetch_shock_events.py \
        --api-key "YOUR_KEY" \
        --org-id 1234 \
        --from-date "2026-02-20" \
        --to-date "2026-03-22" \
        --output /tmp/shock_output

Usage — specific devices:
    python3 fetch_shock_events.py \
        --api-key "YOUR_KEY" \
        --serials ABC123 DEF456 \
        --from-date "2026-03-01" \
        --to-date "2026-03-22" \
        --output /tmp/shock_output

Outputs:
    <output>/devices.json        — device objects (only when using --org-id)
    <output>/shock_events.json   — {serial: [shock_points]} for all devices
    <output>/summary.json        — compact stats (force, duration, orientation, etc.)

Each data point contains:
    averageForce       — average force of the shock impact (int)
    shockDuration      — duration of the shock event (int)
    shockSamples       — array of individual shock sample values
    shockOrientation   — axis of the shock: ABSOLUTE, X_AXIS, Y_AXIS, Z_AXIS
    time               — message timestamp (ISO-8601)
    insertTime         — when the platform received it
    seqNbr             — sequence number
"""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta


# ---------------------------------------------------------------------------
# Common helpers (shared pattern across all fetch scripts)
# ---------------------------------------------------------------------------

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


def fetch_data_batch(api_key: str, serials: list, data_type: str,
                     from_iso: str, to_iso: str, base_url: str,
                     limit: int = 1000, per_device_from: dict = None) -> tuple:
    """
    Fetch aggregated data for a batch of devices using
    POST /api/v2/devices/data/aggregated/{data_type}.

    Returns:
        (results, skipped_serials, truncated_info)
    """
    if per_device_from is None:
        per_device_from = {}

    url = (f"{base_url}/api/v2/devices/data/aggregated/{data_type}"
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

            is_truncated = item.get('truncated') or len(points) >= limit
            if is_truncated:
                last_time = points[-1].get('time', '')
                truncated_info[serial] = last_time

    return results, skipped_serials, truncated_info


def fetch_all_data(api_key: str, serials: list, data_type: str,
                   from_iso: str, to_iso: str, base_url: str,
                   batch_size: int = 50, limit: int = 1000) -> dict:
    """
    Fetch aggregated data for all given serials, handling skipped and truncated
    responses automatically.
    """
    all_data = {}
    remaining = list(serials)
    per_device_from = {}
    round_num = 0
    max_rounds = 500

    while remaining and round_num < max_rounds:
        round_num += 1
        batch = remaining[:batch_size]
        remaining = remaining[batch_size:]

        results, skipped, truncated = fetch_data_batch(
            api_key, batch, data_type, from_iso, to_iso, base_url, limit, per_device_from
        )

        for serial, points in results.items():
            if serial in all_data:
                all_data[serial].extend(points)
            else:
                all_data[serial] = points

        if skipped:
            remaining = skipped + remaining

        for serial, last_time in truncated.items():
            try:
                dt = datetime.fromisoformat(last_time.replace('+0000', '+00:00'))
                new_from = (dt + timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
            except (ValueError, AttributeError):
                new_from = last_time
            per_device_from[serial] = new_from
            remaining = [serial] + remaining

        total_points = sum(len(pts) for pts in all_data.values())
        print(f"  Round {round_num}: {len(all_data)} devices with data, "
              f"{total_points} total points, {len(remaining)} remaining"
              f"{f' (skipped {len(skipped)}, truncated {len(truncated)})' if skipped or truncated else ''}",
              flush=True)

    return all_data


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


# ---------------------------------------------------------------------------
# Shock-specific summary
# ---------------------------------------------------------------------------

def build_summary(data: dict) -> dict:
    """Build a compact summary of shock event data."""
    total_events = sum(len(pts) for pts in data.values())

    orientations = Counter()
    forces = []
    durations = []

    for serial, points in data.items():
        for pt in points:
            orient = pt.get('shockOrientation', 'unknown')
            orientations[orient] += 1
            if pt.get('averageForce') is not None:
                forces.append(pt['averageForce'])
            if pt.get('shockDuration') is not None:
                durations.append(pt['shockDuration'])

    # Top devices by shock count
    device_counts = {s: len(pts) for s, pts in data.items()}
    top_devices = dict(sorted(device_counts.items(), key=lambda x: -x[1])[:20])

    summary = {
        "total_shock_events": total_events,
        "devices_with_shocks": len(data),
        "orientation_breakdown": dict(orientations.most_common()),
        "top_devices_by_shock_count": top_devices,
    }

    if forces:
        summary["average_force_stats"] = {
            "min": min(forces),
            "max": max(forces),
            "mean": round(sum(forces) / len(forces), 1),
        }
    if durations:
        summary["shock_duration_stats"] = {
            "min": min(durations),
            "max": max(durations),
            "mean": round(sum(durations) / len(durations), 1),
        }

    return summary


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Bulk-fetch Sensolus shock events (shock_event)")

    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--org-id", help="Organisation ID — fetch for all devices in this org")
    source.add_argument("--serials", nargs='+', help="Specific device serial(s)")

    parser.add_argument("--api-key", required=True, help="Sensolus API key or JWT token")
    parser.add_argument("--from-date", required=True, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--to-date", required=True, help="End date (YYYY-MM-DD)")
    parser.add_argument("--output", required=True, help="Output directory path")
    parser.add_argument("--batch-size", type=int, default=50, help="Devices per API batch (default: 50)")
    parser.add_argument("--limit", type=int, default=1000, help="Max points per device per request (max: 1000)")
    parser.add_argument("--base-url", default="https://cloud.sensolus.com/rest", help="API base URL")
    parser.add_argument("--installed-only", action="store_true", default=True,
                        help="Skip READY_FOR_USE devices (only with --org-id)")
    args = parser.parse_args()

    os.makedirs(args.output, exist_ok=True)
    from_iso = f"{args.from_date}T00:00:00Z"
    to_iso = f"{args.to_date}T23:59:59Z"

    serials, devices = resolve_serials(args)

    if devices:
        with open(os.path.join(args.output, "devices.json"), 'w') as f:
            json.dump(devices, f)
        print(f"  Saved devices to {args.output}/devices.json")

    print(f"\nFetching shock_event data for {len(serials)} devices "
          f"({args.from_date} to {args.to_date})...")

    all_data = fetch_all_data(
        args.api_key, serials, "shock_event", from_iso, to_iso,
        args.base_url, batch_size=args.batch_size, limit=args.limit
    )

    data_path = os.path.join(args.output, "shock_events.json")
    with open(data_path, 'w') as f:
        json.dump(all_data, f)

    summary = build_summary(all_data)
    summary["data_type"] = "shock_event"
    summary["date_range"] = {"from": args.from_date, "to": args.to_date}
    if args.org_id:
        summary["org_id"] = args.org_id
        summary["total_devices_in_org"] = len(devices)
    else:
        summary["serials"] = serials

    with open(os.path.join(args.output, "summary.json"), 'w') as f:
        json.dump(summary, f, indent=2)

    total_events = sum(len(pts) for pts in all_data.values())
    print(f"\n{'='*50}")
    print(f"SUMMARY (shock_event)")
    print(f"{'='*50}")
    print(json.dumps(summary, indent=2))
    print(f"\nAll data saved to: {args.output}/")
    if devices:
        print(f"  devices.json       — {len(devices)} devices")
    print(f"  shock_events.json  — {len(all_data)} devices with shocks, {total_events} total events")
    print(f"  summary.json       — compact stats")


if __name__ == "__main__":
    main()
