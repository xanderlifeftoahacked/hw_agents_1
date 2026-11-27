import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

SECRET_KEYS = re.compile(r"(api[_-]?key|token|secret|password|authorization)", re.IGNORECASE)
SECRET_VALUE = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]{12,})")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text.encode("utf-8")) + 3) // 4)


def redact(value):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if SECRET_KEYS.search(str(key)) and str(key) not in (
                "input_tokens",
                "output_tokens",
                "cached_tokens",
                "total_tokens",
                "estimated_input_tokens",
                "estimated_output_tokens",
            ):
                cleaned[key] = "[REDACTED]"
            else:
                cleaned[key] = redact(item)
        return cleaned
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        api_key = os.environ.get("OPENAI_API_KEY", "")
        result = value
        if api_key and len(api_key) >= 8 and api_key != "ollama":
            result = result.replace(api_key, "[REDACTED]")
        return SECRET_VALUE.sub("[REDACTED]", result)
    return value


class EventLog:
    def __init__(self, paths: list[Path], session_id: str, run_id: str, listener=None):
        self.paths = [Path(p) for p in paths]
        self.session_id = session_id
        self.run_id = run_id
        self.listener = listener
        self.seq = self._initial_seq()

    def _initial_seq(self) -> int:
        count = 0
        for path in self.paths:
            if path.is_file():
                count = max(count, sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip()))
        return count

    def emit(self, event_type: str, data: dict | None = None, run_id: str | None = None) -> dict:
        self.seq += 1
        event = {
            "id": f"e{self.seq}",
            "time": now_iso(),
            "session_id": self.session_id,
            "run_id": run_id if run_id is not None else self.run_id,
            "type": event_type,
            "data": redact(data or {}),
        }
        line = json.dumps(event, ensure_ascii=False) + "\n"
        for path in self.paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
        if self.listener is not None:
            self.listener(event)
        return event


def read_events(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    events = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line:
            events.append(json.loads(line))
    return events


def summarize_events(events: list[dict], run_id: str | None = None) -> dict:
    if run_id is not None:
        events = [e for e in events if e.get("run_id") == run_id]
    skills: dict[str, int] = {}
    tools: dict[str, int] = {}
    mcp_calls: dict[str, int] = {}
    mcp_errors: dict[str, int] = {}
    errors = 0
    denials = 0
    rejections = 0

    def empty_usage() -> dict:
        return {
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_tokens": 0,
            "estimated_input_tokens": 0,
            "estimated_output_tokens": 0,
            "complete_count": 0,
            "unknown_count": 0,
            "partial_count": 0,
            "usage_status": "unknown",
        }

    usage_by_actor = {"agent": empty_usage(), "doctor": empty_usage()}
    runs_usage: dict[str, dict] = {}

    for event in events:
        kind = event.get("type")
        data = event.get("data") or {}
        ev_run = event.get("run_id") or ""
        if kind == "skill_loaded":
            name = data.get("name")
            if name:
                skills[name] = skills.get(name, 0) + 1
        elif kind == "tool_call":
            name = data.get("name", "")
            if name:
                tools[name] = tools.get(name, 0) + 1
            server = data.get("server")
            mcp_tool = data.get("mcp_tool")
            if server and mcp_tool:
                key = f"{server}/{mcp_tool}"
                mcp_calls[key] = mcp_calls.get(key, 0) + 1
        elif kind in ("tool_error", "mcp_error", "skill_error", "market_error"):
            errors += 1
            server = data.get("server")
            mcp_tool = data.get("mcp_tool")
            if server and mcp_tool:
                key = f"{server}/{mcp_tool}"
                mcp_errors[key] = mcp_errors.get(key, 0) + 1
        elif kind == "tool_denied":
            denials += 1
        elif kind == "tool_rejected":
            rejections += 1
        elif kind == "model_response":
            actor = data.get("actor", "agent")
            bucket = usage_by_actor.setdefault(actor, empty_usage())
            run_bucket = runs_usage.setdefault(ev_run, empty_usage()) if actor == "agent" and ev_run else None
            targets = [bucket] + ([run_bucket] if run_bucket is not None else [])
            status = data.get("usage_status", "unknown")
            inp = data.get("input_tokens")
            out = data.get("output_tokens")
            cached = data.get("cached_tokens") or 0
            est_in = data.get("estimated_input_tokens") or 0
            est_out = data.get("estimated_output_tokens") or 0
            for target in targets:
                target["requests"] += 1
                target["estimated_input_tokens"] += int(est_in)
                target["estimated_output_tokens"] += int(est_out)
                if status == "complete" and inp is not None and out is not None:
                    target["input_tokens"] += int(inp)
                    target["output_tokens"] += int(out)
                    target["cached_tokens"] += int(cached)
                    target["complete_count"] += 1
                elif status == "partial":
                    if inp is not None:
                        target["input_tokens"] += int(inp)
                    if out is not None:
                        target["output_tokens"] += int(out)
                    target["cached_tokens"] += int(cached)
                    target["partial_count"] += 1
                else:
                    target["unknown_count"] += 1

    def finalize_usage(bucket: dict) -> dict:
        if bucket["requests"] == 0:
            bucket["usage_status"] = "unknown"
        elif bucket["complete_count"] == bucket["requests"]:
            bucket["usage_status"] = "complete"
        elif bucket["complete_count"] > 0 or bucket["partial_count"] > 0:
            bucket["usage_status"] = "partial"
        else:
            bucket["usage_status"] = "unknown"
        return bucket

    for bucket in usage_by_actor.values():
        finalize_usage(bucket)
    for bucket in runs_usage.values():
        finalize_usage(bucket)

    return {
        "events_count": len(events),
        "skills": skills,
        "unique_skills": len(skills),
        "tools": tools,
        "unique_tools": len(tools),
        "mcp_calls": mcp_calls,
        "mcp_errors": mcp_errors,
        "errors": errors,
        "denials": denials,
        "rejections": rejections,
        "usage": usage_by_actor["agent"],
        "doctor_usage": usage_by_actor["doctor"],
        "runs": runs_usage,
    }


def format_stats(stats: dict) -> str:
    usage = stats["usage"]
    status = usage["usage_status"]
    if status == "complete":
        tok = f"input={usage['input_tokens']}, output={usage['output_tokens']}"
        if usage["cached_tokens"]:
            tok += f" (cached={usage['cached_tokens']}, not double-counted)"
    elif status == "partial":
        tok = f"input={usage['input_tokens']}, output={usage['output_tokens']} (partial)"
    else:
        tok = "unknown"
    lines = [
        f"Events: {stats['events_count']}",
        f"Agent model requests: {usage['requests']}; tokens: {tok}; est: in~{usage['estimated_input_tokens']}, out~{usage['estimated_output_tokens']}",
    ]
    doc_u = stats["doctor_usage"]
    if doc_u["requests"]:
        lines.append(
            f"Doctor model requests: {doc_u['requests']}; tokens: "
            + (f"in={doc_u['input_tokens']}, out={doc_u['output_tokens']}" if doc_u["usage_status"] == "complete" else doc_u["usage_status"])
        )
    skill_items = ", ".join(f"{k}={v}" for k, v in sorted(stats["skills"].items())) or "none"
    tool_items = ", ".join(f"{k}={v}" for k, v in sorted(stats["tools"].items())) or "none"
    mcp_items = ", ".join(f"{k}={v}" for k, v in sorted(stats["mcp_calls"].items())) or "none"
    lines.append(f"Skills loaded ({stats['unique_skills']} unique): {skill_items}")
    lines.append(f"Tool calls ({stats['unique_tools']} unique): {tool_items}")
    lines.append(f"MCP calls: {mcp_items}")
    lines.append(f"Errors: {stats['errors']}, Denials: {stats['denials']}, Rejections: {stats['rejections']}")
    return "\n".join(lines)
