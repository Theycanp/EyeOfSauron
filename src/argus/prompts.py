"""A versioned instruction to a model; each lives beside the code that reads the answer."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    prompt_id: str
    version: int
    system_text: str

    def __post_init__(self) -> None:
        if not self.prompt_id or len(self.prompt_id) > 64:
            raise ValueError("prompt ID is invalid")
        if self.version < 1:
            raise ValueError("prompt version is invalid")
        if not self.system_text.strip() or len(self.system_text) > 12000:
            raise ValueError("prompt text is invalid")
