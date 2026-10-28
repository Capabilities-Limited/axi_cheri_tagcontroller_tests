"""Memory models, served through named read and write ports.

A `Memory` holds sparse contents and serves them through the ports it is given, as a dict of port
configs. A `ReadPortCfg` builds a `ReadPort` and a `WritePortCfg` builds a `WritePort`, and each
port becomes an attribute named after its key:

    mem = Memory(parent, {"wr": WritePortCfg(), "rd": ReadPortCfg(latency=8)})
    mem.rd.ar, mem.rd.r            # a Sink for requests, a Source for responses
    mem.wr.aw, mem.wr.w, mem.wr.b

A port knows nothing about pins. Pin adapters (as in `AXIMemory`), a test or a model put requests
into it and take responses from it through the `Sink` and `Source` methods. `AXIMemory` is the
memory behind the controller: a write port and a read port plugged into an `AXISubPort` on the
mem_* pins.

- `peek64`, `poke64`: read and write the contents directly, bypassing the ports.
- `port.log`: the bursts each port accepted, with cycle numbers.
- `inject_error`: answer SLVERR or DECERR for an address range, on every port.

Contents are 8-byte words, and unwritten memory reads as zero. Requests with an AxSIZE above the
8-byte bus are served as 8-byte beats. The log keeps the AxSIZE of the request.

Every burst a port accepts goes through the same stages:
1. Accepted while fewer than `depth` bursts hold a slot. A write then collects its W beats, in AW
   order, and writes each one to the contents as it arrives.
2. Ready for service: a read at once, a write at its last W beat. It waits for one of `servers`.
3. In service: it is due `latency` cycles later, plus a random 0 to `jitter` from the port's
   `rng`, plus `latency_fn(txn)`.
4. Done: it waits for the response channel. `order` decides which done burst responds next.
5. Responding: a read sends its R beats, each read from the contents as it goes onto the channel,
   and a write sends its B. The burst keeps its server until its last response is taken. It keeps
   its slot until then with `release=TAKEN`, or until its last response goes onto the channel with
   `release=SENT`.

The default config, one slot and one server with no latency, serves one burst at a time. Ports
work once per cycle, after every pin adapter has sampled, in the order of the dict. A port sees
the work earlier ports did in the same cycle. In `AXIMemory` the write port comes first, so a read
beat sent in the cycle a W beat to its address arrives returns the new data.

A port's config is fixed when the memory is built, and a reset restores it. `port.reconfigure()`
changes it for the rest of a test, while the port is idle.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum

from .axi import BURST_FIXED, BURST_WRAP, RESP_OKAY, AXISubPort, B, R
from .fifo import Sink, Source
from .loop import Component

# The bus is 8 bytes wide. The controller forwards 16-byte (AxSIZE 4) requests, served as 8-byte
# beats.
MAX_SIZE = 3


def strb_mask(strb):
  return sum(0xFF << (8 * i) for i in range(8) if strb >> i & 1)


# ---- configs ----


class Order(Enum):
  FIFO = "fifo"  # responses leave in the order the bursts were accepted
  BY_ID = "by_id"  # a done burst may overtake an older one with another ID, never its own ID


class Release(Enum):
  TAKEN = "taken"  # a burst holds its slot until its last response is taken
  SENT = "sent"  # ... until its last response goes onto the channel


@dataclass(slots=True)
class PortCfg:
  """What read and write ports share. See the module docstring for the stages they drive."""

  depth: int = 1  # bursts holding a slot at once
  servers: int = 1  # bursts in service at once, from entering service until the last response
  latency: int = 0  # cycles from entering service to the first response
  jitter: int = 0  # up to this many more cycles per burst, at random
  latency_fn: Callable[[object], int] | None = None  # more cycles for a burst, given its txn
  order: Order = Order.FIFO
  release: Release = Release.TAKEN
  ready_stall: float = 0.0  # chance that AR or AW ready is low in a cycle with a slot free
  # Read port: chance of an idle cycle before each R beat after the first. Write port: chance that
  # W ready is low in a cycle.
  beat_gap: float = 0.0

  def __post_init__(self):
    if self.depth < 1 or self.servers < 1:
      raise ValueError(f"depth {self.depth} and servers {self.servers} must be at least 1")
    if self.latency < 0 or self.jitter < 0:
      raise ValueError(f"latency {self.latency} and jitter {self.jitter} must not be negative")
    if not (0 <= self.ready_stall < 1 and 0 <= self.beat_gap < 1):
      raise ValueError(f"ready_stall {self.ready_stall} and beat_gap {self.beat_gap} not in [0, 1)")
    self.order = Order(self.order)
    self.release = Release(self.release)


@dataclass(slots=True)
class ReadPortCfg(PortCfg):
  interleave: bool = False  # with Order.BY_ID, R beats of bursts with different IDs may mix


@dataclass(slots=True)
class WritePortCfg(PortCfg):
  w_before_aw: bool = False  # accept the W beats of a burst before its AW, in a free slot


# ---- the log ----


@dataclass
class ReadTxn:
  id: int
  addr: int
  len: int
  size: int
  burst: int
  ar_cycle: int
  r_cycles: list = field(default_factory=list)  # the cycle each R beat went onto the channel


@dataclass
class WriteTxn:
  id: int
  addr: int
  len: int
  size: int
  burst: int
  aw_cycle: int
  beats: list = field(default_factory=list)  # (data, strb, cycle)
  b_cycle: int = -1  # the cycle the B went onto the channel, -1 until then


# ---- endpoints ----


class _RequestSink(Sink):
  """Takes one request beat per cycle. The port decides readiness and takes the beat in `step()`."""

  def __init__(self, ready):
    self.ready = ready
    self.beat = None

  def can_put(self):
    return self.ready()

  def put(self, beat):
    self.beat = beat

  def take(self):
    beat, self.beat = self.beat, None
    return beat


class _ResponseSource(Source):
  """Offers one response beat at a time. `drop()` is the handshake, which `step()` then handles."""

  def __init__(self):
    self.clear()

  def clear(self):
    self.offer = None  # (beat, job, last)
    self.dropped = None

  def can_peek(self):
    return self.offer is not None

  def peek(self):
    return self.offer[0]

  def drop(self):
    self.dropped, self.offer = self.offer, None


# ---- ports ----


@dataclass
class _Burst:
  start: int = 0
  addr: int = 0
  id: int = 0
  len: int = 0
  size: int = 0
  burst: int = 0
  beat: int = 0

  @classmethod
  def from_beat(cls, a):
    """The burst an AW or AR beat starts. Sizes above the bus width are clamped."""
    return cls(a.addr, a.addr, a.id, a.len, min(a.size, MAX_SIZE), a.burst)

  def advance(self):
    self.addr = self.next_addr()
    self.beat += 1

  def next_addr(self):
    n = 1 << self.size
    if self.burst == BURST_FIXED:
      return self.addr
    nxt = (self.addr & ~(n - 1)) + n
    if self.burst == BURST_WRAP:
      total = n * (self.len + 1)
      lo = self.start & ~(total - 1)
      if nxt >= lo + total:
        nxt = lo
    return nxt


COLLECT, READY, SERVING, DONE, SENDING = "collect", "ready", "serving", "done", "sending"


class _Job:
  """One burst in a port, from acceptance until its last response is taken."""

  __slots__ = ("burst", "due", "early", "resp", "seq", "server", "slot", "state", "txn", "wdone")

  def __init__(self, seq, burst, txn, state):
    self.seq = seq
    self.burst = burst  # None for a write whose W beats came before its AW
    self.txn = txn
    self.state = state
    self.early = []  # W beats that came before the AW: (data, strb, cycle)
    self.wdone = False  # a write received its last W beat
    self.resp = RESP_OKAY  # a write's B response
    self.due = 0
    self.slot = True
    self.server = False


class Port(Component):
  """One read or write port of a Memory. Subclasses add the channels and what a burst does."""

  def __init__(self, memory, name, cfg):
    super().__init__(memory)
    self.memory = memory
    self.name = name
    self._default = replace(cfg)
    self._out = _ResponseSource()
    self._endpoints()
    self.on_reset()

  @property
  def cfg(self):
    """A copy of the current config. Change it with `reconfigure`."""
    return replace(self._cfg)

  @property
  def idle(self):
    """No burst in flight, so `reconfigure` may run."""
    return not self._jobs and self._out.offer is None

  def reconfigure(self, **changes):
    """Change config fields for the rest of the test. The port must be idle."""
    if not self.idle:
      raise RuntimeError(f"{self.name}: reconfigure with {len(self._jobs)} bursts in flight")
    self._cfg = replace(self._cfg, **changes)

  def clear_log(self):
    self.log.clear()

  def on_reset(self):
    self._cfg = replace(self._default)
    self.log = []
    self._jobs = []  # oldest first
    self._seq = 0
    self._sending = None  # the burst part way through its R beats, sent next unless interleaving
    self._stall = False  # AR or AW ready is low this cycle
    self._out.clear()
    self._clear_requests()

  # -- per cycle --

  def step(self):
    """One cycle of work, after the pin adapters have sampled."""
    if self._out.dropped is not None:
      self._taken(*self._out.dropped[1:])
      self._out.dropped = None
    self._intake()
    self._serve()
    self._respond()
    self._stall = self._chance(self._cfg.ready_stall)

  def _chance(self, p):
    return p > 0 and self.rng.random() < p

  def _slots_used(self):
    return sum(j.slot for j in self._jobs)

  def _new_job(self, burst, txn, state):
    self._seq += 1
    job = _Job(self._seq, burst, txn, state)
    self._jobs.append(job)
    return job

  def _taken(self, job, last):
    if not last:
      job.burst.advance()
      return
    job.server = job.slot = False
    self._jobs.remove(job)
    if self._sending is job:
      self._sending = None

  def _serve(self):
    cfg = self._cfg
    now = self.bench.cycle
    free = cfg.servers - sum(j.server for j in self._jobs)
    for job in self._jobs:
      if job.state == READY and free > 0:
        free -= 1
        job.server = True
        job.state = SERVING
        extra = self.rng.randint(0, cfg.jitter) if cfg.jitter else 0
        if cfg.latency_fn is not None:
          extra += cfg.latency_fn(job.txn)
        job.due = now + cfg.latency + extra
      if job.state == SERVING and now >= job.due:
        job.state = DONE

  def _respond(self):
    if self._out.offer is not None:
      return
    job = self._pick()
    if job is None:
      return
    if job.state == SENDING and self._chance(self._cfg.beat_gap):
      return
    job.state = SENDING
    beat, last = self._response(job)
    self._out.offer = (beat, job, last)
    self._sending = None if last else job
    if last and self._cfg.release is Release.SENT:
      job.slot = False

  def _pick(self):
    """The burst whose response goes onto the channel next, or None."""
    cfg = self._cfg
    interleave = getattr(cfg, "interleave", False) and cfg.order is Order.BY_ID
    if self._sending is not None and not interleave:
      return self._sending
    ready = (DONE, SENDING)
    if cfg.order is Order.FIFO:
      head = next((j for j in self._jobs if j.burst is not None), None)
      return head if head is not None and head.state in ready else None
    seen, candidates = set(), []
    for job in self._jobs:  # oldest first, so an older burst blocks younger ones with its ID
      if job.burst is None:
        continue
      if job.burst.id not in seen and job.state in ready:
        candidates.append(job)
      seen.add(job.burst.id)
    if not candidates:
      return None
    if interleave:  # any burst may send the next beat, so beats of different IDs mix
      return self.rng.choice(candidates)
    return min(candidates, key=lambda j: (j.due, j.seq))

  # -- per kind --

  def _endpoints(self):
    raise NotImplementedError

  def _clear_requests(self):
    raise NotImplementedError

  def _intake(self):
    raise NotImplementedError

  def _response(self, job):
    """The next response beat of a burst, and whether it is the last."""
    raise NotImplementedError


class ReadPort(Port):
  """A read port: requests on `ar`, responses on `r`."""

  def _endpoints(self):
    self.ar = _RequestSink(self._ar_ready)
    self.r = self._out

  def _clear_requests(self):
    self.ar.beat = None

  def _ar_ready(self):
    return self.bench.live and not self._stall and self._slots_used() < self._cfg.depth

  def _intake(self):
    ar = self.ar.take()
    if ar is None:
      return
    burst = _Burst.from_beat(ar)
    txn = ReadTxn(burst.id, burst.addr, burst.len, ar.size, burst.burst, self.bench.cycle)
    self.log.append(txn)
    self._new_job(burst, txn, READY)

  def _response(self, job):
    b, mem = job.burst, self.memory
    last = b.beat == b.len
    job.txn.r_cycles.append(self.bench.cycle)
    beat = R(id=b.id, data=mem.peek64(b.addr), resp=mem.resp_for(b.addr), last=int(last))
    return beat, last


class WritePort(Port):
  """A write port: requests on `aw` and `w`, responses on `b`."""

  def _endpoints(self):
    self.aw = _RequestSink(self._aw_ready)
    self.w = _RequestSink(self._w_ready)
    self.b = self._out

  def on_reset(self):
    super().on_reset()
    self._w_stall = False

  def step(self):
    super().step()
    self._w_stall = self._chance(self._cfg.beat_gap)

  def _clear_requests(self):
    self.aw.beat = self.w.beat = None

  def _aw_ready(self):
    if not self.bench.live or self._stall:
      return False
    early = any(j.burst is None for j in self._jobs)  # W beats waiting for this AW
    return early or self._slots_used() < self._cfg.depth

  def _w_ready(self):
    if not self.bench.live or self._w_stall:
      return False
    if any(not j.wdone for j in self._jobs):
      return True
    return self._cfg.w_before_aw and self._slots_used() < self._cfg.depth

  def _intake(self):
    now = self.bench.cycle
    w = self.w.take()
    if w is not None:  # W beats follow AW order, so they belong to the oldest unfinished burst
      job = next((j for j in self._jobs if not j.wdone), None)
      if job is None:
        job = self._new_job(None, None, COLLECT)
      if job.burst is None:
        job.early.append((w.data, w.strb, now))
      else:
        self._write_beat(job, w.data, w.strb, now)
      if w.last:
        job.wdone = True
        if job.burst is not None:
          job.state = READY
    aw = self.aw.take()
    if aw is not None:
      burst = _Burst.from_beat(aw)
      txn = WriteTxn(burst.id, burst.addr, burst.len, aw.size, burst.burst, now)
      self.log.append(txn)
      job = next((j for j in self._jobs if j.burst is None), None)
      if job is None:
        self._new_job(burst, txn, COLLECT)
        return
      job.burst, job.txn = burst, txn
      for beat in job.early:
        self._write_beat(job, *beat)
      job.early.clear()
      if job.wdone:
        job.state = READY

  def _write_beat(self, job, data, strb, cycle):
    b, mem = job.burst, self.memory
    resp = mem.resp_for(b.addr)
    if resp == RESP_OKAY:
      mem.poke64(b.addr, data, strb)
    else:
      job.resp = resp
    job.txn.beats.append((data, strb, cycle))
    b.advance()

  def _response(self, job):
    job.txn.b_cycle = self.bench.cycle
    return B(id=job.burst.id, resp=job.resp), True


PORT_FOR = {ReadPortCfg: ReadPort, WritePortCfg: WritePort}


# ---- memories ----


class Memory(Component):
  """Sparse contents served through the ports in `ports`, each an attribute named after its key."""

  def __init__(self, parent, ports: dict[str, PortCfg]):
    super().__init__(parent)
    self._contents = {}
    self._errors = []
    self.ports = {}
    for name, cfg in ports.items():
      if not name.isidentifier() or name.startswith("_") or hasattr(self, name):
        raise ValueError(f"port name {name!r} cannot be an attribute of {type(self).__name__}")
      kind = next((p for c, p in PORT_FOR.items() if isinstance(cfg, c)), None)
      if kind is None:
        raise TypeError(f"port {name!r}: {type(cfg).__name__} is not a read or write port config")
      self.ports[name] = kind(self, name, cfg)
      setattr(self, name, self.ports[name])

  # ---- contents (bypass the ports) ----

  def peek64(self, addr):
    return self._contents.get(addr >> 3, 0)

  def poke64(self, addr, data, strb=0xFF):
    m = strb_mask(strb)
    self._contents[addr >> 3] = (self._contents.get(addr >> 3, 0) & ~m) | (data & m)

  # ---- bus behaviour ----

  def inject_error(self, base, length, resp):
    """Answer `resp`, and drop the write, for each beat with an address in [base, base+length)."""
    self._errors.append((base, length, resp))

  def clear_errors(self):
    self._errors.clear()

  def resp_for(self, addr):
    for base, length, resp in self._errors:
      if base <= addr < base + length:
        return resp
    return RESP_OKAY

  def clear_log(self):
    for port in self.ports.values():
      port.clear_log()

  def on_reset(self):
    """Empty, with no errors. The ports have already reset, as children."""
    self._contents.clear()
    self._errors.clear()

  def on_sample(self):
    if not self.bench.live:
      return
    for port in self.ports.values():
      port.step()


class AXIMemory(Memory):
  """The controller's memory: a write port and a read port behind an AXISubPort on mem_*."""

  wr: WritePort
  rd: ReadPort

  def __init__(self, parent, rd: ReadPortCfg | None = None, wr: WritePortCfg | None = None):
    super().__init__(parent, {"wr": wr or WritePortCfg(), "rd": rd or ReadPortCfg()})
    self.bus = AXISubPort(self, "mem", rd=self.rd, wr=self.wr)
