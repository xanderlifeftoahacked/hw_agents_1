from codeagent import doctor
from codeagent.llm import Reply, ScriptedModel, call
from codeagent.runtime import Runtime
from codeagent.skills import SkillRegistry
from codeagent.store import Store

from helpers import FIXED, ROOT, answer, calls


def test_doctor_detects_all_four_issue_types_and_reports_limitations(project):
    policy = project.policy()
    store = Store(policy.state_dir)
    registry = SkillRegistry(ROOT / "skills")
    model = ScriptedModel([
        Reply(
            tool_calls=[
                call("read_file", "r1", path="order.py"),
                call("read_file", "r2", path="order.py"),
                call("read_file", "e1", path="missing.py"),
                call("read_file", "e2", path="missing.py"),
                call("write_file", "w1", path="order.py", content=FIXED),
            ],
            usage=None,
        ),
        Reply(tool_calls=[call("load_skill", "s1", name="c-bug-triage")], usage=None),
        Reply(content="finished without running tests", usage=None),
    ])
    rt = Runtime(policy, store, model, out=lambda _: None, skills=registry)
    session = rt.start_session(mode="auto")
    run = rt.advance(rt.start("messy run", mode="auto", session_id=session["session_id"]))
    assert run["status"] == "finished"

    report = doctor.analyze_session(store, session["session_id"])
    kinds = {f["kind"] for f in report["findings"]}
    assert kinds == {"repeated_errors", "redundant_reads", "unused_skill", "unverified_completion"}
    for finding in report["findings"]:
        assert finding["run_id"] == run["run_id"]
        assert finding["event_ids"]
        assert finding["counts"]
        assert finding["interpretation"]
        assert finding["recommendation"]
    assert any("unknown" in note for note in report["limitations"])
    rendered = doctor.format_doctor_report(report)
    assert "Session Doctor" in rendered


def test_doctor_reports_no_issues_for_clean_verified_session(project):
    policy = project.policy()
    store = Store(policy.state_dir)
    registry = SkillRegistry(ROOT / "skills")
    model = ScriptedModel([
        Reply(
            tool_calls=[call("load_skill", "s1", name="c-bug-triage")],
            usage={"prompt_tokens": 120, "completion_tokens": 15},
        ),
        Reply(
            tool_calls=[call("read_file", "r1", path="order.py")],
            usage={"prompt_tokens": 200, "completion_tokens": 20},
        ),
        Reply(
            tool_calls=[call("write_file", "w1", path="order.py", content=FIXED)],
            usage={"prompt_tokens": 250, "completion_tokens": 60},
        ),
        Reply(
            tool_calls=[call("Bash", "b1", command="python3 -m unittest -v", cwd=".")],
            usage={"prompt_tokens": 280, "completion_tokens": 20},
        ),
        Reply(content="Fixed and verified.", usage={"prompt_tokens": 300, "completion_tokens": 12}),
    ])
    rt = Runtime(policy, store, model, out=lambda _: None, skills=registry)
    session = rt.start_session(mode="auto")
    run = rt.advance(rt.start("clean fix", mode="auto", session_id=session["session_id"]))
    assert run["status"] == "finished"

    report = doctor.analyze_session(store, session["session_id"])
    assert report["findings"] == []
    assert report["limitations"] == []
    assert report["stats"]["usage"]["usage_status"] == "complete"
    assert report["stats"]["usage"]["input_tokens"] == 1150
