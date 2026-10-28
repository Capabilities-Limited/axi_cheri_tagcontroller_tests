"""Record every change of valid, ready and payload on the ten AXI channels, with its cycle.

The recorder reads the pins directly in `on_sample()`, so it records the same thing whatever the
revision of the channel classes. Set HSDUMP_DIR to turn it on, and HSDUMP_STACK to name the
revision (default "tb"). Each test writes `<HSDUMP_DIR>/<stack>/<test key>.json` when it ends.
After a refactor, run the suite once per revision and compare the two with
`scripts/diff_handshakes.py`.
"""

import hashlib
import json
import os
import re
from pathlib import Path

from tb.loop import Component

ADDR = ["id", "addr", "len", "size", "burst", "user"]
CHANNELS = {
  "aw": ADDR,
  "ar": ADDR,
  "w": ["data", "strb", "last", "user"],
  "b": ["id", "resp", "user"],
  "r": ["id", "data", "resp", "last", "user"],
}
PORTS = ("cpu", "cfg", "mem")


def enabled():
  return bool(os.environ.get("HSDUMP_DIR"))


class HandshakeDump(Component):
  def __init__(self, bench, stack):
    super().__init__(bench)
    self.stack = stack
    d = bench.dut
    self.chans = {}
    for port in PORTS:
      for ch, fields in CHANNELS.items():
        p = f"{port}_{ch}"
        self.chans[p] = (
          getattr(d, f"{p}_valid"),
          getattr(d, f"{p}_ready"),
          [getattr(d, f"{p}_{f}") for f in fields],
        )
    self.events = []
    self.prev = {}

  def on_reset(self):
    self.events = []
    self.prev = {}

  def on_sample(self):
    if not self.bench.live:
      return
    for name, (valid, ready, sigs) in self.chans.items():
      v, r = int(valid.value), int(ready.value)
      state = (v, r, [int(s.value) for s in sigs] if v else None)
      if state != self.prev.get(name):
        self.prev[name] = state
        self.events.append([self.bench.cycle, name, *state])

  def write(self, key):
    key = re.sub(r"[^A-Za-z0-9_.=,-]", "_", key)
    if len(key) > 120:
      key = key[:100] + "-" + hashlib.sha1(key.encode()).hexdigest()[:10]
    out = Path(os.environ["HSDUMP_DIR"]) / self.stack
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{key}.json").write_text(json.dumps(self.events))


def test_key(body, params):
  return f"{body.__module__}.{body.__name__}{sorted(params.items())}"
