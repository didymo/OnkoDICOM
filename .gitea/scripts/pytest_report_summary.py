"""Print a short summary of a pytest-json-report file, for a CI log that must stay small.

The full result is the JSON file itself, uploaded as the job's artifact; this prints only
the counts and, for each failure or error, its node id and the last lines of its report.

Usage: python pytest_report_summary.py REPORT_JSON

Exit status:
  0  the report was read (whether tests passed or failed: the pytest step decides that)
  1  there is no readable report, so pytest did not finish: a hang cut by --timeout
     dumps every thread's stack and exits without writing one. The dump is in the
     pytest step's log above.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

TAIL_LINES = 15
# At most this many failures are printed, so the summary stays under ~200 lines on a
# runner whose job log stops at about 2000 (connor-227743e6). The rest are in the report.
MAX_SHOWN = 10


def _tail(text: str, lines: int = TAIL_LINES) -> str:
    kept = text.strip().splitlines()[-lines:]
    return "\n".join("    " + line for line in kept)


def _longrepr(test: dict) -> str:
    for phase in ("call", "setup", "teardown"):
        repr_ = (test.get(phase) or {}).get("longrepr")
        if repr_:
            return str(repr_)
    return "(no report text)"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 1
    path = Path(argv[1])
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"NO PYTEST REPORT at {path}: {exc}")
        print("pytest did not finish. A hang cut by --timeout prints every thread's stack in the step above.")
        return 1

    summary = report.get("summary", {})
    # A collection error stops pytest before any test runs: the summary then holds only
    # total 0 and collected, so the outcome keys are absent rather than zero.
    counts = ", ".join(
        f"{key} {summary[key]}" for key in ("passed", "failed", "error", "skipped", "xfailed", "xpassed") if key in summary
    )
    counts = counts or "NO TESTS RAN"
    print(
        f"pytest: {counts} (total {summary.get('total', '?')}, collected {summary.get('collected', '?')}, "
        f"exit {report.get('exitcode', '?')}, "
        f"{report.get('duration', 0):.0f} s)"
    )

    broken_collectors = [c for c in report.get("collectors", []) if c.get("outcome") not in (None, "passed")]
    failing = [t for t in report.get("tests", []) if t.get("outcome") in ("failed", "error")]
    problems = [("COLLECTION ERROR", c.get("nodeid") or "<root>", str(c.get("longrepr", ""))) for c in broken_collectors]
    problems += [(t["outcome"].upper(), t.get("nodeid"), _longrepr(t)) for t in failing]
    for kind, nodeid, text in problems[:MAX_SHOWN]:
        print(f"\n{kind} {nodeid}\n{_tail(text)}")
    if len(problems) > MAX_SHOWN:
        print(
            f"\n... and {len(problems) - MAX_SHOWN} more: see the pytest-report artifact (pytest-report.json, pytest-output.txt)."
        )

    if not failing and not broken_collectors:
        print("no failures or errors")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
