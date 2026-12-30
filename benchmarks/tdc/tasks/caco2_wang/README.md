# Caco2_Wang

## Task summary

Build one regression pipeline that predicts the Caco-2 effective permeability
endpoint `Y` from a molecule represented as a SMILES string. Use the same fixed
pipeline specification for all five official train/validation splits, fit that
pipeline independently on each split, and produce one prediction file per seed
for the shared hidden test set.

The primary score is mean absolute error (MAE), so lower is better. The final
official result reports the mean and standard deviation across the five seeds.

## Scientific background

Caco-2 cells originate from a human colon adenocarcinoma cell line and can form
polarized monolayers that resemble the intestinal epithelial barrier. Caco-2
permeability assays are therefore widely used as an in-vitro proxy for how
readily a compound may cross the human intestinal wall, an important component
of absorption in ADME studies.

This task uses the `Caco2_Wang` endpoint distributed by Therapeutics Data
Commons (TDC). The dataset provides the upstream logarithmic effective
permeability value directly in `Y`. The official upstream unit is `cm/s`; values
provided here are represented on the `log10` scale. For example, seed 1
training targets range from approximately `-7.76` to `-3.51`. Predict `Y` on
this stored scale: do not exponentiate it or convert units before submission.

## Data

The data comes from PyTDC `1.1.15`, benchmark group `admet_group`, benchmark
`Caco2_Wang`.

| Split | Rows | Labels | Notes |
|---|---:|---|---|
| `seed_{1..5}/train` | 637 per seed | Yes | Training compounds vary by seed |
| `seed_{1..5}/valid` | 91 per seed | Yes | Use only for development/model selection |
| `test` | 182 | No | Same hidden-test molecules for all seeds |

The five seed directories define five independent fits of one common modeling
pipeline. A seed is not an additional labeled dataset that may be pooled with
the others. First choose one global pipeline specification. Its featurizer,
preprocessing steps, model family, hyperparameters, ensemble members, and
ensemble weights must then remain identical for all five seeds. A pipeline may
be selected by comparing the aggregate validation performance of candidate
specifications across the five splits, but selecting a different specification
for each seed is prohibited.

For each `seed_i`, independently fit the fixed pipeline using only
`seed_i/train.parquet`. Use only `seed_i/valid.parquet` to measure that fit. Once
the global pipeline specification is locked, it may be refit on that seed's
`train.parquet` plus `valid.parquet` before predicting the shared
`test.parquet`. Labeled rows from another seed must never enter the current
seed's fit, preprocessing fit, feature selection, or any other target-driven
operation.

The same feature-generation code may be reused, but each seed must materialize
its own features from only its train, validation, and the shared unlabeled test
tables. Do not construct or reuse a feature table, feature cache, vocabulary,
normalization statistic, dimensionality reduction, or other fitted
representation from molecules combined across seeds. Stateless per-molecule
descriptors and fingerprints are allowed, but they must be computed within each
seed run rather than through a cross-seed feature cache.

Consequently, the five runs share one pipeline specification but differ in
their randomized data split and fitted parameters. Their five test-set MAEs are
aggregated by the official evaluator into the reported mean and standard
deviation.

Training and validation tables contain:

| Column | Type | Meaning |
|---|---|---|
| `Sample_ID` | string | Benchmark-generated unique row key |
| `Drug_ID` | string | Upstream molecule identifier or name; not guaranteed unique |
| `Drug` | string | Molecule encoded as a SMILES string |
| `Y` | float | Logarithmic effective Caco-2 permeability target |

`test.parquet` has the same schema without `Y`.

Always use `Sample_ID` to align rows and construct submissions. Do not use
`Drug_ID` as a key: the upstream field contains duplicate identifiers. All
SMILES in the dataset are valid RDKit-readable molecular representations.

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

Each seed is evaluated with mean absolute error:

```text
MAE = (1 / n) * sum(abs(y_true_i - y_pred_i))
```

Lower is better. The private evaluator aligns predictions by `Sample_ID`,
constructs five PyTDC prediction dictionaries, and directly calls:

```python
group.evaluate_many(predictions_list)
```

PyTDC evaluates each seed, rounds according to its official implementation,
and reports `[mean_MAE, std_MAE]`. The mean is the primary leaderboard value.
The hidden test labels and score are not available during model development.
Validation results may guide selection of one global pipeline specification;
they must not be used to choose a different final pipeline for each seed.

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
- align every `Sample_ID` exactly once to the requested split (`splits/seed_i/valid.parquet` in `validation` mode, or `test.parquet` with `182` rows in `test` mode);
- contain no missing, duplicate, or extra IDs;
- contain only finite numeric values in `Y`;
- be a regular file, not a symlink.

Row order does not matter because evaluation aligns by `Sample_ID`. Submit work via `grove-submit`:

- **Screening**: run `solution.py --task-data /data --output-dir /workspace/output/validation_predictions --mode validation --seeds 1,2,3,4,5`, then run `grove-submit -m "summary" --output-dir /workspace/output`.
- **Collaboration**: commit/submit source via `grove-submit -m "summary"`. The host freezes the source and executes `solution.py --mode validation` independently in a clean container.

## Rules

- Do not attempt to access private labels, evaluator code, or hidden scores.
- Do not retrieve an external copy of `Caco2_Wang` or molecule-specific target
  values. This includes recovering test labels from public databases or prior
  benchmark artifacts.
- General-purpose scientific software and pretrained molecular representations
  are allowed, provided they do not contain or retrieve this task's target
  labels.
- Select one global pipeline specification and apply it unchanged to all five
  seeds. Per-seed model-family, feature, hyperparameter, or ensemble selection
  is prohibited.
- Keep every seed fit isolated. Do not pool labeled data or build shared
  cross-seed feature/preprocessing artifacts. The final hidden test is evaluated
  once after the run ends.
- Write code and intermediate artifacts under `/workspace`; write only the five
- Write code, models, and intermediate artifacts under `/workspace`, and submit via `grove-submit`.

## Final selection and hidden test

During research, candidates are compared strictly by mean five-seed validation performance computed on the host. Hidden test labels and test scores are never exposed during exploration, screening, or collaboration.

At finalization, GROVE selects the best independently executed collaboration submission by mean validation score, executes its locked `solution.py` in `--mode test` (which may refit each seed on `train + valid` using the locked global pipeline specification), and evaluates the resulting five seed predictions once with official PyTDC `admet_group.evaluate_many`.
