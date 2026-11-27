---
name: sys-incident-triage
description: >-
  Triage Linux system incidents (OOM kills, file descriptor exhaustion, segfaults)
  using sysmon MCP tools and service limits, then write a structured JSON triage report.
  Use when asked to inspect system incidents or check service resource breaches.
version: 1.1.0
---

1. Call `mcp__sysmon__list_incidents` with `{"status": "open"}` once to retrieve open incidents only. Exclude any resolved incidents from both `open_count` and `breaches`.
2. For each open incident, call `mcp__sysmon__get_incident` once and `mcp__sysmon__get_service_limits` once per unique service (reuse limits if multiple incidents share a service).
3. Classify limit breaches strictly:
   - `rss_mb > max_rss_mb` -> `cause: "oom_kill"`, `observed: rss_mb`, `limit: max_rss_mb`.
   - `fd_open > max_fds` -> `cause: "fd_exhaustion"`, `observed: fd_open`, `limit: max_fds`.
   - Omit incidents whose observed metrics are within all limits.
4. Sort `breaches` ascending by `incident_id` and keep `observed` and `limit` as integers.
5. Write valid JSON with exact top-level keys `open_count` and `breaches`, and exact item keys `incident_id`, `service`, `cause`, `observed`, `limit`.
6. If any `sysmon` MCP call fails, do not invent incidents; write the requested failure report honestly.
