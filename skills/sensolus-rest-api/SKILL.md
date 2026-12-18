---
name: sensolus-rest-api
description: >
  Use this skill whenever the user wants to query, retrieve, or manipulate data from the Sensolus platform via its REST API — especially when MCP tools are unavailable, would overload the context window, or when the user explicitly asks to "call the API directly", "use the REST API", or "use the openapi". This skill covers all Sensolus API v2 operations: devices, geozones, alert rules, geozone visits, locations, sensor data, usage profiles, dashboards, organisations, maintenance programs, processes, flows. Also trigger when the user asks about "my trackers", "assets", "device data", or wants to run custom queries against Sensolus. Prefer this over MCP for bulk queries, filtered searches, and any operation that returns large datasets.
---

# Sensolus REST API Skill

This skill allows Claude to call the Sensolus Platform REST API directly using HTTP requests via `bash_tool` (curl). The API spec is **not bundled** — it is downloaded on first use with `scripts/fetch_openapi.py` (see Step 2), because the spec returned by the platform depends on the API key's account and permissions.

**Bundled references:**
- `references/domain-hints.md` — load this when asked for an organisation analysis or health report

**Bundled scripts:**
- `scripts/fetch_openapi.py` — download the OpenAPI spec for the current API key to disk (run once per session, before the first API call)

The data-fetch scripts below all support two modes: `--org-id` (fetch for all devices in an org) or `--serials` (fetch for specific device serial numbers).
- `scripts/fetch_org_locations.py` — bulk-fetch location histories (see "Location Data" section)
- `scripts/fetch_org_geozone_visits.py` — bulk-fetch geozone visits (see "Geozone Visits" section)
- `scripts/fetch_sensor_data.py` — bulk-fetch BLE sensor data: temperature, humidity, switch state, etc. (see "Sensor Data" section)
- `scripts/fetch_shock_events.py` — bulk-fetch shock/impact events (see "Shock Events" section)
- `scripts/fetch_orientation_state.py` — bulk-fetch orientation state data: pitch, roll, yaw (see "Orientation State" section)
- `scripts/fetch_device_messages.py` — bulk-fetch raw low-level device messages with full paging (see "Device Messages" section)

**Base URL:** `https://cloud.sensolus.com/rest`
**Auth:** `?apiKey=<key>` query parameter on every request

---

## 🥇 Always start with the bundled scripts

For **location history, sensor data, shock events, orientation state, geozone visits, and low-level device messages**, bundled scripts already exist that handle all the hard parts: pagination, truncation follow-up, skipped-device retries, batching, and saving results to disk so the context window stays clean.

**How to decide what to do:**
1. Does a bundled script cover the data type? → **Run the script.** All scripts accept `--org-id` (org-wide) or `--serials SERIAL1 SERIAL2` (specific devices).
2. After the script runs, need to filter/aggregate/analyze the results? → **Load the saved JSON files in Python** and process from there. Don't re-call the API.
3. Need something the scripts don't cover (e.g. alert rules, diagnostics snapshots, user management)? → **Write a Python script** that calls the API (using `subprocess` + `curl` or `urllib`), saves responses to disk, and processes them. Follow the patterns in the bundled scripts. See the manual steps below for auth and endpoint details.

---

## 🚫 NEVER use `/copy/` endpoints

All endpoints with `/copy/` in the path (e.g. `/api/v2/devices/{serial}/copy/aggregatedLocations`, `/copy/geozonevisits`, `/copy/messages`, etc.) are **internal-only** endpoints. They are not part of the public API and must never be used.

Use the proper public endpoints instead:
- For location history → `POST /api/v2/devices/data/aggregated/location` (multi-device, see below)
- For geozone visits → `GET /api/v2/geozonevisits/{serial}` or `POST /api/v2/geozonevisits/byFilter`
- For sensor data → `POST /api/v2/devices/data/aggregated/{name}` with the appropriate type

---

## 🚨 CRITICAL: Always use `POST /api/v2/devices/byFilter` for device queries

Accounts with access to many organisations (for example partner accounts) can see **tens of thousands of devices**. Calling `GET /api/v2/devices` without filtering returns the entire fleet and will time out or crash.

**Hard rules:**
- ❌ `GET /api/v2/devices` with no filter — **NEVER do this** on an account with access to many organisations
- ❌ `GET /api/v2/devices?orgId=<id>` — `orgId` is **NOT a valid query parameter** on this endpoint. Don't invent parameters.
- ✅ `POST /api/v2/devices/byFilter` with an `ORGANISATION` filter — **always use this** for org-scoped queries

If you don't know which org to scope to yet, query `/api/v2/organisations?nameFilter=NAME` first (small response), get the org ID, then use it in a byFilter call.

---

## 🔑 How to retrieve devices for an organisation (byFilter)

This is the single most common operation. The `GET /api/v2/devices` endpoint has **no organisation filter parameter** — you must use `POST /api/v2/devices/byFilter`.

### The byFilter body structure

The request body uses a **discriminated filter** with a `type` field. Available filter types: `ORGANISATION`, `STRING`, `TAG`, `MULTI`.

For organisation-scoped queries, use `type: "ORGANISATION"` with an `ids` array:
```json
{
  "maxResults": 500,
  "startIndex": 0,
  "filter": {
    "type": "ORGANISATION",
    "ids": ["1234"]
  }
}
```

Key details:
- `ids` values are **strings** (not integers), even though org IDs are numeric
- This returns only devices **directly owned** by that organisation — not devices in child organisations
- Pagination uses `maxResults` + `startIndex` (not `limit`/`offset`)
- The response is a JSON array (not wrapped in `{data: [...], paging: {...}}`)

### Step-by-step: org name → devices

```bash
# 1. Look up the org ID by name
curl -s "https://cloud.sensolus.com/rest/api/v2/organisations?apiKey=KEY&nameFilter=Acme" \
  > /tmp/orgs.json
ORG_ID=$(python3 -c "import json; orgs=json.load(open('/tmp/orgs.json')); print(orgs[0]['id'])")

# 2. Fetch devices using byFilter with ORGANISATION filter
curl -s -X POST "https://cloud.sensolus.com/rest/api/v2/devices/byFilter?apiKey=KEY" \
  -H "Content-Type: application/json" \
  -d "{\"maxResults\": 500, \"startIndex\": 0, \"filter\": {\"type\": \"ORGANISATION\", \"ids\": [\"$ORG_ID\"]}}" \
  > /tmp/devices.json
```

### Other filter types

```json
// STRING filter — search by serial/name text
{"maxResults": 100, "startIndex": 0, "filter": {"type": "STRING", "value": "TRAILER"}}

// TAG filter — search by device tag
{"maxResults": 100, "startIndex": 0, "filter": {"type": "TAG", "ids": ["my-tag"]}}

// MULTI filter — combine multiple filters
{"maxResults": 100, "startIndex": 0, "filter": {"type": "MULTI", "filters": [
  {"type": "ORGANISATION", "ids": ["1234"]},
  {"type": "TAG", "ids": ["active"]}
]}}
```

---

## Step 1: Get Authentication

Before making any API call, you need a token or API key. **Always follow this decision tree:**

### Option A — Use the Sensolus connector (preferred)

If the Sensolus MCP connector is connected in the current session (its tools include `get_login_info`), **get a token from it first**. The token belongs to the signed-in user, so the user does not have to create or paste an API key.

Call the MCP tool `get_login_info`. Its response contains an `apiToken` field — use that value as the `apiKey` query parameter for all subsequent REST calls.

Example tool call (pseudo-code):
```
mcp_tool: get_login_info
→ response contains { apiToken: "<token>", ... }
```

Use the returned token for all `curl` calls, in place of `YOUR_KEY` in the examples:
```bash
curl -s "https://cloud.sensolus.com/rest/api/v2/devices?apiKey=YOUR_KEY&limit=10"
```

If the `get_login_info` call fails or the connector is not connected, fall back to Option B.

### Option B — Ask the user explicitly

If the connector is not connected (or if `get_login_info` failed), **always explicitly ask the user which authentication method they prefer** before proceeding:

> "To query the Sensolus API, I need authentication. I can either:
> - **Use the token from your connected Sensolus connector** (if available) — no key needed from you
> - **Use an explicit API key** — you can create one on the **API access** page of the Sensolus platform
>
> Which would you prefer, or should I try the MCP connector automatically?"

If the user provides an API key directly, use it as-is.

### Auth format

Regardless of source, the key/token is passed as a **query parameter** on every request:
```
?apiKey=<key-or-token>
```

---

## Step 2: Download the OpenAPI Spec (once per session)

The spec served by `GET /api/v2/openapi.json` is generated **for the calling API key**: it only contains the endpoints, parameters and schemas that this account is allowed to use. A spec downloaded with one key is not valid for another. So the workflow is always: **get auth → download the spec → move on**.

```bash
# YOUR_KEY = the token or API key from Step 1
SPEC=$(python3 /path/to/skill/scripts/fetch_openapi.py --api-key "YOUR_KEY" | tail -n 1)
echo "$SPEC"   # e.g. /tmp/sensolus_openapi_ab12cd34ef56.json
```

- The script writes to `$TMPDIR/sensolus_openapi_<key-hash>.json` by default (override with `--output`), reuses a copy younger than 24h, and prints the file path as its last stdout line. A one-line summary (number of paths/operations available to this key) goes to stderr.
- Pass `--force` to re-download (e.g. after switching accounts or when an endpoint you expect is missing).
- The file is ~2 MB. **Never `cat` it or load it into the context window** — always query it with small Python snippets as shown in Step 4.
- If an endpoint mentioned in this document is absent from the downloaded spec, the current account lacks permission for it — tell the user instead of guessing parameters.

---

## ⚠️ Step 3: Process Data Outside the Context Window

**This is critical.** API responses can be large (hundreds of devices, thousands of visits, etc.). Loading large JSON payloads into the conversation context window will degrade performance and may cause failures.

**Always follow this pattern:**

### Save API responses to disk, never print them raw
```bash
# GOOD: save to file
curl -s "https://cloud.sensolus.com/rest/api/v2/devices?apiKey=KEY&limit=500" \
  > /tmp/devices.json

# BAD: printing large responses floods the context window
curl -s "..." | python3 -m json.tool   # only do this for small/debug responses
```

### Process and summarize with Python before showing the user
```bash
python3 << 'EOF'
import json

with open('/tmp/devices.json') as f:
    data = json.load(f)

devices = data if isinstance(data, list) else data.get('data', data)

# Extract only what's needed — never dump the full payload
# Note: device list uses flat fields like lastLat, lastLng, lastAddress (not nested lastLocation)
summary = [
    {
        'serial': d.get('serial'),
        'name': d.get('name'),
        'status': d.get('status'),
        'lastSeenAlive': d.get('lastSeenAlive'),
        'lastLat': d.get('lastLat'),
        'lastLng': d.get('lastLng'),
        'lastAddress': d.get('lastAddress'),
        'tags': [t.get('name') for t in d.get('deviceTags', [])],
    }
    for d in devices
]

print(f"Total devices: {len(summary)}")
for d in summary[:20]:   # show first 20 in context, rest on disk
    print(d)

if len(summary) > 20:
    print(f"... and {len(summary) - 20} more (full data in /tmp/devices.json)")
EOF
```

### Rules for context window hygiene
- **Never** load the raw full API response into the context window if it has more than ~20 items or deeply nested objects
- **Always** save raw responses to `/tmp/<descriptive-name>.json`
- **Always** summarize or filter in Python before presenting results to the user
- For follow-up analysis (filtering, counting, sorting), re-read from the saved file — don't re-call the API
- Use `fields=` query param to request only the fields you need, reducing payload size at the source
- When paginating, append results to a file rather than accumulating in memory

### Pagination pattern for byFilter (write to file)
```bash
# ✅ Always use byFilter POST for device pagination — never paginate bare GET /devices
python3 << 'EOF'
import subprocess, json

base_url = "https://cloud.sensolus.com/rest/api/v2/devices/byFilter"
api_key = "YOUR_KEY"
org_id = "1234"          # always scope to an org
all_devices = []
start_index = 0
batch_size = 500

while True:
    payload = json.dumps({
        "maxResults": batch_size,
        "startIndex": start_index,
        "filter": {
            "type": "ORGANISATION",
            "ids": [org_id]
        }
    })
    result = subprocess.run(
        ['curl', '-s', '--max-time', '30', '-X', 'POST',
         f"{base_url}?apiKey={api_key}",
         '-H', 'Content-Type: application/json',
         '-d', payload],
        capture_output=True, text=True
    )
    data = json.loads(result.stdout)

    # byFilter returns a flat array (or {data:[...]} depending on version)
    batch = data if isinstance(data, list) else data.get('data', [])
    all_devices.extend(batch)
    print(f"Fetched {len(all_devices)} (batch={len(batch)}, startIndex={start_index})")

    if len(batch) < batch_size:
        break
    start_index += batch_size

# Save full dataset to disk
with open('/tmp/all_devices.json', 'w') as f:
    json.dump(all_devices, f)

print(f"Saved {len(all_devices)} devices to /tmp/all_devices.json")
EOF
```

---

## Step 4: Consult the OpenAPI Spec

Before making any call, read the relevant endpoint from the spec downloaded in Step 2:

```bash
# Quick endpoint lookup - search by keyword
SPEC=$(python3 /path/to/skill/scripts/fetch_openapi.py --api-key "YOUR_KEY" | tail -n 1)
python3 -c "
import json, sys
with open('$SPEC') as f:
    api = json.load(f)
for path, methods in api['paths'].items():
    if '/copy/' in path:
        continue  # skip internal-only endpoints
    for method, details in methods.items():
        summary = details.get('summary', '')
        if 'KEYWORD' in summary.lower() or 'KEYWORD' in path.lower():
            print(f'{method.upper()} {path}')
            print(f'  {summary}')
            params = [p for p in details.get('parameters', []) if p.get('name') != 'apiKey']
            for p in params:
                req = '(required)' if p.get('required') else '(optional)'
                print(f'  param: {p[\"name\"]} [{p.get(\"in\")}] {req} - {p.get(\"description\",\"\")[:80]}')
"
```

The spec lives at the path printed by `fetch_openapi.py` (a writable temp location, so no copying is needed). Re-run the script any time you lost the path — it returns the cached file instantly.

---

## Step 5: Make the API Call

### Authentication
All endpoints require `apiKey` as a **query parameter**. Use the same token/API key you passed to `fetch_openapi.py` — the `apiToken` from the connector's `get_login_info` call (Step 1, Option A) or the user-provided API key (Option B). Both work identically here.

### Basic GET example
```bash
curl -s "https://cloud.sensolus.com/rest/api/v2/devices?apiKey=YOUR_KEY&limit=10" \
  > /tmp/devices_sample.json
python3 -c "import json; d=json.load(open('/tmp/devices_sample.json')); print(json.dumps(d, indent=2)[:2000])"
```

### POST with body
```bash
curl -s -X POST "https://cloud.sensolus.com/rest/api/v2/devices/byFilter?apiKey=YOUR_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json" \
  -d '{"tags": ["my-tag"], "limit": 50}' | python3 -m json.tool
```

### Handling pagination
Many list endpoints support `limit` and `offset`. Check the response for a `paging` object:
```json
{ "data": [...], "paging": { "nextOffset": 50, "total": 200 } }
```
Loop with increasing `offset` until all data is retrieved.

---

## Common Endpoints Reference

Use the downloaded spec (Step 2) for full details — the tables below are a memory aid and may list endpoints the current account cannot access. Quick reference for most-used endpoints:

### Devices
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/v2/devices` | ⚠️ **DANGEROUS** — no org filter param available; prefer `byFilter` |
| POST | `/api/v2/devices/byFilter` | ✅ **Always use this** — filter by ORGANISATION, STRING, TAG, or MULTI |
| GET | `/api/v2/devices/{serial}` | Single device by serial |
| GET | `/api/v2/devices/byTags/{tag}` | Devices by tag |
| POST | `/api/v2/devices/data/aggregated/{name}` | ✅ **Multi-device data retrieval** — location, activity, beaconscan, tilt, etc. (see below) |
| GET | `/api/v2/devices/{serial}/journey` | Journey timeline with stops/moves (max 90 days) |

### Multi-device data: `POST /api/v2/devices/data/aggregated/{name}`

This is the primary endpoint for retrieving historical data across multiple devices in a single request. The `{name}` path parameter determines the data type. Each type returns different fields in the `data` array, but the request structure and pagination (truncated/skipped handling) are identical.

Available `{name}` types: `location`, `sensor_data_ext`, `shock_event`, `orientation_state`, `activity`, `beaconscan`, `tilt`, `all`

Dedicated sections and bundled scripts exist for: **location** (most common), **sensor_data_ext** (BLE sensors), **shock_event** (impacts), and **orientation_state** (device attitude).

### Geozones
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/v2/geozones` | List all geozones |
| POST | `/api/v2/geozones/byFilter` | Filter geozones |
| GET | `/api/v2/geozone/{geozoneId}` | Single geozone |

### Geozone Visits
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/v2/geozonevisits/{serial}` | Visits for a single device (requires `from`, `to` in ISO-8601) |
| POST | `/api/v2/geozonevisits/byFilter` | ✅ Multi-device visits with org/tag filters + pagination |

### Alert Rules
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/v2/alertRules` | All alert rules |
| GET | `/api/v2/alertRules/byType/{alertType}` | By type |

### Organisations
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/v2/organisations` | List organisations |
| GET | `/api/v2/organisations/{id}` | Single org |

### Diagnostics
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/v2/devices/diagnostics/snapshots` | Org-level diagnostic snapshots |
| POST | `/api/v2/devices/diagnostics/data` | Diagnostic data by filter |

### Auth / Account Info
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/v2/loginInfo` | Login info & preferences (language, timezone, units, permissions, feature flags). Returns user details for Bearer token auth, or org defaults for API key auth. |

---

## Domain Knowledge

This section contains interpretation rules for common analysis tasks. For full organisation analysis report structure, see `references/domain-hints.md`.

### General rules
- Stick to facts. Back every conclusion with retrieved data. Use relevant icons (⚠️ ✅ 🔋 etc.) to highlight important findings in reports.
- Always do a proper distribution analysis when working with numbers — don't just report averages.
- When asked a specific question, stay on that topic only. Don't expand into a full org analysis unless asked.
- Do **not** use web search unless the user explicitly asks for it. Use API data first.

### Organisation name → ID
Before querying devices in an organisation, always translate the name to an ID first:
```bash
curl -s "https://cloud.sensolus.com/rest/api/v2/organisations?apiKey=KEY&nameFilter=ORGNAME" \
  > /tmp/orgs.json
# Then extract the id field and use it in subsequent calls
```

### Device categories
Always distinguish between: **TRACKERS**, **INFRA**, and **SENSOR**. Filter or group by `deviceCategory` in every device analysis.

### Device status & installation
- `ready_for_use` = not yet installed. Exclude from online/offline/throttling percentages.
- Online % = online devices ÷ installed devices only (installed = not `ready_for_use`).
- >5% offline (especially last seen >14 days ago) is a warning sign.
- Use `firstMessageAt` to understand activation waves — group by month.
- Devices not yet installed after 6 months past `contractStartDate` (>10%) should be flagged, but with neutral wording.

### Profiles & firmware
- Installed devices should all have an **applied profile**. `ready_for_use` devices should have a **pending profile**.
- Devices with a `pendingFirmware` will auto-upgrade at next sync — no customer action needed, purely informational.

### Battery analysis
- Use `batteryInfo.batteryLevelPercentage` for a histogram across the fleet.
- `batteryInfo.estimatedRemainingBatteryLife` is in **months**. Flag devices with <12 months remaining.
- Battery analysis applies to ONLINE and OFFLINE devices only — skip `ready_for_use`.

### Diagnostics & failures
- Check diagnostic warnings and highlight those with the highest counts in the org.
- Flag devices with these failure categories — they likely need **replacement**:
  - `battery passivation`
  - `GPS chip failure`
  - `SIM card failure`

### Device message analysis
- Retrieve messages with `scripts/fetch_device_messages.py` (see "Device Messages" section) — never page through `GET /api/v2/devices/{serial}/messages` by hand, and never load the result into the context window. Start from `summary.json`, then aggregate `messages.json` in Python.
- Always start with aggregation queries — there can be thousands of messages (roughly 50–100 per device per day is normal for NB-IoT trackers).
- Good aggregation fields: `rawMsg.firstReceiveTime`, `decodedMsg.messageType`.
- `NBIOT_DIAGNOSTICS` messages are an add-on to every message — high counts are normal.
- FOTA sequence: multiple `FOTA` start messages = multiple download attempts → ends with `REJECT` or `ACK` → followed by `BOOT`.
- For counter analysis over a time window: request `min` + `max` aggregation, then calculate the delta. Analyze oldest → newest (counters increment).
- Lost messages can be detected by gaps in `backendSeqNbr`.

### Location & geozones
- Last location source breakdown matters: **network** = imprecise; **GPS / WiFi / BLE** = precise.
- Geobeacon localizations are energy-efficient — a high proportion is a positive sign.
- Key geozones (home bases, customer sites): aggregate on `lastGeozones.name`.

### Device tagging & icons
- Aggregate on `deviceTags.name` for a tag breakdown. No tags at all = flag as a soft warning.
- Aggregate on `iconInfo.name` for asset type breakdown. No custom icons = soft recommendation only.

### Users
- Active user = logged in at least once in the last month (not just `status: ACTIVE`).
- Identify superusers (very frequent logins) by **name and email**.

### Sigfox vs NB-IoT product classification
Use the `Product` field to differentiate:
- **Sigfox**: TRACK 1001, TRACK 1000, TRACK 1020, TRACK 1010, Lykaner N5, SNT2, SNT2 PRO GPS, Skalli, TRACK 1030
- **NB-IoT**: TRACK 1100, TRACK 1140, TRACK 1101, TRACK 1105, TRACK 1110, TRACK 1141, Hati, TRACK 1210, TRACK 1130, TRACK 1101 IF, Hati Wired

---

## Location Data: Multi-device endpoint & Bulk Retrieval

### Device list location fields (flat)

When you fetch devices via byFilter or GET /devices, last-known location is in **flat top-level fields** (not nested):
```
lastLat: 51.05432        # latitude (float)
lastLng: 3.71234         # longitude (float)
lastAddress: "Gent, Belgium"   # reverse-geocoded address
lastLocationUpdate: "2026-03-10T10:58:00+0000"
lastLocationSource: "gps"    # gps | network | wifi | ble
lastLocationAccuracy: 10     # meters
lastActivityDetected: "2026-03-10T10:58:00+0000"
lastActivity: "STOP"         # STOP | START | ON_THE_MOVE
```

### Location history: `POST /api/v2/devices/data/aggregated/location`

This is the **correct** endpoint for retrieving location history across one or more devices in a single request.

**Request:**
```
POST /api/v2/devices/data/aggregated/location?apiKey=KEY&timeFilter=byMessageTime&limit=1000
Content-Type: application/json
```

The body is an **array of TrackersFilter** objects, each specifying a device and time window:
```json
[
  {"serial": "ABC123", "from": "2026-03-15T00:00:00Z", "to": "2026-03-22T23:59:59Z"},
  {"serial": "DEF456", "from": "2026-03-15T00:00:00Z", "to": "2026-03-22T23:59:59Z"}
]
```

Query parameters:
- `timeFilter` (required): `byMessageTime` or `byInsertTime`
- `timeSorting` (optional): `ASC` (default) or `DESC`
- `limit` (optional): max data entries per device, default and max is 1000

**Response:**
The API returns an array of per-device result wrappers:
```json
[
  {
    "serial": "DEF456",
    "name": "Trailer 042",
    "thirdPartyId": "T-042",
    "type": "seri",
    "truncated": false,
    "skipped": false,
    "data": [
      {
        "state": "START",
        "lat": 51.27420,
        "lng": 4.33440,
        "accuracy": 20,
        "source": "gps",
        "geozones": [],
        "address": "Port of Antwerp, ..., Belgium",
        "structuredAddress": {
          "fullAddress": "...",
          "city": "Antwerp",
          "region": "Flanders",
          "postalCode": "2030",
          "countryCode": "BE"
        },
        "type": "location",
        "id": 123456789,
        "time": "2026-03-15T15:55:00+0000",
        "insertTime": "2026-03-15T16:43:17+0000"
      }
    ]
  }
]
```

Key fields per location point:
- `lat` / `lng` — latitude and longitude (standard naming, unlike the deprecated `/copy/` endpoint)
- `state` — `START` (began moving), `STOP` (stopped), `ON_THE_MOVE` (periodic update while moving), `PERIODIC`, `SCHEDULED`, `TILT`, `SHOCK`, etc.
- `source` — `gps`, `network`, `wifi`, `ble`
- `geozones` — list of geozone objects the device was inside at this location
- `address` — reverse-geocoded human-readable address
- `structuredAddress` — parsed address components (city, region, postalCode, countryCode)
- `time` — message timestamp
- `insertTime` — when the platform received it
- `accuracy` — location accuracy in meters

### Handling `truncated` and `skipped` flags

The API has a global response budget. When you request data for many devices, the API may not be able to return everything in one call:

- **`skipped: true`** — The device was **not processed at all**. The API ran out of budget before reaching this device. Re-request these serials in a follow-up batch.
- **`truncated: true`** — The device was processed but its data was **cut short** (the per-device `limit` was reached or the global budget was exhausted). The `data` array contains a partial result. To get the rest, make another request for this serial with the `from` time slid forward to just after the last received point's `time` field.

Practical batch size: **~50 devices per request** works well for most organisations. If you see many skipped devices, reduce the batch size.

### Bundled script: Bulk location retrieval

Use `scripts/fetch_org_locations.py` rather than writing location retrieval from scratch. It handles device pagination, batching, and automatic retry of skipped/truncated devices.

```bash
# Org-wide
python3 <skill-path>/scripts/fetch_org_locations.py \
  --api-key "YOUR_KEY" \
  --org-id 1234 \
  --from-date "2026-02-20" \
  --to-date "2026-03-22" \
  --output /tmp/locations_output \
  --batch-size 50

# Specific devices
python3 <skill-path>/scripts/fetch_org_locations.py \
  --api-key "YOUR_KEY" \
  --serials ABC123 DEF456 \
  --from-date "2026-03-15" \
  --to-date "2026-03-22" \
  --output /tmp/locations_output
```

This produces:
- `/tmp/locations_output/devices.json` — all devices in the org (only with `--org-id`)
- `/tmp/locations_output/locations.json` — dict of `{serial: [location_points]}` for all devices
- `/tmp/locations_output/summary.json` — quick stats (device counts by status, total points, etc.)

After running, load and analyze the saved files in Python — don't re-call the API.

---

## Geozone Visits: Bulk Retrieval

### Per-device: `GET /api/v2/geozonevisits/{serial}`

Retrieve visits for a single device:
```bash
curl -s "https://cloud.sensolus.com/rest/api/v2/geozonevisits/DEF456?apiKey=KEY&from=2026-03-01T00:00:00Z&to=2026-03-22T23:59:59Z"
```

### Multi-device: `POST /api/v2/geozonevisits/byFilter`

Retrieve visits across many devices with organisation, tag, or string filters:
```json
{
  "from": "2026-03-01T00:00:00Z",
  "to": "2026-03-22T23:59:59Z",
  "maxResults": 2000,
  "startIndex": 0,
  "deviceFilter": {
    "type": "ORGANISATION",
    "ids": ["1234"]
  }
}
```

Response is paginated: `{ "count": 12345, "data": [...], "success": true }`. Loop with increasing `startIndex` until you've fetched all `count` visits.

Each visit object contains:
- `visitId`, `geozoneId`, `geozoneName` — which geozone was visited
- `serial`, `deviceName` — which device
- `entryTime`, `exitTime` — visit start/end (exitTime is null if still inside)
- `duration` — total visit duration in milliseconds
- `durationSelectedTimeWindow` — duration within the requested time window
- `tags` — geozone tags (array of `{id, name}`)
- `prevAreaName`, `nextAreaName` — the geozone before/after this visit
- `prevExitTime`, `nextEntryTime` — timing of transitions

### Bundled script: Bulk geozone visits

```bash
# Org-wide
python3 <skill-path>/scripts/fetch_org_geozone_visits.py \
  --api-key "YOUR_KEY" \
  --org-id 1234 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/visits_output

# Specific devices
python3 <skill-path>/scripts/fetch_org_geozone_visits.py \
  --api-key "YOUR_KEY" \
  --serials ABC123 DEF456 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/visits_output
```

This produces:
- `/tmp/visits_output/visits.json` — all geozone visits
- `/tmp/visits_output/summary.json` — quick stats (top geozones, top devices, tag breakdown)

---

## Sensor Data (BLE): `sensor_data_ext`

Devices with attached BLE sensors (e.g. temperature probes, door contacts) report measurements via the `sensor_data_ext` aggregated data type. A single device can have **multiple sensor channels**, each identified by a `bleIndex` (0–7). For example, a device with two temperature probes reports on bleIndex 0 and bleIndex 1.

### Endpoint

Same multi-device endpoint as location data, just with `sensor_data_ext` as the name:
```
POST /api/v2/devices/data/aggregated/sensor_data_ext?apiKey=KEY&timeFilter=byMessageTime&limit=1000
```

Request body and pagination (truncated/skipped handling) are identical to the location endpoint.

### Response fields per data point

| Field | Type | Description |
|-------|------|-------------|
| `bleIndex` | int (0–7) | Sensor channel index — different index = different physical sensor |
| `bleType` | string | Sensor type: `temperature`, `humidity`, `switchState`, `presence`, `eventcount`, `orientation`, `pir`, `iaq`, `unknown`, `none` |
| `bleMeasurement` | float | Primary measurement value |
| `originalValue` | float | Raw unprocessed value |
| `smoothedValue` | float | Smoothed/filtered value |
| `smoothedThreshold` | int | Smoothing window size |
| `bleState` | string | Mapped state label (e.g. `OPEN`, `CLOSED`, `NORMAL`, `ALARM`) — may be empty for numeric-only sensors |
| `sensorName` | string | Human-readable sensor name |
| `time` | ISO-8601 | Message timestamp |
| `insertTime` | ISO-8601 | Platform receive time |
| `seqNbr` | int | Sequence number |

### Key concepts

- **Sensor data lives on the TRACKER, not the BLE sensor device.** BLE sensors (deviceCategory=`SENSOR`) are beacons linked to a tracker. The tracker collects and reports their readings. When querying `sensor_data_ext`, use the **tracker's** serial, not the sensor's serial. The sensor device itself returns no aggregated data.
- **bleIndex** is the critical field for distinguishing channels. When a device has 2 temperature sensors, group/filter by `bleIndex` to separate them.
- **bleState** contains the mapped state when the sensor has state mapping configured (e.g. a door contact maps raw values to `OPEN`/`CLOSED`). For purely numeric sensors like temperature, `bleState` may be empty.
- **bleMeasurement** vs **originalValue**: `bleMeasurement` is the calibrated/processed value; `originalValue` is what the sensor actually reported. For most analysis, use `bleMeasurement`.

### Bundled script: Bulk sensor data retrieval

```bash
# Org-wide
python3 <skill-path>/scripts/fetch_sensor_data.py \
  --api-key "YOUR_KEY" \
  --org-id 1234 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/sensor_output

# Specific devices
python3 <skill-path>/scripts/fetch_sensor_data.py \
  --api-key "YOUR_KEY" \
  --serials ABC123 DEF456 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/sensor_output
```

This produces:
- `sensor_data.json` — `{serial: [sensor_points]}` for all devices
- `summary.json` — sensor type breakdown, channel breakdown, state values, devices per channel
- `devices.json` — device objects (only with `--org-id`)

---

## Shock Events: `shock_event`

Shock events capture physical impacts detected by the device's accelerometer. Useful for monitoring rough handling, drops, or collisions during transport.

### Endpoint

```
POST /api/v2/devices/data/aggregated/shock_event?apiKey=KEY&timeFilter=byMessageTime&limit=1000
```

### Response fields per data point

| Field | Type | Description |
|-------|------|-------------|
| `averageForce` | int | Average force of the impact |
| `shockDuration` | int | Duration of the shock event |
| `shockSamples` | int[] | Array of individual shock sample values |
| `shockOrientation` | string | Axis of shock: `ABSOLUTE`, `X_AXIS`, `Y_AXIS`, `Z_AXIS` |
| `time` | ISO-8601 | Message timestamp |
| `insertTime` | ISO-8601 | Platform receive time |
| `seqNbr` | int | Sequence number |

### Bundled script: Bulk shock event retrieval

```bash
# Org-wide
python3 <skill-path>/scripts/fetch_shock_events.py \
  --api-key "YOUR_KEY" \
  --org-id 1234 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/shock_output

# Specific devices
python3 <skill-path>/scripts/fetch_shock_events.py \
  --api-key "YOUR_KEY" \
  --serials ABC123 DEF456 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/shock_output
```

This produces:
- `shock_events.json` — `{serial: [shock_points]}` for all devices
- `summary.json` — force stats, duration stats, orientation breakdown, top devices by shock count

---

## Orientation State: `orientation_state`

Orientation state captures the physical orientation of the device using pitch, roll, and yaw angles. Useful for detecting tilt, flip, or rotation events.

### Endpoint

```
POST /api/v2/devices/data/aggregated/orientation_state?apiKey=KEY&timeFilter=byMessageTime&limit=1000
```

### Response fields per data point

| Field | Type | Description |
|-------|------|-------------|
| `state` | string | Current orientation state label |
| `currentState` | string | Current state value |
| `baseState` | string | Base/reference state |
| `yaw` | string | Yaw angle (rotation around vertical axis) |
| `roll` | string | Roll angle (rotation around longitudinal axis) |
| `pitch` | string | Pitch angle (rotation around lateral axis) |
| `time` | ISO-8601 | Message timestamp |
| `insertTime` | ISO-8601 | Platform receive time |
| `seqNbr` | int | Sequence number |

### Bundled script: Bulk orientation state retrieval

```bash
# Org-wide
python3 <skill-path>/scripts/fetch_orientation_state.py \
  --api-key "YOUR_KEY" \
  --org-id 1234 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/orient_output

# Specific devices
python3 <skill-path>/scripts/fetch_orientation_state.py \
  --api-key "YOUR_KEY" \
  --serials ABC123 DEF456 \
  --from-date "2026-03-01" \
  --to-date "2026-03-22" \
  --output /tmp/orient_output
```

This produces:
- `orientation_state.json` — `{serial: [orientation_points]}` for all devices
- `summary.json` — state breakdown, base state breakdown, top devices by event count

---

## Device Messages: `GET /api/v2/devices/{serial}/messages`

Low-level device messages are the raw uplinks as received by the platform (location updates, WiFi scans, keep-alives, boot events, NB-IoT diagnostics, FOTA, …). Use them for troubleshooting connectivity, firmware and message-loss questions. For business questions (where is the asset, how long was it in a zone) use the aggregated data endpoints instead — they are far smaller.

### Endpoint

```
GET /api/v2/devices/{serial}/messages?apiKey=KEY&from=ISO&to=ISO&start=0&limit=1000[&message_type=T1&message_type=T2]
```

Facts learned from the live API (verified, but the platform states this schema is **not guaranteed stable**):
- **Per device only** — no multi-device variant. Org-wide retrieval = one paging loop per device.
- Returns a **bare JSON list**, newest first, **no paging envelope**. Page with `start` (offset) + `limit` until a page shorter than `limit` comes back. `limit=5000` was accepted; 1000 is a safe default.
- `message_type` must be a **repeated query parameter** (`&message_type=A&message_type=B`). A comma-separated value returns `404`.
- Even with a `message_type` filter the API still returns the companion `NBIOT_DIAGNOSTICS` record attached to each matching message — filter client-side if you only want the requested types.
- Requires the **"View device messages"** permission **and** the **"Device message viewer"** feature on the account → otherwise `403`.
- BLE **sensor** products (`productKey` starting with `SENSE_`, e.g. `SENSE_FL_4300`, `SENSE_T_4000`) answer `400 "A device with serial X could not be found"` — they have no message store of their own; their readings arrive as `SENSOR_DATA` / `GENERIC_SENSOR` messages on the tracker or anchor that scanned them. The bundled script records these under `errors` in `summary.json`; this is expected, not a failure.
- Message time is `rawMsg.firstReceiveTime`; type is `decodedMsg.messageType`; `rawMsg.id` is unique; gaps in `rawMsg.backendSeqNbr` indicate lost messages. `rawMsg.dataDecoded` is a JSON string duplicate of `decodedMsg`.

### Bundled script: Bulk device message retrieval

```bash
# Org-wide (one paging loop per device, 4 devices concurrently)
python3 <skill-path>/scripts/fetch_device_messages.py \
  --api-key "YOUR_KEY" \
  --org-id 1234 \
  --from-date "2026-09-14" \
  --to-date "2026-09-21" \
  --output /tmp/messages_output

# Specific devices, only location-type messages, no diagnostics companions
python3 <skill-path>/scripts/fetch_device_messages.py \
  --api-key "YOUR_KEY" \
  --serials ABC123 DEF456 \
  --from-date "2026-09-01" \
  --to-date "2026-09-21" \
  --message-types LOCATION_UPDATE WIFI_LOCATION LOCATION_UPDATE_WITH_ACCURACY_AND_FIXTIME --strict-types \
  --output /tmp/messages_output
```

Options: `--message-types TYPE...` (server-side filter), `--strict-types` (also drop companion diagnostics), `--page-size` (default 1000), `--workers` (default 4 concurrent devices), `--keep-raw-decoded` (keep the duplicate `rawMsg.dataDecoded` string; dropped by default to save ~40% disk).

The script handles paging until exhaustion, retries with backoff on network errors / 5xx / 429, stops early on 401/403 (same for every device), de-duplicates on `rawMsg.id` (offsets shift when new messages arrive while paging), and accepts full ISO timestamps for `--from-date`/`--to-date` when you need sub-day windows.

This produces:
- `messages.json` — `{serial: [message, ...]}` newest first per device
- `summary.json` — message type breakdown, per-day counts, origin/transport breakdown, ignored/corrupt counts, top devices, per-device errors
- `devices.json` — only with `--org-id`

Analyse from disk, e.g. message-type counts per device or `backendSeqNbr` gap detection:
```bash
python3 - << 'EOF'
import json
from collections import Counter
msgs = json.load(open('/tmp/messages_output/messages.json'))
for serial, ms in msgs.items():
    types = Counter(m['decodedMsg']['messageType'] for m in ms if m.get('decodedMsg'))
    seq = sorted(m['rawMsg']['backendSeqNbr'] for m in ms if m['rawMsg'].get('backendSeqNbr'))
    gaps = sum(b - a - 1 for a, b in zip(seq, seq[1:]) if b - a > 1)
    print(serial, len(ms), dict(types.most_common(3)), f'seq gaps={gaps}')
EOF
```

---

## Tips & Gotchas

- **Prefer v2 over v1** — v1 endpoints are deprecated
- **Never use `/copy/` endpoints** — they are internal-only and not part of the public API
- **`fields` parameter**: Use comma-separated field paths to reduce response size, e.g. `fields=serial,name,lastLocation`
- **Timestamps**: Dates and timestamps follow ISO 8601 format (e.g. `2025-01-31` for dates, `2025-01-31T12:00:00Z` for datetimes)
- **Rate limits**: The platform enforces rate limits per tier (ESSENTIAL / PROFESSIONAL / ANALYTICS). If you hit a 400 with a rate-limit message, wait before retrying.
- **Large datasets**: Always use `limit` + `offset` pagination for device lists; don't fetch everything at once
- **Error codes**: 401 = invalid or expired token/API key (if using the connector's token, call `get_login_info` again to get a fresh one), 403 = no permission, 400 = bad request or rate limit exceeded

---

## Lookup Helper

To inspect a specific endpoint's full schema from the spec:

```bash
SPEC=$(python3 /path/to/skill/scripts/fetch_openapi.py --api-key "YOUR_KEY" | tail -n 1)
python3 - "$SPEC" << 'EOF'
import json, sys
with open(sys.argv[1]) as f:
    api = json.load(f)

path = '/api/v2/devices'   # change this
method = 'get'             # change this

endpoint = api['paths'].get(path, {}).get(method, {})
print(json.dumps(endpoint, indent=2))
EOF
```
