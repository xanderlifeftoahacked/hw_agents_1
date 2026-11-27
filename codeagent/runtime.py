import json
import os
import secrets
import time

from . import budget, events, journal, planning, prompts
from .guard import MODES, Denied, authorize
from .llm import normalize_usage
from .policy import Policy, PolicyError
from .skills import Skill, make_load_skill_tool
from .store import Store
from .tools import CONTROL, EXECUTING, PLANNING, SIDE_EFFECTS, TOOLS, Tool, ToolError

BASE_TOOLS = TOOLS | planning.CONTROL_TOOLS
ALL_TOOLS = BASE_TOOLS


class UserError(Exception):
    pass


def env_fault(point: str) -> None:
    if os.environ.get("AGENT_FAULT") == point:
        print(f"[fault] simulated crash at {point}", flush=True)
        os._exit(70)


def parse_arguments(raw: str) -> tuple[dict, str | None]:
    try:
        args = json.loads(raw or "{}")
    except json.JSONDecodeError as error:
        return {}, f"arguments are not valid JSON: {error}"
    if not isinstance(args, dict):
        return {}, "arguments must be a JSON object"
    return args, None


def short(text: str, lines: int = 12) -> str:
    rows = text.splitlines()
    return "\n".join(rows[:lines] + ([f"... ({len(rows) - lines} more lines)"] if len(rows) > lines else []))


def split_mcp_name(name: str) -> tuple[str | None, str | None]:
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3:
            return parts[1], parts[2]
    return None, None


class Runtime:
    def __init__(
        self,
        policy: Policy,
        store: Store,
        model=None,
        out=print,
        fault=env_fault,
        skills=None,
        mcp=None,
        market=None,
        skills_enabled: bool = True,
        event_listener=None,
    ):
        self.policy = policy
        self.store = store
        self.model = model
        self.out = out
        self.fault = fault
        self.skills = skills
        self.mcp = mcp
        self.market = market
        self.skills_enabled = skills_enabled
        self.event_listener = event_listener
        self._event_logs: dict[str, events.EventLog] = {}

    def _new_session_id(self) -> str:
        return "s-" + time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)

    def start_session(self, mode: str = "safe", plan: bool = False, skills_enabled: bool | None = None) -> dict:
        if mode not in MODES:
            raise UserError(f"unknown mode: {mode}")
        use_skills = self.skills_enabled if skills_enabled is None else skills_enabled
        session = {
            "session_id": self._new_session_id(),
            "created_at": events.now_iso(),
            "mode": mode,
            "plan_mode": plan,
            "skills_enabled": use_skills,
            "messages": [],
            "run_ids": [],
        }
        self.store.save_session(session)
        return session

    def load_session(self, session_id: str) -> dict:
        return self.store.load_session(session_id)

    def _event_log(self, run: dict) -> events.EventLog:
        run_id = run["run_id"]
        log = self._event_logs.get(run_id)
        if log is not None:
            return log
        paths = [self.store.run_events_path(run_id)]
        session_id = run.get("session_id")
        if session_id:
            paths.append(self.store.session_events_path(session_id))
        log = events.EventLog(paths, session_id or run_id, run_id, listener=self.event_listener)
        self._event_logs[run_id] = log
        return log

    def emit(self, run: dict, event_type: str, data: dict | None = None) -> dict:
        return self._event_log(run).emit(event_type, data)

    def _skill_snapshot_from_run(self, run: dict) -> dict[str, Skill]:
        snap = run.get("skill_snapshot") or {}
        if not snap:
            return {}
        from pathlib import Path

        return {
            name: Skill(
                name=info["name"],
                description=info["description"],
                body=info["body"],
                path=Path(info["path"]),
                version=info.get("version", "1.0.0"),
                revision=info.get("revision", ""),
                source=info.get("source", "local"),
                sha256=info.get("sha256", ""),
                enabled=True,
            )
            for name, info in snap.items()
        }

    def run_tools(self, run: dict) -> dict[str, Tool]:
        tools = dict(BASE_TOOLS)
        if run.get("skills_enabled") and (run.get("skill_snapshot") or self.skills is not None):
            snap = self._skill_snapshot_from_run(run)
            tools["load_skill"] = make_load_skill_tool(snap)
        if self.mcp is not None:
            tools.update(self.mcp.build_tools())
        if self.market is not None and run.get("skills_enabled"):
            tools.update(self.market.build_tools(self, run))
        return tools

    def start(
        self,
        task: str,
        mode: str = "safe",
        plan: bool = False,
        session_id: str | None = None,
        skills_enabled: bool | None = None,
    ) -> dict:
        if mode not in MODES:
            raise UserError(f"unknown mode: {mode}")
        use_skills = self.skills_enabled if skills_enabled is None else skills_enabled
        if session_id is not None:
            session = self.store.load_session(session_id)
        else:
            session = self.start_session(mode=mode, plan=plan, skills_enabled=use_skills)
        run_id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        active_skills: list[Skill] = []
        skill_snapshot = {}
        skill_errors = []
        if use_skills and self.skills is not None:
            self.skills.reload()
            snap = self.skills.snapshot()
            active_skills = list(snap.values())
            skill_snapshot = {
                name: {
                    "name": s.name,
                    "description": s.description,
                    "body": s.body,
                    "path": str(s.path),
                    "version": s.version,
                    "revision": s.revision,
                    "source": s.source,
                    "sha256": s.sha256,
                }
                for name, s in snap.items()
            }
            skill_errors = list(self.skills.errors)

        mcp_connected = []
        mcp_errors = []
        if self.mcp is not None:
            mcp_connected = self.mcp.connect_all()
            mcp_errors = list(self.mcp.errors)
        mcp_server_names = [row["server"] for row in mcp_connected]

        system_prompt = prompts.system(
            self.policy,
            plan,
            skills=active_skills if use_skills else None,
            mcp_servers=mcp_server_names,
            market_enabled=bool(use_skills and self.market is not None),
        )
        history = [m for m in session.get("messages", []) if m.get("role") != "system"]
        messages = [{"role": "system", "content": system_prompt}, *history, {"role": "user", "content": task}]

        run = {
            "run_id": run_id,
            "session_id": session["session_id"],
            "task": task,
            "mode": mode,
            "plan_mode": plan,
            "skills_enabled": use_skills,
            "skill_snapshot": skill_snapshot,
            "phase": PLANNING if plan else EXECUTING,
            "status": "running",
            "waiting": None,
            "messages": messages,
            "queue": [],
            "calls": {},
            "seq": 0,
            "budget": budget.new(self.policy.budget),
            "plan": None,
            "tasks": {},
            "current_task": None,
            "final_requested": False,
            "journal": journal.new(),
            "result": None,
            "error": None,
        }
        self.save(run)
        session["run_ids"].append(run_id)
        self.store.save_session(session)

        self.emit(
            run,
            "run_started",
            {
                "task": task,
                "mode": mode,
                "plan_mode": plan,
                "skills_enabled": use_skills,
                "model": getattr(self.model, "model", "unknown"),
            },
        )
        if use_skills and self.skills is not None:
            self.emit(
                run,
                "skills_discovered",
                {
                    "count": len(active_skills),
                    "skills": [
                        {"name": s.name, "version": s.version, "revision": s.revision, "source": s.source}
                        for s in active_skills
                    ],
                    "errors": skill_errors,
                },
            )
            for err in skill_errors:
                self.emit(run, "skill_error", err)
            self.out(f"[skills] discovered: {len(active_skills)}")
        for item in mcp_connected:
            self.emit(run, "mcp_connected", item)
            self.out(f"[mcp] connected {item['server']}: {len(item['tools'])} tools")
        for err in mcp_errors:
            self.emit(run, "mcp_error", err)
            self.out(f"[mcp] error {err['server']}: {err['error']}")

        self.out(f"run_id: {run_id} (session {session['session_id']}, mode {mode}{', plan mode' if plan else ''})")
        return run

    def load(self, run_id: str) -> dict:
        return self.store.load(run_id)

    def save(self, run: dict) -> None:
        self.store.save(run)

    def _sync_session(self, run: dict) -> None:
        session_id = run.get("session_id")
        if not session_id:
            return
        try:
            session = self.store.load_session(session_id)
        except Exception:
            return
        session["messages"] = run["messages"]
        self.store.save_session(session)

    def advance(self, run: dict) -> dict:
        self.detect_crash(run)
        while run["status"] == "running":
            try:
                self.step(run)
            except budget.Exhausted as error:
                self.fail(run, f"budget exhausted: {error}")
        return run

    def step(self, run: dict) -> None:
        if run["queue"]:
            self.process(run, run["queue"][0])
            return
        if run["phase"] == EXECUTING and run["tasks"]:
            self.schedule(run)
            if run["status"] != "running":
                return
        self.ask_model(run)

    def ask_model(self, run: dict) -> None:
        budget.spend(run, "model_requests")
        self.save(run)
        specs = self.specs(run)
        est_in = events.estimate_tokens(json.dumps(run["messages"], ensure_ascii=False))
        self.emit(
            run,
            "model_request",
            {
                "actor": "agent",
                "model": getattr(self.model, "model", "unknown"),
                "messages_count": len(run["messages"]),
                "tools_count": len(specs),
                "estimated_input_tokens": est_in,
            },
        )
        reply = self.model.complete(run["messages"], specs)
        usage = normalize_usage(getattr(reply, "usage", None))
        est_out = events.estimate_tokens(
            (reply.content or "") + json.dumps(reply.tool_calls or [], ensure_ascii=False)
        )
        self.emit(
            run,
            "model_response",
            {
                "actor": "agent",
                "model": getattr(self.model, "model", "unknown"),
                "tool_calls_count": len(reply.tool_calls),
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "cached_tokens": usage["cached_tokens"],
                "usage_status": usage["usage_status"],
                "estimated_input_tokens": est_in,
                "estimated_output_tokens": est_out,
            },
        )
        message = {"role": "assistant", "content": reply.content}
        if reply.tool_calls:
            message["tool_calls"] = [
                {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in reply.tool_calls
            ]
        run["messages"].append(message)
        if reply.content:
            self.out(f"model: {reply.content}")
        if reply.tool_calls:
            self.accept(run, reply.tool_calls)
        else:
            self.on_answer(run, reply.content)
        self.save(run)

    def specs(self, run: dict) -> list[dict]:
        return [
            tool.spec()
            for tool in self.run_tools(run).values()
            if run["phase"] in tool.phases and (tool.name != "complete_task" or run["tasks"])
        ]

    def accept(self, run: dict, calls: list[dict]) -> None:
        tools = self.run_tools(run)
        side_effects = sum(1 for c in calls if c["name"] in tools and tools[c["name"]].kind in SIDE_EFFECTS)
        missing = budget.first_missing(run, {"tool_calls": len(calls), "side_effects": side_effects})
        if missing:
            for c in calls:
                self.reply(run, c["id"], f"error: not executed, the {missing} budget cannot cover this batch")
            raise budget.Exhausted(f"{missing}: batch of {len(calls)} tool calls does not fit into the remaining budget")
        budget.spend(run, "tool_calls", len(calls))
        seen = set(run["calls"])
        for c in calls:
            run["queue"].append({"id": c["id"], "name": c["name"], "raw": c["arguments"], "duplicate": c["id"] in seen})
            seen.add(c["id"])

    def on_answer(self, run: dict, content: str) -> None:
        if run["phase"] == PLANNING:
            run["messages"].append({"role": "user", "content": prompts.NEED_PLAN})
            return
        if run["tasks"] and not planning.all_done(run["tasks"]):
            task = run["tasks"][run["current_task"]]
            run["messages"].append({"role": "user", "content": prompts.unfinished(task)})
            return
        run["status"] = "finished"
        run["result"] = content
        self._sync_session(run)
        stats = events.summarize_events(events.read_events(self.store.run_events_path(run["run_id"])))
        usage = stats["usage"]
        tok_info = (
            f"input={usage['input_tokens']}, output={usage['output_tokens']}"
            if usage["usage_status"] != "unknown"
            else "unknown"
        )
        self.out(f"[usage] requests: {usage['requests']}; tokens: {tok_info}")
        self.emit(run, "run_finished", {"result_preview": content[:300]})

    def schedule(self, run: dict) -> None:
        tasks = run["tasks"]
        if run["current_task"]:
            return
        task = planning.next_task(tasks)
        if task:
            task["status"] = "running"
            run["current_task"] = task["id"]
            run["messages"].append({"role": "user", "content": prompts.task(task)})
            self.out(planning.checklist(tasks))
            self.save(run)
        elif not planning.all_done(tasks):
            self.fail(run, "no task can run: dependencies are not done")
        elif not run["final_requested"]:
            run["final_requested"] = True
            self.out(planning.checklist(tasks))
            run["messages"].append({"role": "user", "content": prompts.FINAL})
            self.save(run)

    def process(self, run: dict, item: dict) -> None:
        if item["duplicate"]:
            self.replay(run, item)
            return
        call = run["calls"].get(item["id"]) or self.register(run, item)
        self.execute(run, call)

    def register(self, run: dict, item: dict) -> dict:
        args, error = parse_arguments(item["raw"])
        call = {
            "id": item["id"],
            "name": item["name"],
            "args": args,
            "error": error,
            "phase": run["phase"],
            "task_id": run["current_task"] if run["phase"] == EXECUTING else None,
            "status": "proposed",
            "decision": None,
            "reason": None,
            "attempts": [],
            "result": None,
            "seq": None,
        }
        run["calls"][item["id"]] = call
        server, mcp_tool = split_mcp_name(call["name"])
        event_data = {"call_id": call["id"], "name": call["name"], "args": args, "phase": call["phase"]}
        if server:
            event_data["server"] = server
            event_data["mcp_tool"] = mcp_tool
        self.emit(run, "tool_call", event_data)
        task = f" [{call['task_id']}]" if call["task_id"] else ""
        self.out(f"-> {call['name']}{task} {json.dumps(args, ensure_ascii=False)[:300]}")
        return call

    def replay(self, run: dict, item: dict) -> None:
        call = run["calls"][item["id"]]
        args, error = parse_arguments(item["raw"])
        if call["name"] != item["name"] or call["args"] != args or call["error"] != error:
            text = f"error: protocol error: tool_call_id {item['id']} was already used with another tool or arguments"
        else:
            text = call["result"]["text"]
        self.reply(run, item["id"], text)
        run["queue"].pop(0)
        self.save(run)

    def execute(self, run: dict, call: dict) -> None:
        tools = self.run_tools(run)
        try:
            tool, prepared, confirm = authorize(self.policy, tools, call, run["mode"])
        except Denied as error:
            self.finish(run, call, "denied", f"error: {error}")
            return
        if tool.kind == CONTROL:
            self.control(run, call)
        elif call["decision"] == "denied":
            self.finish(run, call, "rejected", f"error: rejected by the user: {call['reason'] or 'no reason given'}")
        elif confirm and call["decision"] is None:
            call["status"] = "awaiting_confirmation"
            self.pause(run, {"kind": "confirm", "call_id": call["id"]})
        elif tool.kind in SIDE_EFFECTS:
            self.run_side_effect(run, call, tool, prepared)
        else:
            self.run_read(run, call, tool, prepared)

    def invoke(self, tool, prepared, call: dict, limit: int) -> tuple[bool, str, dict]:
        try:
            result = tool.run(self.policy, prepared, call["args"], limit)
            return True, result.text, result.data
        except (ToolError, PolicyError, OSError) as error:
            return False, f"error: {error}", {}

    def run_read(self, run: dict, call: dict, tool, prepared) -> None:
        limit = budget.output_limit(run, self.policy.max_output)
        ok, text, data = self.invoke(tool, prepared, call, limit)
        self.complete(run, call, ok, text, data, limit)

    def run_side_effect(self, run: dict, call: dict, tool, prepared) -> None:
        before = journal.snapshot(self.store, run, self.policy)
        known = run["journal"]["tree"]
        if known is not None and before != known:
            self.pause(run, self.recovery(run, "conflict", call, known, before))
            return
        limit = budget.output_limit(run, self.policy.max_output)
        budget.spend(run, "side_effects")
        run["journal"]["tree"] = before
        attempt = {"n": len(call["attempts"]) + 1, "status": "started"}
        call["attempts"].append(attempt)
        call["status"] = "started"
        self.save(run)

        ok, text, data = self.invoke(tool, prepared, call, limit)
        self.fault("after_execute")

        after = journal.snapshot(self.store, run, self.policy)
        journal.record(self.store, run, before, after, call["id"], attempt["n"], call["task_id"])
        attempt["status"] = "completed"
        self.complete(run, call, ok, text, data, limit)

    def complete(self, run: dict, call: dict, ok: bool, text: str, data: dict, limit: int) -> None:
        text, size, truncated = budget.clip(text, limit)
        budget.spend(run, "result_bytes", size)
        run["seq"] += 1
        call["seq"] = run["seq"]
        self.finish(run, call, "completed" if ok else "failed", text, data, truncated)

    def finish(self, run: dict, call: dict, status: str, text: str, data: dict | None = None, truncated: bool = False) -> None:
        call["status"] = status
        payload = data or {}
        call["result"] = {"ok": status == "completed", "text": text, "data": payload, "truncated": truncated}
        server, mcp_tool = split_mcp_name(call["name"])
        base_event = {
            "call_id": call["id"],
            "name": call["name"],
            "status": status,
            "ok": status == "completed",
            "truncated": truncated,
            "preview": text[:400],
        }
        if server:
            base_event["server"] = server
            base_event["mcp_tool"] = mcp_tool
        if status == "denied":
            self.emit(run, "tool_denied", base_event | {"error": text})
        elif status == "rejected":
            self.emit(run, "tool_rejected", base_event | {"reason": call.get("reason") or ""})
        elif status == "failed":
            if call["name"] == "load_skill":
                self.emit(run, "skill_error", {"call_id": call["id"], "name": call["args"].get("name"), "error": text})
            elif server:
                self.emit(run, "mcp_error", base_event | {"error": text})
            else:
                self.emit(run, "tool_error", base_event | {"error": text})
        else:
            if call["name"] == "load_skill" and payload.get("skill"):
                self.emit(
                    run,
                    "skill_loaded",
                    {
                        "call_id": call["id"],
                        "name": payload["skill"],
                        "version": payload.get("version"),
                        "revision": payload.get("revision"),
                        "source": payload.get("source"),
                    },
                )
                self.out(f"[skills] loaded: {payload['skill']} (v{payload.get('version', '1.0.0')})")
            self.emit(run, "tool_result", base_event | {"data": payload})
        self.reply(run, call["id"], text)
        run["queue"].pop(0)
        self.save(run)

    def reply(self, run: dict, call_id: str, text: str) -> None:
        run["messages"].append({"role": "tool", "tool_call_id": call_id, "content": text})
        self.out("<- " + short(text).replace("\n", "\n   "))

    def control(self, run: dict, call: dict) -> None:
        if call["name"] == "submit_plan":
            try:
                planning.check_plan(self.policy, call["args"])
            except ValueError as error:
                self.finish(run, call, "failed", f"error: invalid plan: {error}")
                return
            run["plan"] = call["args"] | {"status": "proposed", "call_id": call["id"]}
            call["status"] = "awaiting_approval"
            self.pause(run, {"kind": "plan", "call_id": call["id"]})
            return
        task = run["tasks"].get(call["args"]["task_id"])
        if task is None or task["id"] != run["current_task"]:
            self.finish(run, call, "failed", f"error: {call['args']['task_id']} is not the current task ({run['current_task']})")
            return
        try:
            evidence = planning.verify(run, task)
        except ValueError as error:
            self.finish(run, call, "failed", f"error: task {task['id']} is not complete: {error}")
            return
        task["status"] = "done"
        task["evidence"] = evidence
        run["current_task"] = None
        self.finish(run, call, "completed", f"task {task['id']} is done: {evidence['detail']}")

    def recovery(self, run: dict, reason: str, call: dict, before: dict, after: dict) -> dict:
        paths = journal.changed(before, after)
        return {
            "kind": "recovery",
            "reason": reason,
            "call_id": call["id"],
            "changes": paths,
            "diff": journal.diff(self.store, run["run_id"], before, after, paths),
        }

    def detect_crash(self, run: dict) -> None:
        if run["status"] != "running":
            return
        for call in run["calls"].values():
            if call["status"] == "started":
                call["status"] = "uncertain"
                call["attempts"][-1]["status"] = "uncertain"
                current = journal.snapshot(self.store, run, self.policy)
                self.pause(run, self.recovery(run, "uncertain", call, run["journal"]["tree"], current))
                return

    def pause(self, run: dict, waiting: dict) -> None:
        run["status"] = "waiting"
        run["waiting"] = waiting
        self.save(run)

    def fail(self, run: dict, error: str) -> None:
        run["status"] = "failed"
        run["error"] = error
        run["waiting"] = None
        self.save(run)
        self._sync_session(run)
        self.emit(run, "run_failed", {"error": error})

    def waiting(self, run: dict, *kinds: str) -> dict:
        waiting = run["waiting"]
        if run["status"] != "waiting" or waiting["kind"] not in kinds:
            raise UserError(f"run {run['run_id']} is not waiting for {' or '.join(kinds)}")
        return waiting

    def resume_waiting(self, run: dict) -> None:
        run["status"] = "running"
        run["waiting"] = None
        self.save(run)

    def approve(self, run: dict) -> None:
        waiting = self.waiting(run, "confirm", "plan")
        call = run["calls"][waiting["call_id"]]
        if waiting["kind"] == "confirm":
            call["decision"] = "approved"
            self.emit(run, "tool_confirmed", {"call_id": call["id"], "name": call["name"]})
        else:
            run["plan"]["status"] = "approved"
            run["phase"] = EXECUTING
            run["tasks"] = planning.make_tasks(run["plan"])
            self.finish(run, call, "completed", "Plan approved by the user. Tasks will be given one by one.")
        self.resume_waiting(run)

    def reject(self, run: dict, reason: str = "") -> None:
        waiting = self.waiting(run, "confirm", "plan")
        call = run["calls"][waiting["call_id"]]
        if waiting["kind"] == "confirm":
            call["decision"] = "denied"
            call["reason"] = reason
        else:
            run["plan"]["status"] = "rejected"
            text = f"Plan rejected by the user: {reason or 'no reason given'}. Revise the plan and call submit_plan again."
            self.finish(run, call, "rejected", text)
        self.resume_waiting(run)

    def resolve(self, run: dict, action: str, changes: str | None = None) -> None:
        waiting = self.waiting(run, "recovery")
        call = run["calls"][waiting["call_id"]]
        tools = self.run_tools(run)
        if action not in ("retry", "fail", "abort"):
            raise UserError(f"unknown action: {action}")
        if waiting["changes"] and changes not in ("ours", "foreign"):
            raise UserError("the workspace has changed: choose --changes ours or --changes foreign")
        if action == "retry" and waiting["reason"] == "uncertain" and not tools[call["name"]].retryable:
            raise UserError(f"{call['name']} is not safely retryable: choose fail or abort")
        if waiting["changes"]:
            current = journal.snapshot(self.store, run, self.policy)
            if changes == "ours":
                journal.record(self.store, run, run["journal"]["tree"], current, call["id"], len(call["attempts"]), call["task_id"])
            else:
                run["journal"]["tree"] = current
        self.resume_waiting(run)
        if action == "abort":
            self.fail(run, f"aborted by the user after {waiting['reason']} call {call['id']}")
        elif action == "fail":
            reason = "its outcome is unknown after a crash" if waiting["reason"] == "uncertain" else "the workspace was changed outside the agent"
            self.finish(run, call, "failed", f"error: the call was not completed, {reason}; treat it as failed")
        else:
            call["status"] = "proposed"
            if waiting["reason"] == "uncertain":
                call["decision"] = "approved"
            self.save(run)

    def rollback(self, run: dict) -> list[str]:
        self.detect_crash(run)
        if run["status"] == "waiting" and run["waiting"]["kind"] == "recovery":
            raise UserError("resolve the pending recovery first: agent resolve <run_id> ...")
        paths = journal.rollback(self.store, run, self.policy)
        run["status"] = "rolled_back"
        run["waiting"] = None
        self.save(run)
        return paths
