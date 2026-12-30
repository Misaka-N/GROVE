#!/usr/bin/env python3
"""Materialize TDC ADMET task directories from PyTDC using bundled task specs.

Creates the public/private layout expected by GROVE's TDC adapter:
  <output-dir>/<task_id>/
    public/
      README.md
      task.json
      test.parquet                       (unlabeled: Sample_ID, Drug_ID, Drug)
      splits/seed_{1..5}/
        train.parquet                    (Sample_ID, Drug_ID, Drug, Y)
        valid.parquet                    (Sample_ID, Drug_ID, Drug, Y)
    private/
      official_data/admet_group/<task_id>/
        test.csv                         (host-only official test table for PyTDC)

Requires: pandas, pyarrow, PyTDC (tdc.benchmark_group.admet_group).
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

DEFAULT_SPECS_DIR = Path(__file__).resolve().parents[1] / "benchmarks" / "tdc" / "tasks"


def _normalize_frame(spec: dict, frame, split_name: str):
    import pandas as pd

    task_id = spec["task_id"]
    schema = spec["schema"]
    sample_id_col = schema["sample_id_column"]
    id_col = schema["id_column"]
    drug_col = schema["drug_column"]
    target_col = schema["target_column"]
    required = [id_col, drug_col, target_col]
    missing = [col for col in required if col not in frame.columns]
    if missing:
        raise ValueError(f"{task_id}/{split_name} is missing required columns: {missing}")

    out = frame[required].copy().reset_index(drop=True)
    missing_ids = out[id_col].isna()
    if missing_ids.any():
        for idx in out.index[missing_ids]:
            out.at[idx, id_col] = f"{task_id}:missing-id:{idx:06d}"
    if out[[drug_col, target_col]].isna().any().any():
        counts = out[[drug_col, target_col]].isna().sum().to_dict()
        raise ValueError(f"{task_id}/{split_name} contains missing required values: {counts}")

    out.insert(0, sample_id_col, [f"{task_id}:{split_name}:{idx:06d}" for idx in range(len(out))])
    out[id_col] = out[id_col].astype(str)
    out[drug_col] = out[drug_col].astype(str)
    out[target_col] = pd.to_numeric(out[target_col], errors="raise").astype(float)
    return out


def _require_count(task_id: str, actual: int, expected: int, split_name: str) -> None:
    if actual != expected:
        raise ValueError(f"{task_id}/{split_name} has {actual} rows; task.json expects {expected}")


def prepare_one(spec_dir: Path, output_root: Path, group) -> Path:
    spec = json.loads((spec_dir / "task.json").read_text())
    task_id = spec["task_id"]
    source = spec["source"]
    if str(source["group"]) != "admet_group":
        raise ValueError(f"{task_id}: unsupported source.group={source['group']!r}")

    seeds = [int(s) for s in spec["split"]["seeds"]]
    if len(seeds) < 5 or len(set(seeds)) != len(seeds):
        raise ValueError(f"{task_id}: expected at least five unique seeds")

    benchmark_name = str(source["benchmark"])
    benchmark = group.get(benchmark_name)
    official_test = benchmark["test"].copy().reset_index(drop=True)
    test_df = _normalize_frame(spec, official_test, "test")

    counts = spec["counts"]
    _require_count(task_id, len(test_df), int(counts["test"]), "test")

    task_dir = output_root / task_id
    public_dir = task_dir / "public"
    splits_dir = public_dir / "splits"
    official_test_dir = task_dir / "private" / "official_data" / str(source["group"]) / task_id
    public_dir.mkdir(parents=True, exist_ok=True)
    splits_dir.mkdir(parents=True, exist_ok=True)
    official_test_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(spec_dir / "README.md", public_dir / "README.md")
    shutil.copy2(spec_dir / "task.json", public_dir / "task.json")
    official_test.to_csv(official_test_dir / "test.csv", index=False)

    schema = spec["schema"]
    test_cols = [schema["sample_id_column"], schema["id_column"], schema["drug_column"]]
    test_df[test_cols].to_parquet(public_dir / "test.parquet", index=False)

    split_type = str(spec["split"].get("split_type", "default"))
    split_counts = counts["splits"]
    for seed in seeds:
        train_raw, valid_raw = group.get_train_valid_split(
            seed=seed,
            benchmark=benchmark_name,
            split_type=split_type,
        )
        train_df = _normalize_frame(spec, train_raw, f"seed_{seed}:train")
        valid_df = _normalize_frame(spec, valid_raw, f"seed_{seed}:valid")
        expected = split_counts[str(seed)]
        _require_count(task_id, len(train_df), int(expected["train"]), f"seed_{seed}/train")
        _require_count(task_id, len(valid_df), int(expected["valid"]), f"seed_{seed}/valid")

        seed_dir = splits_dir / f"seed_{seed}"
        seed_dir.mkdir(parents=True, exist_ok=True)
        train_df.to_parquet(seed_dir / "train.parquet", index=False)
        valid_df.to_parquet(seed_dir / "valid.parquet", index=False)

    return task_dir


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Prepare TDC ADMET task directories for GROVE")
    parser.add_argument("--specs-dir", type=Path, default=DEFAULT_SPECS_DIR,
                        help="Directory containing bundled <task_id>/{README.md,task.json} specs")
    parser.add_argument("--output-dir", type=Path,
                        help="Target directory where <task_id>/{public,private} will be created")
    parser.add_argument("--cache-dir", type=Path, default=None,
                        help="PyTDC download cache directory (default: <output-dir>/.pytdc_cache)")
    parser.add_argument("--task", action="append", default=[],
                        help="Task ID to prepare (repeatable)")
    parser.add_argument("--all", action="store_true",
                        help="Prepare all bundled TDC ADMET tasks")
    parser.add_argument("--list", action="store_true",
                        help="List available bundled task IDs and exit")
    args = parser.parse_args(argv)

    available = sorted(p.name for p in args.specs_dir.iterdir()
                       if p.is_dir() and (p / "task.json").is_file())
    if args.list:
        for tid in available:
            print(tid)
        return 0

    if not args.output_dir:
        parser.error("--output-dir is required unless --list is used")
    selected = available if args.all else args.task
    if not selected:
        parser.error("Specify --all or at least one --task <task_id>")
    unknown = sorted(set(selected) - set(available))
    if unknown:
        parser.error(f"Unknown task ID(s): {', '.join(unknown)}")

    from tdc.benchmark_group import admet_group

    cache_dir = args.cache_dir or (args.output_dir / ".pytdc_cache")
    cache_dir.mkdir(parents=True, exist_ok=True)
    group = admet_group(path=str(cache_dir))

    for tid in selected:
        dest = prepare_one(args.specs_dir / tid, args.output_dir, group)
        print(f"Prepared {tid} -> {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
