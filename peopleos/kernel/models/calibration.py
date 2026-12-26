"""Confidence calibration: turn a model's self-reported confidence into a measured one.

A model says "0.92"; the calibration table says how often answers in the 0.9-1.0 bin were
actually right for that model and task. With enough samples the measured rate replaces the raw
number; below `min_samples` the raw number is used and flagged uncalibrated, so the engine's
threshold still applies but a reviewer can see the gate was not yet measured.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg


@dataclass
class CalibrationBin:
    bin: int
    lo: float
    hi: float
    n: int
    correct: int

    @property
    def accuracy(self) -> float | None:
        return self.correct / self.n if self.n else None


class Calibrator:
    def __init__(self, bins: int = 10, min_samples: int = 20) -> None:
        self.bins = max(2, bins)
        self.min_samples = max(1, min_samples)

    def bin_of(self, confidence: float) -> int:
        c = min(max(confidence, 0.0), 1.0)
        return min(int(c * self.bins), self.bins - 1)

    def record(
        self,
        conn: psycopg.Connection[Any],
        model_key: str,
        task: str,
        confidence: float,
        correct: bool,
    ) -> None:
        conn.execute(
            """insert into model_calibration(model, task, bin, n, correct)
               values (%s, %s, %s, 1, %s)
               on conflict (model, task, bin) do update
                  set n = model_calibration.n + 1,
                      correct = model_calibration.correct + excluded.correct,
                      updated_at = now()""",
            (model_key, task, self.bin_of(confidence), 1 if correct else 0),
        )

    def table(
        self, conn: psycopg.Connection[Any], model_key: str, task: str
    ) -> list[CalibrationBin]:
        rows = conn.execute(
            "select bin, n, correct from model_calibration where model = %s and task = %s order by bin",
            (model_key, task),
        ).fetchall()
        by_bin = {int(r["bin"]): r for r in rows}
        width = 1.0 / self.bins
        return [
            CalibrationBin(
                b,
                round(b * width, 3),
                round((b + 1) * width, 3),
                int(by_bin[b]["n"]) if b in by_bin else 0,
                int(by_bin[b]["correct"]) if b in by_bin else 0,
            )
            for b in range(self.bins)
        ]

    def calibrate(
        self, conn: psycopg.Connection[Any] | None, model_key: str, task: str, raw: float
    ) -> tuple[float, bool]:
        """Returns (confidence, calibrated?). Pools neighbouring bins until at least 3 samples."""
        raw = min(max(raw, 0.0), 1.0)
        if conn is None:
            return raw, False
        table = self.table(conn, model_key, task)
        if sum(b.n for b in table) < self.min_samples:
            return raw, False
        centre = self.bin_of(raw)
        n = correct = 0
        for radius in range(self.bins):
            for b in range(centre - radius, centre + radius + 1):
                if 0 <= b < self.bins and (radius == 0 or abs(b - centre) == radius):
                    n += table[b].n
                    correct += table[b].correct
            if n >= 3:
                break
        if n == 0:
            return raw, False
        # Laplace smoothing keeps a 3/3 bin from claiming certainty.
        return round((correct + 1) / (n + 2), 4), True

    def curve(self, conn: psycopg.Connection[Any], model_key: str, task: str) -> dict[str, Any]:
        table = self.table(conn, model_key, task)
        total = sum(b.n for b in table)
        ece = 0.0
        for b in table:
            if b.n:
                ece += (b.n / total) * abs(((b.lo + b.hi) / 2) - (b.correct / b.n))
        return {
            "model": model_key,
            "task": task,
            "samples": total,
            "calibrated": total >= self.min_samples,
            "expected_calibration_error": round(ece, 4) if total else None,
            "bins": [{"lo": b.lo, "hi": b.hi, "n": b.n, "accuracy": b.accuracy} for b in table],
        }
