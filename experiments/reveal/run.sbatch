#!/bin/bash
# the fits of a reveal study: one element per array task, or with `--stride <array size>` every
# stride-th element from the task's index. Arguments after the study's directory go to `run.py run`.
# submit from the repository root, the cache warm and `uv sync` run once, with the partition, the
# QOS and the log directory on the command line. brms runs its four chains on four CPUs:
#   mkdir -p <dir>/logs
#   sbatch --array=0-99 --cpus-per-task=4 --mem=8G --output=<dir>/logs/%A_%a.log \
#     experiments/reveal/run.sbatch <dir> --stride 100
# lme4 on one:
#   sbatch --array=0-99 --cpus-per-task=1 --mem=8G --output=<dir>/logs/%A_%a.log \
#     experiments/reveal/run.sbatch <dir> --stride 100
# the elements `collect` lists as unfinished go back without a stride, one per array task
#SBATCH --job-name=reveal
#SBATCH --time=1-00:00:00

# no sync per task, which concurrent tasks would race on in the shared .venv
export UV_NO_SYNC=1
# CmdStan's draws, beside the study rather than on the node's /tmp or in the home quota
export TMPDIR="$1/tmp"
mkdir -p "$TMPDIR"
# lme4 on its one CPU
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
uv run python -u experiments/reveal/run.py run "$1" "$SLURM_ARRAY_TASK_ID" "${@:2}"
