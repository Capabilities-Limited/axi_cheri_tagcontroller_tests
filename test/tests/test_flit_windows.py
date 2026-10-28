"""Requests against the tag flit windows: inside one, at its edges, and across several.

A leaf flit holds the tags of LEAF_FLIT_CAPS caps, and those caps form a window. Requests that
cross a window boundary are legal AXI. A lookup engine that only takes requests inside one window
answers them with DECERR, and the crossing tests fail. One that takes them allocates one
scoreboard entry per window and holds the request until all are allocated.
"""

import cocotb
from tb import tb_test
from tb.axi import RESP_OKAY
from tb.checks import (
  expect_all_okay_b,
  expect_burst,
  expect_burst_beats,
  expect_caps_one_by_one,
  tag_of,
)
from tb.scenarios import (
  BOUNDARY_CAPS,
  GROUPING_FACTOR,
  LEAF_FLIT_CAPS,
  SmallLayout,
  boundary_cap,
  bring_up_serving,
)
from tb.traffic import burst_read, burst_write, cap_read, cap_write, mixed_tags

# ---- one request at a time ----

DATA = 0x7000


async def write_and_read_back(tb, layout, first, caps, tags=None):
  """Write `caps` caps from cap `first` as one burst (with `mixed_tags` unless given `tags`),
  then read them back."""
  tags = tags or mixed_tags(caps)
  w = burst_write(1, layout.cap(first), DATA, tags)
  expect_all_okay_b(await tb.traffic.run([w]), [w])

  await expect_caps_one_by_one(tb, layout, first, DATA, tags)
  result = await tb.traffic.run([burst_read(2, layout.cap(first), caps)])
  assert not result.timed_out, "read did not complete"
  assert len(result.r) == 2 * caps, f"{len(result.r)} beats"
  beats = range(2 * caps)  # two beats per capability, both with its tag
  expect_burst_beats(result.r, 0, 2, [DATA + i for i in beats], [tags[i // 2] for i in beats])

  for neighbour in (first - 1, first + caps):
    if neighbour >= 0:
      assert await tag_of(tb, layout.cap(neighbour)) == 0, f"cap {neighbour}"


@tb_test
@cocotb.parametrize(boundary=["in_flit", *BOUNDARY_CAPS])
async def burst_across_boundary(tb, boundary):
  """A burst with mixed tags across `boundary`, written as one request.

  It is read back one cap at a time, which checks the stored tags, then as one burst. The caps
  on either side stay untagged.
  - `in_flit`: every cap of the first window, crossing no window boundary. With a flit of more
    than 8 caps this checks the tags past the first 8, which a wrongly sized tag RAM access loses.
  - `flit`, `two_kib`, `root`: two caps on each side of that boundary in BOUNDARY_CAPS. `root`
    exists only when a root bit covers less than 4 KiB: the burst then spans two root bits and
    two leaf lines.
  """
  layout = await bring_up_serving(tb)
  if boundary == "in_flit":
    await write_and_read_back(tb, layout, 0, LEAF_FLIT_CAPS)
  else:
    await write_and_read_back(tb, layout, boundary_cap(layout, boundary) - 2, 4)


@tb_test
@cocotb.parametrize(
  (("before", "after"), [(1, 1), (2, 1), (3, 1), (1, 2), (1, 3), (2, 2)]),
  boundary=[b for b in BOUNDARY_CAPS if b != "two_kib"],
)
async def tagged_burst_split_across_flit_boundary(tb, before, after, boundary):
  """A burst of tagged caps, `before` of them below `boundary` and `after` above, keeps every
  tag. Read back as in `burst_across_boundary`. `root` (only when a root bit covers less than
  4 KiB) puts the two flits under two root bits and in two leaf lines."""
  assert before <= LEAF_FLIT_CAPS, f"{before} caps do not fit below the boundary"
  layout = await bring_up_serving(tb)
  caps = before + after
  await write_and_read_back(tb, layout, boundary_cap(layout, boundary) - before, caps, [1] * caps)


# The longest burst of 8-byte beats, 2 KiB, from half a root bit in (at most cap 128, so that it
# ends inside the first 4 KiB page). With a root bit of 1 KiB it spans three root bits.
_LONG_CAPS = 128
_LONG_FIRST = min(GROUPING_FACTOR // 2, 4096 // 16 - _LONG_CAPS)


# 128 MiB covered: the root table (4 KiB at the default grouping) is bigger than the 2 KiB root
# cache, so zeroing leaves the first root lines only in memory (as in test_tag_errors).
_COLD_ROOT_LAYOUT = SmallLayout(covered_base=0x4000_0000, covered_top=0x4800_0000)


@tb_test
@cocotb.parametrize(roots=["clear", "set"], root_cache=["hit", "miss"])
async def long_burst_across_root_bits(tb, roots, root_cache):
  """A 2 KiB write burst with mixed tags, over many tag flits under each root bit it touches
  (several root bits when one covers less than 2 KiB), keeps every tag it wrote.

  - `clear`: every root bit is clear before, so each leaf line the burst touches is synthesized.
  - `set`: the caps just below and just above the burst are tagged first, so the root bits under
    its first and last caps are set, and those caps must keep their tags.
  - `root_cache=miss`: the first root lookups miss the root cache, so they take a memory round
    trip, and the lookups of the later tag flits of the burst come while they are outstanding.
  It is read back one cap at a time, then as one burst.
  """
  layout = await bring_up_serving(tb, _COLD_ROOT_LAYOUT if root_cache == "miss" else None)
  first, caps = _LONG_FIRST, _LONG_CAPS
  below, above = first - 1, first + caps
  if roots == "set":
    for n in (below, above):
      w = cap_write(1, layout.cap(n), DATA + n, 1)
      expect_all_okay_b(await tb.traffic.run([w]), [w])

  tags = mixed_tags(caps)
  w = burst_write(1, layout.cap(first), DATA, tags)
  expect_all_okay_b(await tb.traffic.run([w]), [w])

  await expect_caps_one_by_one(tb, layout, first, DATA, tags)
  result = await tb.traffic.run([burst_read(2, layout.cap(first), caps)])
  assert not result.timed_out, "read did not complete"
  beats = range(2 * caps)
  expect_burst_beats(result.r, 0, 2, [DATA + i for i in beats], [tags[i // 2] for i in beats])
  for n in (below, above):
    want = 1 if roots == "set" else 0
    assert await tag_of(tb, layout.cap(n)) == want, f"cap {n}, next to the burst"


@tb_test
async def writes_at_flit_window_edges_set_their_own_tags(tb):
  """A write of 1, 2 or 4 caps at the start or end of a tag flit window sets its own tags, and
  not those of the caps just before and after it. Windows 0, 1 and 3, at the built flit width.
  """
  for window in (0, 1, 3):
    for caps in (1, 2, 4):
      if caps > LEAF_FLIT_CAPS:
        continue
      for at_end in (False, True):
        if at_end and caps == LEAF_FLIT_CAPS:  # the whole window, the same as the start case
          continue
        start = window * LEAF_FLIT_CAPS + (LEAF_FLIT_CAPS - caps if at_end else 0)
        if start + caps > SmallLayout().covered_caps:  # past the covered region
          continue
        where = (
          f"{caps} caps at cap {start} (flit {LEAF_FLIT_CAPS} caps, window {window}, "
          f"{'end' if at_end else 'start'})"
        )
        layout = await bring_up_serving(tb)
        w = burst_write(1, layout.cap(start), 0x7000, [1] * caps)
        expect_all_okay_b(await tb.traffic.run([w]), [w])

        await expect_burst(tb, 1, layout.cap(start), 0x7000, caps, 1)
        for neighbour in (start - 1, start + caps):
          if neighbour < 0:
            continue
          r = await tb.traffic.run([burst_read(2, layout.cap(neighbour), 1)])
          assert not r.timed_out, f"{where}: neighbour read did not complete"
          assert len(r.r) == 2, f"{where}: neighbour read {len(r.r)} beats"
          assert r.r[0].user == 0, f"{where}: cap {neighbour} beat 0"
          assert r.r[1].user == 0, f"{where}: cap {neighbour} beat 1"


# ---- several requests in flight ----


@tb_test
async def pipelined_straddling_writes_get_one_b_each(tb):
  """Straddling writes with single-cap writes between them, all outstanding together, at read
  latencies 0, 8 and 40. Each write gets exactly one B, in order, and every tag reads back."""
  for latency in (0, 8, 40):
    layout = await bring_up_serving(tb)
    tb.mem.rd.reconfigure(latency=latency)

    first_a = LEAF_FLIT_CAPS - 2
    single = 2 * LEAF_FLIT_CAPS + 1
    first_b = 4 * LEAF_FLIT_CAPS - 1
    tags_a = mixed_tags(4)
    tags_b = mixed_tags(3)
    writes = [
      burst_write(1, layout.cap(first_a), 0x1000, tags_a),
      cap_write(2, layout.cap(single), 0x2000, 1),
      burst_write(3, layout.cap(first_b), 0x3000, tags_b),
      cap_write(4, layout.cap(0), 0x4000, 1),
    ]
    expect_all_okay_b(await tb.traffic.run(writes), writes)

    await expect_caps_one_by_one(tb, layout, first_a, 0x1000, tags_a)
    await expect_caps_one_by_one(tb, layout, first_b, 0x3000, tags_b)
    where = f"read latency {latency}"
    assert await tag_of(tb, layout.cap(single)) == 1, f"{where}: single cap"
    assert await tag_of(tb, layout.cap(0)) == 1, f"{where}: cap 0"


@tb_test
async def straddling_writes_overwrite_tags_on_both_sides(tb):
  """Straddling writes that clear set tags (across cap 64) and set clear ones (across cap 128),
  with a write inside one flit queued behind. Caps 64 and 128 are window boundaries for any flit
  of at most 64 caps.
  """
  layout = await bring_up_serving(tb)

  # Tag caps 62..65 with two bursts that each stay inside one flit.
  for w in (
    burst_write(1, layout.cap(62), 0x1000, [1, 1]),
    burst_write(2, layout.cap(64), 0x2000, [1, 1]),
  ):
    expect_all_okay_b(await tb.traffic.run([w]), [w])

  clear_tags = [0, 0, 0, 0]
  set_tags = [1, 1, 1, 1]
  writes = [
    burst_write(7, layout.cap(62), 0xBAD0, clear_tags),
    burst_write(8, layout.cap(126), 0xBAD1 + 0x100, set_tags),
    burst_write(9, layout.cap(0), 0x9000, [1, 1]),
  ]
  expect_all_okay_b(await tb.traffic.run(writes), writes)

  await expect_caps_one_by_one(tb, layout, 62, 0xBAD0, clear_tags)
  await expect_caps_one_by_one(tb, layout, 126, 0xBAD1 + 0x100, set_tags)
  await expect_caps_one_by_one(tb, layout, 0, 0x9000, [1, 1])


# A burst from cap LEAF_FLIT_CAPS - 1 across three whole windows needs this many caps.
_SPAN_CAPS = 3 * LEAF_FLIT_CAPS + 2


@cocotb.skipif(
  _SPAN_CAPS > 128, reason=f"{_SPAN_CAPS} caps do not fit in one burst of 64-bit beats"
)
@tb_test
@cocotb.parametrize(tagged_by=["cap_writes", "burst"])
async def request_spanning_more_flits_than_scoreboard_entries(tb, tagged_by):
  """A burst from the last cap of window 0 to the first of window 4 spans five windows, one more
  than the scoreboard has entries, so it must wait for entries to retire.

  The caps are tagged by single-cap writes (`cap_writes`, so only the read spans the windows), or
  by one burst write with a tagged single-cap write queued behind it (`burst`). They are read
  back as one burst with a single-cap read queued behind it.
  """
  caps = _SPAN_CAPS
  layout = await bring_up_serving(tb)

  first = LEAF_FLIT_CAPS - 1
  after = layout.cap(first + caps)
  tags = mixed_tags(caps)
  if tagged_by == "cap_writes":
    for i in range(caps):
      r = await tb.driver.cpu_write(layout.cap(first + i), 0x3000 + 2 * i, tags[i])
      assert r.resp == RESP_OKAY, f"write of cap {first + i}"
    after_tag = 0
  else:
    writes = [burst_write(1, layout.cap(first), 0x3000, tags), cap_write(2, after, 0xAAAA, 1)]
    expect_all_okay_b(await tb.traffic.run(writes), writes)
    after_tag = 1

  result = await tb.traffic.run([burst_read(3, layout.cap(first), caps), cap_read(4, after)])
  assert not result.timed_out, "reads did not complete"
  assert len(result.r) == 2 * caps + 1, f"{len(result.r)} beats"
  for i in range(2 * caps):
    assert result.r[i].id == 3, f"beat {i} id"
    assert result.r[i].resp == RESP_OKAY, f"beat {i} resp"
    if tagged_by == "burst":  # a single-cap write leaves the cap's second beat unwritten
      assert result.r[i].data == 0x3000 + i, f"beat {i} data"
    assert result.r[i].user == tags[i // 2], f"cap {i // 2}"
  assert result.r[2 * caps].id == 4, "last read id"
  assert result.r[2 * caps].user == after_tag, "last read tag"
