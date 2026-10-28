"""Writes in flight together: their tags, and how they reach the memory.

Each test starts with the memory shape set by the TAGCTRL_MEM_* variables and changes it as it
needs.
"""

import cocotb
from tb import tb_test
from tb.checks import expect_all_okay_b, tag_of
from tb.scenarios import CAP_DATA, GROUPING_FACTOR, LEAF_FLIT_CAPS, SmallLayout, bring_up_serving
from tb.traffic import burst_write, cap_write, mixed_tags


# Two single-cap writes back to back, the second to cap `second_cap`. Two hazards:
# - Same cap, set then clear: the clearing write can read a stale root bit of 0 while the setting
#   write has not written the root yet. It then skips its leaf write and the tag stays set.
# - Two tags set in one root group (256 caps, 4 KiB): each write synthesizes a zero leaf line when
#   its root bit reads 0, so the second can erase the first's tag. Cap 1 shares cap 0's flit,
#   cap LEAF_FLIT_CAPS is in the next flit of the same leaf line (a synthesized zero line rewrites
#   every flit), and cap 128 is in another leaf line under the same root bit.
# A longer memory read latency widens the gap between a write's root read and its root write.
@tb_test
@cocotb.parametrize(
  (
    ("second_cap", "first_tag", "second_tag", "latency"),
    [
      (0, 1, 0, 0),
      (0, 1, 0, 8),
      (0, 1, 0, 40),
      (0, 1, 1, 8),
      (1, 1, 1, 8),
      (LEAF_FLIT_CAPS, 1, 1, 0),
      (LEAF_FLIT_CAPS, 1, 1, 8),
      (128, 1, 1, 8),
    ],
  )
)
async def two_writes_in_flight(tb, second_cap, first_tag, second_tag, latency):
  """Two writes to cap 0 and cap `second_cap`, in flight together, leave the tags they wrote."""
  layout = await bring_up_serving(tb)
  tb.mem.rd.reconfigure(latency=latency)

  first, second = layout.cap(0), layout.cap(second_cap)
  writes = [
    cap_write(1, first, CAP_DATA, first_tag),
    cap_write(2, second, CAP_DATA + 1, second_tag),
  ]
  result = await tb.traffic.run(writes)
  expect_all_okay_b(result, writes)
  assert result.txns[1].accepted < min(t.done for t in result.txns), "writes did not overlap"
  if second_cap == 0:
    assert await tag_of(tb, first) == second_tag, "final tag"
  else:
    assert await tag_of(tb, first) == first_tag, "first tag erased by the second write"
    assert await tag_of(tb, second) == second_tag, "second tag"


@tb_test
async def writes_are_forwarded_to_memory_without_waiting_for_b(tb):
  """The controller forwards later writes to memory while the first B is outstanding.

  The memory takes up to four write bursts at once and holds each B for 40 cycles. The AW and W
  of every later data write must reach it before the first B. Tag table writes are ignored.
  """
  layout = await bring_up_serving(tb)
  tb.mem.wr.reconfigure(depth=4, servers=4, latency=40)
  tb.mem.clear_log()

  writes = [cap_write(1 + i, layout.cap(i), CAP_DATA + i, 0) for i in range(4)]
  expect_all_okay_b(await tb.traffic.run(writes), writes)

  data = [t for t in tb.mem.wr.log if layout.covered_base <= t.addr < layout.covered_top]
  assert len(data) == len(writes), f"{len(data)} data writes reached the memory"
  assert all(t.b_cycle >= 0 for t in data), "a data write never got its B"
  first_b = data[0].b_cycle
  for i, t in enumerate(data[1:], 1):
    assert t.aw_cycle < first_b, f"AW {i} at cycle {t.aw_cycle}, after the first B at {first_b}"
    assert t.beats[0][2] < first_b, (
      f"W {i} at cycle {t.beats[0][2]}, after the first B at {first_b}"
    )


# 128 MiB covered: zeroing writes its root table (4 KiB at the default grouping) through the 2 KiB
# root cache, so the cache ends full of dirty root lines and the first root lines are only in
# memory. A root lookup there misses and has to write a dirty line back first.
_COLD_ROOT_LAYOUT = SmallLayout(covered_base=0x4000_0000, covered_top=0x4800_0000)
# Covered bytes per root table line: 64 bytes of root bits, one root bit per GROUPING_FACTOR caps.
_ROOT_LINE_SPAN = 64 * 8 * GROUPING_FACTOR * 16
_STUCK_WRITES = 16  # more than the write scoreboard and the tag FIFO in front of it hold


@tb_test
@cocotb.parametrize(last=["cap", "long_burst", "long_burst_mid_flit"])
async def writes_behind_root_misses_with_write_backs_complete(tb, last):
  """Tagged writes whose root lookups miss, each miss needing a dirty root line written back,
  then one more write, all in flight together: they all complete and keep their tags.

  The first writes fill the write scoreboard and wait for their root lookups. The write-backs
  those need share the memory W channel with the last write, so the controller must not hold
  the last write's W beats at the memory waiting for room on the tag side.
  - `cap`: the last write is one cap, whose tag is handed on with its last beat.
  - `long_burst`: the last write is 2 KiB of tagged caps, whose tag flits are handed on along
    the burst. On a DUT that only takes requests inside one window it is refused, and this
    case fails.
  - `long_burst_mid_flit`: the same burst, starting one cap past a flit boundary. Every burst
    fragment then touches one tag flit more than its length covers, so a controller whose W
    beats wait for room on the tag side has less room per fragment.
  """
  layout = await bring_up_serving(tb, _COLD_ROOT_LAYOUT)
  tb.mem.rd.reconfigure(latency=40)  # slow misses, so the first writes are still stuck

  stuck = [layout.covered_base + k * _ROOT_LINE_SPAN for k in range(_STUCK_WRITES)]
  writes = [cap_write(1 + k % 8, a, CAP_DATA + k, 1) for k, a in enumerate(stuck)]
  last_addr = layout.covered_base + _STUCK_WRITES * _ROOT_LINE_SPAN
  if last == "long_burst_mid_flit":
    last_addr += 16
  if last == "cap":
    writes.append(cap_write(9, last_addr, CAP_DATA, 1))
  else:
    writes.append(burst_write(9, last_addr, CAP_DATA, mixed_tags(128)))
  result = await tb.traffic.run(writes, max_cycles=50000)
  expect_all_okay_b(result, writes)

  for k, a in enumerate(stuck):
    assert await tag_of(tb, a) == 1, f"tag of stuck write {k}"
  tags = [1] if last == "cap" else mixed_tags(128)
  for i, tag in enumerate(tags):
    assert await tag_of(tb, last_addr + 16 * i) == tag, f"tag of cap {i} of the last write"
