"""The clock, the reset and the per-cycle loop that runs the components.

Inputs change just after the falling edge and are sampled just before the rising edge, so a
handshake completes at the rising edge that follows the sample. Each cycle the loop does this, in
order:

1. `drive()` on every component, right after the falling edge, then the timers that fall due.
2. The test coroutines run, because the loop yields. They see a settled falling edge and may
   write signals.
3. `sample()` on every component, in the ReadOnly phase before the rising edge.

Components form a tree, and the bench is its root. A call on a component runs its children first
and then its own hook (`on_reset`, `on_drive`, `on_sample`), so a parent always acts on what its
children have just captured.

Each component has its own random generator, `rng`. A reset seeds it, before the children and
`on_reset`, from the bench's `seed` and the component's place in the tree (`path`). So a
component draws the same values after every reset with the same seed, whatever the others draw.
`bench.py` sets the seed per test. A generator passed in as `rng` belongs to the caller, and a
reset leaves it alone.

`writable` is true from step 1 until the ReadOnly phase. A call that waits on a guard (`until`)
is woken in step 1, after the drives, never in the ReadOnly phase where it could not write.
"""

import heapq
import random
from itertools import count

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Event, FallingEdge, ReadOnly


class Pin:
  """A signal that is written only when its value changes."""

  __slots__ = ("sig", "val")

  def __init__(self, sig):
    self.sig = sig
    self.val = None

  def set(self, value):
    value = int(value)
    if value != self.val:
      self.sig.value = value
      self.val = value

  def forget(self):
    """The next set() writes even if the value is unchanged."""
    self.val = None


class Component:
  """A part of the testbench. `parent` is another component, or None for the bench itself.

  `reset()`, `drive()` and `sample()` run the children in the order they were added, then the
  component's own hook. Subclasses override the hooks, not those three.
  """

  def __init__(self, parent, rng=None):
    self.children = []
    self._own_rng = rng is None
    self.rng = random.Random() if rng is None else rng
    if parent is None:
      self.bench = self
      self.path = ""
    else:
      self.bench = parent.bench
      self.path = f"{parent.path}/{len(parent.children)}"
      parent.add_child(self)

  def add_child(self, child):
    self.children.append(child)

  def reset(self):
    if self._own_rng:
      self.rng.seed(f"{self.bench.seed}{self.path}")
    for child in self.children:
      child.reset()
    self.on_reset()

  def drive(self):
    for child in self.children:
      child.drive()
    self.on_drive()

  def sample(self):
    for child in self.children:
      child.sample()
    self.on_sample()

  def on_reset(self):
    pass

  def on_drive(self):
    pass

  def on_sample(self):
    pass


class ResetError(RuntimeError):
  """Raised in a blocked call when its channel is reset."""


class _Wait:
  __slots__ = ("deadline", "error", "event", "guard", "owner", "what")

  def __init__(self, guard, deadline, what, owner):
    self.guard = guard
    self.deadline = deadline
    self.what = what
    self.owner = owner
    self.event = Event()
    self.error = None


class Bench(Component):
  def __init__(self, dut, period_ns=10, reset_cycles=10, seed=0):
    self.seed = seed
    super().__init__(None)
    self.dut = dut
    self.period_ns = period_ns
    self.reset_cycles = reset_cycles
    self.cycle = 0  # cycles seen with reset released
    self.now = 0  # loop iterations since start, the unit of every deadline
    self.live = False
    self.writable = False
    self._rst = 0
    self._timers = []
    self._seq = count()
    self._waits = []

  async def start(self):
    """Start the clock and the loop, and reset the DUT and every component.

    Reset is low before the first clock edge, so the RTL assertions never see an unreset design.
    Call it at the start of every test: cocotb cancels the clock and the loop when a test ends.
    """
    d = self.dut
    self._rst = 0
    d.rst_ni.value = 0
    d.clk_i.value = 0
    self.live = False
    self.writable = False
    self.cycle = 0
    self.now = 0
    self._timers.clear()
    self._waits.clear()
    self.reset()
    cocotb.start_soon(Clock(d.clk_i, self.period_ns, unit="ns").start(start_high=False))
    await FallingEdge(d.clk_i)
    cocotb.start_soon(self._loop())
    await self.tick(self.reset_cycles)
    self._rst = 1
    await self.tick(1)

  async def _loop(self):
    d = self.dut
    while True:
      self.now += 1
      d.rst_ni.value = self._rst
      self.live = self._rst == 1
      self.writable = True
      self.drive()
      while self._timers and self._timers[0][0] <= self.now:
        heapq.heappop(self._timers)[2].set()
      self._check_waits()
      await ReadOnly()
      self.writable = False
      if self.live:
        self.cycle += 1
      self.sample()
      await FallingEdge(d.clk_i)

  async def tick(self, n=1):
    """Wait n cycles and resume once, after the components of that cycle have driven."""
    if n < 1:
      return
    event = Event()
    heapq.heappush(self._timers, (self.now + n, next(self._seq), event))
    await event.wait()

  async def until(self, guard, timeout, what, owner=None):
    """Return once guard() is true, checked after the drives of each cycle.

    Raise TimeoutError after `timeout` cycles, or ResetError if `fail_waits(owner)` runs first.
    """
    deadline = self.now + timeout
    while not guard():
      wait = _Wait(guard, deadline, what, owner)
      self._waits.append(wait)
      await wait.event.wait()
      if wait.error:
        raise wait.error

  def fail_waits(self, owner):
    """Fail the blocked calls of `owner` with ResetError, so a reset leaves no task waiting."""
    for w in [w for w in self._waits if w.owner is owner]:
      self._waits.remove(w)
      w.error = ResetError(f"{w.what}: reset")
      w.event.set()

  def _check_waits(self):
    for w in list(self._waits):
      if w.guard():
        w.event.set()
      elif w.deadline <= self.now:
        w.error = TimeoutError(w.what)
        w.event.set()
      else:
        continue
      self._waits.remove(w)
