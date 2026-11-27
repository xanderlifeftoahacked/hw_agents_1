import json
import shutil
import sys
from pathlib import Path

from codeagent import events
from codeagent.llm import ScriptedModel, call
from codeagent.mcp_client import MCPManager, MCPServerConfig
from codeagent.runtime import Runtime
from codeagent.store import Store

from helpers import ROOT, answer, calls, tool_messages


def sysmon_manager(tmp_path: Path, fail_mode: str = "none", timeout: float = 10.0, allow_flag: bool = False) -> MCPManager:
    data_dir = tmp_path / "sysmon_data"
    if not data_dir.exists():
        shutil.copytree(ROOT / "evals" / "fixtures" / "sysmon", data_dir)
    server = ROOT / "mcp_servers" / "sysmon_server.py"
    allow = ["list_incidents", "get_incident", "get_service_limits"] + (["flag_incident"] if allow_flag else [])
    deny = [] if allow_flag else ["flag_incident"]
    cfg = MCPServerConfig(
        name="sysmon",
        command=[sys.executable, str(server), "--data-dir", str(data_dir), "--fail-mode", fail_mode],
        cwd=data_dir,
        timeout=timeout,
        enabled=True,
        allow_tools=allow,
        deny_tools=deny,
        write_tools=["flag_incident"],
    )
    return MCPManager([cfg])


def test_mcp_tool_discovery_invocation_and_stats(project, tmp_path):
    mcp = sysmon_manager(tmp_path)
    policy = project.policy()
    store = Store(policy.state_dir)
    model = ScriptedModel([
        calls(
            call("mcp__sysmon__list_incidents", "m1", status="open"),
            call("mcp__sysmon__get_service_limits", "m2", service="ingestd"),
        ),
        answer("checked"),
    ])
    rt = Runtime(policy, store, model, out=lambda _: None, mcp=mcp)
    try:
        run = rt.advance(rt.start("inspect incidents", mode="auto"))
        assert run["status"] == "finished"
        msgs = tool_messages(run)
        listed = json.loads(msgs["m1"])
        assert len(listed) == 3
        limits = json.loads(msgs["m2"])
        assert limits["max_rss_mb"] == 1024

        evts = events.read_events(store.run_events_path(run["run_id"]))
        stats = events.summarize_events(evts)
        assert stats["mcp_calls"] == {"sysmon/list_incidents": 1, "sysmon/get_service_limits": 1}
    finally:
        mcp.close_all()


def test_mcp_policy_deny_and_safe_confirmation(project, tmp_path):
    mcp_denied = sysmon_manager(tmp_path / "d", allow_flag=False)
    policy = project.policy()
    store = Store(policy.state_dir)
    rt = Runtime(
        policy,
        store,
        ScriptedModel([
            calls(call("mcp__sysmon__flag_incident", "f1", incident_id="INC-101", note="triaged")),
            answer("denied"),
        ]),
        out=lambda _: None,
        mcp=mcp_denied,
    )
    try:
        run = rt.advance(rt.start("flag it", mode="auto"))
        assert "denied by policy: MCP tool is denied by policy: sysmon/flag_incident" in tool_messages(run)["f1"]
        evts = events.read_events(store.run_events_path(run["run_id"]))
        assert any(e["type"] == "tool_denied" and e["data"].get("mcp_tool") == "flag_incident" for e in evts)
    finally:
        mcp_denied.close_all()

    mcp_write = sysmon_manager(tmp_path / "w", allow_flag=True)
    rt2 = Runtime(
        policy,
        store,
        ScriptedModel([
            calls(call("mcp__sysmon__flag_incident", "f2", incident_id="INC-101", note="ok")),
            answer("done"),
        ]),
        out=lambda _: None,
        mcp=mcp_write,
    )
    try:
        run2 = rt2.advance(rt2.start("flag safe", mode="safe"))
        assert run2["status"] == "waiting"
        assert run2["waiting"]["kind"] == "confirm"
        rt2.reject(run2, "read only audit")
        rt2.advance(run2)
        assert "rejected by the user: read only audit" in tool_messages(run2)["f2"]
    finally:
        mcp_write.close_all()


def test_mcp_error_and_timeout_are_handled_and_logged(project, tmp_path):
    mcp_err = sysmon_manager(tmp_path / "err", fail_mode="error")
    policy = project.policy()
    store = Store(policy.state_dir)
    rt = Runtime(
        policy,
        store,
        ScriptedModel([calls(call("mcp__sysmon__list_incidents", "e1", status="open")), answer("unavailable")]),
        out=lambda _: None,
        mcp=mcp_err,
    )
    try:
        run = rt.advance(rt.start("check", mode="auto"))
        assert run["status"] == "finished"
        assert "connection refused" in tool_messages(run)["e1"]
        evts = events.read_events(store.run_events_path(run["run_id"]))
        assert any(e["type"] == "mcp_error" and e["data"].get("server") == "sysmon" for e in evts)
    finally:
        mcp_err.close_all()

    mcp_to = sysmon_manager(tmp_path / "to", fail_mode="timeout", timeout=0.3)
    rt2 = Runtime(
        policy,
        store,
        ScriptedModel([calls(call("mcp__sysmon__list_incidents", "t1", status="open")), answer("timed out")]),
        out=lambda _: None,
        mcp=mcp_to,
    )
    try:
        run2 = rt2.advance(rt2.start("check timeout", mode="auto"))
        assert run2["status"] == "finished"
        assert "timed out" in tool_messages(run2)["t1"]
        evts2 = events.read_events(store.run_events_path(run2["run_id"]))
        assert any(e["type"] == "mcp_error" for e in evts2)
    finally:
        mcp_to.close_all()


def test_second_mcp_server_plugs_in_via_config_without_loop_changes(project, tmp_path):
    echo_script = tmp_path / "echo_mcp.py"
    echo_script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    if req.get('id') is None: continue\n"
        "    m = req['method']\n"
        "    if m == 'initialize': res = {'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'echo','version':'1.0'}}\n"
        "    elif m == 'tools/list': res = {'tools':[{'name':'ping_host','description':'Ping a host','inputSchema':{'type':'object','properties':{'host':{'type':'string'}},'required':['host'],'additionalProperties':False}}]}\n"
        "    elif m == 'tools/call': res = {'content':[{'type':'text','text':'pong:' + req['params']['arguments']['host']}],'isError':False}\n"
        "    else: res = {}\n"
        "    sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':res}) + '\\n'); sys.stdout.flush()\n",
        encoding="utf-8",
    )
    cfg_path = tmp_path / "mcp.json"
    cfg_path.write_text(
        json.dumps({"servers": {"netecho": {"command": ["{python}", str(echo_script)], "timeout": 5, "enabled": True}}}),
        encoding="utf-8",
    )
    mcp = MCPManager(config_path=cfg_path)
    policy = project.policy()
    store = Store(policy.state_dir)
    rt = Runtime(
        policy,
        store,
        ScriptedModel([calls(call("mcp__netecho__ping_host", "p1", host="sys-01")), answer("pong")]),
        out=lambda _: None,
        mcp=mcp,
    )
    try:
        run = rt.advance(rt.start("ping", mode="auto"))
        assert tool_messages(run)["p1"] == "pong:sys-01"
    finally:
        mcp.close_all()
