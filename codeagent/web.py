import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import cli, doctor, evals, events
from .llm import OpenAIModel
from .market import MarketError, Marketplace
from .mcp_client import MCPManager, MCPServerConfig, save_mcp_configs
from .policy import PolicyError, load_policy
from .runtime import Runtime, UserError
from .skills import SkillRegistry
from .store import RunNotFound, Store
from .updater import DEFAULT_MAX_TOKEN_INCREASE_PCT, SkillUpdater

UI_HTML = Path(__file__).resolve().parent / "ui.html"


class WebBackend:
    def __init__(self, policy_path: str, model_factory=None):
        self.policy_path = str(Path(policy_path).resolve())
        self.policy = load_policy(self.policy_path)
        self.project_root = self.policy.path.parent
        self.store = Store(self.policy.state_dir)
        self.model_factory = model_factory or (lambda: OpenAIModel())
        settings = self.store.load_settings()
        disabled = set(settings.get("disabled_skills") or [])
        self.skills = SkillRegistry(self.policy.skills_dir, disabled=disabled) if self.policy.skills_dir else None
        self.mcp = MCPManager(config_path=self.policy.mcp_config) if self.policy.mcp_config else None
        if self.mcp is not None:
            self.mcp.connect_all()
        self.market = Marketplace(self.policy.market_config, self.skills, self.store) if (self.policy.market_config and self.skills) else None
        self.updater = SkillUpdater(self.project_root, self.policy, self.market, self.store) if self.market else None
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.active_runs: dict[str, bool] = {}

    def _runtime(self, skills_enabled: bool = True, with_model: bool = False) -> Runtime:
        return Runtime(
            self.policy,
            self.store,
            model=self.model_factory() if with_model else None,
            out=lambda _msg: None,
            skills=self.skills,
            mcp=self.mcp,
            market=self.market,
            skills_enabled=skills_enabled,
        )

    def _run_background(self, run_id: str, skills_enabled: bool) -> None:
        self.active_runs[run_id] = True

        def worker():
            try:
                rt = self._runtime(skills_enabled=skills_enabled, with_model=True)
                run = rt.load(run_id)
                rt.advance(run)
            except Exception as error:
                try:
                    rt = self._runtime(skills_enabled=skills_enabled)
                    run = rt.load(run_id)
                    rt.fail(run, f"{type(error).__name__}: {error}")
                except Exception:
                    pass
            finally:
                self.active_runs.pop(run_id, None)

        threading.Thread(target=worker, daemon=True).start()

    def overview(self) -> dict:
        if self.skills:
            self.skills.reload()
        sessions = []
        for s in reversed(self.store.sessions()):
            sessions.append(
                {
                    "session_id": s["session_id"],
                    "created_at": s.get("created_at", ""),
                    "mode": s.get("mode", "safe"),
                    "plan_mode": bool(s.get("plan_mode", False)),
                    "skills_enabled": bool(s.get("skills_enabled", True)),
                    "runs_count": len(s.get("run_ids", [])),
                }
            )
        eval_runs = []
        evals_root = self.project_root / "evals"
        if evals_root.is_dir():
            for path in sorted(evals_root.glob("*/summary.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    eval_runs.append({"name": path.parent.name, "summary": data.get("summary"), "rows": data.get("rows", [])})
                except json.JSONDecodeError:
                    continue
        return {
            "sessions": sessions,
            "skills": [s.summary() for s in self.skills.skills.values()] if self.skills else [],
            "skill_errors": list(self.skills.errors) if self.skills else [],
            "mcp": self.mcp.summary() if self.mcp else [],
            "mcp_errors": list(self.mcp.errors) if self.mcp else [],
            "market": self.market.summary() if self.market else None,
            "market_log": self.market.read_log()[-30:] if self.market else [],
            "update_reports": self.updater.list_reports() if self.updater else [],
            "eval_runs": eval_runs,
            "jobs": self.jobs,
        }

    def create_session(self, body: dict) -> dict:
        rt = self._runtime(skills_enabled=bool(body.get("skills_enabled", True)))
        return rt.start_session(
            mode=body.get("mode", "safe"),
            plan=bool(body.get("plan_mode", False)),
            skills_enabled=bool(body.get("skills_enabled", True)),
        )

    def get_session(self, session_id: str) -> dict:
        session = self.store.load_session(session_id)
        evts = events.read_events(self.store.session_events_path(session_id))
        stats = events.summarize_events(evts)
        runs = []
        pending = None
        rt = self._runtime()
        for rid in session.get("run_ids", []):
            try:
                run = self.store.load(rid)
            except RunNotFound:
                continue
            item = {
                "run_id": rid,
                "task": run["task"],
                "status": run["status"],
                "mode": run["mode"],
                "phase": run["phase"],
                "error": run.get("error"),
                "result": run.get("result"),
                "active": rid in self.active_runs,
            }
            if run["status"] == "waiting" and run.get("waiting"):
                pending = {
                    "run_id": rid,
                    "waiting": run["waiting"],
                    "description": cli.describe_waiting(rt, run),
                }
            runs.append(item)
        return {
            "session": session,
            "runs": runs,
            "pending": pending,
            "events": evts,
            "stats": stats,
        }

    def send_message(self, session_id: str, body: dict) -> dict:
        text = str(body.get("message", "")).strip()
        if not text:
            raise UserError("message must not be empty")
        session = self.store.load_session(session_id)
        mode = body.get("mode") or session.get("mode", "safe")
        plan = bool(body.get("plan_mode", session.get("plan_mode", False)))
        skills_enabled = bool(body.get("skills_enabled", session.get("skills_enabled", True)))
        rt = self._runtime(skills_enabled=skills_enabled)
        run = rt.start(text, mode=mode, plan=plan, session_id=session_id, skills_enabled=skills_enabled)
        self._run_background(run["run_id"], skills_enabled)
        return {"run_id": run["run_id"], "session_id": session_id, "status": "running"}

    def approve_run(self, run_id: str) -> dict:
        rt = self._runtime()
        run = rt.load(run_id)
        rt.approve(run)
        self._run_background(run_id, bool(run.get("skills_enabled", True)))
        return {"run_id": run_id, "status": "running"}

    def reject_run(self, run_id: str, body: dict) -> dict:
        rt = self._runtime()
        run = rt.load(run_id)
        rt.reject(run, str(body.get("reason", "")))
        self._run_background(run_id, bool(run.get("skills_enabled", True)))
        return {"run_id": run_id, "status": "running"}

    def resolve_run(self, run_id: str, body: dict) -> dict:
        rt = self._runtime()
        run = rt.load(run_id)
        rt.resolve(run, str(body.get("action", "")), body.get("changes"))
        self._run_background(run_id, bool(run.get("skills_enabled", True)))
        return {"run_id": run_id, "status": "running"}

    def rollback_run(self, run_id: str) -> dict:
        rt = self._runtime()
        run = rt.load(run_id)
        paths = rt.rollback(run)
        return {"run_id": run_id, "restored": paths}

    def toggle_skill(self, body: dict) -> dict:
        if not self.skills:
            raise UserError("skills are not configured")
        name = str(body.get("name", ""))
        enabled = bool(body.get("enabled", True))
        self.skills.set_enabled(name, enabled)
        settings = self.store.load_settings()
        settings["disabled_skills"] = sorted(self.skills.disabled)
        self.store.save_settings(settings)
        return {"name": name, "enabled": enabled}

    def update_mcp(self, body: dict) -> dict:
        if not self.mcp or not self.policy.mcp_config:
            raise UserError("MCP is not configured")
        action = body.get("action", "toggle")
        if action == "toggle":
            name = str(body["name"])
            cfg = self.mcp.configs.get(name)
            if cfg is None:
                raise UserError(f"unknown MCP server: {name}")
            cfg.enabled = bool(body.get("enabled", True))
            if not cfg.enabled and name in self.mcp.connections:
                self.mcp.connections.pop(name).close()
        elif action == "add":
            name = str(body["name"]).strip()
            command = body.get("command") or []
            if isinstance(command, str):
                command = command.split()
            cfg = MCPServerConfig(
                name=name,
                command=list(command),
                timeout=float(body.get("timeout", 15)),
                enabled=bool(body.get("enabled", True)),
                allow_tools=list(body.get("allow_tools") or []),
                deny_tools=list(body.get("deny_tools") or []),
                write_tools=list(body.get("write_tools") or []),
            )
            self.mcp.configs[name] = cfg
        save_mcp_configs(self.policy.mcp_config, list(self.mcp.configs.values()))
        self.mcp.connect_all()
        return {"mcp": self.mcp.summary(), "errors": self.mcp.errors}

    def market_config(self, body: dict) -> dict:
        if not self.market:
            raise MarketError("marketplace is not configured")
        src = self.market.set_source_flags(
            str(body["name"]),
            enabled=body.get("enabled"),
            auto_update=body.get("auto_update"),
            path=body.get("path"),
        )
        return src.to_dict()

    def market_check(self, body: dict) -> dict:
        if not self.market:
            raise MarketError("marketplace is not configured")
        stage_only = bool(body.get("stage_only", True))
        return self.market.check_updates(force=True, stage_only=stage_only)

    def market_install(self, body: dict) -> dict:
        if not self.market:
            raise MarketError("marketplace is not configured")
        return self.market.install(str(body["name"]), body.get("source"))

    def market_rollback(self, body: dict) -> dict:
        if not self.market:
            raise MarketError("marketplace is not configured")
        return self.market.rollback_skill(str(body["name"]))

    def start_market_eval(self, body: dict) -> dict:
        if not self.updater:
            raise MarketError("marketplace is not configured")
        skill_name = str(body["name"])
        trials = int(body.get("trials", 3))
        threshold = float(body.get("max_token_increase_pct", DEFAULT_MAX_TOKEN_INCREASE_PCT))
        cases = body.get("cases")
        job_id = f"update-{skill_name}-{int(time.time())}"
        self.jobs[job_id] = {"id": job_id, "kind": "update_eval", "skill": skill_name, "status": "running", "logs": []}

        def worker():
            try:
                res = self.updater.evaluate_candidate(
                    skill_name,
                    model_factory=lambda _c, _v, _t: self.model_factory(),
                    trials=trials,
                    max_token_increase_pct=threshold,
                    case_ids=cases,
                    out=lambda line: self.jobs[job_id]["logs"].append(line),
                )
                self.jobs[job_id]["status"] = "finished"
                self.jobs[job_id]["result"] = res["decision"]
            except Exception as error:
                self.jobs[job_id]["status"] = "failed"
                self.jobs[job_id]["error"] = str(error)

        threading.Thread(target=worker, daemon=True).start()
        return self.jobs[job_id]

    def start_eval(self, body: dict) -> dict:
        name = str(body.get("name") or f"ui-{time.strftime('%Y%m%d-%H%M%S')}")
        trials = int(body.get("trials", 1))
        cases = body.get("cases")
        out_dir = (self.project_root / "evals" / name).resolve()
        job_id = f"eval-{name}"
        self.jobs[job_id] = {"id": job_id, "kind": "eval", "name": name, "status": "running", "logs": []}

        def worker():
            try:
                res = evals.run_eval(
                    self.project_root,
                    self.policy,
                    model_factory=lambda _c, _v, _t: self.model_factory(),
                    out_dir=out_dir,
                    trials=trials,
                    mode="ab",
                    case_ids=cases,
                    resume=True,
                    out=lambda line: self.jobs[job_id]["logs"].append(line),
                )
                self.jobs[job_id]["status"] = "finished"
                self.jobs[job_id]["summary"] = res["summary"]
            except Exception as error:
                self.jobs[job_id]["status"] = "failed"
                self.jobs[job_id]["error"] = str(error)

        threading.Thread(target=worker, daemon=True).start()
        return self.jobs[job_id]

    def run_doctor(self, session_id: str) -> dict:
        return doctor.analyze_session(self.store, session_id)

    def close(self) -> None:
        if self.mcp:
            self.mcp.close_all()


def make_handler(backend: WebBackend):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_json(self, payload, status=HTTPStatus.OK) -> None:
            raw = json.dumps(events.redact(payload), ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/":
                    html = UI_HTML.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return
                if path == "/api/state":
                    self._send_json(backend.overview())
                    return
                if path.startswith("/api/sessions/") and path.endswith("/events"):
                    sid = path.split("/")[3]
                    qs = parse_qs(parsed.query)
                    after = int((qs.get("after") or ["0"])[0])
                    evts = events.read_events(backend.store.session_events_path(sid))
                    self._send_json({"events": evts[after:], "total": len(evts)})
                    return
                if path.startswith("/api/sessions/"):
                    sid = path.split("/")[3]
                    self._send_json(backend.get_session(sid))
                    return
                if path.startswith("/api/doctor/"):
                    sid = path.split("/")[3]
                    self._send_json(backend.run_doctor(sid))
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            except (UserError, PolicyError, RunNotFound, MarketError) as error:
                self._send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            except Exception as error:
                self._send_json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_body()
                if path == "/api/sessions":
                    self._send_json(backend.create_session(body))
                    return
                if path.startswith("/api/sessions/") and path.endswith("/message"):
                    sid = path.split("/")[3]
                    self._send_json(backend.send_message(sid, body))
                    return
                if path.startswith("/api/runs/") and path.endswith("/approve"):
                    rid = path.split("/")[3]
                    self._send_json(backend.approve_run(rid))
                    return
                if path.startswith("/api/runs/") and path.endswith("/reject"):
                    rid = path.split("/")[3]
                    self._send_json(backend.reject_run(rid, body))
                    return
                if path.startswith("/api/runs/") and path.endswith("/resolve"):
                    rid = path.split("/")[3]
                    self._send_json(backend.resolve_run(rid, body))
                    return
                if path.startswith("/api/runs/") and path.endswith("/rollback"):
                    rid = path.split("/")[3]
                    self._send_json(backend.rollback_run(rid))
                    return
                if path == "/api/skills/toggle":
                    self._send_json(backend.toggle_skill(body))
                    return
                if path == "/api/mcp/update":
                    self._send_json(backend.update_mcp(body))
                    return
                if path == "/api/market/config":
                    self._send_json(backend.market_config(body))
                    return
                if path == "/api/market/check":
                    self._send_json(backend.market_check(body))
                    return
                if path == "/api/market/install":
                    self._send_json(backend.market_install(body))
                    return
                if path == "/api/market/evaluate":
                    self._send_json(backend.start_market_eval(body))
                    return
                if path == "/api/market/rollback":
                    self._send_json(backend.market_rollback(body))
                    return
                if path == "/api/eval/run":
                    self._send_json(backend.start_eval(body))
                    return
                self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            except (UserError, PolicyError, RunNotFound, MarketError) as error:
                self._send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            except Exception as error:
                self._send_json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return Handler


def create_server(policy_path: str, host: str = "127.0.0.1", port: int = 8765, model_factory=None):
    backend = WebBackend(policy_path, model_factory=model_factory)
    server = ThreadingHTTPServer((host, port), make_handler(backend))
    return server, backend


def serve_ui(policy_path: str, host: str = "127.0.0.1", port: int = 8765) -> None:
    server, backend = create_server(policy_path, host=host, port=port)
    print(f"CodeAgent Web UI listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Web UI...")
    finally:
        server.server_close()
        backend.close()
