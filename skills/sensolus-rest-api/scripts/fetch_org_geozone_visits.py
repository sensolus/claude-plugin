#!/usr/bin/env python3
"""
Bulk-fetch geozone visits for a Sensolus organisation or specific devices.

Uses POST /api/v2/geozonevisits/byFilter with an ORGANISATION or STRING device
filter to retrieve visits across devices in one paginated query.

Usage — org-wide:
    python3 fetch_org_geozone_visits.py \
        --api-key "YOUR_KEY" \
        --org-id 1234 \
        --from-date "2026-03-01" \
        --to-date "2026-03-22" \
        --output /tmp/visits_output

Usage — specific devices:
    python3 fetch_org_geozone_visits.py \
        --api-key "YOUR_KEY" \
        --serials ABC123 DEF456 \
        --from-date "2026-03-01" \
        --to-date "2026-03-22" \
        --output /tmp/visits_output

Outputs:
    <output>/visits.json   — all geozone visits [{visitId, geozoneId, geozoneName, serial, ...}]
    <output>/summary.json  — quick stats (total visits, top geozones, top devices, etc.)
"""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter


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


def fetch_geozone_visits_by_org(api_key: str, org_id: str, from_iso: str, to_iso: str,
                                base_url: str, page_size: int = 2000) -> list:
    """
    Fetch all geozone visits for an organisation using POST /api/v2/geozonevisits/byFilter.
    """
    url = f"{base_url}/api/v2/geozonevisits/byFilter?apiKey={api_key}"
    all_visits = []
    start_index = 0
    total_count = None

    while True:
        payload = json.dumps({
            "from": from_iso,
            "to": to_iso,
            "maxResults": page_size,
            "startIndex": start_index,
            "deviceFilter": {
                "type": "ORGANISATION",
                "ids": [str(org_id)]
            }
        })

        data = api_call('POST', url, payload, timeout=120)

        if total_count is None:
            total_count = data.get('count', 0)
            print(f"  Total visits to fetch: {total_count}", flush=True)

        visits = data.get('data', [])
        if not visits:
            break

        all_visits.extend(visits)
        start_index += len(visits)

        print(f"  Fetched {len(all_visits)}/{total_count} visits", flush=True)

        if len(all_visits) >= total_count:
            break

    return all_visits


def fetch_geozone_visits_by_serial(api_key: str, serial: str, from_iso: str, to_iso: str,
                                   base_url: str) -> list:
    """
    Fetch geozone visits for a single device using GET /api/v2/geozonevisits/{serial}.
    """
    url = (f"{base_url}/api/v2/geozonevisits/{serial}"
           f"?apiKey={api_key}&from={from_iso}&to={to_iso}")
    data = api_call('GET', url, timeout=60)

    # Response can be a list directly or wrapped in {data: [...]}
    if isinstance(data, list):
        return data
    return data.get('data', [])


def fetch_geozone_visits_by_serials(api_key: str, serials: list, from_iso: str, to_iso: str,
                                    base_url: str) -> list:
    """
    Fetch geozone visits for multiple specific devices, one at a time.
    """
    all_visits = []
    for i, serial in enumerate(serials):
        print(f"  Fetching visits for {serial} ({i+1}/{len(serials)})...", flush=True)
        visits = fetch_geozone_visits_by_serial(api_key, serial, from_iso, to_iso, base_url)
        all_visits.extend(visits)
        print(f"    → {len(visits)} visits", flush=True)
    return all_visits


def build_summary(visits: list) -> dict:
    """Build a compact summary suitable for printing to context window."""
    geozone_counts = Counter(v.get('geozoneName', 'Unknown') for v in visits)
    device_counts = Counter(v.get('serial', 'Unknown') for v in visits)

    # Collect all unique geozone tags
    tag_counts = Counter()
    for v in visits:
        for tag in v.get('tags', []):
            tag_counts[tag.get('name', 'Unknown')] += 1

    # Active visits (no exit time yet)
    active = sum(1 for v in visits if not v.get('exitTime'))

    return {
        "total_visits": len(visits),
        "active_visits": active,
        "completed_visits": len(visits) - active,
        "unique_geozones": len(geozone_counts),
        "unique_devices": len(device_counts),
        "top_geozones": dict(geozone_counts.most_common(20)),
        "top_devices": dict(device_counts.most_common(20)),
        "geozone_tags": dict(tag_counts.most_common(20)),
    }


def main():
    parser = argparse.ArgumentParser(description="Bulk-fetch Sensolus geozone visits")

    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--org-id", help="Organisation ID — fetch visits for all devices in this org")
    source.add_argument("--serials", nargs='+', help="Specific device serial(s)")

    parser.add_argument("--api-key", required=True, help="Sensolus API key or JWT token")
    parser.add_argument("--from-date", required=True, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--to-date", required=True, help="End date (YYYY-MM-DD)")
    parser.add_argument("--output", required=True, help="Output directory path")
    parser.add_argument("--page-size", type=int, default=2000,
                        help="Results per page for org queries (default/max: 2000)")
    parser.add_argument("--base-url", default="https://cloud.sensolus.com/rest", help="API base URL")
    args = parser.parse_args()

    os.makedirs(args.output, exist_ok=True)

    from_iso = f"{args.from_date}T00:00:00Z"
    to_iso = f"{args.to_date}T23:59:59Z"

    # Fetch visits
    if args.org_id:
        print(f"Fetching geozone visits for org {args.org_id} ({args.from_date} to {args.to_date})...")
        visits = fetch_geozone_visits_by_org(args.api_key, args.org_id, from_iso, to_iso,
                                             args.base_url, page_size=args.page_size)
    else:
        print(f"Fetching geozone visits for {len(args.serials)} device(s) "
              f"({args.from_date} to {args.to_date})...")
        visits = fetch_geozone_visits_by_serials(args.api_key, args.serials, from_iso, to_iso,
                                                 args.base_url)

    visits_path = os.path.join(args.output, "visits.json")
    with open(visits_path, 'w') as f:
        json.dump(visits, f)
    print(f"  Saved {len(visits)} visits to {visits_path}")

    # Build and save summary
    summary = build_summary(visits)
    summary["date_range"] = {"from": args.from_date, "to": args.to_date}
    if args.org_id:
        summary["org_id"] = args.org_id
    else:
        summary["serials"] = args.serials

    summary_path = os.path.join(args.output, "summary.json")
    with open(summary_path, 'w') as f:
        json.dump(summary, f, indent=2)

    print(f"\n{'='*50}")
    print(f"SUMMARY")
    print(f"{'='*50}")
    print(json.dumps(summary, indent=2))
    print(f"\nAll data saved to: {args.output}/")
    print(f"  visits.json   — {len(visits)} geozone visits")
    print(f"  summary.json  — compact stats")


if __name__ == "__main__":
    main()
