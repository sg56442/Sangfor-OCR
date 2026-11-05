#!/usr/bin/env python3
"""Merge the native outputs of page shards into one native output directory.

Each shard is a complete native run (code/runtime/run_native.py --audit) on a disjoint subset of the
pages. The merged directory has the layout of a single native run on all pages: predictions/raw and
predictions/markdown (one file per page), predictions/route_trace.jsonl, predictions/worker_receipt.json,
predictions/layout_*.json, audit/http.jsonl, audit/images/ and run.json. Nothing inside a page is changed.

usage: merge_native.py OUT SHARD_DIR [SHARD_DIR ...]
"""
import json
import shutil
import sys
from pathlib import Path


def main():
    out, shards = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
    assert shards and not out.exists(), "OUT must not exist"
    for sub in ["predictions/raw", "predictions/markdown", "audit/images"]:
        (out / sub).mkdir(parents=True)
    receipts, ids = [], set()
    with (out / "predictions/route_trace.jsonl").open("w") as trace, (out / "audit/http.jsonl").open("w") as http:
        for k, shard in enumerate(shards):
            pred = shard / "predictions"
            receipt = json.loads((pred / "worker_receipt.json").read_text())
            assert receipt.get("is_complete") and receipt["status"] == "complete", f"shard {shard} is incomplete"
            receipts.append(receipt)
            for kind in ["raw", "markdown"]:
                for f in sorted((pred / kind).iterdir()):
                    target = out / "predictions" / kind / f.name
                    assert not target.exists(), f"page {f.name} appears in two shards"
                    shutil.copy2(f, target)
            ids |= {f.stem for f in (pred / "raw").glob("*.json")}
            for f in sorted(pred.glob("layout_*.json")):
                shutil.copy2(f, out / "predictions" / f"layout_s{k:02d}_{f.name[len('layout_'):]}")
            trace.write((pred / "route_trace.jsonl").read_text())
            http.write((shard / "audit/http.jsonl").read_text())
            for img in (shard / "audit/images").iterdir():
                target = out / "audit/images" / img.name
                if not target.exists():  # images are named by content hash
                    shutil.copy2(img, target)
    first = receipts[0]
    for r in receipts:
        for key in ["model", "model_weight_sha256", "endpoint_port", "single_checkpoint"]:
            assert r[key] == first[key], f"shards disagree on {key}"
    routes = {}
    for r in receipts:
        for key, value in r["route_counts"].items():
            routes[key] = routes.get(key, 0) + value
    merged = dict(first)
    merged.update(
        expected_count=sum(r["expected_count"] for r in receipts),
        processed_count=sum(r["processed_count"] for r in receipts),
        route_counts=routes,
        started_at=min(r["started_at"] for r in receipts),
        finished_at=max(r["finished_at"] for r in receipts),
        elapsed_seconds=max(r["finished_at"] for r in receipts) - min(r["started_at"] for r in receipts),
        empty_pages=sorted(p for r in receipts for p in r.get("empty_pages", [])),
        shards=[dict(pages=r["processed_count"], elapsed_seconds=r["elapsed_seconds"]) for r in receipts],
    )
    assert merged["processed_count"] == len(ids)
    (out / "predictions/worker_receipt.json").write_text(json.dumps(merged, ensure_ascii=False, indent=2))
    (out / "run.json").write_text(json.dumps(dict(returncode=0, elapsed_seconds=merged["elapsed_seconds"],
                                                  audited=True, shards=len(shards)), indent=2))
    print(json.dumps(dict(pages=len(ids), shards=len(shards), route_counts=routes)))


if __name__ == "__main__":
    main()
