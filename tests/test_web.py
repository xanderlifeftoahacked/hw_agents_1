import json
import shutil
import threading
import time
import urllib.request
from pathlib import Path

from codeagent.llm import Reply, ScriptedModel, call
from codeagent.web import create_server

from helpers import FIXED, ROOT, answer, calls


def http_json(base: str, path: str, body=None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_web_ui_end_to_end_session_approval_doctor_and_settings(project, tmp_path):
    sdir = project.root / "skills"
    shutil.copytree(ROOT / "skills", sdir)
    mcfg = project.root / "market.json"
    mcfg.write_text(
        json.dumps({"sources": [{"name": "syslab", "path": str((ROOT / "marketplace" / "v2").resolve()), "enabled": True, "auto_update": False}]}),
        encoding="utf-8",
    )
    policy_file = project.root / "policy.toml"
    policy_file.write_text(
        policy_file.read_text() + '\n[skills]\ndir = "skills"\n\n[market]\nconfig = "market.json"\n',
        encoding="utf-8",
    )

    replies_queue = [
        ScriptedModel([
            Reply(tool_calls=[call("write_file", "w1", path="order.py", content=FIXED)], usage={"prompt_tokens": 120, "completion_tokens": 30}),
            Reply(content="Updated order.py", usage={"prompt_tokens": 150, "completion_tokens": 20}),
        ]),
        ScriptedModel([Reply(content="Updated order.py", usage={"prompt_tokens": 150, "completion_tokens": 20})]),
    ]

    def next_model():
        return replies_queue.pop(0) if replies_queue else ScriptedModel([answer("ok")])

    server, backend = create_server(str(policy_file), host="127.0.0.1", port=0, model_factory=next_model)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            assert b"CodeAgent" in resp.read()

        overview = http_json(base, "/api/state")
        assert len(overview["skills"]) == 3

        http_json(base, "/api/skills/toggle", {"name": "sql-migration-review", "enabled": False})
        overview2 = http_json(base, "/api/state")
        sql_skill = [s for s in overview2["skills"] if s["name"] == "sql-migration-review"][0]
        assert sql_skill["enabled"] is False

        sess = http_json(base, "/api/sessions", {"mode": "safe", "plan_mode": False, "skills_enabled": True})
        sid = sess["session_id"]
        sent = http_json(base, f"/api/sessions/{sid}/message", {"message": "fix order.py", "mode": "safe"})
        rid = sent["run_id"]

        for _ in range(40):
            sdata = http_json(base, f"/api/sessions/{sid}")
            if sdata["pending"] is not None:
                break
            time.sleep(0.05)
        assert sdata["pending"]["waiting"]["kind"] == "confirm"

        http_json(base, f"/api/runs/{rid}/approve", {})
        for _ in range(40):
            sdata = http_json(base, f"/api/sessions/{sid}")
            if sdata["runs"][0]["status"] == "finished":
                break
            time.sleep(0.05)
        assert sdata["runs"][0]["status"] == "finished"
        assert sdata["stats"]["usage"]["usage_status"] == "complete"

        doc = http_json(base, f"/api/doctor/{sid}")
        assert any(f["kind"] == "unverified_completion" for f in doc["findings"])

        chk = http_json(base, "/api/market/check", {"stage_only": True})
        assert any(s["name"] == "elf-binary-audit" for s in chk["new_skills"])
        http_json(base, "/api/market/install", {"name": "elf-binary-audit"})
        overview3 = http_json(base, "/api/state")
        assert any(s["name"] == "elf-binary-audit" for s in overview3["skills"])
    finally:
        server.shutdown()
        server.server_close()
        backend.close()
