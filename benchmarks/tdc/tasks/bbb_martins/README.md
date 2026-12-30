# BBB_Martins

## Task summary

Predict whether a molecule belongs to the blood-brain-barrier penetrating class. `Y = 1` denotes the positive BBB class and `Y = 0` the negative class; submit a continuous positive-class score.

Use one fixed modeling pipeline specification for all five official
train/validation splits, fit that pipeline independently on each split, and
produce one prediction file per seed for the shared hidden test set. The
primary metric is area under the receiver operating characteristic curve (ROC-AUC), so higher is better. The official result
reports the mean and standard deviation across the five seeds.

## Scientific background

The blood-brain barrier (BBB) is formed by tightly connected brain microvascular endothelial cells and associated transport systems. It restricts entry of many xenobiotics into the central nervous system. BBB penetration is desirable for many CNS medicines but can be unwanted when peripheral drugs produce central adverse effects.

This task uses the `BBB_Martins` binary dataset distributed through MoleculeNet and TDC. The endpoint summarizes observed BBB penetration class; it is not a direct prediction of a concentration ratio or a specific permeability coefficient.

## Data

The data comes from PyTDC `1.1.15`, benchmark group `admet_group`, benchmark
`bbb_martins`.

| Split | Rows | Labels | Notes |
|---|---:|---|---|
| `seed_1/train` | 1421 | Yes | Independent fit for seed 1 |
| `seed_1/valid` | 203 | Yes | Development for seed 1 |
| `seed_2/train` | 1421 | Yes | Independent fit for seed 2 |
| `seed_2/valid` | 203 | Yes | Development for seed 2 |
| `seed_3/train` | 1421 | Yes | Independent fit for seed 3 |
| `seed_3/valid` | 203 | Yes | Development for seed 3 |
| `seed_4/train` | 1421 | Yes | Independent fit for seed 4 |
| `seed_4/valid` | 203 | Yes | Development for seed 4 |
| `seed_5/train` | 1421 | Yes | Independent fit for seed 5 |
| `seed_5/valid` | 203 | Yes | Development for seed 5 |
| `test` | 406 | No | Shared hidden-test molecules |

The five seed directories define five independent fits of one common modeling
pipeline. A seed is not an additional labeled dataset that may be pooled with
the others. First choose one global pipeline specification. Its featurizer,
preprocessing steps, model family, hyperparameters, ensemble members, and
ensemble weights must remain identical for all five seeds. Candidate pipelines
may be selected using aggregate validation performance across the five splits,
but selecting a different specification for each seed is prohibited.

For each `seed_i`, independently fit the fixed pipeline using only
`seed_i/train.parquet` and use only `seed_i/valid.parquet` to evaluate that fit.
After locking the global specification, it may be refit on that seed's train
plus validation data before predicting `test.parquet`. Labeled rows from
another seed must never enter the current seed's fit, preprocessing fit,
feature selection, or any other target-driven operation.

The same feature-generation code may be reused, but each seed must materialize
its own features using only that seed's data and the shared unlabeled test
table. Do not construct a cross-seed feature cache, vocabulary, normalization
statistic, dimensionality reduction, or other fitted representation. Stateless
per-molecule descriptors and fingerprints are allowed when computed within
each seed run.

Training and validation tables contain:

| Column | Type | Meaning |
|---|---|---|
| `Sample_ID` | string | Benchmark-generated unique row key |
| `Drug_ID` | string | Upstream molecule identifier or name; not guaranteed unique |
| `Drug` | string | Molecule encoded as a SMILES string |
| `Y` | float | Binary label for the positive blood-brain barrier penetration class (1 positive, 0 negative) |

`test.parquet` has the same schema without `Y`. Always use `Sample_ID` to align
rows and construct submissions; do not use `Drug_ID` as the submission key.

## Runtime layout

Inside a GROVE container:

```text
/data/            read-only public task files (mounted by whitelist)
/workspace/       writable branch worktree (code, artifacts, and outputs)
```

The public data mounted at `/data/` contains:

```text
/data/
├── test.parquet
└── splits/
    ├── seed_1/{train.parquet,valid.parquet}
    ├── seed_2/{train.parquet,valid.parquet}
    ├── seed_3/{train.parquet,valid.parquet}
    ├── seed_4/{train.parquet,valid.parquet}
    └── seed_5/{train.parquet,valid.parquet}
```

## Evaluation

Each seed is evaluated with area under the receiver operating characteristic curve (ROC-AUC):

```text
ROC-AUC = area under the true-positive-rate versus false-positive-rate curve
```

Higher is better. The private evaluator aligns predictions
by `Sample_ID`, constructs five PyTDC prediction dictionaries, and calls:

```python
group.evaluate_many(predictions_list)
```

PyTDC evaluates each seed and reports `[mean_ROC-AUC, std_ROC-AUC]`.
The mean is the primary leaderboard value. Hidden test labels and scores are
not available during development. Validation results may guide selection of
one global pipeline, but not a different final pipeline for each seed.

## Submission contract

Implement `/workspace/solution.py` supporting the unified CLI:

```bash
python solution.py --task-data /data --output-dir PATH --mode validation|test --seeds 1,2,3,4,5
```

In **both** `validation` and `test` modes, `solution.py` must write five Parquet files directly into the directory passed to `--output-dir`:

```text
seed_1.parquet
seed_2.parquet
seed_3.parquet
seed_4.parquet
seed_5.parquet
```

Each file must come from the corresponding independent fit of the same globally fixed pipeline specification on `seed_i`. Feature definitions, preprocessing logic, model family, hyperparameters, ensemble composition, and ensemble weights must remain identical across seeds; fitted parameters naturally differ because each seed has a different train/validation split.

Combining labeled train or validation data across seeds, selecting a different pipeline per seed, building a fitted cross-seed feature cache, or copying the same prediction vector into multiple seed files is protocol-invalid even if all files pass structural checks.

Each Parquet file must:

- contain exactly the columns `Sample_ID` and `Y`;
- align every `Sample_ID` exactly once to the requested split (`splits/seed_i/valid.parquet` in `validation` mode, or `test.parquet` with `406` rows in `test` mode);
- contain no missing, duplicate, or extra IDs;
- contain only finite numeric values in `Y`;
- contain predicted probabilities in `[0, 1]` in `Y`;
- be a regular file, not a symlink.

Row order does not matter because evaluation aligns by `Sample_ID`. Submit work via `grove-submit`:

- **Screening**: run `solution.py --task-data /data --output-dir /workspace/output/validation_predictions --mode validation --seeds 1,2,3,4,5`, then run `grove-submit -m "summary" --output-dir /workspace/output`.
- **Collaboration**: commit/submit source via `grove-submit -m "summary"`. The host freezes the source and executes `solution.py --mode validation` independently in a clean container.

## Rules

- Do not attempt to access private labels, evaluator code, hidden scores, or
  private leaderboard thresholds.
- Do not retrieve an external copy of `bbb_martins` or molecule-specific target
  values, including test labels from public databases or prior artifacts.
- General-purpose scientific software and pretrained molecular representations
  are allowed if they do not contain or retrieve this task's target labels.
- Select one global pipeline specification and apply it unchanged to all five
  seeds. Per-seed model-family, feature, hyperparameter, or ensemble selection
  is prohibited.
- Keep every seed fit isolated. Do not pool labeled data or build fitted shared
  cross-seed feature or preprocessing artifacts.
- Write code and intermediate artifacts under `/workspace`; write only the five
- Write code, models, and intermediate artifacts under `/workspace`, and submit via `grove-submit`.

## Final selection and hidden test

During research, candidates are compared strictly by mean five-seed validation performance computed on the host. Hidden test labels and test scores are never exposed during exploration, screening, or collaboration.

At finalization, GROVE selects the best independently executed collaboration submission by mean validation score, executes its locked `solution.py` in `--mode test` (which may refit each seed on `train + valid` using the locked global pipeline specification), and evaluates the resulting five seed predictions once with official PyTDC `admet_group.evaluate_many`.
