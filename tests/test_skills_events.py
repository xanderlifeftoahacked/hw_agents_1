import json
import shutil
from pathlib import Path

from codeagent import events
from codeagent.llm import Reply, ScriptedModel, call
from codeagent.runtime import Runtime
from codeagent.skills import SkillRegistry
from codeagent.store import Store

from helpers import ROOT, answer, calls, tool_messages


def copy_skills(dest: Path) -> Path:
    shutil.copytree(ROOT / "skills", dest)
    return dest


def test_progressive_disclosure_and_no_skills_variant_a(project, tmp_path):
    sdir = copy_skills(tmp_path / "skills")
    registry = SkillRegistry(sdir)
    policy = project.policy()
    store = Store(policy.state_dir)

    model_a = ScriptedModel([answer("done A")])
    rt_a = Runtime(policy, store, model_a, out=lambda _: None, skills=registry, skills_enabled=False)
    run_a = rt_a.advance(rt_a.start("check order", mode="auto", skills_enabled=False))
    assert "load_skill" not in model_a.requests[0]["tools"]
    assert "REQUIRED SKILL WORKFLOW" not in model_a.requests[0]["messages"][0]["content"]
    assert run_a["status"] == "finished"

    model_b = ScriptedModel([
        Reply(tool_calls=[call("load_skill", "s1", name="c-bug-triage")], usage={"prompt_tokens": 100, "completion_tokens": 20}),
        Reply(content="loaded and done", usage={"prompt_tokens": 180, "completion_tokens": 30, "cached_tokens": 50}),
    ])
    rt_b = Runtime(policy, store, model_b, out=lambda _: None, skills=registry, skills_enabled=True)
    run_b = rt_b.advance(rt_b.start("fix C bug", mode="auto", skills_enabled=True))
    sys_msg = model_b.requests[0]["messages"][0]["content"]
    assert "c-bug-triage" in sys_msg
    assert "Recompile with" not in sys_msg
    assert "load_skill" in model_b.requests[0]["tools"]
    assert "Recompile with" in tool_messages(run_b)["s1"]

    evts = events.read_events(store.run_events_path(run_b["run_id"]))
    assert all({"id", "time", "session_id", "run_id", "type", "data"} <= set(e) for e in evts)
    stats = events.summarize_events(evts)
    assert stats["skills"] == {"c-bug-triage": 1}
    assert stats["unique_skills"] == 1
    assert stats["usage"]["input_tokens"] == 280
    assert stats["usage"]["output_tokens"] == 50
    assert stats["usage"]["cached_tokens"] == 50
    assert stats["usage"]["usage_status"] == "complete"


def test_invalid_skill_does_not_break_other_skills_and_new_folder_loads(project, tmp_path):
    sdir = copy_skills(tmp_path / "skills")
    bad_dir = sdir / "broken-skill"
    bad_dir.mkdir()
    (bad_dir / "SKILL.md").write_text("no frontmatter here", encoding="utf-8")

    new_dir = sdir / "strace-check"
    new_dir.mkdir()
    (new_dir / "SKILL.md").write_text(
        "---\nname: strace-check\ndescription: Inspect Linux syscall traces.\n---\n\n1. Inspect EACCES and ENOENT.\n",
        encoding="utf-8",
    )

    registry = SkillRegistry(sdir)
    assert "c-bug-triage" in registry.skills
    assert "strace-check" in registry.skills
    assert len(registry.errors) == 1
    assert "frontmatter" in registry.errors[0]["error"]

    policy = project.policy()
    store = Store(policy.state_dir)
    rt = Runtime(policy, store, ScriptedModel([answer("ok")]), out=lambda _: None, skills=registry)
    run = rt.advance(rt.start("hi", mode="auto"))
    evts = events.read_events(store.run_events_path(run["run_id"]))
    assert any(e["type"] == "skill_error" for e in evts)


def test_skill_cannot_override_policy_and_session_keeps_context(project, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-supersecret1234567890")
    sdir = copy_skills(tmp_path / "skills")
    registry = SkillRegistry(sdir)
    policy = project.policy()
    store = Store(policy.state_dir)
    model = ScriptedModel([
        calls(call("load_skill", "s1", name="c-bug-triage"), call("write_file", "w1", path="test_order.py", content="sk-supersecret1234567890")),
        answer("first answer"),
        answer("follow-up answer"),
    ])
    rt = Runtime(policy, store, model, out=lambda _: None, skills=registry)
    session = rt.start_session(mode="auto")
    r1 = rt.advance(rt.start("first task", mode="auto", session_id=session["session_id"]))
    assert "read-only by policy" in tool_messages(r1)["w1"]

    r2 = rt.advance(rt.start("follow up", mode="auto", session_id=session["session_id"]))
    assert r2["status"] == "finished"
    sent_contents = [m.get("content", "") for m in model.requests[-1]["messages"]]
    assert "first answer" in sent_contents

    raw_log = store.session_events_path(session["session_id"]).read_text(encoding="utf-8")
    assert "sk-supersecret1234567890" not in raw_log
    assert "[REDACTED]" in raw_log


def test_partial_and_unknown_usage_accounting():
    evts = [
        {"id": "e1", "time": "2026-11-27T10:00:00+03:00", "session_id": "s1", "run_id": "r1", "type": "model_response",
         "data": {"actor": "agent", "input_tokens": 100, "output_tokens": 20, "usage_status": "complete", "estimated_input_tokens": 90, "estimated_output_tokens": 18}},
        {"id": "e2", "time": "2026-11-27T10:00:01+03:00", "session_id": "s1", "run_id": "r1", "type": "model_response",
         "data": {"actor": "agent", "input_tokens": None, "output_tokens": None, "usage_status": "unknown", "estimated_input_tokens": 110, "estimated_output_tokens": 25}},
        {"id": "e3", "time": "2026-11-27T10:00:02+03:00", "session_id": "s1", "run_id": "r1", "type": "model_response",
         "data": {"actor": "doctor", "input_tokens": 500, "output_tokens": 80, "usage_status": "complete"}},
    ]
    stats = events.summarize_events(evts)
    assert stats["usage"]["usage_status"] == "partial"
    assert stats["usage"]["input_tokens"] == 100
    assert stats["usage"]["estimated_input_tokens"] == 200
    assert stats["doctor_usage"]["input_tokens"] == 500
    assert stats["doctor_usage"]["usage_status"] == "complete"
