# Sensolus Domain Hints — Organisation Analysis

Read this file when asked to produce a full organisation analysis or health report. For quick lookups, the key rules are already in SKILL.md under "Domain Knowledge".

---

## Organisation Analysis Report Structure

When asked for an overview of an organisation, produce a report in the following sections. Use relevant icons to highlight important findings. Keep language professional and factual — no "state of the art" or strong negative wording.

---

### Executive Overview
A few bullet points summarising all key findings and recommendations from the sections below. Write this last, after completing the analysis.

---

### Devices: Installation & Health

Retrieve all devices for the org. Always distinguish by `deviceCategory`: **TRACKERS**, **INFRA**, **SENSOR**.

**Status overview**
- Count devices per status. Online % = online ÷ (online + offline + throttling) — exclude `ready_for_use`.
- ⚠️ Flag if >5% of installed devices are offline, especially if last seen >14 days ago.

**Installation status**
- `ready_for_use` = not yet installed.
- Break down `ready_for_use` devices by months elapsed since `contractStartDate`.
- ⚠️ Flag (neutrally) if >10% of devices remain uninstalled 6+ months after `contractStartDate`. Customers have their own timelines.

**Activation waves**
- Use `firstMessageAt` to build a month-by-month activation chart.
- Highlight large installation waves or significant gaps in activity.

**Product breakdown**
- Group by `Product` field. No good/bad judgement — purely informational.

**Profile configuration**
- Installed (online/offline/throttling) devices should all have an applied profile.
- `ready_for_use` devices should have a pending profile (ensures they get configured on first activation).
- When listing profiles, include the selected non-default options for each profile.

**Firmware**
- Show % of devices with a `pendingFirmware`. No action required by the customer — auto-upgrades on next sync.
- Firmware management is handled by Sensolus, not the end customer.

**Battery**
- Scope: ONLINE + OFFLINE devices only. Skip `ready_for_use`.
- Build a distribution of `batteryInfo.batteryLevelPercentage` across the fleet.
- Report `batteryInfo.estimatedRemainingBatteryLife` (in months): distribution, min, max.
- 🔋 Flag any devices with <12 months estimated remaining life.

**Diagnostic warnings**
- Retrieve diagnostic snapshots for the org.
- Highlight the warning types with the highest counts.
- Diagnostic warnings often indicate configuration issues that need attention.

**Failure categories**
- Flag devices with any of these failure categories — they likely need **replacement**:
  - `battery passivation`
  - `GPS chip failure`
  - `SIM card failure`

---

### Device Localisation

Only relevant for installed devices.

- Break down `lastLocationSource` values: **network** (imprecise) vs **GPS / WiFi / BLE** (precise).
- Geobeacon localizations are energy-efficient — a high proportion is a positive sign. A low proportion is not inherently bad.
- Key geozones: aggregate on `lastGeozones.name` to find the most common home locations or customer sites.

---

### Device Labelling & Tagging

Only relevant for installed devices.

**Device tags**
- Aggregate on `deviceTags.name` for a breakdown of the most-used tags.
- Elaborate tag usage = platform features are well utilised.
- ⚠️ If no devices have tags, flag this as a soft recommendation (tags help with classification and filtering).

**Asset icons**
- Aggregate on `iconInfo.name` for a breakdown of icon usage.
- Report how many trackers have no icon assigned.
- No custom icons = soft recommendation only, not a problem.

---

### Users

- Total user count for the organisation.
- Active users = logged in at least once in the last 30 days (not just `status: ACTIVE`).
- Identify superusers — those with very high login frequency. Report by **full name and email address**.

---

### Summary

Close with a concise summary of the most important findings and any recommended actions.
