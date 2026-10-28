#!/usr/bin/env python3
"""Compare the handshake dumps of two testbench stacks, test by test.

HSDUMP_DIR=/tmp/dump HSDUMP_STACK=before scripts/run.py ...   (writes /tmp/dump/before/*.json)
HSDUMP_DIR=/tmp/dump HSDUMP_STACK=after scripts/run.py ...
scripts/diff_handshakes.py /tmp/dump before after
"""

import json
import sys
from pathlib import Path


def main():
  if len(sys.argv) != 4:
    sys.exit("usage: diff_handshakes.py <dump dir> <stack A> <stack B>")
  root, a, b = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
  fa = {p.name: p for p in (root / a).glob("*.json")}
  fb = {p.name: p for p in (root / b).glob("*.json")}
  bad = 0
  for name in sorted(set(fa) | set(fb)):
    if name not in fa or name not in fb:
      print(f"only in {a if name in fa else b}: {name}")
      bad += 1
      continue
    ea, eb = json.loads(fa[name].read_text()), json.loads(fb[name].read_text())
    if ea != eb:
      bad += 1
      i = next((i for i, (x, y) in enumerate(zip(ea, eb)) if x != y), min(len(ea), len(eb)))
      print(f"DIFF {name} at event {i} of {len(ea)} / {len(eb)}")
      print("  ", a, ea[i] if i < len(ea) else None)
      print("  ", b, eb[i] if i < len(eb) else None)
  print(f"{len(fa)} / {len(fb)} tests compared, {bad} differ")
  sys.exit(1 if bad else 0)


if __name__ == "__main__":
  main()
