"""Error detection and correction (SECDED ECC) in the tag caches.

Needs a DUT built with ECC in its tag caches (run.py --define TAGCTRL_ECC), with an HPDcache
that supports ECC on the tag caches' 1-bit words. The tests flip bits in the SRAMs of the root and
leaf tag caches (see tb/ecc.py):

- a single-bit error in a codeword is corrected: the read returns the right tag;
- a double-bit error is detected. In a clean line, the line is dropped and refetched from memory,
  so the read still returns the right tag. In a dirty line (tags not written back yet), the tags
  are lost: the read returns an error (SLVERR) with the tag cleared, as for a bus error on the tag
  table, and like a load gets a hardware error exception from the CVA6 data cache.

In no case may a read return a tag that was not written: a wrong tag is only ever returned as 0,
and only along with an error.

The layout is that of test_tag_errors: a 128 MiB covered region, so that the leaf cache lines of
capabilities 512 KiB apart map to the same set, and writes at that stride evict a leaf line.
"""

import os
import random

import cocotb
from tb import tb_test
from tb.axi import RESP_OKAY, RESP_SLVERR
from tb.ecc import inject
from tb.scenarios import (
  SmallLayout,
  configure_layout,
  stop_and_wait_unconfigured,
  wait_until_serving,
)

ECC = "TAGCTRL_ECC" in os.environ.get("TAGCTRL_DEFINES", "").split(",")
NO_ECC_REASON = "needs a DUT built with ECC in the tag caches (run.py --define TAGCTRL_ECC)"

COVERED_BASE = 0x40000000
COVERED_TOP = 0x48000000
TABLE_BASE = 0x1000
SET_STRIDE = 0x80000  # capabilities whose leaf lines map to the same leaf cache set
EVICTING_ACCESSES = 6  # more than the ways of the leaf cache
LEAF_LINE_COVERS = 0x1000  # a 256-bit leaf line holds the tags of 4 KiB of capabilities


async def setup_serving(tb):
  drv = tb.driver
  drv.reset_cpu_interface()
  drv.reset_cfg_interface()
  await tb.tick(20)
  await wait_until_serving(tb)
  await stop_and_wait_unconfigured(tb)
  await configure_layout(tb, SmallLayout(COVERED_BASE, COVERED_TOP, TABLE_BASE))
  await drv.cfg_write(0x008, 0x1)  # start
  await tb.tick(1)
  assert await drv.wait_for_status_bit(1), "timed out waiting for ZEROING state"
  assert await drv.wait_for_status_bit(0, True, 2000, 10), "timed out waiting for SERVING"


def cap_set(seed):
  """Capabilities over several root and leaf lines, some dense in one leaf line, with random
  tags and data: {address: (data, tag)}."""
  rng = random.Random(seed)
  addrs = [COVERED_BASE + k * 0x40000 for k in range(24)]  # 24 leaf lines, 6 root lines
  addrs += [COVERED_BASE + 0x10000 + k * 0x10 for k in range(32)]  # one leaf line
  return {a: (rng.getrandbits(64), rng.getrandbits(1)) for a in addrs}


async def write_caps(tb, caps):
  for addr, (data, tag) in caps.items():
    r = await tb.driver.cpu_write(addr, data, tag)
    assert r.resp == RESP_OKAY, f"write @0x{addr:x}"


async def read_caps(tb, caps, allow_loss=False):
  """Read the capabilities back. Without loss allowed, every read returns its data and tag.

  With loss allowed (after uncorrectable errors in dirty lines), a read may instead return
  SLVERR with the tag cleared, or a lost tag (OKAY with the tag cleared). A read never returns a
  tag that was not written. Returns the addresses read with an error, and those whose tag was
  lost."""
  errors, lost = [], []
  for addr, (data, tag) in caps.items():
    r = await tb.driver.cpu_read(addr)
    assert r.data == data, f"@0x{addr:x}: data 0x{r.data:x} != 0x{data:x}"
    if allow_loss and r.resp == RESP_SLVERR:
      assert r.user == 0, f"@0x{addr:x}: tag returned along with an error"
      errors.append(addr)
      continue
    assert r.resp == RESP_OKAY, f"@0x{addr:x}: resp {r.resp}"
    if allow_loss and r.user < tag:
      lost.append(addr)
      continue
    assert r.user == tag, f"@0x{addr:x}: tag {r.user} != {tag}"
  return errors, lost


async def evict_leaf_line(tb, addr):
  """Evict the leaf line holding the tag of `addr` (written back if dirty), with tagged writes
  of capabilities whose leaf lines map to the same leaf cache set (a read of an untagged
  capability does not look its leaf line up)."""
  for k in range(1, EVICTING_ACCESSES + 1):
    r = await tb.driver.cpu_write(addr + k * SET_STRIDE, 0xE71C7 + k, 1)
    assert r.resp == RESP_OKAY, f"evicting write {k}"


@cocotb.skipif(not ECC, reason=NO_ECC_REASON)
@tb_test
async def single_bit_errors_are_corrected(tb):
  """A single-bit error in every codeword of the data and directory SRAMs of both tag caches
  is corrected: every capability reads back with its tag."""
  await setup_serving(tb)
  caps = cap_set(1)
  await write_caps(tb, caps)
  await read_caps(tb, caps)

  hit = inject(tb, 1, seed=1)
  tb.dut._log.info(f"flipped one bit in each of {hit} codewords")

  await read_caps(tb, caps)
  # once corrected, they stay correct
  await read_caps(tb, caps)


@cocotb.skipif(not ECC, reason=NO_ECC_REASON)
@tb_test
async def double_bit_errors_never_return_a_wrong_tag(tb):
  """A double-bit error in every codeword of both tag caches is detected. The written lines are
  dirty, so their tags are lost: the first read of each line returns SLVERR with the tag
  cleared, and later reads may return the tag cleared (lost), but never a tag that was not
  written."""
  await setup_serving(tb)
  caps = cap_set(2)
  await write_caps(tb, caps)
  await read_caps(tb, caps)

  hit = inject(tb, 2, seed=2)
  tb.dut._log.info(f"flipped two bits in each of {hit} codewords")

  errors, lost = await read_caps(tb, caps, allow_loss=True)
  tb.dut._log.info(f"{len(errors)} of {len(caps)} reads returned an error, {len(lost)} lost tags")
  assert errors, "no read reported the uncorrectable errors in the dirty lines"

  # The dirty lines were dropped, and the tag table in memory was never written: the tags read
  # as 0 (lost) from now on, and no tag is set that was not written.
  await read_caps(tb, caps, allow_loss=True)


@cocotb.skipif(not ECC, reason=NO_ECC_REASON)
@tb_test
async def double_bit_errors_in_clean_lines_are_recovered(tb):
  """A double-bit error in a clean leaf line is recovered: the line is dropped and refetched
  from memory, and the read returns the right tag without an error.

  A load reads every way of its set, and an uncorrectable error in a dirty way fails the access,
  so all the lines of the set are made clean first."""
  await setup_serving(tb)
  caps = {COVERED_BASE + k * 0x10: (0x1111 * (k + 1), int(k == 0 or k % 2 == 1)) for k in range(16)}
  await write_caps(tb, caps)
  # write the dirty leaf line back to memory, along with the lines that evict it
  await evict_leaf_line(tb, COVERED_BASE)
  # cycle reads over more lines of the set than it has ways, so that every line it holds was
  # brought in by a read (clean), ending with the line of the capabilities
  others = [COVERED_BASE + k * SET_STRIDE for k in range(1, EVICTING_ACCESSES + 1)]
  for _ in range(2):
    for addr in others + [COVERED_BASE]:
      r = await tb.driver.cpu_read(addr)
      assert r.resp == RESP_OKAY
  await read_caps(tb, caps)

  inject(tb, 2, caches=("leaf",), directory=False, seed=3)

  await read_caps(tb, caps)


@cocotb.skipif(not ECC, reason=NO_ECC_REASON)
@tb_test
async def lost_dirty_tags_do_not_reappear(tb):
  """A cleared tag whose dirty leaf line is lost to an uncorrectable error must not come back
  from the stale copy of the line in memory: a capability whose tag was cleared (by a data
  write) must never read as tagged."""
  await setup_serving(tb)
  addr = COVERED_BASE
  await write_caps(tb, {addr: (0xCAFE, 1)})
  # the tag (1) reaches the leaf table in memory
  await evict_leaf_line(tb, addr)
  # a data write clears the tag: the leaf line is refetched and dirty, with the tag cleared
  await write_caps(tb, {addr: (0xD00D, 0)})

  inject(tb, 2, caches=("leaf",), directory=False, seed=4)

  first = await tb.driver.cpu_read(addr)
  assert first.resp == RESP_SLVERR and first.user == 0, (
    f"uncorrectable error in a dirty line: resp {first.resp} tag {first.user}"
  )
  again = await tb.driver.cpu_read(addr)
  assert again.data == 0xD00D
  assert again.user == 0, "the cleared tag came back from the stale leaf line in memory"
