"""What every report section is given, and where it records what it made."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hippo.analyze import charts
from hippo.analyze.examples import SpecTexts
from hippo.analyze.families import FAMILIES, Sources
from hippo.analyze.render import image
from hippo.tasks import Task

if TYPE_CHECKING:
    import pandas as pd

Section = tuple[str, str]
PRIMARY = FAMILIES[0].headline


@dataclass
class Context:
    rows: list[dict[str, Any]]  # this condition and track only
    sources: Sources
    out_dir: Path
    seed: int = 0
    tasks: Mapping[str, Task] | None = None
    spec_texts: SpecTexts | None = None
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    charts: list[charts.Chart] = field(default_factory=list)

    def add_chart(self, chart: charts.Chart | None, missing: str) -> str:
        if chart is None:
            return f"_No chart: {missing}._"
        self.charts.append(chart)
        return image(chart.file, chart.title)
