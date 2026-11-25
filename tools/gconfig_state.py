"""Pure state model for the gateway configuration TUI."""

from __future__ import annotations

import copy
import difflib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from gateway.config import normalize_config, validate_config


@dataclass
class GconfigState:
    original_raw: dict[str, Any]
    original_normalized: dict[str, Any]
    candidate: dict[str, Any]
    legacy_version: int
    validation_errors: list[str] = field(default_factory=list)
    validation_warnings: list[str] = field(default_factory=list)
    last_apply_result: str = "Not applied"
    last_validation_time: Optional[datetime] = None
    last_save_time: Optional[datetime] = None
    loaded_at: datetime = field(default_factory=datetime.now)

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "GconfigState":
        version = int(raw.get("version", 1))
        normalized = normalize_config(raw)
        return cls(copy.deepcopy(raw), copy.deepcopy(normalized), copy.deepcopy(normalized), version)

    @property
    def dirty(self) -> bool:
        return self.canonical(self.candidate) != self.canonical(self.original_normalized)

    @staticmethod
    def canonical(value: dict[str, Any]) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)

    def validate(self) -> bool:
        self.last_validation_time = datetime.now()
        try:
            validate_config(self.candidate, source_version=self.legacy_version)
        except ValueError as error:
            self.validation_errors = [str(error)]
            return False
        self.validation_errors = []
        self.validation_warnings = (["Legacy v1 will be saved as canonical v2."] if self.legacy_version == 1 else [])
        return True

    def diff(self) -> list[str]:
        before = json.dumps(normalize_config(self.original_raw), indent=2, sort_keys=True).splitlines()
        after = json.dumps(self.candidate, indent=2, sort_keys=True).splitlines()
        return list(difflib.unified_diff(before, after, fromfile="loaded", tofile="candidate", lineterm=""))

    def reload(self, raw: dict[str, Any]) -> None:
        refreshed = self.from_raw(raw)
        self.original_raw = refreshed.original_raw
        self.original_normalized = refreshed.original_normalized
        self.candidate = refreshed.candidate
        self.legacy_version = refreshed.legacy_version
        self.validation_errors = []
        self.validation_warnings = []
        self.loaded_at = refreshed.loaded_at
