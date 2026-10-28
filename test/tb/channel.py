"""Pin adapters between a DUT channel and one half of a FIFO.

Names follow the testbench's point of view:
- `Put` drives a DUT input channel and is a `Sink`. The test or a model puts, and the pins show
  the item.
- `Get` reads a DUT output channel and is a `Source`. The pins collect an item, and the test or a
  model peeks and drops it.
Each adapter has a default `Fifo` behind it. `Put(input=x)` takes items from any Source instead,
and `Get(output=x)` hands them to any Sink. An adapter built with its default Fifo can take a
plug-in for a while: `plug(x)` swaps x in and `plug()` puts the Fifo back (see `axi.plugged`).

For test scripts, the channel is callable:
- `await put_ch(x)` offers x and returns once the DUT has taken it.
- `await get_ch()` returns the next item the DUT sends.
Each call returns at the handshake. To overlap transactions, start one task per transaction. Puts
on one channel go out in the order they start.

For models that run inside `sample()` and cannot await, the Sink and Source methods: `can_put()`
and `put(x)` on a Put, `can_peek()`, `peek()` and `drop()` on a Get. Check the guard first. Use one
consumer per channel, calls or a model, not both. Both go through the default Fifo, so with a
plug-in in place they only reach what the plug-in exposes.

The adapters never look inside an item. A codec turns it into pin values and back. The pin of
field `f` on channel `p` is `p_f`, with the fields from `codec.fields`.

Nothing polls. A blocked call sleeps on a guard (`Bench.until`) and wakes after the drives of the
cycle in which the guard became true. Pins are written in `drive()`, and when an item is put
during the test phase, and read in `sample()` (see `loop.py` for the timing).
"""

from .fifo import Fifo, Sink, Source
from .loop import Component, Pin


class _Channel(Component):
  """What Put and Get share. `count` is the number of handshakes since reset."""

  def __init__(self, parent, prefix, codec, timeout):
    super().__init__(parent)
    self.name = prefix
    self.codec = codec
    self.timeout = timeout
    self.count = 0

  def on_reset(self):
    self.bench.fail_waits(self)
    self.count = 0


class Put(_Channel, Sink):
  """The test puts, the DUT takes. Implements `Sink`."""

  def __init__(self, parent, prefix, codec, input: Source | None = None, timeout=100000):
    super().__init__(parent, prefix, codec, timeout)
    d = self.bench.dut
    self.own = Fifo() if input is None else None
    self.input = input if input is not None else self.own
    self.valid = Pin(getattr(d, f"{prefix}_valid"))
    self.ready = getattr(d, f"{prefix}_ready")
    self.pins = {f: Pin(getattr(d, f"{prefix}_{f}")) for f in codec.fields}

  def plug(self, source=None):
    """Take items from `source` in place of the default Fifo, or from the default Fifo again."""
    if self.own is None:
      raise RuntimeError(f"{self.name} was built with an input and cannot be replugged")
    self.input = self.own if source is None else source
    if self.bench.writable:
      self._refresh()

  def can_put(self):
    return self.input.can_put()

  def put(self, item):
    self.input.put(item)
    if self.bench.writable:  # else, from sample(), the next drive() shows it
      self._refresh()

  async def __call__(self, item):
    """Offer an item and return once the DUT has taken it."""
    await self.bench.until(
      self.can_put, self.timeout, f"timed out waiting to put on {self.name}", self
    )
    self.put(item)
    n = self.input.n_put  # the position of this item in the order of puts
    await self.bench.until(
      lambda: self.input.n_dropped >= n,
      self.timeout,
      f"timed out waiting for {self.name}_ready",
      self,
    )

  def on_reset(self):
    super().on_reset()
    if self.own is not None:
      self.own.clear()
    self.valid.forget()
    for p in self.pins.values():
      p.forget()
    self._refresh()

  def _refresh(self):
    """Show the head item on the pins, or an idle channel if there is none."""
    has_item = self.input.can_peek()
    values = self.codec.encode(self.input.peek()) if has_item else {}
    self.valid.set(has_item)
    for f, p in self.pins.items():
      p.set(values.get(f, 0))

  def on_drive(self):
    self._refresh()

  def on_sample(self):
    if self.valid.val and int(self.ready.value):
      self.input.drop()
      self.count += 1


class Get(_Channel, Source):
  """The DUT sends, the test gets. Implements `Source`.

  `ready` follows `output.can_put()`, so a plugged-in Sink decides when to accept. With
  `demand=True` and the default Fifo, ready also stays low unless a call is waiting for an item the
  Fifo does not hold yet.
  """

  def __init__(
    self, parent, prefix, codec, output: Sink | None = None, demand=False, timeout=100000
  ):
    super().__init__(parent, prefix, codec, timeout)
    d = self.bench.dut
    self.own = Fifo() if output is None else None
    self.output = output if output is not None else self.own
    self._demand = self._demand_default = demand
    self.ready = Pin(getattr(d, f"{prefix}_ready"))
    self.valid = getattr(d, f"{prefix}_valid")
    self.sigs = {f: getattr(d, f"{prefix}_{f}") for f in codec.fields}
    self.waiting = 0  # coroutines waiting for an item
    self._epoch = 0  # counts resets, so a waiter failed by a reset leaves `waiting` alone

  @property
  def demand(self):
    return self._demand

  @demand.setter
  def demand(self, value):
    self._demand = value
    self._update_ready()

  def plug(self, sink=None):
    """Hand items to `sink` in place of the default Fifo, or to the default Fifo again."""
    if self.own is None:
      raise RuntimeError(f"{self.name} was built with an output and cannot be replugged")
    self.output = self.own if sink is None else sink
    self._update_ready()

  def can_peek(self):
    return self.output.can_peek()

  def peek(self):
    return self.output.peek()

  def drop(self):
    self.output.drop()

  async def __call__(self):
    """Wait for an item and return it."""
    self.waiting += 1
    self._update_ready()
    epoch = self._epoch
    try:
      await self.bench.until(
        self.can_peek, self.timeout, f"timed out waiting for {self.name}_valid", self
      )
    finally:
      if epoch == self._epoch:  # else a reset has already cleared the count
        self.waiting -= 1
    item = self.peek()
    self.drop()
    return item

  def on_reset(self):
    super().on_reset()
    if self.own is not None:
      self.own.clear()
    self.waiting = 0
    self._epoch += 1
    self._demand = self._demand_default
    self.ready.forget()
    self.ready.set(0)

  def _update_ready(self):
    if self.bench.writable:  # else, in ReadOnly, the next drive() applies it
      self.ready.set(self._want_ready())

  def _want_ready(self):
    if not self.output.can_put():
      return False
    if self.output is not self.own:  # a plug-in decides alone
      return True
    return not self._demand or self.waiting > len(self.own)

  def on_drive(self):
    self._update_ready()

  def on_sample(self):
    if self.ready.val and int(self.valid.value):
      self.output.put(self.codec.decode({f: int(s.value) for f, s in self.sigs.items()}))
      self.count += 1
