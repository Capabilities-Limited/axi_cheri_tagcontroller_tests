"""AXI beats and ports, on the flat pin names (`cpu_aw_id` and so on).

Beats are dataclasses. Their fields default to zero, except the B and R responses, which default
to DECERR so a beat left unset never reads as OKAY.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields

from .channel import Get, Put
from .fifo import Sink, Source
from .loop import Component

RESP_OKAY, RESP_SLVERR, RESP_DECERR = 0, 2, 3
BURST_FIXED, BURST_INCR, BURST_WRAP = 0, 1, 2


@dataclass
class Ax:
  id: int = 0
  addr: int = 0
  len: int = 0
  size: int = 0
  burst: int = 0
  user: int = 0


@dataclass
class W:
  data: int = 0
  strb: int = 0
  last: int = 0
  user: int = 0


@dataclass
class B:
  id: int = 0
  resp: int = RESP_DECERR
  user: int = 0


@dataclass
class R:
  id: int = 0
  data: int = 0
  resp: int = RESP_DECERR
  last: int = 0
  user: int = 0


CHANNEL_BEATS = {"aw": Ax, "ar": Ax, "w": W, "b": B, "r": R}


class BeatCodec:
  """Turns a beat dataclass into pin values and back."""

  def __init__(self, beat_cls):
    self.beat_cls = beat_cls
    self.fields = [f.name for f in fields(beat_cls)]

  def encode(self, beat):
    return asdict(beat)

  def decode(self, values):
    return self.beat_cls(**values)


CODECS = {channel: BeatCodec(cls) for channel, cls in CHANNEL_BEATS.items()}


# ---- port bundles ----
#
# Each class bundles the pin adapters of one AXI interface and is named after the testbench's role
# on it. On a manager port the testbench sends requests (AR, AW and W are `Put`) and receives
# responses (R and B are `Get`). On a subordinate port it is the other way round. Each channel can
# take a model to plug in: a `Source` for a channel the testbench sends on, a `Sink` for one it
# receives on. Without one, the adapter uses its own Fifo. The read and write halves work alone,
# and the full ports combine them and expose the five channels directly.


@contextmanager
def plugged(port, model):
  """Plug a model into a port for the duration of a `with` block.

  Each channel of the port takes the model's endpoint of the same name (`ar`, `r`, ...). On exit
  the channels go back to their default Fifos. The port must have been built without plug-ins.
  """
  names = [n for n in CHANNEL_BEATS if hasattr(port, n)]
  for n in names:
    getattr(port, n).plug(getattr(model, n))
  try:
    yield
  finally:
    for n in names:
      getattr(port, n).plug()


def _halves(model, *names):
  """The channel endpoints a model exposes under these names, for plugging into a port."""
  return {} if model is None else {n: getattr(model, n) for n in names}


class AXIReadMgrPort(Component):
  """The read half of an AXI manager: the testbench sends AR and receives R."""

  def __init__(self, parent, prefix, ar: Source | None = None, r: Sink | None = None, demand=False):
    super().__init__(parent)
    self.ar = Put(self, f"{prefix}_ar", CODECS["ar"], input=ar)
    self.r = Get(self, f"{prefix}_r", CODECS["r"], output=r, demand=demand)


class AXIWriteMgrPort(Component):
  """The write half of an AXI manager: the testbench sends AW and W and receives B."""

  def __init__(
    self,
    parent,
    prefix,
    aw: Source | None = None,
    w: Source | None = None,
    b: Sink | None = None,
    demand=False,
  ):
    super().__init__(parent)
    self.aw = Put(self, f"{prefix}_aw", CODECS["aw"], input=aw)
    self.w = Put(self, f"{prefix}_w", CODECS["w"], input=w)
    self.b = Get(self, f"{prefix}_b", CODECS["b"], output=b, demand=demand)


class AXIMgrPort(Component):
  """A full AXI manager port. `rd` and `wr` take a model with the matching endpoints.

  With `demand=True` R and B ready stay low until a test waits for a beat.
  """

  def __init__(self, parent, prefix, rd=None, wr=None, demand=False):
    super().__init__(parent)
    self.wr = AXIWriteMgrPort(self, prefix, **_halves(wr, "aw", "w", "b"), demand=demand)
    self.rd = AXIReadMgrPort(self, prefix, **_halves(rd, "ar", "r"), demand=demand)
    self.aw, self.w, self.b = self.wr.aw, self.wr.w, self.wr.b
    self.ar, self.r = self.rd.ar, self.rd.r


class AXIReadSubPort(Component):
  """The read half of an AXI subordinate: the testbench receives AR and sends R."""

  def __init__(self, parent, prefix, ar: Sink | None = None, r: Source | None = None):
    super().__init__(parent)
    self.ar = Get(self, f"{prefix}_ar", CODECS["ar"], output=ar)
    self.r = Put(self, f"{prefix}_r", CODECS["r"], input=r)


class AXIWriteSubPort(Component):
  """The write half of an AXI subordinate: the testbench receives AW and W and sends B."""

  def __init__(
    self,
    parent,
    prefix,
    aw: Sink | None = None,
    w: Sink | None = None,
    b: Source | None = None,
  ):
    super().__init__(parent)
    self.aw = Get(self, f"{prefix}_aw", CODECS["aw"], output=aw)
    self.w = Get(self, f"{prefix}_w", CODECS["w"], output=w)
    self.b = Put(self, f"{prefix}_b", CODECS["b"], input=b)


class AXISubPort(Component):
  """A full AXI subordinate port. `rd` and `wr` take a model with the matching endpoints."""

  def __init__(self, parent, prefix, rd=None, wr=None):
    super().__init__(parent)
    self.wr = AXIWriteSubPort(self, prefix, **_halves(wr, "aw", "w", "b"))
    self.rd = AXIReadSubPort(self, prefix, **_halves(rd, "ar", "r"))
    self.aw, self.w, self.b = self.wr.aw, self.wr.w, self.wr.b
    self.ar, self.r = self.rd.ar, self.rd.r
