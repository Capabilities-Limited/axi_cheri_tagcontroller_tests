"""Bus errors on the tag table reads must reach the CPU as error responses with the tag cleared.

The covered region is 128 MiB. Its root table (4 KiB) is bigger than the 2 KiB root cache, so
zeroing at start leaves the first root lines only in memory, and a read of the first capability
has to fetch its root line from memory. The leaf table (1 MiB) is always cold at the start.
"""

import cocotb
from tb import tb_test
from tb.axi import BURST_INCR, RESP_DECERR, RESP_OKAY, RESP_SLVERR, Ax
from tb.scenarios import (
  GROUPING_FACTOR,
  LEAF_FLIT_CAPS,
  SmallLayout,
  configure_layout,
  leave_boot_state,
  wait_until_serving,
)

COVERED_BASE = 0x40000000
COVERED_TOP = 0x48000000
TABLE_BASE = 0x1000
# Leaf cache lines 512 KiB of covered address space apart map to the same set (see
# test_leaf_cancel), so writes at this stride evict the leaf line of the first tag.
SET_STRIDE = 0x80000
EVICTING_WRITES = 6
LINE_BYTES = 64  # error ranges are rounded up to this around a table line

DATA = 0x0123456789ABCDEF


class Env:
  """The first root table line, which zeroing writes back, and the first leaf line."""

  def __init__(self):
    self.root_line = 0
    self.leaf_line = TABLE_BASE


async def setup_serving(tb):
  """Serving over the layout above. The root line is not in the root cache after zeroing."""
  drv, mem = tb.driver, tb.mem
  await leave_boot_state(tb)

  await configure_layout(tb, SmallLayout(COVERED_BASE, COVERED_TOP, TABLE_BASE))

  mem.clear_log()
  await drv.cfg_write(0x008, 0x1)  # start
  await tb.tick(1)
  await wait_until_serving(tb)

  # The root table follows the leaf table, which holds one tag bit per 16-byte capability.
  env = Env()
  env.root_line = TABLE_BASE + (COVERED_TOP - COVERED_BASE) // 16 // 8
  assert any(w.addr & ~(LINE_BYTES - 1) == env.root_line for w in mem.wr.log), (
    "the root line was not written back to memory during zeroing"
  )
  mem.clear_log()
  return env


async def tag_first_cap_and_evict_leaf(tb):
  """Tag the first capability, then evict its leaf line, so the root bit is 1 and the leaf is
  only in memory."""
  assert (await tb.driver.cpu_write(COVERED_BASE, DATA, 1)).resp == RESP_OKAY
  for k in range(1, EVICTING_WRITES + 1):
    r = await tb.driver.cpu_write(COVERED_BASE + k * SET_STRIDE, DATA, 1)
    assert r.resp == RESP_OKAY, f"evicting write {k}"
  tb.mem.clear_log()


def read_touched(tb, line):
  """Whether a logged memory read overlaps any byte of the line."""
  return any(
    r.addr < line + LINE_BYTES and line < r.addr + ((r.len + 1) << r.size) for r in tb.mem.rd.log
  )


def is_error(resp):
  return resp in (RESP_SLVERR, RESP_DECERR)


async def read_burst(tb, addr, length):
  await tb.driver.cpu.ar(Ax(id=3, addr=addr, len=length, size=3, burst=BURST_INCR))
  return [await tb.driver.cpu.r() for _ in range(length + 1)]


@tb_test
async def root_table_read_error_propagates_to_read(tb):
  """A bus error fetching the root table line comes back to the CPU as an error response with
  the tag cleared, and the data from the data side is still delivered."""
  env = await setup_serving(tb)
  tb.mem.poke64(COVERED_BASE, DATA)
  tb.mem.inject_error(env.root_line, LINE_BYTES, RESP_SLVERR)

  r = await tb.driver.cpu_read(COVERED_BASE)

  assert read_touched(tb, env.root_line), "the root line was not fetched from memory"
  assert r.resp == RESP_SLVERR
  assert r.user == 0
  assert r.data == DATA, "data side was lost along with the tag error"


@tb_test
async def leaf_table_read_error_propagates_to_read(tb):
  """Same for the leaf table line, which is only fetched when the root bit is set. The tag that
  is in the table must not leak out alongside the error."""
  env = await setup_serving(tb)
  await tag_first_cap_and_evict_leaf(tb)
  tb.mem.inject_error(env.leaf_line, LINE_BYTES, RESP_SLVERR)

  r = await tb.driver.cpu_read(COVERED_BASE)

  assert read_touched(tb, env.leaf_line), "the leaf line was not fetched from memory"
  assert r.resp == RESP_SLVERR
  assert r.user == 0, "tag returned alongside a tag table error"
  assert r.data == DATA


@tb_test
async def tag_table_decerr_is_reported_as_error(tb):
  """A DECERR from the tag table reaches the CPU as an error, never as OKAY. The tag side may
  report it as SLVERR."""
  env = await setup_serving(tb)
  tb.mem.inject_error(env.root_line, LINE_BYTES, RESP_DECERR)

  r = await tb.driver.cpu_read(COVERED_BASE)

  assert read_touched(tb, env.root_line)
  assert is_error(r.resp), f"tag table DECERR was returned as resp {r.resp}"
  assert r.user == 0


@tb_test
async def error_on_any_refill_beat_propagates(tb):
  """The tag cache refills a line in several beats. An error on any one of them, not only the
  last, fails the access."""
  env = await setup_serving(tb)

  for beat in range(4):
    tb.mem.clear_errors()
    tb.mem.inject_error(env.root_line + beat * 8, 8, RESP_SLVERR)
    tb.mem.clear_log()

    r = await tb.driver.cpu_read(COVERED_BASE)

    assert read_touched(tb, env.root_line), f"beat {beat}: line not refetched"
    assert r.resp == RESP_SLVERR, f"error on refill beat {beat} was lost"
    assert r.user == 0, f"beat {beat}: tag not cleared"


@tb_test
async def data_error_wins_over_tag_error(tb):
  """When both sides fail, the data side's response code is kept and the tag is cleared."""
  env = await setup_serving(tb)
  tb.mem.inject_error(env.root_line, LINE_BYTES, RESP_SLVERR)
  tb.mem.inject_error(COVERED_BASE, 16, RESP_DECERR)

  r = await tb.driver.cpu_read(COVERED_BASE)

  assert read_touched(tb, env.root_line)
  assert r.resp == RESP_DECERR, "data side response was replaced by the tag side's"
  assert r.user == 0


@tb_test
@cocotb.parametrize(burst=["in_flit", "crossing"], table=["root", "leaf"])
async def tag_error_applies_to_every_burst_beat(tb, burst, table):
  """The memory answers the fetch of the burst's root or leaf table line with SLVERR.

  Every beat of the burst carries the error with the tag cleared, and the burst still ends with
  last. Once the memory recovers the same burst gets OKAY, so no lookup was left behind.
  - `in_flit`: four caps inside the first tag flit window (fewer if the flit is smaller), one
    tag lookup.
  - `crossing`: two caps on each side of the first window boundary, one tag lookup per flit.
    Both flits share a root table line and a leaf table line, so the error fails both, except a
    flit under a clear root bit, which needs no leaf: when the window boundary is also a root bit
    boundary (one flit per leaf line), the caps above it get OKAY and tag 0 even with `leaf`.
    On a DUT that only takes requests inside one window the crossing burst is refused before
    any table line is fetched, and this case fails.
  """
  env = await setup_serving(tb)
  if table == "leaf":
    await tag_first_cap_and_evict_leaf(tb)  # the root bit is set, so the leaf line is fetched
  line = env.root_line if table == "root" else env.leaf_line
  tb.mem.inject_error(line, LINE_BYTES, RESP_SLVERR)
  if burst == "in_flit":
    first, caps = 0, min(4, LEAF_FLIT_CAPS)
  else:
    first, caps = LEAF_FLIT_CAPS - 2, 4
  addr, length = COVERED_BASE + first * 16, 2 * caps - 1

  beats = await read_burst(tb, addr, length)
  assert read_touched(tb, line), f"the {table} line was not fetched from memory"
  assert len(beats) == length + 1
  for i, b in enumerate(beats):
    # Only cap 0 is tagged, so with `leaf` only the caps under its root bit fetch the leaf line.
    failed = table == "root" or (first + i // 2) < GROUPING_FACTOR
    assert b.resp == (RESP_SLVERR if failed else RESP_OKAY), f"beat {i} resp"
    assert b.user == 0, f"beat {i} tag"
    assert b.last == (1 if i == length else 0), f"beat {i} last"

  tb.mem.clear_errors()
  beats = await read_burst(tb, addr, length)
  for i, b in enumerate(beats):
    assert b.resp == RESP_OKAY, f"after recovery, beat {i} resp"
    assert b.user == (1 if table == "leaf" and first + i // 2 == 0 else 0), (
      f"after recovery, beat {i} tag"
    )


@tb_test
async def read_after_tag_error_is_unaffected(tb):
  """A failed tag lookup does not poison later ones. A read whose tag lines are fine gets OKAY
  and its real tag, and the failed address succeeds once the memory recovers."""
  env = await setup_serving(tb)
  await tag_first_cap_and_evict_leaf(tb)
  tb.mem.inject_error(env.leaf_line, LINE_BYTES, RESP_SLVERR)

  failed = await tb.driver.cpu_read(COVERED_BASE)
  assert failed.resp == RESP_SLVERR

  # Cap in a different 4 KiB page. Its root bit is 0 and it never touches the failed leaf line.
  other = await tb.driver.cpu_read(COVERED_BASE + 0x10000)
  assert other.resp == RESP_OKAY
  assert other.user == 0

  tb.mem.clear_errors()
  r = await tb.driver.cpu_read(COVERED_BASE)
  assert r.resp == RESP_OKAY, "address still fails after the tag memory recovered"
  assert r.user == 1, "tag lost after the tag memory recovered"
  assert r.data == DATA
