"""Local embeddings with FastEmbed (ONNX on CPU; no PyTorch, nothing leaves the machine).

The model (`BAAI/bge-small-en-v1.5`, MIT, 384 dimensions) is downloaded on first use; on the
reference laptop that first load took 23 s including the download. Every batch is metered as
`kind = 'embedding'` compute in the cost ledger.
"""

from __future__ import annotations

import time
from typing import Any

import psycopg

from peopleos.kernel.models.config import EmbeddingsConfig
from peopleos.kernel.models.cost import CostMeter, Priced


class Embedder:
    def __init__(self, config: EmbeddingsConfig, cost: CostMeter | None = None) -> None:
        self.config = config
        self.cost = cost
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is None:
            from fastembed import TextEmbedding  # heavy import, kept lazy

            self._model = TextEmbedding(self.config.model)
        return self._model

    @property
    def dimensions(self) -> int:
        return self.config.dimensions

    def embed(
        self,
        texts: list[str],
        conn: psycopg.Connection[Any] | None = None,
        *,
        run_id: str = "",
        tag: str = "",
    ) -> list[list[float]]:
        t0 = time.perf_counter()
        vectors = [[float(x) for x in v] for v in self._load().embed(texts)]
        seconds = time.perf_counter() - t0
        if conn is not None and self.cost is not None:
            inr = seconds * self.config.compute_inr_per_second
            self.cost.record(
                conn,
                kind="embedding",
                provider="local",
                model=self.config.model,
                hosting_region="IN",
                priced=Priced(inr, inr, 0.0, 0.0, 0.0, self.cost.config.fx_inr_per_usd),
                compute_seconds=seconds,
                run_id=run_id,
                latency_ms=int(seconds * 1000),
                tag=tag or f"{len(texts)} texts",
            )
        return vectors


_default: Embedder | None = None


def default_embedder() -> Embedder:
    """Process-wide embedder built from config/models.yaml (lazy; FastEmbed loads on first use)."""
    global _default
    if _default is None:
        from peopleos.kernel.models.config import load_models_config
        from peopleos.kernel.models.cost import CostMeter
        from peopleos.settings import get_settings

        config = load_models_config()
        _default = Embedder(config.embeddings, CostMeter(config, get_settings().hardware_profile))
    return _default
