#!/usr/bin/env python3
"""Reproducible tabular bench for stage 4a: pandas CPU vs cudf.pandas.

Synthetic orders + products (TaskFlow-like price/order shape).
Ops: filter, groupby, merge/join, aggregates.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from pathlib import Path


def build_frames(pd, *, n_orders: int, n_products: int, seed: int):
    rng = __import__("numpy").random.default_rng(seed)
    product_ids = __import__("numpy").arange(1, n_products + 1)
    products = pd.DataFrame(
        {
            "product_id": product_ids,
            "category": rng.choice(
                ["saas", "hardware", "support", "training", "addon"],
                size=n_products,
            ),
            "list_price": rng.uniform(10.0, 5000.0, size=n_products).round(2),
            "region": rng.choice(["eu", "us", "apac", "latam"], size=n_products),
        }
    )
    orders = pd.DataFrame(
        {
            "order_id": __import__("numpy").arange(1, n_orders + 1),
            "product_id": rng.choice(product_ids, size=n_orders),
            "qty": rng.integers(1, 20, size=n_orders),
            "discount": rng.uniform(0.0, 0.35, size=n_orders).round(3),
            "status": rng.choice(
                ["paid", "pending", "cancelled", "refunded"],
                size=n_orders,
                p=[0.62, 0.2, 0.1, 0.08],
            ),
            "channel": rng.choice(["web", "sales", "partner"], size=n_orders),
        }
    )
    return products, orders


def run_pipeline(pd, products, orders):
    paid = orders[orders["status"] == "paid"]
    joined = paid.merge(products, on="product_id", how="inner")
    joined = joined.copy()
    joined["revenue"] = joined["qty"] * joined["list_price"] * (1.0 - joined["discount"])
    by_cat = (
        joined.groupby("category", as_index=False)
        .agg(orders=("order_id", "count"), revenue=("revenue", "sum"), avg_qty=("qty", "mean"))
        .sort_values("revenue", ascending=False)
    )
    by_region_channel = (
        joined.groupby(["region", "channel"], as_index=False)
        .agg(orders=("order_id", "count"), revenue=("revenue", "sum"))
        .sort_values("revenue", ascending=False)
    )
    top = by_cat.head(3)
    return {
        "paid_rows": int(len(paid)),
        "joined_rows": int(len(joined)),
        "categories": int(len(by_cat)),
        "region_channel_rows": int(len(by_region_channel)),
        "top_category": str(top.iloc[0]["category"]) if len(top) else None,
        "top_revenue": float(top.iloc[0]["revenue"]) if len(top) else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["pandas", "cudf"], required=True)
    parser.add_argument("--orders", type=int, default=500_000)
    parser.add_argument("--products", type=int, default=5_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--label", default="")
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.warmup < 0 or args.repeats < 1:
        parser.error("--warmup must be >= 0 and --repeats must be >= 1")

    if args.mode == "cudf":
        # Must activate before importing pandas.
        import cudf.pandas  # noqa: F401

        cudf.pandas.install()
    import pandas as pd

    wall0 = time.perf_counter()
    products, orders = build_frames(
        pd, n_orders=args.orders, n_products=args.products, seed=args.seed
    )
    build_s = time.perf_counter() - wall0

    pandas_is_proxy = False
    if args.mode == "cudf":
        from cudf.pandas import is_proxy_object

        pandas_is_proxy = bool(is_proxy_object(orders))

    warmup_s: list[float] = []
    for _ in range(args.warmup):
        tw = time.perf_counter()
        run_pipeline(pd, products, orders)
        warmup_s.append(time.perf_counter() - tw)

    repeat_s: list[float] = []
    summary = None
    for _ in range(args.repeats):
        t0 = time.perf_counter()
        summary = run_pipeline(pd, products, orders)
        repeat_s.append(time.perf_counter() - t0)
    # Force materialization for cudf.pandas lazy paths.
    if hasattr(summary["top_revenue"], "item"):
        summary["top_revenue"] = float(summary["top_revenue"].item())
    compute_s = statistics.median(repeat_s)
    total_s = time.perf_counter() - wall0

    # Rough host RSS; VRAM peak is sampled externally via nvidia-smi.
    rss_mib = None
    try:
        import resource

        rss_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except Exception:
        pass

    payload = {
        "label": args.label or args.mode,
        "mode": args.mode,
        "orders": args.orders,
        "products": args.products,
        "seed": args.seed,
        "build_s": round(build_s, 4),
        "warmup": args.warmup,
        "repeats": args.repeats,
        "warmup_s": [round(x, 4) for x in warmup_s],
        "repeat_s": [round(x, 4) for x in repeat_s],
        "compute_s": round(compute_s, 4),
        "compute_min_s": round(min(repeat_s), 4),
        "compute_max_s": round(max(repeat_s), 4),
        "total_s": round(total_s, 4),
        "rss_mib": round(rss_mib, 1) if rss_mib is not None else None,
        "pandas_is_proxy": pandas_is_proxy,
        "summary": summary,
        "pandas_module": getattr(pd, "__file__", None),
        "cudf_module": None,
        "pid": os.getpid(),
    }
    if args.mode == "cudf":
        import cudf

        payload["cudf_module"] = getattr(cudf, "__file__", None)
        payload["cudf_version"] = getattr(cudf, "__version__", None)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
