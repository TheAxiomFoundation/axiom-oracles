from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


Value = float | int | bool | str | None


@dataclass(frozen=True)
class EngineResult:
    engine: str
    household_id: int | str
    values: dict[str, Value]
    raw: Any = None
    errors: tuple[str, ...] = field(default_factory=tuple)
    # Requested outputs the engine ran without an error and gave no value, each
    # with the reason. They are not errors: the result's other values stand.
    undetermined: Mapping[str, str] = field(default_factory=dict)

    def get(self, key: str, default: Value = None) -> Value:
        return self.values.get(key, default)
