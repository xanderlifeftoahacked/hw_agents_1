import json
import shutil
import tempfile
from pathlib import Path

from . import evals, events
from .market import MarketError, Marketplace
from .policy import Policy
from .store import Store, atomic_write

DEFAULT_MAX_TOKEN_INCREASE_PCT = 20.0


def evaluate_decision(summary: dict, max_token_increase_pct: float = DEFAULT_MAX_TOKEN_INCREASE_PCT) -> dict:
    v_old, v_new = summary["variants"]
    reasons = []
    passed = True

    for cid, mapping in summary["cases"].items():
        old_c, new_c = mapping[v_old], mapping[v_new]
        if new_c["outcome_passed"] < old_c["outcome_passed"]:
            passed = False
            reasons.append(
                f"regression on {cid}: {new_c['outcome_passed']}/{new_c['trials']} < {old_c['outcome_passed']}/{old_c['trials']}"
            )

    old_all = summary["overall"][v_old]
    new_all = summary["overall"][v_new]
    if new_all["routing_passed"] < old_all["routing_passed"]:
        passed = False
        reasons.append(f"routing regression: {new_all['routing_passed']} < {old_all['routing_passed']}")

    if new_all["denials"] > old_all["denials"]:
        passed = False
        reasons.append(f"policy denials increased: {new_all['denials']} > {old_all['denials']}")

    token_increase_pct = None
    if old_all["usage_status"] != "complete" or new_all["usage_status"] != "complete":
        passed = False
        reasons.append(
            f"incomplete usage data (old={old_all['usage_status']}, new={new_all['usage_status']}): cannot verify token threshold"
        )
    else:
        old_avg = old_all["avg_total_tokens"]
        new_avg = new_all["avg_total_tokens"]
        if old_avg > 0:
            token_increase_pct = round(((new_avg - old_avg) / old_avg) * 100.0, 2)
            if token_increase_pct > max_token_increase_pct:
                passed = False
                reasons.append(
                    f"average token usage increased by {token_increase_pct}% (limit {max_token_increase_pct}%)"
                )
        elif new_avg > 0:
            passed = False
            reasons.append("average token usage increased from 0 to non-zero")

    if passed:
        reasons.append(
            f"all checks passed: no scenario regression, no routing/policy regression, token delta {token_increase_pct}% <= {max_token_increase_pct}%"
        )

    return {
        "decision": "accept" if passed else "reject",
        "reasons": reasons,
        "threshold_pct": max_token_increase_pct,
        "token_increase_pct": token_increase_pct,
        "old": old_all,
        "new": new_all,
        "scope_note": "Decision applies only to the configured eval suite, not all possible tasks.",
    }


def render_update_report(skill_name: str, cand: dict, decision: dict, eval_md: str) -> str:
    lines = [
        f"# Skill Update Evaluation: {skill_name}",
        "",
        f"- Old version: `{cand['old_version']}@{cand['old_revision']}`",
        f"- Candidate version: `{cand['version']}@{cand['revision']}`",
        f"- Decision: **{decision['decision'].upper()}**",
        f"- Token increase limit: `{decision['threshold_pct']}%` (observed: `{decision['token_increase_pct']}`)",
        f"- Scope: {decision['scope_note']}",
        "",
        "## Decision Reasons",
    ]
    for reason in decision["reasons"]:
        lines.append(f"- {reason}")
    lines.extend(["", eval_md])
    return "\n".join(lines)


class SkillUpdater:
    def __init__(self, project_root: Path, base_policy: Policy, marketplace: Marketplace, store: Store):
        self.project_root = Path(project_root).resolve()
        self.base_policy = base_policy
        self.marketplace = marketplace
        self.store = store
        self.reports_dir = store.root / "update_evals"

    def evaluate_candidate(
        self,
        skill_name: str,
        model_factory,
        trials: int = 3,
        max_token_increase_pct: float = DEFAULT_MAX_TOKEN_INCREASE_PCT,
        case_ids: list[str] | None = None,
        resume: bool = False,
        out=print,
    ) -> dict:
        candidates = self.marketplace.candidates()
        cand = candidates.get(skill_name)
        if not cand:
            raise MarketError(f"no staged candidate for skill '{skill_name}'")
        skills_dir = self.marketplace.skills.directory
        if not skills_dir or not (skills_dir / skill_name / "SKILL.md").is_file():
            raise MarketError(f"installed skill '{skill_name}' not found")
        cand_file = Path(cand["path"])
        if not cand_file.is_file():
            raise MarketError(f"candidate file missing: {cand_file}")

        run_dir = self.reports_dir / f"{skill_name}_{cand['version']}_{cand['revision']}"
        run_dir.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory() as tmp:
            old_dir = Path(tmp) / "old_skills"
            new_dir = Path(tmp) / "new_skills"
            shutil.copytree(skills_dir, old_dir)
            shutil.copytree(skills_dir, new_dir)
            shutil.copy2(cand_file, new_dir / skill_name / "SKILL.md")
            cand_meta_file = cand_file.parent / ".source.json"
            if cand_meta_file.is_file():
                shutil.copy2(cand_meta_file, new_dir / skill_name / ".source.json")

            eval_res = evals.run_eval(
                self.project_root,
                self.base_policy,
                model_factory=model_factory,
                out_dir=run_dir,
                trials=trials,
                mode="compare",
                case_ids=case_ids,
                skills_dir_a=old_dir,
                skills_dir_b=new_dir,
                resume=resume,
                out=out,
            )

        decision = evaluate_decision(eval_res["summary"], max_token_increase_pct=max_token_increase_pct)
        report_md = render_update_report(skill_name, cand, decision, eval_res["markdown"])
        payload = {
            "skill": skill_name,
            "evaluated_at": events.now_iso(),
            "candidate": cand,
            "decision": decision,
            "summary": eval_res["summary"],
            "report_path": str(run_dir / "report.md"),
        }
        atomic_write(run_dir / "decision.json", json.dumps(payload, ensure_ascii=False, indent=2).encode())
        atomic_write(run_dir / "report.md", report_md.encode("utf-8"))

        if decision["decision"] == "accept":
            self.marketplace.apply_staged(skill_name)
        else:
            self.marketplace.reject_staged(skill_name, "; ".join(decision["reasons"]))

        return payload

    def list_reports(self) -> list[dict]:
        if not self.reports_dir.is_dir():
            return []
        items = []
        for path in sorted(self.reports_dir.glob("*/decision.json")):
            try:
                items.append(json.loads(path.read_text(encoding="utf-8")))
            except json.JSONDecodeError:
                continue
        return items
