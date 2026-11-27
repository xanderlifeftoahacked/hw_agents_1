import argparse
import difflib
import json
import os
import sys
from pathlib import Path

from . import budget, doctor, evals, events, journal, planning
from .guard import MODES
from .journal import RollbackConflict
from .llm import OpenAIModel
from .market import MarketError, Marketplace
from .mcp_client import MCPManager
from .policy import PolicyError, load_policy
from .runtime import Runtime, UserError
from .skills import SkillRegistry
from .store import RunNotFound, Store
from .updater import DEFAULT_MAX_TOKEN_INCREASE_PCT, SkillUpdater

ERRORS = (UserError, PolicyError, RunNotFound, RollbackConflict, MarketError)

HELP = """Type a message for the agent or a command:
  /mode safe|auto          mode for new runs
  /plan on|off             Plan Mode for new runs
  /skills [on|off|enable NAME|disable NAME]
  /mcp                     show MCP servers and tools
  /stats [ID]              token and tool statistics (session or run)
  /doctor [SESSION_ID]     analyze saved session events
  /market check|search Q|install NAME|eval NAME|rollback NAME|autoupdate SRC on|off
  /sessions, /session ID, /new
  /runs, /resume ID, /status [ID], /tasks [ID], /diff [ID], /rollback [ID]
  /help, /exit"""


def short_hash(digest: str | None) -> str:
    return digest[:10] if digest else "no file"


def build_context(policy_path: str, model=None, skills_enabled: bool = True, connect_mcp: bool = True):
    policy = load_policy(policy_path)
    store = Store(policy.state_dir)
    settings = store.load_settings()
    disabled = set(settings.get("disabled_skills") or [])
    skills = SkillRegistry(policy.skills_dir, disabled=disabled) if policy.skills_dir else None
    mcp = MCPManager(config_path=policy.mcp_config) if policy.mcp_config else None
    if mcp is not None and connect_mcp:
        mcp.connect_all()
    market = Marketplace(policy.market_config, skills, store) if (policy.market_config and skills) else None
    runtime = Runtime(
        policy,
        store,
        model or OpenAIModel(),
        skills=skills,
        mcp=mcp,
        market=market,
        skills_enabled=skills_enabled,
    )
    return runtime, policy, store, skills, mcp, market


def preview(runtime: Runtime, call: dict) -> str:
    args = call["args"]
    if call["name"] == "write_file":
        try:
            path = runtime.policy.resolve(args["path"])
            old = path.read_text(encoding="utf-8") if path.is_file() else ""
        except (PolicyError, OSError, UnicodeError):
            old = ""
        lines = difflib.unified_diff(
            old.splitlines(keepends=True), args["content"].splitlines(keepends=True), f"a/{args['path']}", f"b/{args['path']}"
        )
        return "".join(line if line.endswith("\n") else line + "\n" for line in lines) or "(content does not change)"
    if call["name"] == "edit_file":
        return f"{args['path']}\n--- before\n{args['old']}\n+++ after\n{args['new']}"
    if call["name"] == "Bash":
        return f"$ {args['command']}    (cwd: {args['cwd']})"
    return json.dumps(args, ensure_ascii=False, indent=2)


def describe_waiting(runtime: Runtime, run: dict) -> str:
    waiting = run["waiting"]
    call = run["calls"][waiting["call_id"]]
    if waiting["kind"] == "confirm":
        return f"\nConfirmation required: {call['name']} (mode {run['mode']})\n{preview(runtime, call)}"
    if waiting["kind"] == "plan":
        return "\nPlan awaits approval:\n" + planning.render_plan(run["plan"])
    what = "the call outcome is unknown after a crash" if waiting["reason"] == "uncertain" else "the workspace was changed outside the agent"
    lines = [f"\nDecision required for {call['name']} {call['id']}: {what}"]
    if waiting["changes"]:
        lines.append("Detected changes: " + ", ".join(waiting["changes"]))
        lines.append(waiting["diff"])
    else:
        lines.append("No changes detected in the workspace.")
    return "\n".join(lines)


def hint(run: dict) -> str:
    run_id = run["run_id"]
    if run["waiting"]["kind"] in ("confirm", "plan"):
        return f"Approve: ./agent approve {run_id}\nReject:  ./agent reject {run_id} --reason \"...\""
    changes = " --changes ours|foreign" if run["waiting"]["changes"] else ""
    return f"Resolve: ./agent resolve {run_id} retry|fail|abort{changes}"


def report(runtime: Runtime, run: dict, interactive: bool = False) -> None:
    status = run["status"]
    if status == "waiting":
        print(describe_waiting(runtime, run))
        if not interactive:
            print(hint(run))
    elif status == "finished":
        print(f"\nDone: {run['result']}")
    elif status == "failed":
        print(f"\nRun failed: {run['error']}")
    print(f"run_id: {run['run_id']}, status: {status}, budget: {budget.render(run)}")


def advance(runtime: Runtime, run: dict) -> bool:
    try:
        runtime.advance(run)
        return True
    except ERRORS:
        raise
    except Exception as error:
        print(f"\nModel error: {type(error).__name__}: {error}")
        print(f"State saved, continue with: ./agent resume {run['run_id']}")
        return False


def show_status(runtime: Runtime, run: dict) -> None:
    print(f"run_id: {run['run_id']}")
    if run.get("session_id"):
        print(f"session_id: {run['session_id']}")
    print(f"task: {run['task']}")
    print(f"mode: {run['mode']}, phase: {run['phase']}, status: {run['status']}")
    print(f"budget: {budget.render(run)}")
    if run["plan"]:
        print(f"plan: {run['plan']['status']}")
    if run["tasks"]:
        print(planning.checklist(run["tasks"]))
    if run["status"] == "waiting":
        print(describe_waiting(runtime, run))
        print(hint(run))
    if run["result"]:
        print(f"result: {run['result']}")
    if run["error"]:
        print(f"error: {run['error']}")


def show_tasks(runtime: Runtime, run: dict) -> None:
    if not run["tasks"]:
        print("the run has no tasks (they appear after the plan is approved)")
        return
    print(planning.checklist(run["tasks"]))
    for task in run["tasks"].values():
        if task["evidence"]:
            print(f"  {task['id']}: {task['evidence']['detail']}")


def show_diff(runtime: Runtime, run: dict) -> None:
    files = run["journal"]["files"]
    if not files:
        print("the run did not change any files")
        return
    print(journal.net_diff(runtime.store, run))
    print("Files:")
    for path, entry in files.items():
        current = journal.file_hash(runtime.policy.workspace / path)
        state = "matches the journal" if current == entry["after"] else "changed outside the agent"
        print(f"  {path}: {short_hash(entry['before'])} -> {short_hash(entry['after'])} (now {state})")
    print("Journal:")
    for change in run["journal"]["changes"]:
        task = f", task {change['task_id']}" if change["task_id"] else ""
        print(f"  #{change['seq']} {change['call_id']} attempt {change['attempt']}{task}: {', '.join(change['paths'])}")
    if run["journal"]["rolled_back"]:
        print("the run changes are rolled back")


def do_rollback(runtime: Runtime, run: dict) -> None:
    try:
        paths = runtime.rollback(run)
    except RollbackConflict as error:
        print("Rollback cancelled, no file was changed:")
        for problem in error.problems:
            print(f"  {problem}")
        return
    print("Restored: " + (", ".join(paths) or "nothing to restore"))


def show_runs(runtime: Runtime) -> None:
    for run in runtime.store.runs():
        print(f"{run['run_id']}  {run['status']:<12} {run['mode']:<5} {run['task'][:60]}")


def show_sessions(runtime: Runtime) -> None:
    for session in runtime.store.sessions():
        print(f"{session['session_id']}  runs={len(session.get('run_ids', []))}  mode={session['mode']}  created={session.get('created_at', '')}")


def show_stats(runtime: Runtime, target_id: str) -> None:
    if target_id.startswith("s-"):
        evts = events.read_events(runtime.store.session_events_path(target_id))
        print(f"Session {target_id}:")
    else:
        evts = events.read_events(runtime.store.run_events_path(target_id))
        print(f"Run {target_id}:")
    print(events.format_stats(events.summarize_events(evts)))


def show_skills(runtime: Runtime) -> None:
    if runtime.skills is None:
        print("skills directory is not configured")
        return
    runtime.skills.reload()
    for skill in runtime.skills.skills.values():
        state = "enabled" if skill.enabled else "disabled"
        print(f"  {skill.name:<24} v{skill.version:<8} [{state}] ({skill.source}) - {skill.description[:70]}")
    for err in runtime.skills.errors:
        print(f"  ERROR {err['path']}: {err['error']}")


def show_mcp(runtime: Runtime) -> None:
    if runtime.mcp is None:
        print("MCP is not configured")
        return
    for srv in runtime.mcp.summary():
        state = "connected" if srv["connected"] else ("enabled" if srv["enabled"] else "disabled")
        print(f"  {srv['name']:<16} [{state}] tools={', '.join(srv['tools']) or 'none'}")
    for err in runtime.mcp.errors:
        print(f"  ERROR {err['server']}: {err['error']}")


def print_market_check(summary: dict) -> None:
    if summary["new_skills"]:
        names = ", ".join(f"{s['name']} v{s['version']}" for s in summary["new_skills"])
        print(f"[market] new skills available: {names}")
    if summary["updates"]:
        names = ", ".join(f"{u['name']} {u['old_version']}->{u['new_version']}" for u in summary["updates"])
        print(f"[market] updates detected: {names}")
    if summary["staged"]:
        names = ", ".join(s["name"] for s in summary["staged"])
        print(f"[market] staged for eval: {names}")
    if summary["applied"]:
        names = ", ".join(s["name"] for s in summary["applied"])
        print(f"[market] auto-updated: {names}")
    for err in summary["errors"]:
        print(f"[market] error: {err.get('error')}")


VIEWS = {"status": show_status, "tasks": show_tasks, "diff": show_diff, "rollback": do_rollback}


def ask(prompt: str, options: tuple) -> str:
    while True:
        try:
            answer = input(prompt).strip().lower()
        except EOFError:
            raise KeyboardInterrupt
        if answer in options:
            return answer


def drive(runtime: Runtime, run: dict) -> None:
    while advance(runtime, run):
        if run["status"] != "waiting":
            report(runtime, run, interactive=True)
            return
        print(describe_waiting(runtime, run))
        if run["waiting"]["kind"] in ("confirm", "plan"):
            question = "Approve the plan? [y/n]: " if run["waiting"]["kind"] == "plan" else "Allow? [y/n]: "
            if ask(question, ("y", "n")) == "y":
                runtime.approve(run)
            else:
                runtime.reject(run, input("Reason: ").strip())
            continue
        changes = None
        if run["waiting"]["changes"]:
            changes = ask("Attribute these changes to the run? [ours/foreign]: ", ("ours", "foreign"))
        action = ask("What to do with the call? [retry/fail/abort]: ", ("retry", "fail", "abort"))
        try:
            runtime.resolve(run, action, changes)
        except UserError as error:
            print(error)


def chat(runtime: Runtime, mode: str, plan: bool, session_id: str | None = None) -> None:
    print(HELP)
    if runtime.market is not None:
        check = runtime.market.check_updates(force=False, stage_only=True)
        print_market_check(check)
    session = runtime.load_session(session_id) if session_id else runtime.start_session(mode=mode, plan=plan)
    current_session = session["session_id"]
    print(f"session_id: {current_session}")
    last = session["run_ids"][-1] if session.get("run_ids") else None
    while True:
        try:
            line = input(f"\n[{mode}{', plan' if plan else ''}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not line:
            continue
        command, _, arg = line[1:].partition(" ")
        arg = arg.strip()
        try:
            if not line.startswith("/"):
                run = runtime.start(line, mode, plan, session_id=current_session)
                last = run["run_id"]
                drive(runtime, run)
            elif command == "exit":
                return
            elif command == "help":
                print(HELP)
            elif command == "mode" and arg in MODES:
                mode = arg
            elif command == "plan" and arg in ("on", "off"):
                plan = arg == "on"
            elif command == "new":
                session = runtime.start_session(mode=mode, plan=plan)
                current_session = session["session_id"]
                last = None
                print(f"session_id: {current_session}")
            elif command == "sessions":
                show_sessions(runtime)
            elif command == "session" and arg:
                session = runtime.load_session(arg)
                current_session = session["session_id"]
                last = session["run_ids"][-1] if session.get("run_ids") else None
                print(f"switched to session {current_session}")
            elif command == "skills":
                parts = arg.split()
                if not parts:
                    show_skills(runtime)
                elif parts[0] in ("on", "off"):
                    runtime.skills_enabled = parts[0] == "on"
                    print(f"skills_enabled={runtime.skills_enabled}")
                elif len(parts) == 2 and parts[0] in ("enable", "disable") and runtime.skills:
                    runtime.skills.set_enabled(parts[1], parts[0] == "enable")
                    settings = runtime.store.load_settings()
                    settings["disabled_skills"] = sorted(runtime.skills.disabled)
                    runtime.store.save_settings(settings)
                    print(f"skill '{parts[1]}' {'enabled' if parts[0] == 'enable' else 'disabled'}")
                else:
                    print("usage: /skills [on|off|enable NAME|disable NAME]")
            elif command == "mcp":
                show_mcp(runtime)
            elif command == "stats":
                show_stats(runtime, arg or current_session)
            elif command == "doctor":
                rep = doctor.analyze_session(runtime.store, arg or current_session)
                print(doctor.format_doctor_report(rep))
            elif command == "market":
                if runtime.market is None:
                    print("marketplace is not configured")
                else:
                    parts = arg.split()
                    subcmd = parts[0] if parts else "status"
                    if subcmd == "check":
                        res = runtime.market.check_updates(force=True, stage_only=True)
                        print_market_check(res)
                    elif subcmd == "search":
                        q = " ".join(parts[1:])
                        for item in runtime.market.search(q):
                            print(f"  {item['name']} v{item['version']} ({item['source']}): {item['description']}")
                    elif subcmd == "install" and len(parts) >= 2:
                        inst = runtime.market.install(parts[1])
                        print(f"installed {inst['name']} v{inst['version']} ({inst['revision']})")
                    elif subcmd == "rollback" and len(parts) >= 2:
                        rb = runtime.market.rollback_skill(parts[1])
                        print(f"rolled back {rb['name']} to v{rb['version']} ({rb['revision']})")
                    elif subcmd == "autoupdate" and len(parts) == 3 and parts[2] in ("on", "off"):
                        src = runtime.market.set_source_flags(parts[1], auto_update=(parts[2] == "on"))
                        print(f"{src.name}: auto_update={src.auto_update}")
                    elif subcmd == "eval" and len(parts) >= 2:
                        updater = SkillUpdater(runtime.policy.path.parent, runtime.policy, runtime.market, runtime.store)
                        res = updater.evaluate_candidate(parts[1], lambda _c, _v, _t: runtime.model)
                        print(f"decision: {res['decision']['decision']} ({'; '.join(res['decision']['reasons'])})")
                    else:
                        print(json.dumps(runtime.market.summary(), ensure_ascii=False, indent=2))
            elif command == "runs":
                show_runs(runtime)
            elif command in ("resume", *VIEWS):
                run = runtime.load(arg or last or "")
                last = run["run_id"]
                if command == "resume":
                    drive(runtime, run)
                else:
                    VIEWS[command](runtime, run)
            else:
                print("unknown command, see /help")
        except KeyboardInterrupt:
            print("\ninterrupted, state saved")
        except ERRORS as error:
            print(f"error: {error}")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="agent", description="Console coding & systems agent with Skills, MCP, Doctor, Evals, Marketplace and UI")
    root.add_argument("--policy", default=os.environ.get("AGENT_POLICY", "policy.toml"))
    sub = root.add_subparsers(dest="command", required=True)

    for name in ("run", "chat"):
        command = sub.add_parser(name)
        if name == "run":
            command.add_argument("task")
        command.add_argument("--mode", choices=MODES, default="safe")
        command.add_argument("--plan", action="store_true", help="start in Plan Mode")
        command.add_argument("--no-skills", action="store_true", help="disable skills (variant A)")
        command.add_argument("--session", default=None, help="continue an existing session_id")

    sub.add_parser("runs")
    sub.add_parser("sessions")
    sub.add_parser("skills")
    sub.add_parser("mcp")

    stats_cmd = sub.add_parser("stats")
    stats_cmd.add_argument("target_id", help="session_id or run_id")

    doc_cmd = sub.add_parser("doctor")
    doc_cmd.add_argument("session_id")
    doc_cmd.add_argument("--json", action="store_true")

    eval_cmd = sub.add_parser("eval")
    eval_sub = eval_cmd.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_sub.add_parser("run")
    eval_run.add_argument("--trials", type=int, default=3)
    eval_run.add_argument("--out", default="evals/latest")
    eval_run.add_argument("--cases", nargs="*", default=None)
    eval_run.add_argument("--no-resume", action="store_true")

    mkt_cmd = sub.add_parser("market")
    mkt_sub = mkt_cmd.add_subparsers(dest="market_command", required=True)
    mkt_check = mkt_sub.add_parser("check")
    mkt_check.add_argument("--apply", action="store_true")
    mkt_search = mkt_sub.add_parser("search")
    mkt_search.add_argument("query", nargs="?", default="")
    mkt_inst = mkt_sub.add_parser("install")
    mkt_inst.add_argument("name")
    mkt_eval = mkt_sub.add_parser("evaluate")
    mkt_eval.add_argument("name")
    mkt_eval.add_argument("--trials", type=int, default=3)
    mkt_eval.add_argument("--max-token-increase-pct", type=float, default=DEFAULT_MAX_TOKEN_INCREASE_PCT)
    mkt_rb = mkt_sub.add_parser("rollback")
    mkt_rb.add_argument("name")
    mkt_cfg = mkt_sub.add_parser("config")
    mkt_cfg.add_argument("source")
    mkt_cfg.add_argument("--enabled", choices=("on", "off"), default=None)
    mkt_cfg.add_argument("--auto-update", choices=("on", "off"), default=None)
    mkt_cfg.add_argument("--path", default=None)

    ui_cmd = sub.add_parser("ui")
    ui_cmd.add_argument("--host", default="127.0.0.1")
    ui_cmd.add_argument("--port", type=int, default=8765)

    for name in ("status", "resume", "approve", "tasks", "diff", "rollback"):
        sub.add_parser(name).add_argument("run_id")
    reject = sub.add_parser("reject")
    reject.add_argument("run_id")
    reject.add_argument("--reason", default="")
    resolve = sub.add_parser("resolve")
    resolve.add_argument("run_id")
    resolve.add_argument("action", choices=("retry", "fail", "abort"))
    resolve.add_argument("--changes", choices=("ours", "foreign"))
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    mcp = None
    try:
        need_model = args.command in ("run", "chat", "resume", "approve", "reject", "resolve", "ui") or (
            args.command == "eval"
        ) or (args.command == "market" and args.market_command == "evaluate")
        connect_mcp = args.command in ("run", "chat", "resume", "approve", "reject", "resolve", "mcp", "ui")
        model = OpenAIModel() if need_model else None
        skills_enabled = not getattr(args, "no_skills", False)
        runtime, policy, store, skills, mcp, market = build_context(
            args.policy, model=model, skills_enabled=skills_enabled, connect_mcp=connect_mcp
        )

        if args.command == "ui":
            from .web import serve_ui

            serve_ui(args.policy, host=args.host, port=args.port)
            return 0
        if args.command == "chat":
            chat(runtime, args.mode, args.plan, session_id=args.session)
            return 0
        if args.command == "runs":
            show_runs(runtime)
            return 0
        if args.command == "sessions":
            show_sessions(runtime)
            return 0
        if args.command == "skills":
            show_skills(runtime)
            return 0
        if args.command == "mcp":
            show_mcp(runtime)
            return 0
        if args.command == "stats":
            show_stats(runtime, args.target_id)
            return 0
        if args.command == "doctor":
            rep = doctor.analyze_session(store, args.session_id)
            if args.json:
                print(json.dumps(rep, ensure_ascii=False, indent=2))
            else:
                print(doctor.format_doctor_report(rep))
            return 0
        if args.command == "eval" and args.eval_command == "run":
            project_root = policy.path.parent
            out_dir = Path(args.out)
            if not out_dir.is_absolute():
                out_dir = (project_root / out_dir).resolve()
            res = evals.run_eval(
                project_root,
                policy,
                model_factory=lambda _c, _v, _t: OpenAIModel(),
                out_dir=out_dir,
                trials=args.trials,
                mode="ab",
                case_ids=args.cases,
                resume=not args.no_resume,
            )
            print(res["markdown"])
            return 0
        if args.command == "market":
            if market is None:
                raise MarketError("marketplace is not configured in policy.toml")
            if args.market_command == "check":
                res = market.check_updates(force=True, stage_only=not args.apply)
                print_market_check(res)
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif args.market_command == "search":
                print(json.dumps(market.search(args.query), ensure_ascii=False, indent=2))
            elif args.market_command == "install":
                print(json.dumps(market.install(args.name), ensure_ascii=False, indent=2))
            elif args.market_command == "rollback":
                print(json.dumps(market.rollback_skill(args.name), ensure_ascii=False, indent=2))
            elif args.market_command == "config":
                src = market.set_source_flags(
                    args.source,
                    enabled=(args.enabled == "on") if args.enabled else None,
                    auto_update=(args.auto_update == "on") if args.auto_update else None,
                    path=args.path,
                )
                print(json.dumps(src.to_dict(), ensure_ascii=False, indent=2))
            elif args.market_command == "evaluate":
                updater = SkillUpdater(policy.path.parent, policy, market, store)
                res = updater.evaluate_candidate(
                    args.name,
                    model_factory=lambda _c, _v, _t: OpenAIModel(),
                    trials=args.trials,
                    max_token_increase_pct=args.max_token_increase_pct,
                )
                print(json.dumps(res["decision"], ensure_ascii=False, indent=2))
            return 0

        if args.command == "run":
            run = runtime.start(args.task, args.mode, args.plan, session_id=args.session, skills_enabled=skills_enabled)
        else:
            run = runtime.load(args.run_id)
        if args.command in VIEWS:
            VIEWS[args.command](runtime, run)
            return 0
        if args.command == "approve":
            runtime.approve(run)
        elif args.command == "reject":
            runtime.reject(run, args.reason)
        elif args.command == "resolve":
            runtime.resolve(run, args.action, args.changes)
        if advance(runtime, run):
            report(runtime, run)
        return 0 if run["status"] in ("finished", "waiting") else 1
    except ERRORS as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        if mcp is not None:
            mcp.close_all()
