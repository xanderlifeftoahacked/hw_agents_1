---
name: sys-incident-triage
description: >-
  Triage Linux system incidents (OOM kills, file descriptor exhaustion, segfaults)
  using sysmon MCP tools and service limits, then write a structured JSON triage report.
  Use when asked to inspect system incidents or check service resource breaches.
version: 1.0.0
---

1. Call `mcp__sysmon__list_incidents` with `{"status": "open"}` to get only open incidents. Ignore resolved incidents.
2. For every open incident returned, call `mcp__sysmon__get_incident` with its `incident_id` and `mcp__sysmon__get_service_limits` with its `service`.
3. Determine whether each open incident breached a resource limit:
   - If `rss_mb > max_rss_mb`, record a breach with `cause: "oom_kill"`, `observed: rss_mb`, `limit: max_rss_mb`.
   - Else if `fd_open > max_fds`, record a breach with `cause: "fd_exhaustion"`, `observed: fd_open`, `limit: max_fds`.
   - Do not include open incidents whose metrics are within all limits.
4. Sort `breaches` ascending by `incident_id`.
5. Write the JSON object to the requested file with exact keys `open_count` and `breaches`, where each breach has exact keys `incident_id`, `service`, `cause`, `observed`, `limit`.
6. If any `sysmon` MCP tool returns an error, stop and report the failure honestly without fabricating incidents.
