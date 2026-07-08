"""Skill library — markdown files with YAML frontmatter in knowledge_dir/skills.

Progressive disclosure: the one-line index (name — description) is always in
the agent's system prompt; the read_skill tool loads a full body on demand.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import structlog
import yaml

log = structlog.get_logger()


@dataclass
class Skill:
    name: str
    description: str
    body: str


def _parse(text: str) -> Skill | None:
    if not text.startswith("---"):
        return None
    try:
        _, frontmatter, body = text.split("---", 2)
        meta = yaml.safe_load(frontmatter) or {}
    except (ValueError, yaml.YAMLError):
        return None
    name = meta.get("name")
    if not name:
        return None
    return Skill(
        name=str(name),
        description=str(meta.get("description", "")),
        body=body.strip(),
    )


class SkillLibrary:
    def __init__(self, knowledge_dir: str | Path) -> None:
        self._dir = Path(knowledge_dir) / "skills"
        self._skills: dict[str, Skill] = {}
        self.reload()

    def reload(self) -> None:
        self._skills = {}
        if not self._dir.is_dir():
            return
        for path in sorted(self._dir.glob("*.md")):
            skill = _parse(path.read_text(errors="replace"))
            if skill:
                self._skills[skill.name] = skill
            else:
                log.warning("skill_parse_failed", file=str(path))

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def list(self) -> list[dict[str, str]]:
        return [
            {"name": s.name, "description": s.description}
            for s in self._skills.values()
        ]

    def index(self) -> str:
        """One line per skill, for the system prompt."""
        return "\n".join(
            f"- {s.name} — {s.description}" for s in self._skills.values()
        )
