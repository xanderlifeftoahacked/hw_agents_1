import json
import shutil
from pathlib import Path

from codeagent.llm import Reply, ScriptedModel, call
from codeagent.market import Marketplace
from codeagent.runtime import Runtime
from codeagent.skills import SkillRegistry
from codeagent.store import Store
from codeagent.updater import SkillUpdater, evaluate_decision

from helpers import ROOT, answer, calls
from test_evals import scripted_eval_model


def setup_market(tmp_path: Path, project):
    sdir = tmp_path / "skills"
    shutil.copytree(ROOT / "skills", sdir)
    mcfg = tmp_path / "market.json"
    mcfg.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "name": "syslab-market",
                        "path": str((ROOT / "marketplace" / "v1").resolve()),
                        "enabled": True,
                        "auto_update": True,
                        "check_interval_seconds": 300,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    registry = SkillRegistry(sdir)
    store = Store(project.policy().state_dir)
    market = Marketplace(mcfg, registry, store)
    return market, registry, store


def test_marketplace_discovery_install_update_idempotency_and_broken_resilience(project, tmp_path):
    market, registry, store = setup_market(tmp_path, project)

    first = market.check_updates(force=True, stage_only=False)
    assert first["updates"] == []
    assert first["new_skills"] == []

    market.set_source_flags("syslab-market", path=str((ROOT / "marketplace" / "v2").resolve()), auto_update=False)
    disabled_check = market.check_updates(force=True, stage_only=False)
    assert any(u["name"] == "sys-incident-triage" for u in disabled_check["updates"])
    assert any(s["name"] == "elf-binary-audit" for s in disabled_check["new_skills"])
    assert disabled_check["applied"] == []
    assert registry.skills["sys-incident-triage"].version == "1.0.0"

    assert [m["name"] for m in market.search("elf")] == ["elf-binary-audit"]
    installed = market.install("elf-binary-audit")
    assert installed["version"] == "1.0.0"
    assert "elf-binary-audit" in registry.skills

    policy = project.policy()
    rt = Runtime(
        policy,
        store,
        ScriptedModel([calls(call("write_file", "w1", path="x.txt", content="1")), answer("done")]),
        out=lambda _: None,
        skills=registry,
        market=market,
    )
    in_progress = rt.start("hold snapshot", mode="safe")
    assert in_progress["skill_snapshot"]["sys-incident-triage"]["version"] == "1.0.0"

    market.set_source_flags("syslab-market", auto_update=True)
    applied = market.check_updates(force=True, stage_only=False)
    assert len(applied["applied"]) == 1
    assert registry.skills["sys-incident-triage"].version == "1.1.0"
    assert in_progress["skill_snapshot"]["sys-incident-triage"]["version"] == "1.0.0"

    repeat = market.check_updates(force=True, stage_only=False)
    assert repeat["updates"] == []
    assert repeat["applied"] == []

    market.set_source_flags("syslab-market", path=str((ROOT / "marketplace" / "broken").resolve()), auto_update=True)
    broken = market.check_updates(force=True, stage_only=False)
    assert broken["errors"]
    assert registry.skills["sys-incident-triage"].version == "1.1.0"


def test_eval_gated_update_accept_reject_and_rollback(project, tmp_path):
    market, registry, store = setup_market(tmp_path, project)
    market.set_source_flags("syslab-market", path=str((ROOT / "marketplace" / "v2").resolve()), auto_update=True)
    staged = market.check_updates(force=True, stage_only=True)
    assert len(staged["staged"]) == 1
    assert registry.skills["sys-incident-triage"].version == "1.0.0"

    updater = SkillUpdater(ROOT, project.policy(), market, store)
    accept_res = updater.evaluate_candidate(
        "sys-incident-triage",
        model_factory=scripted_eval_model,
        trials=1,
        case_ids=["case_1_mcp_triage", "case_3_plain_config_extract"],
        out=lambda _: None,
    )
    assert accept_res["decision"]["decision"] == "accept"
    assert registry.skills["sys-incident-triage"].version == "1.1.0"

    rb = market.rollback_skill("sys-incident-triage")
    assert rb["version"] == "1.0.0"
    assert registry.skills["sys-incident-triage"].version == "1.0.0"

    market.check_updates(force=True, stage_only=True)

    def regressing_factory(cid, var, tr):
        if var == "new" and cid == "case_1_mcp_triage":
            return ScriptedModel([Reply(content="gave up", usage={"prompt_tokens": 100, "completion_tokens": 10})])
        return scripted_eval_model(cid, var, tr)

    reject_res = updater.evaluate_candidate(
        "sys-incident-triage",
        model_factory=regressing_factory,
        trials=1,
        case_ids=["case_1_mcp_triage"],
        out=lambda _: None,
    )
    assert reject_res["decision"]["decision"] == "reject"
    assert registry.skills["sys-incident-triage"].version == "1.0.0"


def test_decision_rule_rejects_token_spike_and_incomplete_usage():
    base = {
        "variants": ["old", "new"],
        "cases": {
            "c1": {
                "old": {"trials": 3, "outcome_passed": 3},
                "new": {"trials": 3, "outcome_passed": 3},
            }
        },
        "overall": {
            "old": {"routing_passed": 3, "denials": 0, "usage_status": "complete", "avg_total_tokens": 1000.0},
            "new": {"routing_passed": 3, "denials": 0, "usage_status": "complete", "avg_total_tokens": 1350.0},
        },
    }
    spike = evaluate_decision(base, max_token_increase_pct=20.0)
    assert spike["decision"] == "reject"
    assert any("increased by 35.0%" in r for r in spike["reasons"])

    base["overall"]["new"]["avg_total_tokens"] = 1000.0
    base["overall"]["new"]["usage_status"] = "partial"
    incomplete = evaluate_decision(base, max_token_increase_pct=20.0)
    assert incomplete["decision"] == "reject"
    assert any("incomplete usage" in r for r in incomplete["reasons"])
