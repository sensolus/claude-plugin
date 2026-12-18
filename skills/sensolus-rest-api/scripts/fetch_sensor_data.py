#!/usr/bin/env python3
"""
Bulk-fetch BLE sensor data (sensor_data_ext) for a Sensolus organisation or
specific devices.

Devices can have multiple sensor channels (e.g. 2x temperature) distinguished
by bleIndex. Each data point includes raw measurement values and optionally a
mapped state (e.g. OPEN/CLOSED).

Uses POST /api/v2/devices/data/aggregated/sensor_data_ext which returns data
for many devices in a single request.

Usage — org-wide:
    python3 fetch_sensor_data.py \
        --api-key "YOUR_KEY" \
        --org-id 1234 \
        --from-date "2026-02-20" \
        --to-date "2026-03-22" \
        --output /tmp/sensor_output

Usage — specific devices:
    python3 fetch_sensor_data.py \
        --api-key "YOUR_KEY" \
        --serials ABC123 DEF456 \
        --from-date "2026-03-01" \
        --to-date "2026-03-22" \
        --output /tmp/sensor_output

Outputs:
    <output>/devices.json      — device objects (only when using --org-id)
    <output>/sensor_data.json  — {serial: [data_points]} for all devices
    <output>/summary.json      — compact stats (channels, types, states, etc.)

Each data point contains:
    bleIndex          — sensor channel index (0-7), different index = different channel
    bleType           — sensor type: temperature, humidity, switchState, presence,
                        eventcount, orientation, pir, iaq, unknown, none
    bleMeasurement    — primary measurement value (float)
    originalValue     — raw unprocessed value (float)
    smoothedValue     — smoothed/filtered value (float)
    bleState          — mapped state string (e.g. "OPEN", "CLOSED") — may be empty
    sensorName        — human-readable sensor name
    time              — message timestamp (ISO-8601)
    insertTime        — when the platform received it
    seqNbr            — sequence number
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

            # Detect truncation: either via the explicit flag, or when the
            # API returns exactly `limit` points (a strong signal that the
            # response was cut short and there is more data to fetch).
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
    max_rounds = 500  # safety limit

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
# Sensor-specific summary
# ---------------------------------------------------------------------------

def build_summary(data: dict) -> dict:
    """Build a compact summary of sensor data, grouped by channel."""
    total_points = sum(len(pts) for pts in data.values())

    type_counts = Counter()
    channel_counts = Counter()   # "bleType[bleIndex]" -> point count
    state_counts = Counter()     # "bleType:state" -> count
    devices_per_channel = {}     # "bleType[bleIndex]" -> device count

    for serial, points in data.items():
        device_channels = set()
        for pt in points:
            ble_type = pt.get('bleType', 'unknown')
            ble_index = pt.get('bleIndex', 0)
            key = f"{ble_type}[{ble_index}]"

            type_counts[ble_type] += 1
            channel_counts[key] += 1
            device_channels.add(key)

            state = pt.get('bleState')
            if state:
                state_counts[f"{ble_type}:{state}"] += 1

        for ch in device_channels:
            devices_per_channel[ch] = devices_per_channel.get(ch, 0) + 1

    return {
        "total_data_points": total_points,
        "devices_with_data": len(data),
        "sensor_type_breakdown": dict(type_counts.most_common()),
        "channel_breakdown": dict(channel_counts.most_common()),
        "devices_per_channel": devices_per_channel,
        "state_values": dict(state_counts.most_common(30)),
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Bulk-fetch Sensolus BLE sensor data (sensor_data_ext)")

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

    print(f"\nFetching sensor_data_ext for {len(serials)} devices "
          f"({args.from_date} to {args.to_date})...")

    all_data = fetch_all_data(
        args.api_key, serials, "sensor_data_ext", from_iso, to_iso,
        args.base_url, batch_size=args.batch_size, limit=args.limit
    )

    data_path = os.path.join(args.output, "sensor_data.json")
    with open(data_path, 'w') as f:
        json.dump(all_data, f)

    summary = build_summary(all_data)
    summary["data_type"] = "sensor_data_ext"
    summary["date_range"] = {"from": args.from_date, "to": args.to_date}
    if args.org_id:
        summary["org_id"] = args.org_id
        summary["total_devices_in_org"] = len(devices)
    else:
        summary["serials"] = serials

    with open(os.path.join(args.output, "summary.json"), 'w') as f:
        json.dump(summary, f, indent=2)

    total_points = sum(len(pts) for pts in all_data.values())
    print(f"\n{'='*50}")
    print(f"SUMMARY (sensor_data_ext)")
    print(f"{'='*50}")
    print(json.dumps(summary, indent=2))
    print(f"\nAll data saved to: {args.output}/")
    if devices:
        print(f"  devices.json     — {len(devices)} devices")
    print(f"  sensor_data.json — {len(all_data)} devices with data, {total_points} total points")
    print(f"  summary.json     — compact stats")


if __name__ == "__main__":
    main()
