import hashlib
import json
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import events
from .skills import NAME_RE, SkillError, SkillRegistry, load_skill_file
from .store import Store, atomic_write
from .tools import BOTH, ONLY_EXECUTING, READ, WRITE, Result, Tool, ToolError, schema, text


class MarketError(Exception):
    pass


@dataclass
class MarketSource:
    name: str
    path: Path
    enabled: bool = True
    auto_update: bool = False
    check_interval_seconds: int = 300

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "path": str(self.path),
            "enabled": self.enabled,
            "auto_update": self.auto_update,
            "check_interval_seconds": self.check_interval_seconds,
        }


def load_market_sources(config_path: Path | None) -> list[MarketSource]:
    if not config_path or not Path(config_path).is_file():
        return []
    path = Path(config_path).resolve()
    base = path.parent
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw.get("sources", [])
    sources = []
    for item in rows:
        target = Path(item["path"])
        resolved = target.resolve() if target.is_absolute() else (base / target).resolve()
        sources.append(
            MarketSource(
                name=str(item["name"]),
                path=resolved,
                enabled=bool(item.get("enabled", True)),
                auto_update=bool(item.get("auto_update", False)),
                check_interval_seconds=int(item.get("check_interval_seconds", 300)),
            )
        )
    return sources


def save_market_sources(config_path: Path, sources: list[MarketSource]) -> None:
    payload = {"sources": [s.to_dict() for s in sources]}
    config_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(config_path, json.dumps(payload, ensure_ascii=False, indent=2).encode())


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Marketplace:
    def __init__(self, config_path: Path | None, skills: SkillRegistry, store: Store, event_listener=None):
        self.config_path = Path(config_path).resolve() if config_path else None
        self.skills = skills
        self.store = store
        self.event_listener = event_listener
        self.sources: dict[str, MarketSource] = {s.name: s for s in load_market_sources(self.config_path)}
        self.state_path = store.root / "market_state.json"
        self.log_path = store.root / "market_log.jsonl"
        self.candidates_dir = store.root / "candidates"
        self.history_dir = store.root / "skill_history"

    def _load_state(self) -> dict:
        if not self.state_path.is_file():
            return {"sources": {}, "candidates": {}, "history": {}}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"sources": {}, "candidates": {}, "history": {}}

    def _save_state(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self.state_path, json.dumps(state, ensure_ascii=False, indent=2).encode())

    def log(self, event_type: str, data: dict) -> dict:
        logger = events.EventLog([self.log_path], "market", "market", listener=self.event_listener)
        return logger.emit(event_type, data)

    def read_log(self) -> list[dict]:
        return events.read_events(self.log_path)

    def set_source_flags(self, name: str, enabled: bool | None = None, auto_update: bool | None = None, path: str | None = None) -> MarketSource:
        src = self.sources.get(name)
        if src is None:
            raise MarketError(f"unknown market source: {name}")
        if enabled is not None:
            src.enabled = enabled
        if auto_update is not None:
            src.auto_update = auto_update
        if path is not None:
            p = Path(path)
            base = self.config_path.parent if self.config_path else Path.cwd()
            src.path = p.resolve() if p.is_absolute() else (base / p).resolve()
        if self.config_path is not None:
            save_market_sources(self.config_path, list(self.sources.values()))
        return src

    def _read_catalog(self, source: MarketSource) -> dict:
        catalog_file = source.path / "catalog.json"
        if not catalog_file.is_file():
            raise MarketError(f"catalog not found for source '{source.name}': {catalog_file}")
        try:
            data = json.loads(catalog_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise MarketError(f"invalid catalog for source '{source.name}': {error}")
        if not isinstance(data.get("skills"), list):
            raise MarketError(f"catalog for '{source.name}' must contain a 'skills' list")
        return data

    def _validate_package(self, source: MarketSource, entry: dict) -> tuple[str, bytes]:
        name = str(entry.get("name", "")).strip()
        if not name or not NAME_RE.fullmatch(name):
            raise MarketError(f"invalid skill name in catalog: {name!r}")
        rel = str(entry.get("entry", "")).strip()
        if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise MarketError(f"invalid package path for '{name}': {rel!r}")
        pkg_path = (source.path / rel).resolve()
        if not pkg_path.is_relative_to(source.path.resolve()) or not pkg_path.is_file():
            raise MarketError(f"package file missing or outside catalog for '{name}': {rel}")
        raw = pkg_path.read_bytes()
        expected = str(entry.get("sha256", "")).strip().lower()
        actual = sha256_bytes(raw)
        if expected and actual != expected:
            raise MarketError(f"sha256 mismatch for '{name}': expected {expected}, got {actual}")
        with tempfile.TemporaryDirectory() as tmp:
            stage_folder = Path(tmp) / name
            stage_folder.mkdir()
            stage_md = stage_folder / "SKILL.md"
            stage_md.write_bytes(raw)
            try:
                load_skill_file(stage_md)
            except SkillError as error:
                raise MarketError(f"invalid SKILL.md for '{name}': {error}")
        return actual, raw

    def _archive_installed(self, name: str, state: dict) -> dict | None:
        if not self.skills.directory:
            return None
        folder = self.skills.directory / name
        skill_md = folder / "SKILL.md"
        if not skill_md.is_file():
            return None
        skill = load_skill_file(skill_md, self.skills.disabled)
        dest = self.history_dir / name / f"{skill.version}-{skill.revision}"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skill_md, dest / "SKILL.md")
        meta = {
            "name": name,
            "version": skill.version,
            "revision": skill.revision,
            "source": skill.source,
            "sha256": skill.sha256,
            "archived_at": events.now_iso(),
            "path": str(dest / "SKILL.md"),
        }
        atomic_write(dest / ".source.json", json.dumps(meta, ensure_ascii=False, indent=2).encode())
        history = state.setdefault("history", {}).setdefault(name, [])
        if not any(h["version"] == meta["version"] and h["revision"] == meta["revision"] for h in history):
            history.append(meta)
        return meta

    def _write_skill(self, name: str, raw: bytes, meta: dict) -> Path:
        if not self.skills.directory:
            raise MarketError("skills directory is not configured")
        dest = self.skills.directory / name
        dest.mkdir(parents=True, exist_ok=True)
        atomic_write(dest / "SKILL.md", raw)
        atomic_write(dest / ".source.json", json.dumps(meta, ensure_ascii=False, indent=2).encode())
        self.skills.reload()
        return dest / "SKILL.md"

    def search(self, query: str = "") -> list[dict]:
        self.skills.reload()
        installed = set(self.skills.skills)
        terms = [t.lower() for t in query.split() if t.strip()]
        matches = []
        for source in self.sources.values():
            if not source.enabled:
                continue
            try:
                catalog = self._read_catalog(source)
            except MarketError as error:
                self.log("market_error", {"source": source.name, "error": str(error)})
                continue
            for entry in catalog["skills"]:
                name = entry.get("name", "")
                if name in installed:
                    continue
                haystack = f"{name} {entry.get('description', '')}".lower()
                if not terms or any(term in haystack for term in terms):
                    matches.append(
                        {
                            "source": source.name,
                            "name": name,
                            "description": entry.get("description", ""),
                            "version": str(entry.get("version", "1.0.0")),
                            "revision": str(entry.get("revision", "")),
                        }
                    )
        return matches

    def install(self, name: str, source_name: str | None = None) -> dict:
        self.skills.reload()
        target_source = None
        target_entry = None
        for src in self.sources.values():
            if source_name and src.name != source_name:
                continue
            if not src.enabled and source_name is None:
                continue
            try:
                catalog = self._read_catalog(src)
            except MarketError as error:
                self.log("market_error", {"source": src.name, "error": str(error)})
                continue
            for entry in catalog["skills"]:
                if entry.get("name") == name:
                    target_source = src
                    target_entry = entry
                    break
            if target_entry is not None:
                break
        if target_source is None or target_entry is None:
            raise MarketError(f"skill '{name}' not found in enabled marketplace sources")
        digest, raw = self._validate_package(target_source, target_entry)
        state = self._load_state()
        old = self.skills.skills.get(name)
        old_rev = f"{old.version}@{old.revision}" if old else None
        if old:
            self._archive_installed(name, state)
        meta = {
            "source": target_source.name,
            "version": str(target_entry.get("version", "1.0.0")),
            "revision": str(target_entry.get("revision") or digest[:12]),
            "sha256": digest,
            "installed_at": events.now_iso(),
        }
        installed_path = self._write_skill(name, raw, meta)
        self._archive_installed(name, state)
        self._save_state(state)
        self.log(
            "market_installed",
            {
                "source": target_source.name,
                "name": name,
                "old_revision": old_rev,
                "new_revision": f"{meta['version']}@{meta['revision']}",
                "sha256": digest,
                "path": str(installed_path),
            },
        )
        return meta | {"name": name, "path": str(installed_path)}

    def check_updates(self, force: bool = False, stage_only: bool = False) -> dict:
        self.skills.reload()
        state = self._load_state()
        now_ts = time.time()
        summary = {"checked_at": events.now_iso(), "sources": [], "new_skills": [], "updates": [], "staged": [], "applied": [], "errors": []}

        for source in self.sources.values():
            if not source.enabled:
                continue
            src_state = state.setdefault("sources", {}).setdefault(source.name, {"last_checked": 0, "seen": []})
            if not force and (now_ts - float(src_state.get("last_checked", 0))) < source.check_interval_seconds:
                continue
            try:
                catalog = self._read_catalog(source)
            except MarketError as error:
                err = {"source": source.name, "error": str(error)}
                summary["errors"].append(err)
                self.log("market_error", err)
                continue

            src_state["last_checked"] = now_ts
            seen = set(src_state.get("seen") or [])
            summary["sources"].append(source.name)

            for entry in catalog["skills"]:
                name = str(entry.get("name", ""))
                version = str(entry.get("version", "1.0.0"))
                revision = str(entry.get("revision", ""))
                expected_sha = str(entry.get("sha256", "")).lower()
                installed = self.skills.skills.get(name)

                if installed is None:
                    info = {
                        "source": source.name,
                        "name": name,
                        "version": version,
                        "revision": revision,
                        "description": entry.get("description", ""),
                        "is_new_since_last_check": name not in seen,
                    }
                    summary["new_skills"].append(info)
                    seen.add(name)
                    continue

                seen.add(name)
                same_version = (
                    installed.version == version
                    and installed.revision == (revision or expected_sha[:12])
                    and (not expected_sha or installed.sha256 == expected_sha)
                )
                if same_version:
                    continue

                update_info = {
                    "source": source.name,
                    "name": name,
                    "old_version": installed.version,
                    "old_revision": installed.revision,
                    "new_version": version,
                    "new_revision": revision,
                    "auto_update": source.auto_update,
                }
                summary["updates"].append(update_info)

                if not source.auto_update:
                    self.log(
                        "market_checked",
                        update_info | {"result": "update_available_auto_update_disabled"},
                    )
                    continue

                try:
                    digest, raw = self._validate_package(source, entry)
                except MarketError as error:
                    err = update_info | {"error": str(error), "result": "rejected_invalid_package"}
                    summary["errors"].append(err)
                    self.log("market_error", err)
                    continue

                cand_meta = {
                    "source": source.name,
                    "name": name,
                    "old_version": installed.version,
                    "old_revision": installed.revision,
                    "version": version,
                    "revision": revision or digest[:12],
                    "sha256": digest,
                    "staged_at": events.now_iso(),
                }
                cand_dir = self.candidates_dir / name / f"{cand_meta['version']}-{cand_meta['revision']}"
                cand_dir.mkdir(parents=True, exist_ok=True)
                atomic_write(cand_dir / "SKILL.md", raw)
                atomic_write(cand_dir / ".source.json", json.dumps(cand_meta, ensure_ascii=False, indent=2).encode())
                cand_meta["path"] = str(cand_dir / "SKILL.md")

                if stage_only:
                    state.setdefault("candidates", {})[name] = cand_meta
                    summary["staged"].append(cand_meta)
                    self.log(
                        "market_checked",
                        update_info | {"result": "staged_for_eval", "candidate_path": cand_meta["path"]},
                    )
                else:
                    self._archive_installed(name, state)
                    install_meta = {
                        "source": source.name,
                        "version": cand_meta["version"],
                        "revision": cand_meta["revision"],
                        "sha256": digest,
                        "installed_at": events.now_iso(),
                    }
                    self._write_skill(name, raw, install_meta)
                    self._archive_installed(name, state)
                    summary["applied"].append(cand_meta)
                    self.log(
                        "market_updated",
                        {
                            "source": source.name,
                            "name": name,
                            "old_revision": f"{installed.version}@{installed.revision}",
                            "new_revision": f"{cand_meta['version']}@{cand_meta['revision']}",
                            "sha256": digest,
                            "result": "applied",
                        },
                    )

            src_state["seen"] = sorted(seen)
            self.log(
                "market_checked",
                {
                    "source": source.name,
                    "checked_at": summary["checked_at"],
                    "new_skills": [s["name"] for s in summary["new_skills"] if s["source"] == source.name],
                    "updates": [u["name"] for u in summary["updates"] if u["source"] == source.name],
                    "result": "ok",
                },
            )

        self._save_state(state)
        return summary

    def candidates(self) -> dict[str, dict]:
        return dict(self._load_state().get("candidates") or {})

    def history(self, name: str | None = None) -> dict:
        hist = self._load_state().get("history") or {}
        if name is not None:
            return {name: hist.get(name, [])}
        return hist

    def apply_staged(self, name: str) -> dict:
        state = self._load_state()
        cand = (state.get("candidates") or {}).get(name)
        if not cand:
            raise MarketError(f"no staged candidate for skill: {name}")
        cand_path = Path(cand["path"])
        if not cand_path.is_file():
            raise MarketError(f"staged file missing: {cand_path}")
        raw = cand_path.read_bytes()
        old_meta = self._archive_installed(name, state)
        install_meta = {
            "source": cand["source"],
            "version": cand["version"],
            "revision": cand["revision"],
            "sha256": cand["sha256"],
            "installed_at": events.now_iso(),
            "previous": old_meta,
        }
        self._write_skill(name, raw, install_meta)
        self._archive_installed(name, state)
        state["candidates"].pop(name, None)
        self._save_state(state)
        self.log(
            "market_updated",
            {
                "source": cand["source"],
                "name": name,
                "old_revision": f"{cand['old_version']}@{cand['old_revision']}",
                "new_revision": f"{cand['version']}@{cand['revision']}",
                "sha256": cand["sha256"],
                "result": "applied_after_eval",
            },
        )
        return install_meta

    def reject_staged(self, name: str, reason: str) -> dict:
        state = self._load_state()
        cand = (state.get("candidates") or {}).pop(name, None)
        self._save_state(state)
        payload = {
            "name": name,
            "candidate": cand,
            "reason": reason,
            "result": "rejected",
        }
        self.log("market_rejected", payload)
        return payload

    def rollback_skill(self, name: str) -> dict:
        self.skills.reload()
        installed = self.skills.skills.get(name)
        if installed is None:
            raise MarketError(f"skill is not installed: {name}")
        state = self._load_state()
        entries = list((state.get("history") or {}).get(name) or [])
        target = None
        for entry in reversed(entries):
            if entry["version"] != installed.version or entry["revision"] != installed.revision:
                target = entry
                break
        if target is None:
            raise MarketError(f"no previous archived version found for skill: {name}")
        archived_path = Path(target["path"])
        if not archived_path.is_file():
            raise MarketError(f"archived skill file missing: {archived_path}")
        raw = archived_path.read_bytes()
        meta = {
            "source": target.get("source", "local"),
            "version": target["version"],
            "revision": target["revision"],
            "sha256": target["sha256"],
            "installed_at": events.now_iso(),
            "rolled_back_from": f"{installed.version}@{installed.revision}",
        }
        self._write_skill(name, raw, meta)
        self.log(
            "market_rollback",
            {
                "name": name,
                "old_revision": f"{installed.version}@{installed.revision}",
                "new_revision": f"{target['version']}@{target['revision']}",
                "result": "rolled_back",
            },
        )
        return meta | {"name": name}

    def summary(self) -> dict:
        state = self._load_state()
        return {
            "sources": [s.to_dict() for s in self.sources.values()],
            "candidates": state.get("candidates") or {},
            "history": state.get("history") or {},
            "available_uninstalled": self.search(""),
        }

    def build_tools(self, runtime, run: dict) -> dict[str, Tool]:
        def run_search(policy, prepared, args: dict, limit: int) -> Result:
            matches = self.search(args.get("query", ""))
            return Result(json.dumps(matches, ensure_ascii=False, indent=2), {"count": len(matches)})

        def run_install(policy, prepared, args: dict, limit: int) -> Result:
            try:
                installed = self.install(args["name"], args.get("source"))
            except MarketError as error:
                raise ToolError(str(error))
            return Result(
                f"Installed skill '{installed['name']}' v{installed['version']} ({installed['revision']}) from {installed['source']}. Available on next run.",
                installed,
            )

        return {
            "search_market": Tool(
                "search_market",
                "Search enabled skill marketplace catalogs for not-yet-installed skills matching a query.",
                schema([], query=text("Search keywords, or empty for all available uninstalled skills")),
                READ,
                BOTH,
                True,
                None,
                run_search,
            ),
            "install_market_skill": Tool(
                "install_market_skill",
                "Install a validated skill from an enabled marketplace source into the local skills directory.",
                schema(["name"], name=text("Exact skill name from search_market")),
                WRITE,
                ONLY_EXECUTING,
                True,
                None,
                run_install,
            ),
        }
