"""Taiwan stock 3-month cycle fundamental & supply-chain analysis subsystem."""

__all__ = [
    "TwStockDB",
    "TwDataFetcher",
    "evaluate_stage1_candidate",
    "compute_stage2_quality_metrics",
]


def __getattr__(name):
    if name == "TwStockDB":
        from tw_stock.db import TwStockDB

        return TwStockDB
    if name == "TwDataFetcher":
        from tw_stock.fetcher import TwDataFetcher

        return TwDataFetcher
    if name in ("evaluate_stage1_candidate", "compute_stage2_quality_metrics"):
        from tw_stock import metrics

        return getattr(metrics, name)
    raise AttributeError(f"module 'tw_stock' has no attribute {name!r}")
