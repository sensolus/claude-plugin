# Sensolus for Claude

Ask Claude about your Sensolus trackers and the assets they follow: where they are, which geozones they visited, how the fleet is doing, which alerts fired. Claude can also export history for analysis, such as location tracks, geozone visits, temperature readings or shock events.

## What it contains

- **Sensolus connector**: the Sensolus MCP server at `https://mcp.agents.sensolus.com/mcp`. Its tools read devices, organisations, geozones, geozone visits, alerts, alert rules, users, usage profiles and diagnostics. A few tools change data (create or update geozones and alert rules, update device details); they are marked as such. You sign in with your own Sensolus account, so Claude only sees what your account may see.
- **`sensolus-rest-api` skill**: teaches Claude to call the Sensolus REST API (v2) directly for large data sets. Helper scripts fetch location history, geozone visits, BLE sensor data, shock events, orientation state and raw device messages, save them to files and summarise them, so big exports don't fill the conversation.

## Setup

1. Add the plugin: on claude.ai, from the plugin directory; in Claude Code 2.1.275 or later, with:
   ```
   /plugin install sensolus --marketplace sensolus/claude-plugin
   ```
2. Connect the **Sensolus** connector and sign in with your Sensolus account: on claude.ai, from the plugin's page under **Connectors**; in Claude Code, with `/mcp`. On Team and Enterprise plans, an Owner adds the connector for the organisation first.
3. The REST API skill uses the connector's sign-in, so it needs nothing more. Without the connector, Claude asks for an API key, which you create on the **API access** page of the Sensolus platform.

The skill's scripts need Python 3 and access to `cloud.sensolus.com` from where Claude runs code.

## What it sends where

- The connector sends Claude's requests to `https://mcp.agents.sensolus.com`, which calls the Sensolus platform on your behalf.
- The skill calls `https://cloud.sensolus.com/rest` with your token or API key, and writes the responses as JSON files where Claude runs code (by default under `/tmp`).
- The plugin contacts no other hosts.

## Links

- Privacy policy: https://www.sensolus.com/legal/privacy-policy/
- Terms of service: https://www.sensolus.com/legal/terms-of-service/
- Support: https://www.sensolus.com/support-desk/
- Documentation: https://doc.sensolus.com/
