"""The driver: one request at a time on the cpu port, and the cfg registers."""

import cocotb

from .axi import BURST_INCR, Ax, AXIMgrPort, W
from .loop import Component

PERF_INHIBIT_ADDR = 0xEB0
PERF_SELECT_ADDR = 0xEC0
PERF_COUNTER_ADDR = 0xF00
PERF_COUNTERS = 32  # the register map's maximum; the harness enables `TagCtrl.perf_counters`


class TagCtrlDriver(Component):
  def __init__(self, parent):
    super().__init__(parent)
    # R and B ready stay low until a test waits for a beat.
    self.cpu = AXIMgrPort(self, "cpu", demand=True)
    self.cfg = AXIMgrPort(self, "cfg", demand=True)

  def reset_cpu_interface(self):
    self.cpu.reset()

  def reset_cfg_interface(self):
    self.cfg.reset()

  # ---- cpu transactions ----

  async def cpu_write(self, addr, data, user=0):
    return await self.cpu_write_sized(addr, data, user, 0xFF, 4)

  async def cpu_write_sized(self, addr, data, user, strb, size):
    """A one-beat write with this AxSIZE and strobe. `cpu_write` uses size 4, strobe 0xff."""
    await self.cpu.aw(Ax(id=0, addr=addr, len=0, size=size, burst=BURST_INCR, user=user))
    await self.cpu.w(W(data=data, strb=strb, last=1, user=user))
    return await self.cpu.b()

  async def cpu_read(self, addr, size=4):
    """Returns the R beat, with `data`, `user` and `resp`."""
    await self.cpu.ar(Ax(id=0, addr=addr, len=0, size=size, burst=BURST_INCR, user=0))
    return await self.cpu.r()

  # ---- cfg transactions ----

  async def cfg_write(self, addr, data):
    # AW and W are offered together and accepted independently.
    aw = cocotb.start_soon(self.cfg.aw(Ax(addr=addr & 0xFFF)))
    w = cocotb.start_soon(self.cfg.w(W(data=data, strb=0xFF, last=1)))
    try:
      await aw
      await w
      await self.cfg.b()
    finally:  # do not leave a put running on the channel after a failure
      for task in (aw, w):
        if not task.done():
          task.cancel()

  async def cfg_read(self, addr):
    await self.cfg.ar(Ax(addr=addr & 0xFFF))
    return (await self.cfg.r()).data

  async def wait_for_status_bit(self, bit, expected=True, max_polls=100, interval=10):
    for _ in range(max_polls):
      if ((await self.cfg_read(0x000) >> bit) & 1) == int(expected):
        return True
      await self.bench.tick(interval)
    return False

  # ---- perf counter bank ----

  async def perf_select(self, idx, event):
    """Count `event` on counter `idx`. A select register holds 8 one-byte selectors, so this
    reads, modifies and writes it back."""
    addr = PERF_SELECT_ADDR + (idx // 8) * 8
    shift = (idx % 8) * 8
    word = await self.cfg_read(addr)
    word = (word & ~(0xFF << shift)) | (event << shift)
    await self.cfg_write(addr, word)

  async def perf_get_select(self, idx):
    return (await self.cfg_read(PERF_SELECT_ADDR + (idx // 8) * 8) >> ((idx % 8) * 8)) & 0xFF

  async def perf_set_inhibit(self, mask):
    await self.cfg_write(PERF_INHIBIT_ADDR, mask)

  async def perf_get_inhibit(self):
    return await self.cfg_read(PERF_INHIBIT_ADDR) & 0xFFFFFFFF

  async def perf_read(self, idx):
    return await self.cfg_read(PERF_COUNTER_ADDR + idx * 8)

  async def perf_write(self, idx, value):
    await self.cfg_write(PERF_COUNTER_ADDR + idx * 8, value)

  # ---- random traffic ----

  def random_ax_beat(self, base, length, window_caps=None):
    """A random INCR burst of 8-byte beats over 1 to 4 whole capabilities in [base, base +
    length), inside one 4 KiB page and, with `window_caps`, inside one window of that many caps.
    Whole capabilities only: what a partial write does to a tag is tested in test_tags.py."""
    assert base % 16 == 0 and length >= 64, f"{base:#x}+{length:#x} holds no 4 caps"
    id_width = int(self.bench.dut.AxiIdWidth.value)
    caps = self.rng.randint(1, min(4, window_caps or 4))
    span = window_caps * 16 if window_caps else 4096
    while True:
      addr = base + self.rng.randrange(length // 16 - caps + 1) * 16
      if (
        addr // span == (addr + caps * 16 - 1) // span
        and addr // 4096 == (addr + caps * 16 - 1) // 4096
      ):
        break
    return Ax(
      id=self.rng.randrange(2**id_width),
      addr=addr,
      len=2 * caps - 1,
      size=3,
      burst=BURST_INCR,
      user=0,
    )

  def random_w_beat(self, last, base, length):
    """A full-strobe W beat with random data in [base, base + length) and a random tag."""
    return W(
      data=self.rng.getrandbits(31) % length + base,
      strb=0xFF,
      last=1 if last else 0,
      user=self.rng.randrange(2),
    )
