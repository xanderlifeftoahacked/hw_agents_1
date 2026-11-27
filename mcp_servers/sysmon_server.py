import argparse
import json
import sys
import time
from pathlib import Path

PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "list_incidents",
        "description": "List Linux system incidents (OOM kills, fd exhaustion, segfaults) with status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["open", "resolved", "all"]},
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_incident",
        "description": "Get detailed kernel and process metrics for one system incident by id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string", "minLength": 1},
            },
            "required": ["incident_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_service_limits",
        "description": "Get configured cgroup and rlimit thresholds for a Linux service.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "minLength": 1},
            },
            "required": ["service"],
            "additionalProperties": False,
        },
    },
    {
        "name": "flag_incident",
        "description": "Attach a triage note to an incident record.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string", "minLength": 1},
                "note": {"type": "string", "minLength": 1},
            },
            "required": ["incident_id", "note"],
            "additionalProperties": False,
        },
    },
]


def load_json(data_dir: Path, name: str):
    target = (data_dir / name).resolve()
    if not target.is_relative_to(data_dir.resolve()):
        raise ValueError("path outside data directory")
    return json.loads(target.read_text(encoding="utf-8"))


def save_json(data_dir: Path, name: str, payload) -> None:
    target = (data_dir / name).resolve()
    if not target.is_relative_to(data_dir.resolve()):
        raise ValueError("path outside data directory")
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def call_tool(data_dir: Path, name: str, args: dict, fail_mode: str) -> tuple[str, bool]:
    if fail_mode == "error":
        return "sysmon backend unavailable: telemetry daemon socket connection refused", True
    if fail_mode == "timeout":
        time.sleep(30)
        return "timed out", True
    incidents = load_json(data_dir, "incidents.json")
    limits = load_json(data_dir, "limits.json")
    if name == "list_incidents":
        status = args.get("status", "all")
        rows = [
            {
                "incident_id": item["incident_id"],
                "service": item["service"],
                "host": item["host"],
                "status": item["status"],
                "summary": item["summary"],
            }
            for item in incidents
            if status == "all" or item["status"] == status
        ]
        return json.dumps(rows, ensure_ascii=False), False
    if name == "get_incident":
        inc_id = args.get("incident_id", "")
        for item in incidents:
            if item["incident_id"] == inc_id:
                return json.dumps(item, ensure_ascii=False), False
        return f"incident not found: {inc_id}", True
    if name == "get_service_limits":
        service = args.get("service", "")
        if service not in limits:
            return f"unknown service: {service}", True
        return json.dumps({"service": service} | limits[service], ensure_ascii=False), False
    if name == "flag_incident":
        inc_id = args.get("incident_id", "")
        note = args.get("note", "")
        for item in incidents:
            if item["incident_id"] == inc_id:
                item.setdefault("notes", []).append(note)
                save_json(data_dir, "incidents.json", incidents)
                return json.dumps({"incident_id": inc_id, "flagged": True, "note": note}, ensure_ascii=False), False
        return f"incident not found: {inc_id}", True
    return f"unknown tool: {name}", True


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(request: dict, data_dir: Path, fail_mode: str) -> dict | None:
    method = request.get("method")
    req_id = request.get("id")
    params = request.get("params") or {}
    if req_id is None:
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "sysmon", "version": "1.0.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        text, is_error = call_tool(data_dir, name, args, fail_mode)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main() -> int:
    parser = argparse.ArgumentParser(prog="sysmon_server")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--fail-mode", default="none", choices=("none", "error", "timeout"))
    args = parser.parse_args()
    data_dir = Path(args.data_dir).resolve()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as error:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(error)}})
            continue
        try:
            response = handle(request, data_dir, args.fail_mode)
        except Exception as error:
            response = {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "error": {"code": -32603, "message": str(error)},
            }
        if response is not None:
            send(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
