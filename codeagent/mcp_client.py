import json
import os
import select
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .policy import Policy, PolicyError
from .tools import BOTH, EXEC, ONLY_EXECUTING, READ, WRITE, Result, Tool, ToolError

PROTOCOL_VERSION = "2024-11-05"
SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "HOME", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE")


class MCPError(Exception):
    pass


@dataclass
class MCPServerConfig:
    name: str
    command: list[str]
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    timeout: float = 15.0
    enabled: bool = True
    allow_tools: list[str] = field(default_factory=list)
    deny_tools: list[str] = field(default_factory=list)
    write_tools: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "command": list(self.command),
            "cwd": str(self.cwd) if self.cwd else None,
            "env": dict(self.env),
            "timeout": self.timeout,
            "enabled": self.enabled,
            "allow_tools": list(self.allow_tools),
            "deny_tools": list(self.deny_tools),
            "write_tools": list(self.write_tools),
        }


def resolve_token(token: str, base: Path) -> str:
    if token == "{python}":
        return sys.executable
    if token.startswith("{root}/"):
        return str((base / token[len("{root}/") :]).resolve())
    if token == "{root}":
        return str(base.resolve())
    return token


def load_mcp_configs(path: Path | None) -> list[MCPServerConfig]:
    if not path or not Path(path).is_file():
        return []
    config_path = Path(path).resolve()
    base = config_path.parent
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    servers = raw.get("servers", raw)
    result = []
    if isinstance(servers, dict):
        items = [(name, cfg) for name, cfg in servers.items()]
    else:
        items = [(cfg["name"], cfg) for cfg in servers]
    for name, cfg in items:
        cmd = cfg.get("command")
        if isinstance(cmd, str):
            command = [cmd] + list(cfg.get("args", []))
        else:
            command = list(cmd or []) + list(cfg.get("args", []))
        command = [resolve_token(str(part), base) for part in command]
        cwd_raw = cfg.get("cwd")
        cwd = Path(resolve_token(str(cwd_raw), base)) if cwd_raw else base
        result.append(
            MCPServerConfig(
                name=name,
                command=command,
                cwd=cwd,
                env={str(k): resolve_token(str(v), base) for k, v in (cfg.get("env") or {}).items()},
                timeout=float(cfg.get("timeout", cfg.get("timeout_seconds", 15.0))),
                enabled=bool(cfg.get("enabled", True)),
                allow_tools=list(cfg.get("allow_tools", [])),
                deny_tools=list(cfg.get("deny_tools", [])),
                write_tools=list(cfg.get("write_tools", [])),
            )
        )
    return result


def save_mcp_configs(path: Path, configs: list[MCPServerConfig]) -> None:
    payload = {"servers": {cfg.name: cfg.to_dict() for cfg in configs}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


class MCPConnection:
    def __init__(self, config: MCPServerConfig):
        self.config = config
        self.process: subprocess.Popen | None = None
        self._req_id = 0
        self.tools: list[dict] = []

    def _clean_env(self) -> dict[str, str]:
        env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.update(self.config.env)
        return env

    def start(self) -> list[dict]:
        if self.process is not None and self.process.poll() is None:
            return self.tools
        if not self.config.command:
            raise MCPError(f"MCP server '{self.config.name}' has empty command")
        try:
            self.process = subprocess.Popen(
                self.config.command,
                cwd=self.config.cwd,
                env=self._clean_env(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as error:
            raise MCPError(f"failed to start MCP server '{self.config.name}': {error}")
        self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "codeagent", "version": "2.0.0"},
            },
        )
        self._notify("notifications/initialized", {})
        listed = self._request("tools/list", {})
        self.tools = list(listed.get("tools") or [])
        return self.tools

    def close(self) -> None:
        if self.process is None:
            return
        try:
            if self.process.stdin:
                self.process.stdin.close()
            self.process.terminate()
            self.process.wait(timeout=2)
        except Exception:
            try:
                self.process.kill()
                self.process.wait(timeout=2)
            except Exception:
                pass
        finally:
            self.process = None

    def _notify(self, method: str, params: dict) -> None:
        if self.process is None or self.process.stdin is None:
            raise MCPError(f"MCP server '{self.config.name}' is not running")
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        try:
            self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except OSError as error:
            raise MCPError(f"MCP write failed on '{self.config.name}': {error}")

    def _read_line(self, deadline: float) -> str:
        if self.process is None or self.process.stdout is None:
            raise MCPError(f"MCP server '{self.config.name}' is not running")
        fd = self.process.stdout.fileno()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise MCPError(f"MCP server '{self.config.name}' timed out after {self.config.timeout:g}s")
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                self.close()
                raise MCPError(f"MCP server '{self.config.name}' timed out after {self.config.timeout:g}s")
            line = self.process.stdout.readline()
            if not line:
                stderr = ""
                if self.process.stderr:
                    try:
                        stderr = self.process.stderr.read().strip()
                    except Exception:
                        stderr = ""
                self.close()
                detail = f": {stderr}" if stderr else ""
                raise MCPError(f"MCP server '{self.config.name}' closed unexpectedly{detail}")
            if line.strip():
                return line

    def _request(self, method: str, params: dict) -> dict:
        if self.process is None or self.process.stdin is None:
            raise MCPError(f"MCP server '{self.config.name}' is not running")
        self._req_id += 1
        req_id = self._req_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        try:
            self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except OSError as error:
            self.close()
            raise MCPError(f"MCP write failed on '{self.config.name}': {error}")
        deadline = time.monotonic() + self.config.timeout
        while True:
            raw = self._read_line(deadline)
            try:
                message = json.loads(raw)
            except json.JSONDecodeError as error:
                raise MCPError(f"MCP server '{self.config.name}' returned invalid JSON: {error}")
            if message.get("id") != req_id:
                continue
            if "error" in message and message["error"] is not None:
                err = message["error"]
                raise MCPError(f"MCP error from '{self.config.name}': {err.get('message', err)}")
            return message.get("result") or {}

    def call_tool(self, tool_name: str, arguments: dict) -> tuple[str, bool]:
        if self.process is None or self.process.poll() is not None:
            self.start()
        result = self._request("tools/call", {"name": tool_name, "arguments": arguments})
        is_error = bool(result.get("isError", False))
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
        text = "\n".join(parts) if parts else json.dumps(result, ensure_ascii=False)
        return text, is_error


class MCPManager:
    def __init__(self, configs: list[MCPServerConfig] | None = None, config_path: Path | None = None):
        self.config_path = Path(config_path).resolve() if config_path else None
        self.configs: dict[str, MCPServerConfig] = {}
        self.connections: dict[str, MCPConnection] = {}
        self.errors: list[dict] = []
        loaded = list(configs) if configs is not None else load_mcp_configs(self.config_path)
        for cfg in loaded:
            self.configs[cfg.name] = cfg

    def connect_all(self) -> list[dict]:
        self.errors = []
        connected = []
        for name, cfg in self.configs.items():
            if not cfg.enabled:
                continue
            conn = self.connections.get(name) or MCPConnection(cfg)
            self.connections[name] = conn
            try:
                tools = conn.start()
                connected.append({"server": name, "tools": [t["name"] for t in tools]})
            except MCPError as error:
                self.errors.append({"server": name, "error": str(error)})
        return connected

    def close_all(self) -> None:
        for conn in self.connections.values():
            conn.close()
        self.connections.clear()

    def check_tool_policy(self, server: str, tool_name: str) -> None:
        cfg = self.configs.get(server)
        if cfg is None or not cfg.enabled:
            raise PolicyError(f"MCP server is disabled or unknown: {server}")
        if tool_name in cfg.deny_tools:
            raise PolicyError(f"MCP tool is denied by policy: {server}/{tool_name}")
        if cfg.allow_tools and tool_name not in cfg.allow_tools:
            raise PolicyError(f"MCP tool is not in allow list: {server}/{tool_name}")

    def build_tools(self) -> dict[str, Tool]:
        registry: dict[str, Tool] = {}
        for server_name, cfg in self.configs.items():
            if not cfg.enabled:
                continue
            conn = self.connections.get(server_name)
            if conn is None or not conn.tools:
                continue
            for item in conn.tools:
                raw_name = item["name"]
                full_name = f"mcp__{server_name}__{raw_name}"
                is_write = raw_name in cfg.write_tools
                kind = WRITE if is_write else READ
                phases = ONLY_EXECUTING if is_write else BOTH
                input_schema = item.get("inputSchema") or {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                }
                desc = f"[MCP {server_name}] {item.get('description', raw_name)}"

                def make_check(srv: str, tname: str):
                    def check(policy: Policy, args: dict):
                        self.check_tool_policy(srv, tname)
                        return srv, tname

                    return check

                def make_run(connection: MCPConnection, srv: str, tname: str):
                    def run(policy: Policy, prepared, args: dict, limit: int) -> Result:
                        try:
                            output, is_error = connection.call_tool(tname, args)
                        except MCPError as error:
                            raise ToolError(str(error))
                        if is_error:
                            raise ToolError(f"MCP {srv}/{tname}: {output}")
                        return Result(output, {"server": srv, "mcp_tool": tname})

                    return run

                registry[full_name] = Tool(
                    full_name,
                    desc,
                    input_schema,
                    kind,
                    phases,
                    not is_write,
                    make_check(server_name, raw_name),
                    make_run(conn, server_name, raw_name),
                )
        return registry

    def summary(self) -> list[dict]:
        rows = []
        for name, cfg in self.configs.items():
            conn = self.connections.get(name)
            tools = [t["name"] for t in conn.tools] if conn else []
            rows.append(
                {
                    "name": name,
                    "enabled": cfg.enabled,
                    "connected": conn is not None and conn.process is not None and conn.process.poll() is None,
                    "tools": tools,
                    "allow_tools": cfg.allow_tools,
                    "deny_tools": cfg.deny_tools,
                    "write_tools": cfg.write_tools,
                    "timeout": cfg.timeout,
                }
            )
        return rows
