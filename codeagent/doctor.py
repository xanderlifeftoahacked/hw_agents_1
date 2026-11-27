import json
from pathlib import Path

from . import events
from .store import Store

SOURCE_EXTS = (".py", ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".js", ".ts")
WRITE_TOOLS = {"write_file", "edit_file", "delete_file"}


def analyze_events(evts: list[dict], session_id: str) -> dict:
    stats = events.summarize_events(evts)
    by_run: dict[str, list[dict]] = {}
    for event in evts:
        rid = event.get("run_id") or ""
        by_run.setdefault(rid, []).append(event)

    findings = []
    for run_id, run_events in by_run.items():
        if not run_id:
            continue
        findings.extend(_check_repeated_errors(run_id, run_events))
        findings.extend(_check_redundant_reads(run_id, run_events))
        findings.extend(_check_unused_skills(run_id, run_events))
        findings.extend(_check_unverified_completion(run_id, run_events))

    limitations = []
    usage_status = stats["usage"]["usage_status"]
    if usage_status == "unknown":
        limitations.append(
            "API token usage is unavailable (unknown); exact token overhead of detected issues cannot be computed."
        )
    elif usage_status == "partial":
        limitations.append(
            "API token usage is only partially available; aggregate token figures are incomplete and savings are not estimated."
        )
    if not evts:
        limitations.append("No events recorded for this session.")

    return {
        "session_id": session_id,
        "stats": stats,
        "findings": findings,
        "limitations": limitations,
    }


def analyze_session(store: Store, session_id: str) -> dict:
    store.load_session(session_id)
    evts = events.read_events(store.session_events_path(session_id))
    return analyze_events(evts, session_id)


def _check_repeated_errors(run_id: str, run_events: list[dict]) -> list[dict]:
    buckets: dict[str, list[str]] = {}
    for ev in run_events:
        if ev.get("type") not in ("tool_error", "mcp_error", "tool_denied", "skill_error"):
            continue
        data = ev.get("data") or {}
        if data.get("server") and data.get("mcp_tool"):
            key = f"{data['server']}/{data['mcp_tool']}"
        else:
            key = data.get("name") or ev["type"]
        buckets.setdefault(key, []).append(ev["id"])
    found = []
    for target, ids in sorted(buckets.items()):
        if len(ids) >= 2:
            found.append(
                {
                    "kind": "repeated_errors",
                    "run_id": run_id,
                    "event_ids": ids,
                    "counts": {"errors": len(ids)},
                    "target": target,
                    "interpretation": f"Repeated failures or denials on '{target}' ({len(ids)} times). Repeating the same failing call may indicate a missing pre-check, wrong arguments, or unavailable backend.",
                    "recommendation": f"Inspect the first error on '{target}' and tighten tool/skill instructions or policy configuration before retrying.",
                }
            )
    return found


def _check_redundant_reads(run_id: str, run_events: list[dict]) -> list[dict]:
    seen_reads: dict[str, list[str]] = {}
    captured: dict[str, list[str]] = {}
    for ev in run_events:
        kind = ev.get("type")
        data = ev.get("data") or {}
        name = data.get("name", "")
        if kind == "tool_call" and (name in WRITE_TOOLS or name == "Bash"):
            seen_reads.clear()
            continue
        if kind != "tool_call":
            continue
        key = None
        if name == "read_file":
            path = (data.get("args") or {}).get("path")
            if path:
                key = f"read_file:{path}"
        elif data.get("server") and data.get("mcp_tool"):
            args_key = json.dumps(data.get("args") or {}, sort_keys=True, ensure_ascii=False)
            key = f"mcp:{data['server']}/{data['mcp_tool']}:{args_key}"
        if key:
            seen_reads.setdefault(key, []).append(ev["id"])
            if len(seen_reads[key]) >= 2:
                captured[key] = list(seen_reads[key])
    found = []
    for key, ids in sorted(captured.items()):
        found.append(
            {
                "kind": "redundant_reads",
                "run_id": run_id,
                "event_ids": ids,
                "counts": {"reads": len(ids)},
                "target": key,
                "interpretation": f"Unchanged target '{key}' was read {len(ids)} times without intervening writes. A repeated read alone does not prove waste, but often signals unnecessary re-fetching.",
                "recommendation": "Reuse previously fetched content in the conversation context instead of re-reading unchanged data.",
            }
        )
    return found


def _check_unused_skills(run_id: str, run_events: list[dict]) -> list[dict]:
    found = []
    for idx, ev in enumerate(run_events):
        if ev.get("type") != "skill_loaded":
            continue
        skill_name = (ev.get("data") or {}).get("name", "")
        after = run_events[idx + 1 :]
        subsequent_calls = [
            e for e in after if e.get("type") == "tool_call" and (e.get("data") or {}).get("name") != "load_skill"
        ]
        if not subsequent_calls:
            found.append(
                {
                    "kind": "unused_skill",
                    "run_id": run_id,
                    "event_ids": [ev["id"]],
                    "counts": {"subsequent_tool_calls": 0},
                    "target": skill_name,
                    "interpretation": f"Skill '{skill_name}' was loaded, but no tool actions followed it in this run.",
                    "recommendation": f"Narrow the description of '{skill_name}' so it is only loaded when the task requires its workflow.",
                }
            )
    return found


def _check_unverified_completion(run_id: str, run_events: list[dict]) -> list[dict]:
    finished = any(ev.get("type") == "run_finished" for ev in run_events)
    if not finished:
        return []
    call_args: dict[str, dict] = {}
    last_code_write_idx = -1
    write_ids = []
    for idx, ev in enumerate(run_events):
        kind = ev.get("type")
        data = ev.get("data") or {}
        if kind == "tool_call":
            call_args[data.get("call_id", "")] = data
        elif kind == "tool_result" and data.get("ok") and data.get("name") in WRITE_TOOLS:
            cid = data.get("call_id", "")
            path = str((call_args.get(cid, {}).get("args") or {}).get("path", ""))
            if path.endswith(SOURCE_EXTS):
                last_code_write_idx = idx
                write_ids.append(ev["id"])
    if last_code_write_idx < 0:
        return []
    verified = False
    for ev in run_events[last_code_write_idx + 1 :]:
        if ev.get("type") == "tool_result" and (ev.get("data") or {}).get("name") == "Bash":
            payload = (ev.get("data") or {}).get("data") or {}
            if payload.get("exit_code") == 0:
                verified = True
                break
    if verified:
        return []
    return [
        {
            "kind": "unverified_completion",
            "run_id": run_id,
            "event_ids": write_ids,
            "counts": {"code_writes": len(write_ids), "verifying_bash_runs": 0},
            "target": "code_changes",
            "interpretation": f"Run modified source code ({len(write_ids)} write(s)) and finished without a passing Bash verification run afterward.",
            "recommendation": "Add or reinforce a verification step (compile/test via Bash) in the relevant skill or prompt before finishing.",
        }
    ]


def format_doctor_report(report: dict) -> str:
    stats = report["stats"]
    lines = [f"=== Session Doctor: {report['session_id']} ===", events.format_stats(stats)]
    if stats["runs"]:
        lines.append("\nUsage by run:")
        for rid, usage in sorted(stats["runs"].items()):
            tok = (
                f"in={usage['input_tokens']}, out={usage['output_tokens']} ({usage['usage_status']})"
                if usage["usage_status"] != "unknown"
                else "unknown"
            )
            lines.append(f"  {rid}: requests={usage['requests']}, tokens={tok}")
    lines.append(f"\nFindings ({len(report['findings'])}):")
    if not report["findings"]:
        lines.append("  No issues detected.")
    for item in report["findings"]:
        lines.append(
            f"  - [{item['kind']}] run={item['run_id']} events={','.join(item['event_ids'])} counts={item['counts']}"
        )
        lines.append(f"    Interpretation: {item['interpretation']}")
        lines.append(f"    Recommendation: {item['recommendation']}")
    if report["limitations"]:
        lines.append("\nLimitations:")
        for note in report["limitations"]:
            lines.append(f"  - {note}")
    return "\n".join(lines)
