"""Overlapped cpu traffic: transactions, their builders, and the model that issues them.

`Traffic` is the cpu side's counterpart of the memory model, `tb.traffic` in tests. For the length
of a run its Fifos plug into the driver's cpu port: the port takes requests from `ar`, `aw` and
`w`, and hands responses to `r` and `b`. The Fifos report each handshake as it happens, so every
transaction records the cycle of each of its handshakes.

`await tb.traffic.run(txns, window=None)` issues `txns` in list order, with at most `window` of
them outstanding (no limit with None), and waits for all of them. A transaction is outstanding from
the cycle it is offered until its last R beat or its B. With no limit every request is queued at
once, so AW, W and AR go out back to back, each channel in list order. B and R are always ready.

Either every transaction has the ID the test gave its builder, or none does (`id=None`) and the run
assigns them: then no two outstanding transactions share an ID, so the controller may complete
them in any order. Responses match transactions by ID, oldest first within an ID, as in AXI.

Cycle numbers are `Bench.cycle` at the sample of the handshake. A request offered in a cycle and
accepted in it has `accepted == issued`. Latency is `done - issued`: queueing behind earlier
requests on the channel counts, as it would for a core.

`Stats` summarises a run and `record_sweep` logs a sweep and writes it to
`<run dir>/throughput/<test>.json`, for `scripts/throughput-report.py`.
"""

import json
import os
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import cocotb

from .axi import BURST_INCR, Ax, W, plugged
from .fifo import Fifo
from .loop import Component

READ, WRITE = "read", "write"
BEAT_BYTES = 8
CAP_BYTES = 16
DRAIN_CYCLES = 4  # cycles a run keeps listening after the last expected response


# ---- transactions ----


@dataclass
class Txn:
  """One read or write burst: its request, its W beats, and what a run records for it."""

  kind: str
  ax: Ax  # an `id` of None is assigned when the run issues it
  w: list = field(default_factory=list)  # a write's beats, `last` set on the final one
  issued: int = -1
  accepted: int = -1
  first: int = -1  # the cycle of the first R beat, or of the B
  done: int = -1  # the cycle of the last R beat, or of the B
  r: list = field(default_factory=list)
  b: object = None

  @property
  def id(self):
    return self.ax.id

  @property
  def addr(self):
    return self.ax.addr

  @property
  def beats(self):
    return self.ax.len + 1


def cap_write(id, addr, data, tag):
  """One capability-sized write, the same shape as `TagCtrlDriver.cpu_write`."""
  return Txn(WRITE, Ax(id, addr, 0, 4, BURST_INCR, tag), [W(data, 0xFF, 1, tag)])


def cap_read(id, addr):
  return Txn(READ, Ax(id, addr, 0, 4, BURST_INCR, 0))


def burst_write(id, addr, seed, tags):
  """A burst of 8-byte beats over `len(tags)` capabilities. Beat i has data seed + i, and both
  beats of a capability carry its tag."""
  beats = 2 * len(tags)
  return Txn(
    WRITE,
    Ax(id, addr, beats - 1, 3, BURST_INCR, 0),
    [W(seed + i, 0xFF, int(i + 1 == beats), tags[i // 2]) for i in range(beats)],
  )


def burst_read(id, addr, caps):
  return Txn(READ, Ax(id, addr, 2 * caps - 1, 3, BURST_INCR, 0))


def mixed_tags(caps):
  """Tags that differ between neighbours, so a tag read or written at the wrong position is seen."""
  return [1 if i % 3 != 1 else 0 for i in range(caps)]


# ---- the model ----


@dataclass
class TrafficResult:
  txns: list  # the run's copies of the transactions, with what it recorded
  window: int | None
  r: list = field(default_factory=list)  # every R beat, in arrival order
  b: list = field(default_factory=list)  # every B beat, in arrival order
  stray: list = field(default_factory=list)  # R or B beats that matched no transaction
  timed_out: bool = False


class Traffic(Component):
  """Issues transactions on a manager port and collects the responses (see the module docstring)."""

  def __init__(self, parent, port, id_count):
    super().__init__(parent)
    self.port = port
    self.id_count = id_count
    self.ar = Fifo(on_drop=lambda _: self._accepted(READ))
    self.aw = Fifo(on_drop=lambda _: self._accepted(WRITE))
    self.w = Fifo()
    self.r = Fifo(on_put=lambda beat: self._response(READ, beat))
    self.b = Fifo(on_put=lambda beat: self._response(WRITE, beat))
    self.on_reset()

  def on_reset(self):
    self.bench.fail_waits(self)
    for endpoint in (self.ar, self.aw, self.w, self.r, self.b):
      endpoint.clear()
    self.result = None
    self.assign = False
    self.free_ids = deque(range(self.id_count))
    self.by_id = {}  # id -> outstanding transactions, oldest first
    self.unaccepted = {READ: deque(), WRITE: deque()}  # issued, request not yet taken
    self.outstanding = 0

  async def run(self, txns, window=None, max_cycles=20000):
    """Issue `txns` with at most `window` outstanding and wait for all of them.

    The run works on copies, so a list may hold one transaction twice. After the last response
    it listens DRAIN_CYCLES more, so a stray extra beat lands in this result and not the next.
    A stray beat, one that matched no outstanding transaction, fails the run.
    """
    txns = [Txn(t.kind, t.ax, t.w) for t in txns]
    unset = {t.id is None for t in txns}
    assert len(unset) <= 1, "either every transaction has an ID or none has"
    self.on_reset()
    self.assign = unset == {True}
    self.result = result = TrafficResult(txns, window)
    start = self.bench.now

    def left():
      return max(1, max_cycles - (self.bench.now - start))

    try:
      with plugged(self.port, self):
        for txn in txns:
          await self.bench.until(
            lambda: self._can_issue(window), left(), "no room to issue a request", self
          )
          self._issue(txn)
        await self.bench.until(
          lambda: self.outstanding == 0, left(), "requests did not complete", self
        )
        await self.bench.tick(DRAIN_CYCLES)
    except TimeoutError:
      result.timed_out = True
    finally:
      self.port.reset()
      result.r, result.b = list(self.r.items), list(self.b.items)
      self.on_reset()
    assert not result.stray, f"{len(result.stray)} responses matched no request: {result.stray}"
    return result

  def _can_issue(self, window):
    room = window is None or self.outstanding < window
    return room and (not self.assign or bool(self.free_ids))

  def _issue(self, txn):
    if self.assign:
      txn.ax = replace(txn.ax, id=self.free_ids.popleft())
    txn.issued = self.bench.cycle + 1  # the cycle number a handshake in this cycle would get
    self.by_id.setdefault(txn.id, deque()).append(txn)
    self.unaccepted[txn.kind].append(txn)
    self.outstanding += 1
    if txn.kind == READ:
      self.port.ar.put(txn.ax)
    else:
      self.port.aw.put(txn.ax)
      for beat in txn.w:
        self.port.w.put(beat)

  def _accepted(self, kind):
    self.unaccepted[kind].popleft().accepted = self.bench.cycle

  def _response(self, kind, beat):
    """Record an R or B beat, in the sample of its handshake."""
    txn = next((t for t in self.by_id.get(beat.id, ()) if t.kind == kind), None)
    if txn is None:
      self.result.stray.append(beat)
      return
    cycle = self.bench.cycle
    if kind == WRITE:
      txn.b = beat
    else:
      txn.r.append(beat)
    if txn.first < 0:
      txn.first = cycle
    if kind == WRITE or beat.last or len(txn.r) == txn.beats:
      txn.done = cycle
      self.by_id[txn.id].remove(txn)  # reads and writes of one ID complete independently
      self.outstanding -= 1
      if self.assign:
        self.free_ids.append(txn.id)


# ---- statistics ----


def _percentile(values, pct):
  ordered = sorted(values)
  return ordered[min(len(ordered) - 1, (len(ordered) * pct) // 100)]


@dataclass
class Latency:
  mean: float
  min: int
  p50: int
  p95: int
  max: int

  @classmethod
  def of(cls, values):
    return cls(
      round(sum(values) / len(values), 1),
      min(values),
      _percentile(values, 50),
      _percentile(values, 95),
      max(values),
    )


@dataclass
class Stats:
  """One point of a sweep. Cycles run from the first request offered to the last response."""

  window: int
  txns: int
  beats: int
  cycles: int
  beats_per_cycle: float  # cpu port data beats per cycle, reads and writes together
  txns_per_kcycle: float
  latency: Latency  # issued to done
  accept: Latency  # issued to accepted
  first_beat: Latency  # issued to first response
  perf: dict = field(default_factory=dict)  # perf counter deltas over the point, if read

  @classmethod
  def of(cls, result, perf=None):
    txns = result.txns
    cycles = max(t.done for t in txns) - min(t.issued for t in txns) + 1
    beats = sum(t.beats for t in txns)
    return cls(
      result.window,
      len(txns),
      beats,
      cycles,
      round(beats / cycles, 3),
      round(1000 * len(txns) / cycles, 1),
      Latency.of([t.done - t.issued for t in txns]),
      Latency.of([t.accepted - t.issued for t in txns]),
      Latency.of([t.first - t.issued for t in txns]),
      dict(perf or {}),
    )


def record_sweep(name, params, points):
  """Log a sweep as a table and write it as JSON when the runner gave a run directory."""
  log = cocotb.log
  log.info("%s: %s", name, ", ".join(f"{k}={v}" for k, v in params.items()))
  log.info(
    "%8s %6s %7s %9s %10s %9s %9s %9s %9s",
    "window",
    "txns",
    "cycles",
    "beats/cyc",
    "txn/kcyc",
    "lat mean",
    "lat p95",
    "accept",
    "first",
  )
  for p in points:
    log.info(
      "%8d %6d %7d %9.3f %10.1f %9.1f %9d %9.1f %9.1f",
      p.window,
      p.txns,
      p.cycles,
      p.beats_per_cycle,
      p.txns_per_kcycle,
      p.latency.mean,
      p.latency.p95,
      p.accept.mean,
      p.first_beat.mean,
    )
    if p.perf:
      log.info("%8s %s", "", " ".join(f"{k}={v}" for k, v in p.perf.items()))
  run_dir = os.environ.get("TAGCTRL_RUN_DIR")
  if run_dir:
    out = Path(run_dir) / "throughput"
    out.mkdir(parents=True, exist_ok=True)
    doc = {"test": name, "params": params, "points": [asdict(p) for p in points]}
    (out / f"{name}.json").write_text(json.dumps(doc, indent=2) + "\n")
