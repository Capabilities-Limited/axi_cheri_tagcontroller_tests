"""The test fixture and the `@tb_test` decorator.

Randomness: the run has one seed, `run.py --seed` (0 by default). While a test runs, cocotb sets
`cocotb.RANDOM_SEED` to that seed plus a hash of the test's full name. Each test seeds the bench
with it, and the reset at the start of the test seeds every component's generator from the bench
(see `loop.py`). So a test draws the same values whether it runs alone or with others, and another
`--seed` changes them all.
"""

import functools
import os
from dataclasses import fields
from enum import Enum

import cocotb
import hsdump
from cocotb._decorators import TestGenerator

from .driver import TagCtrlDriver
from .loop import Bench
from .memory import AXIMemory, ReadPortCfg, WritePortCfg
from .traffic import Traffic

_benches = {}


def _param(name):
  return property(lambda self: int(getattr(self.dut, name).value))


def port_cfg_from_env(cls, port):
  """A port config with fields set from TAGCTRL_MEM_<PORT>_<FIELD>, such as TAGCTRL_MEM_RD_LATENCY.

  An unset or empty variable keeps the default. Enum fields take their value (`fifo`, `by_id`,
  `taken`, `sent`), booleans take 0 or 1.
  """
  changes = {}
  for f in fields(cls):
    raw = os.environ.get(f"TAGCTRL_MEM_{port.upper()}_{f.name.upper()}", "")
    if not raw:
      continue
    kind = type(f.default)
    if issubclass(kind, Enum):
      changes[f.name] = kind(raw)
    elif kind is bool:
      changes[f.name] = bool(int(raw))
    elif kind in (int, float):
      changes[f.name] = kind(raw)
    else:
      raise ValueError(f"memory port field {f.name} cannot be set from the environment")
  return cls(**changes)


class TagCtrl:
  """What every test receives: the bench, the driver, the memory behind the mem port, and the
  traffic model for overlapped requests on the cpu port."""

  def __init__(self, dut):
    self.dut = dut
    self.bench = Bench(dut)
    self.driver = TagCtrlDriver(self.bench)
    # The memory shape from the environment `run.py` exports. Each test starts with it, because a
    # reset restores it.
    self.mem = AXIMemory(
      self.bench,
      rd=port_cfg_from_env(ReadPortCfg, "rd"),
      wr=port_cfg_from_env(WritePortCfg, "wr"),
    )
    self.traffic = Traffic(self.bench, self.driver.cpu, 2**self.axi_id_width)
    self.dump = (
      hsdump.HandshakeDump(self.bench, os.environ.get("HSDUMP_STACK", "tb"))
      if hsdump.enabled()
      else None
    )

  async def start(self):
    """Seed the bench for the running test, then start it (see `Bench.start`)."""
    self.bench.seed = cocotb.RANDOM_SEED
    await self.bench.start()

  async def tick(self, n=1):
    await self.bench.tick(n)

  # Harness localparams, read from the DUT.
  dram_mem_base = _param("DRAMMemBase")
  dram_mem_length = _param("DRAMMemLength")
  cap_size = _param("CapSize")
  axi_id_width = _param("AxiIdWidth")
  perf_counters = _param("PerfCounters")

  def cap_addr_for(self, byte_addr):
    """The capability index of a byte address."""
    return byte_addr >> ((self.cap_size // 8).bit_length() - 1)


def tb_test(fn=None, *, reconfigures=True, **kw):
  """`cocotb.test` that hands the test a ready `TagCtrl`. Keyword arguments go to cocotb.test.

  A test that stops the controller to configure it (`reconfigures`, the default) is skipped on a
  build whose config boots locked (INIT_LOCKED=1), which ignores the stop.
  """
  if reconfigures and int(cocotb.top.InitLocked.value):
    kw.setdefault("skip", True)

  def wrap(f):
    # Under `cocotb.parametrize` the function arrives as a TestGenerator, and each parameter
    # becomes a keyword argument after `tb`.
    generator = f if isinstance(f, TestGenerator) else None
    body = generator.func if generator else f

    @functools.wraps(body)
    async def run(dut, **params):
      tb = _benches.get(id(dut))
      if tb is None:
        tb = _benches[id(dut)] = TagCtrl(dut)
      await tb.start()
      try:
        await body(tb, **params)
      finally:
        if tb.dump:
          tb.dump.write(hsdump.test_key(body, params))

    if generator:
      generator.func = run
      return cocotb.test(**kw)(generator)
    return cocotb.test(**kw)(run)

  return wrap(fn) if fn else wrap
