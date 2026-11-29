#!/bin/bash
# Run a pytest command with its whole output in a file, printing only pytest's progress lines to the job log as
# they happen, then the file's last 200 lines.
#
# Usage: run_pytest_to_file.sh OUTPUT_FILE -- COMMAND [ARGS...]
#
# Why both: this runner's job log stops at about 2000 lines, so a failing run's tracebacks have to go to a file
# (uploaded as an artifact) rather than the log. But a job killed from outside (runs 15504, 16461, 16622) never
# reaches the tail or the upload, so the log must already show how far the suite got. Under -q the progress
# lines ("....  [ 42%]") are a few dozen lines in all.
#
# Exit: the command's own exit code; 2 for a usage error; 3 when the output file could not be written.
set -uo pipefail

if [ $# -lt 3 ] || [ "$2" != "--" ]; then
  echo "usage: $0 OUTPUT_FILE -- COMMAND [ARGS...]" >&2
  exit 2
fi
out=$1
shift 2

# pytest's progress line ends with its percentage, e.g. "....F...  [ 42%]".
progress='\[ *[0-9]+%\]$'

PYTHONUNBUFFERED=1 "$@" 2>&1 | tee "$out" | { grep --line-buffered -E "$progress"; true; }
statuses=("${PIPESTATUS[@]}")
rc=${statuses[0]}
if [ "${statuses[1]}" -ne 0 ]; then
  echo "run_pytest_to_file: could not write $out (tee exit ${statuses[1]}); the command exited $rc" >&2
  exit 3
fi

echo "----- last 200 lines of $out -----"
tail -n 200 "$out"
exit "$rc"
