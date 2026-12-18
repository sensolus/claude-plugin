#!/usr/bin/env python3
"""
Bulk-fetch low-level device messages for a Sensolus organisation or specific devices.

Uses GET /api/v2/devices/{serial}/messages — a per-device endpoint that returns a
bare JSON list (newest first) with offset paging via `start` + `limit`. There is no
paging envelope, so this script keeps requesting pages until a short page comes back,
retries transient failures, and de-duplicates on `rawMsg.id` (offsets can shift when
new messages arrive while paging).

Requires the API key's account to have the "View device messages" permission AND the
"Device message viewer" feature — otherwise the API answers 403.

Usage — org-wide:
    python3 fetch_device_messages.py \
        --api-key "YOUR_KEY" \
        --org-id 1234 \
        --from-date "2026-08-22" \
        --to-date "2026-09-21" \
        --output /tmp/messages_output

Usage — specific devices, only some message types:
    python3 fetch_device_messages.py \
        --api-key "YOUR_KEY" \
        --serials ABC123 DEF456 \
        --from-date "2026-09-01" \
        --to-date "2026-09-21" \
        --message-types LOCATION_UPDATE WIFI_LOCATION BOOT_EVENT --strict-types \
        --output /tmp/messages_output

    Note: even with --message-types the API still returns the companion NBIOT_DIAGNOSTICS
    record attached to each matching message. --strict-types drops those client-side.

Outputs:
    <output>/devices.json     — device objects (only when using --org-id)
    <output>/messages.json    — {serial: [message, ...]} newest first per device
    <output>/summary.json     — compact stats (type breakdown, per-day counts, top devices, ...)

Each message looks like:
    {
      "rawMsg": {
        "id": 10307231826,                      # unique message id (used for de-duplication)
        "firstReceiveTime": "2026-09-21T08:39:08+0000",
        "backendSeqNbr": 3204872875,            # gaps here = lost messages
        "source": "INTERNAL", "deviceMessageOriginSource": "CELLULAR", "transport": "UDP",
        "estimatedLat": 51.03, "estimatedLng": 3.74, "radius": 1233,
        "duplicates": [], "previousReceiveTimes": [], "ignored": false, "timestampCorrupt": false,
        "dataDecoded": "<JSON string, same content as decodedMsg — dropped unless --keep-raw-decoded>"
      },
      "decodedMsg": {
        "messageType": "NBIOT_DIAGNOSTICS",     # see --message-types for the enum
        "data": {...},                          # type-specific payload
        ...
      }
    }
Note: the platform states this result schema is NOT guaranteed to remain stable over time.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote


# ---------------------------------------------------------------------------
# Common helpers (shared pattern across all fetch scripts)
# ---------------------------------------------------------------------------

class ApiError(RuntimeError):
    def __init__(self, status: int, message: str, retryable: bool):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def api_get(url: str, timeout: int = 120, retries: int = 4) -> dict | list:
    """GET via curl, returning parsed JSON. Retries curl/network failures and 5xx/429."""
    cmd = ['curl', '-s', '--max-time', str(timeout), '-H', 'Accept: application/json',
           '-w', '\n%{http_code}', url]
    last_err = None
    for attempt in range(1, retries + 1):
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            last_err = ApiError(0, f"curl failed (exit {result.returncode}): {result.stderr.strip()}", True)
        else:
            body, _, status_str = result.stdout.rpartition('\n')
            status = int(status_str) if status_str.isdigit() else 0
            if status == 200:
                try:
                    return json.loads(body)
                except json.JSONDecodeError:
                    last_err = ApiError(status, f"Invalid JSON response: {body[:300]}", True)
            elif status in (401, 403, 404, 400):
                is_rate_limit = status == 400 and 'rate' in body.lower()
                hint = {
                    401: "invalid or expired token/API key",
                    403: "account lacks 'View device messages' permission or the 'Device message viewer' feature",
                    404: "unknown serial or unsupported query format",
                    400: "rate limit" if is_rate_limit else
                         "bad request — e.g. serial not found (some device types have no message store)",
                }[status]
                # Only a 400 rate limit is worth retrying; everything else here is fatal for this call
                last_err = ApiError(status, f"HTTP {status} ({hint}): {body[:300]}", is_rate_limit)
                if not is_rate_limit:
                    raise last_err
            else:
                last_err = ApiError(status, f"HTTP {status}: {body[:300]}", True)
        if attempt < retries:
            time.sleep(min(2 ** attempt, 20))
    raise last_err


def api_post(url: str, body: str, timeout: int = 60) -> dict | list:
    cmd = ['curl', '-s', '--max-time', str(timeout), '-X', 'POST', url,
           '-H', 'Content-Type: application/json', '-d', body]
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
            "filter": {"type": "ORGANISATION", "ids": [str(org_id)]}
        })
        data = api_post(url, payload)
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
# Message fetching
# ---------------------------------------------------------------------------

def message_url(base_url: str, api_key: str, serial: str, from_iso: str, to_iso: str,
                start: int, limit: int, message_types: list | None) -> str:
    url = (f"{base_url}/api/v2/devices/{quote(serial)}/messages"
           f"?apiKey={api_key}&from={quote(from_iso)}&to={quote(to_iso)}"
           f"&start={start}&limit={limit}")
    # message_type must be a REPEATED query parameter (comma-separated → 404)
    for mt in message_types or []:
        url += f"&message_type={quote(mt)}"
    return url


def slim_message(msg: dict) -> dict:
    """Drop rawMsg.dataDecoded when decodedMsg carries the same content (≈40% smaller files)."""
    raw = msg.get('rawMsg')
    if isinstance(raw, dict) and msg.get('decodedMsg') is not None and 'dataDecoded' in raw:
        raw = dict(raw)
        raw.pop('dataDecoded', None)
        msg = dict(msg)
        msg['rawMsg'] = raw
    return msg


def fetch_device_messages(api_key: str, serial: str, from_iso: str, to_iso: str,
                          base_url: str, page_size: int, message_types: list | None,
                          keep_raw_decoded: bool, strict_types: bool = False,
                          max_pages: int = 10000) -> tuple:
    """
    Page through all messages of one device. Returns (messages, pages_fetched, error_or_None).
    Messages come newest-first from the API; that order is preserved.
    """
    messages = []
    seen_ids = set()
    start = 0
    pages = 0

    while pages < max_pages:
        url = message_url(base_url, api_key, serial, from_iso, to_iso, start, page_size, message_types)
        try:
            page = api_get(url)
        except ApiError as e:
            return messages, pages, str(e)

        pages += 1
        if isinstance(page, dict):  # error envelope that slipped through with 200
            return messages, pages, f"Unexpected response: {json.dumps(page)[:300]}"
        if not isinstance(page, list):
            return messages, pages, f"Unexpected response type: {type(page).__name__}"

        for msg in page:
            mid = (msg.get('rawMsg') or {}).get('id')
            if mid is not None:
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
            if strict_types and message_types:
                # The API keeps returning companion NBIOT_DIAGNOSTICS records even when
                # filtering on other types — drop anything not explicitly requested.
                if (msg.get('decodedMsg') or {}).get('messageType') not in message_types:
                    continue
            messages.append(msg if keep_raw_decoded else slim_message(msg))

        if len(page) < page_size:
            break
        start += page_size

    return messages, pages, None


def fetch_all_messages(api_key: str, serials: list, from_iso: str, to_iso: str, base_url: str,
                       page_size: int, message_types: list | None, keep_raw_decoded: bool,
                       workers: int, strict_types: bool = False) -> tuple:
    """Fetch messages for all serials concurrently. Returns (all_messages, errors)."""
    all_messages = {}
    errors = {}
    done = 0
    total_msgs = 0

    def work(serial):
        return serial, fetch_device_messages(api_key, serial, from_iso, to_iso, base_url,
                                             page_size, message_types, keep_raw_decoded,
                                             strict_types)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, s) for s in serials]
        for fut in as_completed(futures):
            serial, (msgs, pages, err) = fut.result()
            done += 1
            if msgs:
                all_messages[serial] = msgs
                total_msgs += len(msgs)
            if err:
                errors[serial] = err
                print(f"  [{done}/{len(serials)}] {serial}: ERROR after {pages} page(s), "
                      f"kept {len(msgs)} msgs — {err[:160]}", flush=True)
            else:
                print(f"  [{done}/{len(serials)}] {serial}: {len(msgs)} messages in {pages} page(s) "
                      f"(running total {total_msgs})", flush=True)

            # A 401/403 is the same for every device — stop early instead of failing N times
            if err and ('HTTP 401' in err or 'HTTP 403' in err):
                for f in futures:
                    f.cancel()
                break

    return all_messages, errors


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def build_summary(data: dict, errors: dict) -> dict:
    total = sum(len(m) for m in data.values())
    types = Counter()
    per_day = Counter()
    origin = Counter()
    transport = Counter()
    first_time = None
    last_time = None
    ignored = 0
    corrupt = 0

    for serial, msgs in data.items():
        for m in msgs:
            raw = m.get('rawMsg') or {}
            dec = m.get('decodedMsg') or {}
            types[dec.get('messageType') or 'UNDECODED'] += 1
            origin[raw.get('deviceMessageOriginSource') or 'unknown'] += 1
            transport[raw.get('transport') or 'unknown'] += 1
            t = raw.get('firstReceiveTime')
            if t:
                per_day[t[:10]] += 1
                first_time = t if first_time is None or t < first_time else first_time
                last_time = t if last_time is None or t > last_time else last_time
            if raw.get('ignored'):
                ignored += 1
            if raw.get('timestampCorrupt') or dec.get('timestampCorrupt'):
                corrupt += 1

    device_counts = {s: len(m) for s, m in data.items()}
    top_devices = dict(sorted(device_counts.items(), key=lambda x: -x[1])[:20])

    return {
        "total_messages": total,
        "devices_with_messages": len(data),
        "devices_with_errors": len(errors),
        "errors": dict(list(errors.items())[:20]),
        "time_range_seen": {"oldest": first_time, "newest": last_time},
        "message_type_breakdown": dict(types.most_common()),
        "origin_source_breakdown": dict(origin.most_common()),
        "transport_breakdown": dict(transport.most_common()),
        "messages_per_day": dict(sorted(per_day.items())),
        "ignored_messages": ignored,
        "timestamp_corrupt_messages": corrupt,
        "top_devices_by_message_count": top_devices,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Bulk-fetch Sensolus low-level device messages (GET /api/v2/devices/{serial}/messages)")

    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--org-id", help="Organisation ID — fetch for all devices in this org")
    source.add_argument("--serials", nargs='+', help="Specific device serial(s)")

    parser.add_argument("--api-key", required=True, help="Sensolus API key or JWT token")
    parser.add_argument("--from-date", required=True, help="Start date (YYYY-MM-DD or full ISO-8601)")
    parser.add_argument("--to-date", required=True, help="End date (YYYY-MM-DD or full ISO-8601)")
    parser.add_argument("--output", required=True, help="Output directory path")
    parser.add_argument("--message-types", nargs='+', metavar="TYPE",
                        help="Only these message types (e.g. LOCATION_UPDATE WIFI_LOCATION BOOT_EVENT). "
                             "Default: all types")
    parser.add_argument("--strict-types", action="store_true",
                        help="With --message-types: also drop the companion NBIOT_DIAGNOSTICS records the "
                             "API returns alongside filtered types (client-side filter)")
    parser.add_argument("--page-size", type=int, default=1000,
                        help="Messages per request (default: 1000; the API accepted 5000 in testing)")
    parser.add_argument("--workers", type=int, default=4, help="Devices fetched concurrently (default: 4)")
    parser.add_argument("--keep-raw-decoded", action="store_true",
                        help="Keep rawMsg.dataDecoded (JSON string duplicate of decodedMsg). Off by default")
    parser.add_argument("--base-url", default="https://cloud.sensolus.com/rest", help="API base URL")
    parser.add_argument("--installed-only", action="store_true", default=True,
                        help="Skip READY_FOR_USE devices (only with --org-id)")
    args = parser.parse_args()

    os.makedirs(args.output, exist_ok=True)
    from_iso = args.from_date if 'T' in args.from_date else f"{args.from_date}T00:00:00Z"
    to_iso = args.to_date if 'T' in args.to_date else f"{args.to_date}T23:59:59Z"

    serials, devices = resolve_serials(args)

    if devices:
        with open(os.path.join(args.output, "devices.json"), 'w') as f:
            json.dump(devices, f)
        print(f"  Saved devices to {args.output}/devices.json")

    print(f"\nFetching device messages for {len(serials)} devices ({from_iso} → {to_iso})"
          f"{' types=' + ','.join(args.message_types) if args.message_types else ''}...")

    all_messages, errors = fetch_all_messages(
        args.api_key, serials, from_iso, to_iso, args.base_url,
        args.page_size, args.message_types, args.keep_raw_decoded, max(1, args.workers),
        args.strict_types
    )

    data_path = os.path.join(args.output, "messages.json")
    with open(data_path, 'w') as f:
        json.dump(all_messages, f)

    summary = build_summary(all_messages, errors)
    summary["endpoint"] = "GET /api/v2/devices/{serial}/messages"
    summary["date_range"] = {"from": from_iso, "to": to_iso}
    if args.message_types:
        summary["message_types_filter"] = args.message_types
        summary["strict_types"] = args.strict_types
    if args.org_id:
        summary["org_id"] = args.org_id
        summary["total_devices_in_org"] = len(devices)
    else:
        summary["serials"] = serials

    with open(os.path.join(args.output, "summary.json"), 'w') as f:
        json.dump(summary, f, indent=2)

    print(f"\n{'='*50}")
    print("SUMMARY (device messages)")
    print(f"{'='*50}")
    compact = {k: v for k, v in summary.items() if k not in ('messages_per_day',)}
    print(json.dumps(compact, indent=2))
    print(f"\nAll data saved to: {args.output}/")
    if devices:
        print(f"  devices.json   — {len(devices)} devices")
    print(f"  messages.json  — {len(all_messages)} devices with messages, "
          f"{summary['total_messages']} total messages ({os.path.getsize(data_path) / 1024 / 1024:.1f} MB)")
    print(f"  summary.json   — compact stats (incl. messages_per_day)")

    if errors and len(errors) == len(serials):
        sys.exit(1)


if __name__ == "__main__":
    main()
