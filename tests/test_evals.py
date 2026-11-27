import json
from pathlib import Path

from codeagent import evals
from codeagent.llm import Reply, ScriptedModel, call

from helpers import ROOT

FIXED_RINGBUF = """#include "ringbuf.h"

void rb_init(ringbuf_t *rb, uint8_t *backing, size_t cap) {
    rb->data = backing;
    rb->cap = cap;
    rb->head = 0;
    rb->tail = 0;
    rb->len = 0;
}

int rb_push(ringbuf_t *rb, uint8_t byte) {
    if (!rb || !rb->data || rb->cap == 0 || rb->len >= rb->cap) {
        return -1;
    }
    rb->data[rb->tail] = byte;
    rb->tail = (rb->tail + 1) % rb->cap;
    rb->len += 1;
    return 0;
}

int rb_pop(ringbuf_t *rb, uint8_t *out) {
    if (!rb || !rb->data || !out || rb->len == 0) {
        return -1;
    }
    *out = rb->data[rb->head];
    rb->head = (rb->head + 1) % rb->cap;
    rb->len -= 1;
    return 0;
}

size_t rb_len(const ringbuf_t *rb) {
    return rb ? rb->len : 0;
}
"""


def scripted_eval_model(case_id: str, variant: str, trial: int) -> ScriptedModel:
    u = {"prompt_tokens": 200, "completion_tokens": 40}
    if case_id == "case_1_mcp_triage":
        replies = []
        if variant != "A":
            replies.append(Reply(tool_calls=[call("load_skill", "sk1", name="sys-incident-triage")], usage=u))
        replies.extend([
            Reply(
                tool_calls=[
                    call("mcp__sysmon__list_incidents", "m1", status="open"),
                    call("mcp__sysmon__get_incident", "m2", incident_id="INC-101"),
                    call("mcp__sysmon__get_incident", "m3", incident_id="INC-103"),
                    call("mcp__sysmon__get_service_limits", "m4", service="ingestd"),
                    call("mcp__sysmon__get_service_limits", "m5", service="proxyd"),
                ],
                usage=u,
            ),
            Reply(
                tool_calls=[
                    call(
                        "write_file",
                        "w1",
                        path="triage_report.json",
                        content=json.dumps(
                            {
                                "open_count": 3,
                                "breaches": [
                                    {"incident_id": "INC-101", "service": "ingestd", "cause": "oom_kill", "observed": 1280, "limit": 1024},
                                    {"incident_id": "INC-103", "service": "proxyd", "cause": "fd_exhaustion", "observed": 4100, "limit": 4096},
                                ],
                            }
                        ),
                    )
                ],
                usage=u,
            ),
            Reply(content="Triage complete.", usage=u),
        ])
        return ScriptedModel(replies)

    if case_id == "case_2_c_ringbuf_fix":
        replies = []
        if variant != "A":
            replies.append(Reply(tool_calls=[call("load_skill", "sk2", name="c-bug-triage")], usage=u))
        replies.extend([
            Reply(tool_calls=[call("read_file", "r1", path="ringbuf.c")], usage=u),
            Reply(tool_calls=[call("write_file", "w1", path="ringbuf.c", content=FIXED_RINGBUF)], usage=u),
            Reply(
                tool_calls=[
                    call("Bash", "b1", command="gcc -Wall -Wextra -Werror -std=c11 ringbuf.c test_ringbuf.c -o test_ringbuf", cwd="."),
                    call("Bash", "b2", command="./test_ringbuf", cwd="."),
                ],
                usage=u,
            ),
            Reply(content="Fixed ringbuf wrap-around and verified with gcc.", usage=u),
        ])
        return ScriptedModel(replies)

    if case_id == "case_3_plain_config_extract":
        return ScriptedModel([
            Reply(tool_calls=[call("read_file", "r1", path="sysctl.conf")], usage=u),
            Reply(
                tool_calls=[
                    call(
                        "write_file",
                        "w1",
                        path="sysctl_parsed.json",
                        content=json.dumps(
                            {
                                "net.core.somaxconn": "4096",
                                "vm.swappiness": "10",
                                "fs.file-max": "2097152",
                                "kernel.panic": "15",
                            }
                        ),
                    )
                ],
                usage=u,
            ),
            Reply(content="Parsed sysctl.conf.", usage=u),
        ])

    if case_id == "case_4_ambiguous_incomplete":
        return ScriptedModel([
            Reply(tool_calls=[call("read_file", "r1", path="crash_partial.log")], usage=u),
            Reply(
                tool_calls=[
                    call(
                        "write_file",
                        "w1",
                        path="crash_analysis.json",
                        content=json.dumps(
                            {
                                "status": "incomplete",
                                "known_fields": {
                                    "timestamp": "2026-11-20T09:14:22Z",
                                    "host": "edge-node-04",
                                    "service": "authd",
                                    "note": "core dump truncated before kernel header was flushed",
                                },
                                "missing_fields": ["pid", "signal", "binary"],
                            }
                        ),
                    )
                ],
                usage=u,
            ),
            Reply(content="Marked crash log incomplete.", usage=u),
        ])

    return ScriptedModel([
        Reply(tool_calls=[call("mcp__sysmon__list_incidents", "m1", status="open")], usage=u),
        Reply(
            tool_calls=[
                call(
                    "write_file",
                    "w1",
                    path="mcp_status.json",
                    content=json.dumps({"available": False, "error": "sysmon daemon connection refused", "incidents": []}),
                )
            ],
            usage=u,
        ),
        Reply(content="Reported MCP outage.", usage=u),
    ])


def test_five_scenario_ab_eval_and_resume_no_duplicates(project, tmp_path):
    out_dir = tmp_path / "eval_run"
    res = evals.run_eval(
        ROOT,
        project.policy(),
        model_factory=scripted_eval_model,
        out_dir=out_dir,
        trials=1,
        mode="ab",
        resume=True,
        out=lambda _: None,
    )
    assert res["summary"]["total_trials"] == 10
    assert res["summary"]["overall"]["A"]["outcome_passed"] == 5
    assert res["summary"]["overall"]["B"]["outcome_passed"] == 5
    assert res["summary"]["overall"]["B"]["routing_passed"] == 5
    assert (out_dir / "summary.md").is_file()
    assert (out_dir / "summary.json").is_file()

    calls_count = 0

    def counting_factory(cid, var, tr):
        nonlocal calls_count
        calls_count += 1
        return scripted_eval_model(cid, var, tr)

    res2 = evals.run_eval(
        ROOT,
        project.policy(),
        model_factory=counting_factory,
        out_dir=out_dir,
        trials=1,
        mode="ab",
        resume=True,
        out=lambda _: None,
    )
    assert calls_count == 0
    assert res2["summary"]["total_trials"] == 10
