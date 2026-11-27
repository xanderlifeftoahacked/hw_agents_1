import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .tools import BOTH, READ, Result, Tool, ToolError, schema, text

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class SkillError(Exception):
    pass


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path
    version: str = "1.0.0"
    revision: str = ""
    source: str = "local"
    sha256: str = ""
    enabled: bool = True
    metadata: dict = field(default_factory=dict)

    def summary(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "revision": self.revision,
            "source": self.source,
            "sha256": self.sha256,
            "enabled": self.enabled,
            "path": str(self.path),
        }


def parse_frontmatter(raw: str) -> tuple[dict, str]:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillError("SKILL.md must start with YAML frontmatter '---'")
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
    if end is None:
        raise SkillError("SKILL.md frontmatter is missing closing '---'")
    fm_lines = lines[1:end]
    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise SkillError("SKILL.md body must not be empty")
    meta: dict[str, str] = {}
    idx = 0
    while idx < len(fm_lines):
        line = fm_lines[idx]
        if not line.strip() or line.lstrip().startswith("#"):
            idx += 1
            continue
        if ":" not in line or line[0].isspace():
            raise SkillError(f"invalid frontmatter line: {line}")
        key, _, rest = line.partition(":")
        key = key.strip()
        value = rest.strip()
        if value in (">-", ">", "|-", "|"):
            block = []
            idx += 1
            while idx < len(fm_lines) and (not fm_lines[idx].strip() or fm_lines[idx][0].isspace()):
                block.append(fm_lines[idx].strip())
                idx += 1
            joiner = " " if value.startswith(">") else "\n"
            meta[key] = joiner.join(part for part in block if part).strip()
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        meta[key] = value
        idx += 1
    return meta, body


def load_skill_file(skill_md: Path, disabled: set[str] | None = None) -> Skill:
    if not skill_md.is_file():
        raise SkillError(f"missing SKILL.md: {skill_md}")
    raw_bytes = skill_md.read_bytes()
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SkillError(f"SKILL.md is not valid UTF-8: {error}")
    meta, body = parse_frontmatter(raw)
    name = meta.get("name", "").strip()
    description = meta.get("description", "").strip()
    if not name or not NAME_RE.fullmatch(name):
        raise SkillError(f"invalid skill name: {name!r}")
    if not description:
        raise SkillError(f"skill '{name}' is missing description")
    folder = skill_md.parent
    if folder.name != name:
        raise SkillError(f"skill name '{name}' does not match folder '{folder.name}'")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    source_meta = {}
    source_file = folder / ".source.json"
    if source_file.is_file():
        try:
            source_meta = json.loads(source_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            source_meta = {}
    version = str(source_meta.get("version") or meta.get("version") or "1.0.0")
    revision = str(source_meta.get("revision") or digest[:12])
    source = str(source_meta.get("source") or "local")
    enabled = name not in (disabled or set())
    return Skill(
        name=name,
        description=description,
        body=body,
        path=skill_md,
        version=version,
        revision=revision,
        source=source,
        sha256=digest,
        enabled=enabled,
        metadata=meta,
    )


class SkillRegistry:
    def __init__(self, directory: Path | None, disabled: set[str] | None = None):
        self.directory = Path(directory).resolve() if directory else None
        self.disabled = set(disabled or set())
        self.skills: dict[str, Skill] = {}
        self.errors: list[dict] = []
        self.reload()

    def reload(self) -> tuple[dict[str, Skill], list[dict]]:
        self.skills = {}
        self.errors = []
        if not self.directory or not self.directory.is_dir():
            return self.skills, self.errors
        for child in sorted(self.directory.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            skill_md = child / "SKILL.md"
            if not skill_md.exists():
                self.errors.append({"path": str(child), "error": "missing SKILL.md"})
                continue
            try:
                skill = load_skill_file(skill_md, self.disabled)
                self.skills[skill.name] = skill
            except SkillError as error:
                self.errors.append({"path": str(skill_md), "error": str(error)})
        return self.skills, self.errors

    def active(self) -> dict[str, Skill]:
        return {name: skill for name, skill in self.skills.items() if skill.enabled}

    def snapshot(self) -> dict[str, Skill]:
        return dict(self.active())

    def set_enabled(self, name: str, enabled: bool) -> None:
        if enabled:
            self.disabled.discard(name)
        else:
            self.disabled.add(name)
        if name in self.skills:
            self.skills[name].enabled = enabled


def make_load_skill_tool(snapshot: dict[str, Skill]) -> Tool:
    def run_load_skill(policy, prepared, args: dict, limit: int) -> Result:
        name = args["name"]
        skill = snapshot.get(name)
        if skill is None:
            available = ", ".join(sorted(snapshot)) or "none"
            raise ToolError(f"unknown skill '{name}'. Available skills: {available}")
        header = f"# Skill: {skill.name} (v{skill.version})\n\n"
        return Result(
            header + skill.body,
            {
                "skill": skill.name,
                "version": skill.version,
                "revision": skill.revision,
                "source": skill.source,
                "path": str(skill.path),
            },
        )

    return Tool(
        "load_skill",
        "Load the full instructions (SKILL.md) for a skill by name when the task matches its description.",
        schema(["name"], name=text("Exact skill name from the available skills list")),
        READ,
        BOTH,
        True,
        None,
        run_load_skill,
    )
