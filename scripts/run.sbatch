#!/bin/bash
# Example Slurm batch script for a single-GPU GROVE run.
# Override partition, QoS, GPU type, CPU count, memory, and wall time for your cluster.
#SBATCH --job-name=grove
#SBATCH --partition=<partition>
#SBATCH --qos=<qos>
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=48
#SBATCH --gres=gpu:1
#SBATCH --mem=96G
#SBATCH --time=06:00:00

set -euo pipefail

# Slurm copies batch scripts to a spool directory; pass --chdir=/path/to/GROVE explicitly.
GROVE_PROJECT_ROOT="${GROVE_PROJECT_ROOT:-$PWD}"
GROVE_PYTHON="${GROVE_PYTHON:-$GROVE_PROJECT_ROOT/.venv/bin/python}"
export PYTHONPATH="$GROVE_PROJECT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"

# Export your configured API key variable (e.g., LLM_API_KEY) in the submission environment
# rather than hardcoding credentials in scripts or config files.
exec "$GROVE_PYTHON" -m grove.run "$@"
