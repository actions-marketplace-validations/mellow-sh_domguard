"""Core data types for domguard audit findings and reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Severity = Literal["error", "warn"]
Viewport = tuple[int, int]

DEFAULT_VIEWPORTS: tuple[Viewport, ...] = (
    (1440, 900),
    (1024, 768),
    (390, 844),
)


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: Severity
    message: str
    target: str
    viewport: str = ""
    selector: str = ""
    snippet: str = ""
    value: float | None = None
    threshold: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CheckOptions:
    viewports: list[Viewport] = field(default_factory=lambda: list(DEFAULT_VIEWPORTS))
    offline: bool = False
    allow_external: bool = False
    cloak_min_words: int = 40
    save_shots_dir: str | None = None
    baseline: str | None = None
    required_literals: list[str] = field(default_factory=list)
    interactive: bool = False
    interactive_max_steps: int = 8
    stress_rtl: bool = False
    diff_rtl: bool = False
    check_agent_stability: bool = False
    settle_ms: int = 1500
    check_interactions: bool = False
    check_dark: bool = False
    check_mobile: bool = False
    sweep_widths: bool = False


@dataclass
class CheckReport:
    targets: list[str] = field(default_factory=list)
    viewports: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    screenshots: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warn_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warn")

    def ok(self, *, strict: bool = False) -> bool:
        if self.error_count > 0:
            return False
        if strict and self.warn_count > 0:
            return False
        return True

    def to_dict(self, *, strict: bool = False) -> dict[str, Any]:
        return {
            "ok": self.ok(strict=strict),
            "error_count": self.error_count,
            "warn_count": self.warn_count,
            "targets": list(self.targets),
            "viewports": list(self.viewports),
            "screenshots": dict(self.screenshots),
            "metrics": self.metrics,
            "findings": [f.to_dict() for f in self.findings],
        }
