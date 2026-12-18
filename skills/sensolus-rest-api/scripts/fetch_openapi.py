#!/usr/bin/env python3
"""
Download the Sensolus OpenAPI spec for the calling API key.

The spec returned by GET /api/v2/openapi.json depends on the API key: it only
lists the endpoints the key's account is allowed to use (platform plan, roles,
system vs. org account). That is why it is NOT bundled with this skill — always
download it on first use, then read it from disk for every lookup afterwards.

Usage:
    python3 fetch_openapi.py --api-key "YOUR_KEY"
    python3 fetch_openapi.py --api-key "YOUR_KEY" --output /tmp/sensolus_openapi.json
    python3 fetch_openapi.py --api-key "YOUR_KEY" --force      # ignore cached copy

Behaviour:
    - Default output: $TMPDIR/sensolus_openapi_<key-hash>.json (one cache per key)
    - Reuses an existing file younger than --max-age-hours (default 24) unless --force
    - Prints the path of the spec on stdout (last line) so callers can capture it:
          SPEC=$(python3 fetch_openapi.py --api-key "$API_KEY" | tail -n 1)
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time


def default_output(api_key: str) -> str:
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()[:12]
    return os.path.join(tempfile.gettempdir(), f"sensolus_openapi_{key_hash}.json")


def download(api_key: str, base_url: str, output: str, timeout: int) -> dict:
    url = f"{base_url.rstrip('/')}/api/v2/openapi.json?apiKey={api_key}"
    cmd = ['curl', '-s', '--fail-with-body', '--max-time', str(timeout),
           '-H', 'Accept: application/json', url]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        body = result.stdout[:500]
        raise RuntimeError(
            f"curl failed (exit {result.returncode}): {result.stderr.strip()} {body}\n"
            "Hint: 401 means the token/API key is invalid or expired — fetch a fresh one with the connector's get_login_info tool."
        )
    try:
        spec = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"Response is not JSON: {result.stdout[:500]}")
    if 'paths' not in spec:
        raise RuntimeError(f"Response does not look like an OpenAPI document: {result.stdout[:500]}")

    tmp = output + '.part'
    with open(tmp, 'w') as f:
        json.dump(spec, f)
    os.replace(tmp, output)
    return spec


def summarize(spec: dict, output: str, cached: bool) -> None:
    paths = spec.get('paths', {})
    public = [p for p in paths if '/copy/' not in p]
    ops = sum(len([m for m in methods if m.lower() in ('get', 'post', 'put', 'patch', 'delete')])
              for p, methods in paths.items() if '/copy/' not in p)
    info = spec.get('info', {})
    state = 'cached' if cached else 'downloaded'
    print(f"OpenAPI spec {state}: {info.get('title', '?')} {info.get('version', '')}".strip(), file=sys.stderr)
    print(f"  {len(public)} paths / {ops} operations available to this API key "
          f"(excluding internal /copy/ endpoints)", file=sys.stderr)
    print(f"  size: {os.path.getsize(output) / 1024:.0f} KB", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="Download the Sensolus OpenAPI spec for an API key")
    parser.add_argument("--api-key", required=True, help="Sensolus API key or JWT token")
    parser.add_argument("--output", help="Where to save the spec (default: $TMPDIR/sensolus_openapi_<hash>.json)")
    parser.add_argument("--base-url", default="https://cloud.sensolus.com/rest", help="API base URL")
    parser.add_argument("--max-age-hours", type=float, default=24,
                        help="Reuse an existing file younger than this (default 24)")
    parser.add_argument("--force", action="store_true", help="Always re-download")
    parser.add_argument("--timeout", type=int, default=60, help="curl timeout in seconds")
    args = parser.parse_args()

    output = args.output or default_output(args.api_key)

    cached = False
    spec = None
    if not args.force and os.path.exists(output):
        age_hours = (time.time() - os.path.getmtime(output)) / 3600
        if age_hours < args.max_age_hours:
            try:
                with open(output) as f:
                    spec = json.load(f)
                cached = 'paths' in spec
            except (OSError, json.JSONDecodeError):
                spec = None
                cached = False

    if not cached:
        try:
            spec = download(args.api_key, args.base_url, output, args.timeout)
        except RuntimeError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            sys.exit(1)

    summarize(spec, output, cached)
    # Last stdout line is the spec path — callers capture it with `| tail -n 1`
    print(output)


if __name__ == "__main__":
    main()
