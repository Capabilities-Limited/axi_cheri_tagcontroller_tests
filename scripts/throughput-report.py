#!/usr/bin/env python3
"""Render the throughput sweeps of one or more runs as Markdown, to compare controller revisions.

  throughput-report.py <run>...

Each <run> is a run directory (`build/<...>/runs/<run name>/`), its `throughput/` directory, or one
sweep JSON file. Each test gets a table: one row per level of outstanding requests, and for each
run the cpu port throughput (beats per cycle) and mean latency (cycles). With more than one run,
each later run also shows its throughput as a multiple of the first's. Name the runs with
`label=path` to set the column headings.

The sweeps are written by test/tests/test_throughput.py (see `record_sweep` in test/tb/traffic.py).
"""

import argparse
import json
import sys
from pathlib import Path


def load(arg):
  """-> (label, {test: sweep})"""
  # A label never holds "/" or "=", but a build directory name can hold "=".
  label, sep, path = arg.partition("=")
  if not sep or "/" in label or Path(arg).exists():
    label, path = "", arg
  path = Path(path)
  if path.is_dir() and (path / "throughput").is_dir():
    path = path / "throughput"
  files = sorted(path.glob("*.json")) if path.is_dir() else [path]
  if not files:
    sys.exit(f"no sweeps in {path}")
  sweeps = {}
  for f in files:
    doc = json.loads(f.read_text())
    sweeps[doc["test"]] = doc
  return label or str(path), sweeps


def params_line(doc):
  return ", ".join(f"{k}={v}" for k, v in doc["params"].items())


def table(test, runs):
  docs = [(label, sweeps[test]) for label, sweeps in runs if test in sweeps]
  lines = [f"### {test}", ""]
  for label, doc in docs:
    lines.append(f"- {label}: {params_line(doc)}")
  lines.append("")
  head = ["window"]
  for n, (label, _) in enumerate(docs):
    head += [f"{label} beats/cyc", f"{label} latency"]
    if n:
      head.append(f"{label} speedup")
  lines.append("| " + " | ".join(head) + " |")
  lines.append("|" + "---:|" * len(head))
  windows = sorted({p["window"] for _, doc in docs for p in doc["points"]})
  for window in windows:
    row = [str(window)]
    base = None
    for n, (_, doc) in enumerate(docs):
      point = next((p for p in doc["points"] if p["window"] == window), None)
      if point is None:
        row += ["", ""] + ([""] if n else [])
        continue
      row += [f"{point['beats_per_cycle']:.3f}", f"{point['latency']['mean']:.1f}"]
      if n == 0:
        base = point["beats_per_cycle"]
      else:
        row.append(f"{point['beats_per_cycle'] / base:.2f}x" if base else "")
    lines.append("| " + " | ".join(row) + " |")
  lines.append("")
  return "\n".join(lines)


def main():
  ap = argparse.ArgumentParser(
    description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
  )
  ap.add_argument("runs", nargs="+", metavar="[label=]path")
  args = ap.parse_args()
  runs = [load(arg) for arg in args.runs]
  tests = []
  for _, sweeps in runs:
    tests += [t for t in sweeps if t not in tests]
  print("\n".join(table(test, runs) for test in tests))


if __name__ == "__main__":
  main()
