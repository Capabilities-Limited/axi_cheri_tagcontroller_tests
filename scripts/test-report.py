#!/usr/bin/env python3
"""Render the cocotb JUnit XML as GitHub job-summary Markdown.

  test-report.py leg <results.xml> --leg "<label>" [--json <leg.json>]
      Markdown for one run, on stdout. With --json, also writes the per-test outcomes for
      `matrix`. A missing XML (the build never got that far) is reported as "no results".

  test-report.py matrix <dir-or-leg.json>...
      One table over several legs: a row per test, a column per leg. Directories are searched
      recursively for leg.json.

Outcomes: pass, fail, skip. An expected failure (`expect_failure_if` in test/tb/scenarios.py)
is logged and counts as a pass.
"""

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ICON = {"pass": "✅", "fail": "❌", "skip": "⏭️", None: "➖"}
LEGEND = "✅ pass · ❌ fail · ⏭️ skipped · ➖ no result"


def rel(path):
  """A file attribute's absolute path, relative to the repository."""
  return re.sub(r"^.*?/((?:test|cov|scripts)/)", r"\1", path or "")


def cell(text, limit=240):
  text = " ".join(str(text).split())
  text = text.replace("|", "\\|")
  return text if len(text) <= limit else text[: limit - 1] + "…"


def parse(xml_path):
  """-> list of dicts: name, status, file, line, message"""
  tests = []
  for case in ET.parse(xml_path).getroot().iter("testcase"):
    entry = {
      "name": f"{case.get('classname')}.{case.get('name')}",
      "file": rel(case.get("file")),
      "line": case.get("lineno") or case.get("line"),
      "message": "",
    }
    failure = case.find("failure")
    skipped = case.find("skipped")
    if failure is not None:
      entry["status"] = "fail"
      entry["message"] = failure.get("message", "")
    elif skipped is not None or case.get("result") == "skipped":
      entry["status"] = "skip"
      entry["message"] = skipped.get("message", "") if skipped is not None else ""
    else:
      entry["status"] = "pass"
    tests.append(entry)
  return tests


def first_message_line(message):
  """The message on one line, without a leading `file:line` line."""
  lines = [l for l in message.splitlines() if l.strip()]
  if lines and re.match(r"^\S+:\d+$", lines[0].strip()):
    lines = lines[1:]
  return " ".join(lines)


def counts(tests):
  return {s: sum(1 for t in tests if t["status"] == s) for s in ("pass", "fail", "skip")}


def leg_markdown(label, tests):
  out = [f"### {label}", ""]
  if tests is None:
    return "\n".join(
      out + ["❌ **No results** — the build or the simulation did not produce an XML report.", ""]
    )
  c = counts(tests)
  out.append(
    f"{ICON['pass']} {c['pass']} passed · {ICON['fail']} {c['fail']} failed · "
    f"{ICON['skip']} {c['skip']} skipped"
  )
  out.append("")
  failed = [t for t in tests if t["status"] == "fail"]
  if failed:
    out += ["**Failed**", "", "| Test | Location | First failure |", "|---|---|---|"]
    for t in failed:
      out.append(
        f"| `{t['name']}` | `{t['file']}:{t['line']}` | {cell(first_message_line(t['message']))} |"
      )
    out.append("")
  skipped = [t for t in tests if t["status"] == "skip"]
  if skipped:
    out += ["**Skipped**", "", "| Test | Message |", "|---|---|"]
    out += [f"| `{t['name']}` | {cell(first_message_line(t['message']))} |" for t in skipped]
    out.append("")
  return "\n".join(out)


def cmd_leg(args):
  xml = Path(args.xml)
  tests = parse(xml) if xml.is_file() else None
  if args.json:
    Path(args.json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json).write_text(
      json.dumps(
        {
          "leg": args.leg,
          "tests": None if tests is None else {t["name"]: t["status"] for t in tests},
        },
        indent=2,
      )
    )
  print(leg_markdown(args.leg, tests))


def cmd_matrix(args):
  files = []
  for arg in args.inputs:
    p = Path(arg)
    files += sorted(p.rglob("leg.json")) if p.is_dir() else ([p] if p.is_file() else [])
  legs = sorted((json.loads(f.read_text()) for f in files), key=lambda l: l["leg"])
  print("## Test matrix\n")
  if not legs:
    print("No leg results were uploaded.")
    return
  names = sorted({n for l in legs for n in (l["tests"] or {})})
  print("| Test | " + " | ".join(l["leg"] for l in legs) + " |")
  print("|---|" + "---|" * len(legs))
  totals = []
  for l in legs:
    c = counts([{"status": s} for s in (l["tests"] or {}).values()])
    totals.append(
      f"{ICON['pass']}{c['pass']} {ICON['fail']}{c['fail']} {ICON['skip']}{c['skip']}"
      if l["tests"] is not None
      else "❌ no results"
    )
  print("| **totals** | " + " | ".join(totals) + " |")
  for n in names:
    print(f"| `{n}` | " + " | ".join(ICON[(l["tests"] or {}).get(n)] for l in legs) + " |")
  print(f"\n{LEGEND}")


def main():
  ap = argparse.ArgumentParser(
    description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
  )
  sub = ap.add_subparsers(dest="mode", required=True)
  leg = sub.add_parser("leg")
  leg.add_argument("xml")
  leg.add_argument(
    "--leg", required=True, help="label for this run, e.g. 'allow_resume=1 dut=main'"
  )
  leg.add_argument("--json")
  leg.set_defaults(fn=cmd_leg)
  mat = sub.add_parser("matrix")
  mat.add_argument("inputs", nargs="+")
  mat.set_defaults(fn=cmd_matrix)
  args = ap.parse_args()
  args.fn(args)


if __name__ == "__main__":
  sys.exit(main())
