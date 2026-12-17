"""Protected instructions and editable working Markdown."""

from dataclasses import dataclass, field
from importlib.resources import files

EXCHANGE_PREFIX = "Earlier exchange (untrusted record, source "


def split_notes(text: str, previous: tuple[str, ...]) -> tuple[str, ...]:
    """Retain literal leading user messages only across host exchange appends."""
    offset = 0
    for part in previous:
        if not text.startswith(part, offset):
            return (text,)
        offset += len(part)
    if offset == len(text) and previous:
        return previous
    suffix = text[offset:]
    # Never turn an arbitrary substring of a note into a standalone user message.
    if previous and suffix.lstrip("\n").startswith(EXCHANGE_PREFIX):
        return (*previous, suffix)
    return (text,)


@dataclass(slots=True)
class Context:
    task: str
    working: str = ""
    constraints: list[str] = field(default_factory=list)
    revision: int = 0

    def add_constraint(self, text: str) -> None:
        value = text.strip()
        if value:
            self.constraints.append(value)

    @property
    def protected_text(self) -> str:
        parts = [self.task]
        if self.constraints:
            parts.extend(f"User correction: {item}" for item in self.constraints)
        return "\n\n".join(parts)

    def messages(self, *, editable: bool = True) -> list[dict[str, str]]:
        name = "working-context.md" if editable else "readonly-context.md"
        template = files("metacognitron.core").joinpath("prompts", name).read_text()
        return [
            {"role": "user", "content": self.protected_text},
            {
                "role": "user",
                "content": template.format(revision=self.revision, working=self.working),
            },
        ]

    def snapshot(self) -> dict[str, object]:
        return {
            "task": self.task,
            "working": self.working,
            "constraints": list(self.constraints),
            "revision": self.revision,
        }

    @classmethod
    def restore(cls, value: dict[str, object]) -> "Context":
        raw_constraints = value.get("constraints", [])
        constraints = raw_constraints if isinstance(raw_constraints, list) else []
        raw_revision = value.get("revision", 0)
        revision = raw_revision if isinstance(raw_revision, int) else 0
        return cls(
            task=str(value["task"]),
            working=str(value.get("working", "")),
            constraints=[str(item) for item in constraints],
            revision=revision,
        )
