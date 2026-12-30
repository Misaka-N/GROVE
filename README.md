# GROVE

**GROVE** is an autonomous scientific research framework that discovers, implements, screens, and collaboratively refines machine learning solutions under bounded compute and research budgets.

## Overview

GROVE structures autonomous research into three unified stages backed by isolated containers, Git worktrees, a local HTTP submission gateway, and a SQLite control store:

1. **Exploration Space Construction**
   - **Task Audit**: Inspects public data, task constraints, metrics, and runtime environment to synthesize a diagnostic report and decouple the problem into orthogonal exploration dimensions (automatically inferred or explicitly configured).
   - **Factorized Exclusive Rollouts**: Runs independent sequential rollouts per dimension, progressively excluding previously proposed mechanisms to surface diverse tail methods.
   - **Clustered Recombination**: Filters incompatible pairings, partitions the recombined pool into semantic clusters, selects representative initial methods per group, and preserves unselected proposals in a reserve pool.
2. **Progressive Screening (Intra- and Inter-Group)**
   - Executes each candidate method in its own Git worktree within bounded steps.
   - Performs **intra-group screening** to identify strong direction-specific representatives, granting bounded recovery opportunities for fixable implementation failures rather than prematurely discarding promising ideas.
   - Supports **dynamic replenishment** during active rounds from (or beyond) the reserve pool when principal branches require additional rounds and budget permits.
   - Consolidates surviving representatives into **inter-group screening** to select diverse finalists for deep refinement.
3. **Multi-Agent Collaboration**
   - Restores each finalist worktree to its exact winning commit and launches fresh collaborative agent sessions with read-only access to shared scoreboards, peer notes, and peer code.
   - Every collaboration submission freezes source code and runs asynchronous independent host-side re-execution and evaluation before updating shared standings.

## Project Structure

```text
GROVE/
├── benchmarks/
│   └── tdc/tasks/           # Curated README.md and task.json specs for all 22 TDC ADMET tasks
├── configs/
│   ├── naturebench.yaml     # Template config for NatureBench tasks
│   └── tdc.yaml             # Template config for TDC ADMET tasks
├── scripts/
│   ├── prepare_tdc.py       # Materializes TDC public splits and private official_data via PyTDC
│   └── run.sbatch           # Example Slurm launcher
├── src/grove/
│   ├── run.py               # Main CLI entry point (run / resume / check-config)
│   ├── config.py            # Config schema, defaults, and budget/resource validation
│   ├── db.py                # SQLite control store (branches, steps, attempts, accounting)
│   ├── clock.py             # Research clock with verified pause/resume support
│   ├── sandbox.py           # Unified Apptainer container & agent runner
│   ├── eval_server.py       # Local HTTP submission gateway with idempotency & FIFO queues
│   ├── workspace.py         # Git worktree manager and read-only shared views
│   ├── processes.py         # Process-group tracking and cleanup
│   ├── recovery.py          # Crash/interrupt recovery checks
│   ├── benchmarks/          # Benchmark adapters and isolated host-side scoring workers
│   ├── cli/                 # Container-side `grove-submit` CLI
│   ├── prompts/             # Stage prompt templates (audit, rollout, recombine, execute, select, replenish, collaborate)
│   └── stages/              # Exploration, screening, and collaboration orchestrators
└── pyproject.toml
```

## Requirements

- **Python** `>= 3.10` (`PyYAML>=6`; optional `[tdc]` extras: `pandas`, `pyarrow`, `scikit-learn`, `scipy`, `PyTDC` for TDC data preparation and host-side scoring).
- **Apptainer** (or Singularity-compatible runtime) with a base container image (`.sif`) and task-specific Python virtual environments.
- **Node.js** and `@mariozechner/pi-coding-agent` installed in host paths mounted read-only into agent containers.
- An **OpenAI-compatible LLM API endpoint** and API key provided via environment variable.

## Installation

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
# Optional: include TDC data preparation and host-side evaluation dependencies
pip install -e ".[tdc]"
```

## Benchmark Data Preparation

### TDC ADMET (22 Tasks)

Curated task descriptions and metadata (`README.md`, `task.json`) for all 22 TDC ADMET tasks are bundled under `benchmarks/tdc/tasks/`. Use `scripts/prepare_tdc.py` to download official datasets via `PyTDC` and materialize the public 5-seed splits alongside the host-only `private/official_data/` directory:

```bash
# List all 22 bundled TDC ADMET task IDs
python scripts/prepare_tdc.py --list

# Prepare a single task or all 22 tasks
python scripts/prepare_tdc.py --output-dir /path/to/tdc/tasks --task caco2_wang
python scripts/prepare_tdc.py --output-dir /path/to/tdc/tasks --all
```

Each prepared task directory contains `public/{README.md, task.json, test.parquet, splits/seed_{1..5}/{train,valid}.parquet}` (no test labels) and `private/official_data/` (used strictly by the host-side evaluator in `src/grove/benchmarks/tdc_worker.py`).

### NatureBench

Obtain the official NatureBench source, task packages (`problem/` and `evaluation/`), and per-task Python environments from the upstream NatureBench release, then point `env.benchmark_opts` in `configs/naturebench.yaml` to those paths.

## Configuration

Edit either [configs/naturebench.yaml](configs/naturebench.yaml) or [configs/tdc.yaml](configs/tdc.yaml) and fill in:

1. **`model`**: Set `base_url`, `name`, `api_key_env`, `api_style`, and `thinking_format`. Export the corresponding API key in your environment before launching (never store secrets in YAML files):
   ```bash
   export LLM_API_KEY="your-api-key"
   ```
2. **`env`**: Set paths to `apptainer`, container `image`, `node_root`, `pi_modules`, and benchmark-specific `benchmark_opts` (`public_dir`, `task_venv`, `scoring_python`, etc.).
3. **`resources`, `strategy`, and `budget`**: Configure worker concurrency, CPU allocation per worker, group/selection quotas, replenishment caps, and stage time budgets.

Validate a configuration and inspect all resolved defaults without launching containers or API calls:

```bash
grove --config configs/naturebench.yaml --check-config
```

## Usage

### Run a New Experiment

```bash
grove --config configs/naturebench.yaml --run-dir /path/to/runs/my-task
```

### Resume an Interrupted Run

Resumption verifies frozen code checksums, active processes, session state, and original deadlines (no silent budget extension):

```bash
grove --resume /path/to/runs/my-task
```

If an official evaluation pause was left unclosed by a hard controller crash, inspect the run directory first and pass `--close-stale-pause` to close the stale pause conservatively before resuming.

### Slurm Execution

Customize [scripts/run.sbatch](scripts/run.sbatch) for your cluster partition and GPU allocation, then submit with `--chdir` pointing to the repository root:

```bash
sbatch --chdir=/path/to/GROVE scripts/run.sbatch \
  --config configs/naturebench.yaml \
  --run-dir /path/to/runs/my-task
```

## Submission & Evaluation Protocol

Inside research containers, agents submit work exclusively through the mounted `grove-submit` CLI:

```bash
# Screening: submit pre-computed outputs alongside source snapshot
grove-submit -m "initial implementation" --output-dir /workspace/output

# Collaboration: freeze source snapshot for independent host-side execution and scoring
grove-submit -m "refined model"
```

- **NatureBench**: Research execution counts toward the research clock, while official scoring pauses the research clock after verifying active compute processes are stopped. The highest-scoring valid submission undergoes final validity review against its frozen source and scoped execution trace.
- **TDC ADMET**: Research agents compare 5-seed validation scores only; test labels remain private on the host. Final hidden-test evaluation selects the best independently executed collaboration submission by mean validation score and refits the locked source per seed in `--mode test`.

## Outputs

Each `--run-dir` stores self-contained, reproducible artifacts:

- `run.db`: SQLite database tracking branches, steps, attempts, screening decisions, sessions, clock pauses, and token accounting.
- `evidence/`: Immutable source snapshots, outputs, evaluation receipts, and execution logs per submission.
- `shared/` and `views/`: Host-refreshed read-only audit reports, leaderboards, and peer workspaces.
- `final_result.json`: Final selected submission, evaluation metrics, validity verdict (if applicable), runtime statistics, and per-stage token accounting.
