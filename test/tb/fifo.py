"""The two halves of a FIFO as interfaces, and a FIFO that implements both. No pins, no clock.

A `Sink` accepts items and a `Source` offers them. A channel is one or the other toward the
testbench, a model can be either, and a `Fifo` is both. Items are opaque.

An implementer inherits the protocol, so a method it forgets raises `NotImplementedError` when
called instead of silently returning `None`.
"""

from collections import deque
from typing import Protocol


def _missing(obj, method):
  return NotImplementedError(f"{type(obj).__name__} does not implement {method}")


class Sink(Protocol):
  def can_put(self) -> bool:
    raise _missing(self, "can_put")

  def put(self, item) -> None:
    raise _missing(self, "put")


class Source(Protocol):
  def can_peek(self) -> bool:
    raise _missing(self, "can_peek")

  def peek(self):
    raise _missing(self, "peek")

  def drop(self) -> None:
    raise _missing(self, "drop")


class Fifo(Sink, Source):
  """An unbounded FIFO. `n_put` and `n_dropped` count items in and out, so a caller can wait for
  its own item to leave.

  `on_put(item)` and `on_drop(item)` run after an item enters or leaves. Plugged into a channel,
  they report each handshake in the cycle it happens.
  """

  def __init__(self, on_put=None, on_drop=None):
    self.items = deque()
    self.n_put = 0
    self.n_dropped = 0
    self.on_put = on_put
    self.on_drop = on_drop

  def __len__(self):
    return len(self.items)

  def can_put(self):
    return True

  def put(self, item):
    self.items.append(item)
    self.n_put += 1
    if self.on_put:
      self.on_put(item)

  def can_peek(self):
    return bool(self.items)

  def peek(self):
    return self.items[0]

  def drop(self):
    item = self.items.popleft()
    self.n_dropped += 1
    if self.on_drop:
      self.on_drop(item)

  def clear(self):
    self.items.clear()
    self.n_put = self.n_dropped = 0
