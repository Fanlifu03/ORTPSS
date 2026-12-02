"""Process-local replies for the sequence-measurement workbench."""

from dataclasses import dataclass
from os import environ
from typing import Any


THICKNESS_IMPORT = "import.thickness"
THICKNESS_GENERATE = "thickness.generate"
THICKNESS_ACTIONS = (THICKNESS_IMPORT, THICKNESS_GENERATE)


def thickness_enabled() -> bool:
    return environ.get("ORTPSS_THICKNESS") != "0"


@dataclass(frozen=True)
class ThicknessTarget:
    session: str
    block: str
    frame: str
    revision: int
    instance: str
    topology: str | None

    @property
    def binding(self):
        return self.session, self.block, self.frame, self.instance, self.topology


@dataclass(frozen=True)
class ThicknessResult:
    request_id: str
    operation: str
    target: ThicknessTarget
    value: Any
