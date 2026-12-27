"""Copies, as a DMA engine does them: the data of a write comes from a read still in progress.

AXI does not order the read and write channels, so the controller must serve the read while the
write waits for its data. If the read waits for the write, neither can finish.
"""

import cocotb
from tb import tb_test
from tb.axi import BURST_INCR, RESP_OKAY, Ax, W
from tb.scenarios import UNTAGGED_BASE, bring_up_serving

SRC, DST = UNTAGGED_BASE, UNTAGGED_BASE + 0x1000


@tb_test
@cocotb.parametrize(
  beats=[8, 64],  # a cache line, and a burst longer than the controller forwards whole
  first=["read", "write"],
)
async def copy_burst(tb, beats, first):
  """Copy `beats` 8-byte beats from SRC to DST, with the address of the read or the write first."""
  await bring_up_serving(tb)
  cpu = tb.driver.cpu
  data = [0xC0B1_0000 + i for i in range(beats)]
  for i, word in enumerate(data):
    tb.mem.poke64(SRC + 8 * i, word)

  read = Ax(id=1, addr=SRC, len=beats - 1, size=3, burst=BURST_INCR)
  write = Ax(id=2, addr=DST, len=beats - 1, size=3, burst=BURST_INCR)
  if first == "read":
    await cpu.ar(read)
    await cpu.aw(write)
  else:
    await cpu.aw(write)
    await cpu.ar(read)

  # With the write first, the read has to return data while the write still waits for it.
  for i in range(beats):
    r = await cpu.r()
    assert r.resp == RESP_OKAY, f"read beat {i}: resp {r.resp}"
    await cpu.w(W(data=r.data, strb=0xFF, last=int(i == beats - 1)))
  assert (await cpu.b()).resp == RESP_OKAY, "write response"

  assert [tb.mem.peek64(DST + 8 * i) for i in range(beats)] == data, "copied data"
