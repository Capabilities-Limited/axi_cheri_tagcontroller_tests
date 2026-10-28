"""Read bursts and their tags: each burst returns its own tag bits, whatever is queued around it.

The R unit pairs each tagged read burst with the tag response of its lookup. These tests queue
tagged, untagged and flit-crossing reads together, at several memory latencies, and check that
every beat carries its own data and tag. The crossing reads fail on a DUT that only takes
requests inside one tag flit window.
"""

import itertools

import cocotb
from tb import tb_test
from tb.axi import RESP_OKAY
from tb.checks import (
  check_read_ordering,
  expect_all_okay_b,
  expect_burst_beats,
  expect_crossing_burst,
  expect_okay_burst,
)
from tb.scenarios import (
  BOUNDARY_CAPS,
  CAP_DATA,
  LEAF_FLIT_CAPS,
  UNTAGGED_BASE,
  boundary_cap,
  bring_up_serving,
)
from tb.traffic import burst_read, burst_write, cap_read


@tb_test
async def pipelined_same_address_reads_keep_order_and_ids(tb):
  """Reads to one address with different IDs come back in order, with the right ID, data and
  tag."""
  layout = await bring_up_serving(tb)

  tagged, untagged = layout.cap(2), layout.cap(3)
  assert (await tb.driver.cpu_write(tagged, CAP_DATA, 1)).resp == RESP_OKAY
  assert (await tb.driver.cpu_write(untagged, CAP_DATA + 1, 0)).resp == RESP_OKAY

  for latency in (0, 12):
    tb.mem.rd.reconfigure(latency=latency)
    reads = [
      cap_read(5, tagged),
      cap_read(9, tagged),
      cap_read(17, untagged),
      cap_read(33, tagged),
      cap_read(2, untagged),
      cap_read(60, tagged),
    ]
    result = await tb.traffic.run(reads)
    assert not result.timed_out, f"latency {latency}: reads did not complete"
    assert len(result.r) == len(reads), f"latency {latency}: {len(result.r)} beats"
    for i, read in enumerate(reads):
      is_tagged = read.addr == tagged
      where = f"latency {latency}, R {i}"
      assert result.r[i].id == read.id, f"{where}: id"
      assert result.r[i].resp == RESP_OKAY, f"{where}: resp"
      assert result.r[i].data == (CAP_DATA if is_tagged else CAP_DATA + 1), f"{where}: data"
      assert result.r[i].user == (1 if is_tagged else 0), f"{where}: tag"


# ---- interleaved tagged and untagged bursts ----


async def run_interleaved_bursts(
  tb, pipelined_writes, pipelined_reads, read_queue_depth=0, read_latency=0
):
  """Write, then read, six bursts alternating between the covered and the untagged region.

  Every beat must carry its cap's tag, and 0 in the untagged region. `pipelined_writes` and
  `pipelined_reads` send each phase all at once instead of one request at a time. For the reads
  only, a nonzero `read_queue_depth` lets the memory accept that many more ARs while it serves a
  burst, and a nonzero `read_latency` delays the first R beat.
  """
  layout = await bring_up_serving(tb)

  # id, address, seed, tags, covered
  bursts = [
    (1, layout.cap(0), 0x1000, [1, 0, 1, 1], True),
    (2, UNTAGGED_BASE, 0x2000, [1, 1, 0, 1], False),
    (3, layout.cap(8), 0x3000, [0, 1, 1, 0], True),
    (4, UNTAGGED_BASE + 0x100, 0x4000, [0, 1, 0, 1], False),
    (5, layout.cap(16), 0x5000, [1, 1, 1, 1], True),
    (6, UNTAGGED_BASE + 0x200, 0x6000, [1, 0, 0, 0], False),
  ]
  writes = [burst_write(id_, addr, seed, tags) for id_, addr, seed, tags, _ in bursts]
  reads = [burst_read(id_, addr, len(tags)) for id_, addr, _, tags, _ in bursts]
  if pipelined_writes:
    expect_all_okay_b(await tb.traffic.run(writes), writes)
  else:
    for write in writes:
      expect_all_okay_b(await tb.traffic.run([write]), [write])

  changes = {}
  if read_queue_depth:
    changes["depth"] = 1 + read_queue_depth
  if read_latency:
    changes["latency"] = read_latency
  tb.mem.rd.reconfigure(**changes)
  if pipelined_reads:
    result = await tb.traffic.run(reads)
    timed_out, r = result.timed_out, result.r
  else:
    timed_out, r = False, []
    for read in reads:
      one = await tb.traffic.run([read])
      timed_out |= one.timed_out
      r += one.r
  assert not timed_out, "reads did not complete"
  beat = 0
  for id_, _, seed, tags, covered in bursts:
    for i in range(2 * len(tags)):
      assert beat < len(r), f"burst id {id_} beat {i}: missing"
      where = f"burst id {id_} beat {i}"
      assert r[beat].id == id_, f"{where}: id"
      assert r[beat].resp == RESP_OKAY, f"{where}: resp"
      assert r[beat].data == seed + i, f"{where}: data"
      assert r[beat].user == (tags[i // 2] if covered else 0), f"{where}: tag"
      assert r[beat].last == int(i + 1 == 2 * len(tags)), f"{where}: last"
      beat += 1
  assert len(r) == beat, f"{len(r)} beats, expected {beat}"


@tb_test
@cocotb.parametrize(
  (
    ("pipelined_writes", "pipelined_reads", "read_queue_depth", "read_latency"),
    [(False, False, 0, 0), (True, False, 0, 0), (False, True, 0, 0), (False, True, 6, 8)],
  )
)
async def interleaved_tagged_and_untagged_bursts(
  tb, pipelined_writes, pipelined_reads, read_queue_depth, read_latency
):
  """Six bursts alternating between the covered and the untagged region.

  The first row, with nothing pipelined, is the control. In the last row the memory takes six
  more ARs while it serves a burst and returns each first beat after 8 cycles, so several read
  bursts are in flight at once.
  """
  await run_interleaved_bursts(
    tb, pipelined_writes, pipelined_reads, read_queue_depth, read_latency
  )


@tb_test
async def pipelined_tagged_read_then_untagged_read_keeps_tags(tb):
  """A tagged read burst queued before an untagged one keeps its own tags.

  The R unit once took the tagged flag from the next queued descriptor instead of the current
  one, so the tagged burst got all-zero tags.
  """
  layout = await bring_up_serving(tb)

  writes = [
    burst_write(1, layout.cap(0), 0x1000, [1, 1, 1, 1]),
    burst_write(2, UNTAGGED_BASE, 0x2000, [0, 0, 0, 0]),
  ]
  for write in writes:
    expect_all_okay_b(await tb.traffic.run([write]), [write])

  result = await tb.traffic.run([burst_read(1, layout.cap(0), 4), burst_read(2, UNTAGGED_BASE, 4)])
  assert not result.timed_out, "reads did not complete"
  assert len(result.r) == 16, f"{len(result.r)} beats"
  for i in range(8):
    assert result.r[i].id == 1, f"beat {i} id"
    assert result.r[i].user == 1, f"tagged burst, beat {i}"
  for i in range(8, 16):
    assert result.r[i].id == 2, f"beat {i} id"
    assert result.r[i].user == 0, f"untagged burst, beat {i}"


@tb_test
async def pipelined_tagged_reads_in_different_words_around_untagged_reads(tb):
  """Tagged reads in different tag words with short untagged reads between them, at several
  memory latencies.

  Each tagged burst must get its own tag word, whenever the tag responses arrive. A response
  taken by an untagged burst, or by the wrong tagged burst, shows up as wrong tags or a hang.
  """
  layout = await bring_up_serving(tb)

  # id, address, seed, tags, covered
  t1 = (1, layout.cap(0), 0x1000, [1, 1, 1, 1], True)  # tag word 0
  t3 = (3, layout.cap(192), 0x3000, [1, 0, 1, 0], True)  # tag word 3
  t4 = (4, layout.cap(320), 0x4000, [0, 1, 1, 1], True)  # tag word 5
  u2 = (2, UNTAGGED_BASE, 0x2000, [0, 0], False)
  for id_, addr, seed, tags, _ in (t1, t3, t4, u2):
    w = burst_write(id_, addr, seed, tags)
    expect_all_okay_b(await tb.traffic.run([w]), [w])

  for latency in (0, 1, 2, 4, 8, 16, 32):
    tb.mem.rd.reconfigure(latency=latency)
    order = [t1, u2, t3, u2, t4, u2, t1, t3]
    reads = [burst_read(id_, addr, len(tags)) for id_, addr, _, tags, _ in order]
    result = await tb.traffic.run(reads)
    assert not result.timed_out, f"read latency {latency}: reads did not complete"
    beat = 0
    for id_, _, seed, tags, covered in order:
      n = 2 * len(tags)
      beat_tags = [tags[i // 2] if covered else 0 for i in range(n)]
      expect_burst_beats(result.r, beat, id_, [seed + i for i in range(n)], beat_tags)
      beat += n
    assert len(result.r) == beat, f"read latency {latency}: {len(result.r)} beats, expected {beat}"


@tb_test
async def pipelined_untagged_read_does_not_drop_a_later_tag_response(tb):
  """A long tagged burst, a short untagged read, then a tagged read in another tag word.

  The memory accepts the later ARs while the long burst streams, so the last read's tag
  response arrives before the untagged read starts. The untagged read must not use it up.
  """
  layout = await bring_up_serving(tb)

  # Caps 0..15 as four 4-cap bursts, only caps 0..3 tagged. The long burst reads from cap 0 and
  # stays inside one tag flit, so its lengths are capped at LEAF_FLIT_CAPS.
  for j in range(4):
    tag = 1 if j == 0 else 0
    w = burst_write(1, layout.cap(4 * j), 0x1000 * (j + 1), [tag] * 4)
    expect_all_okay_b(await tb.traffic.run([w]), [w])
  w3 = burst_write(3, layout.cap(192), 0x9000, [1, 0, 1, 0])  # tag word 3
  wu = burst_write(2, UNTAGGED_BASE, 0xA000, [0])
  expect_all_okay_b(await tb.traffic.run([w3]), [w3])
  expect_all_okay_b(await tb.traffic.run([wu]), [wu])

  tb.mem.rd.reconfigure(depth=5)  # the burst being served plus 4 more ARs
  for t1_caps in (4, 8, 16):
    if t1_caps > LEAF_FLIT_CAPS:
      continue
    for latency in (0, 6):
      tb.mem.rd.reconfigure(latency=latency)
      case = f"{t1_caps} caps, read latency {latency}"
      result = await tb.traffic.run(
        [
          burst_read(1, layout.cap(0), t1_caps),
          burst_read(2, UNTAGGED_BASE, 1),
          burst_read(3, layout.cap(192), 4),
        ],
        max_cycles=5000,
      )
      assert not result.timed_out, f"{case}: reads did not complete"
      t1_beats = 2 * t1_caps
      assert len(result.r) == t1_beats + 2 + 8, f"{case}: {len(result.r)} beats"
      for k in range(t1_beats):
        r = result.r[k]
        assert r.id == 1, f"{case}: beat {k} id"
        assert r.data == 0x1000 * (k // 8 + 1) + k % 8, f"{case}: beat {k} data"
        assert r.user == (1 if k < 8 else 0), f"{case}: tagged burst, beat {k}"
      for k in range(2):
        r = result.r[t1_beats + k]
        assert r.id == 2, f"{case}: untagged burst, beat {k} id"
        assert r.user == 0, f"{case}: untagged burst, beat {k}"
      t3_tags = [1, 0, 1, 0]
      for k in range(8):
        r = result.r[t1_beats + 2 + k]
        assert r.id == 3, f"{case}: last burst, beat {k} id"
        assert r.data == 0x9000 + k, f"{case}: last burst, beat {k} data"
        assert r.user == t3_tags[k // 2], f"{case}: last burst, beat {k}"


@tb_test
async def tagged_reads_separated_by_idle_gaps_keep_their_tags(tb):
  """Tagged reads in different tag words, one at a time, with idle pauses of 0 to 40 cycles.

  An idle R unit must not use up a tag response. A read's tag response cannot arrive before its
  own descriptor, so this cannot hit that window directly; it checks that no pause length breaks
  the pairing.
  """
  layout = await bring_up_serving(tb)

  bursts = [
    (1, layout.cap(0), 0x1000, [1, 1, 1, 1]),
    (3, layout.cap(192), 0x3000, [1, 0, 1, 0]),
    (4, layout.cap(320), 0x4000, [0, 1, 1, 1]),
  ]
  for id_, addr, seed, tags in bursts:
    w = burst_write(id_, addr, seed, tags)
    expect_all_okay_b(await tb.traffic.run([w]), [w])

  gap = 0
  while gap <= 40:
    for id_, addr, _, tags in bursts:
      result = await tb.traffic.run([burst_read(id_, addr, len(tags))])
      assert not result.timed_out, f"gap {gap}: read did not complete"
      assert len(result.r) == 2 * len(tags), f"gap {gap}: {len(result.r)} beats"
      for i, r in enumerate(result.r):
        assert r.user == tags[i // 2], f"gap {gap}: burst id {id_} beat {i}"
      await tb.tick(gap)
    gap += 1 if gap < 16 else 8


# ---- reads that cross a tag flit window ----


async def read_crossing_burst_and_two_more(tb):
  """Read caps 60..67, across cap 64, then two tagged bursts in other tag words. Returns
  (timed_out, crossing, next, last), the tags of each burst's beats."""
  layout = await bring_up_serving(tb)
  for w in (
    burst_write(1, layout.cap(60), 0x100, [1, 1, 1, 1]),
    burst_write(2, layout.cap(64), 0x200, [1, 1, 1, 1]),
    burst_write(3, layout.cap(192), 0x300, [1, 0, 1, 0]),
    burst_write(4, layout.cap(320), 0x400, [0, 1, 1, 1]),
  ):
    expect_all_okay_b(await tb.traffic.run([w]), [w])
  result = await tb.traffic.run(
    [
      burst_read(5, layout.cap(60), 8),
      burst_read(3, layout.cap(192), 4),
      burst_read(4, layout.cap(320), 4),
    ],
    max_cycles=3000,
  )
  crossing, nxt, last = [], [], []
  for i, r in enumerate(result.r):
    (crossing if i < 16 else nxt if i < 24 else last).append(r.user)
  return result.timed_out, crossing, nxt, last


@tb_test
async def read_crossing_tag_word_does_not_disturb_next_bursts(tb):
  """The bursts queued behind a crossing read get their own tags, not the crossing read's.

  This must hold even on a DUT that refuses the crossing read with DECERR, so it is separate
  from the next test.
  """
  timed_out, _, nxt, last = await read_crossing_burst_and_two_more(tb)
  assert not timed_out, "reads did not complete"
  assert nxt == [1, 1, 0, 0, 1, 1, 0, 0], "tags of the burst after the crossing read"
  assert last == [0, 0, 1, 1, 1, 1, 1, 1], "tags of the last burst"


@tb_test
async def read_crossing_tag_word_returns_tags(tb):
  """A tagged burst across a tag flit window returns the tags on both sides."""
  timed_out, crossing, _, _ = await read_crossing_burst_and_two_more(tb)
  assert not timed_out, "reads did not complete"
  assert crossing == [1] * 16, "tags of the crossing burst"


@tb_test
@cocotb.parametrize(boundary=["one_kib", *(b for b in BOUNDARY_CAPS if b != "flit")])
async def crossing_read_returns_tags_of_both_flits(tb, boundary):
  """A tagged read of two caps on each side of a flit window boundary returns their data and
  tags, alone and with reads queued behind it.

  The caps are written by bursts that each stay inside one flit, so only the read crosses. The
  boundary is cap 64 (`one_kib`), cap 128 (`two_kib`), or the first root bit boundary (`root`,
  when a root bit covers less than 4 KiB): window boundaries for any flit of at most 64 caps.
  """
  layout = await bring_up_serving(tb)
  b = 64 if boundary == "one_kib" else boundary_cap(layout, boundary)
  for w in (
    burst_write(1, layout.cap(b - 2), 0x1000, [1, 1]),
    burst_write(2, layout.cap(b), 0x2000, [1, 1]),
  ):
    expect_all_okay_b(await tb.traffic.run([w]), [w])

  crossing = burst_read(7, layout.cap(b - 2), 4)
  before = burst_read(1, layout.cap(b - 2), 2)
  after = burst_read(2, layout.cap(b), 2)

  # Alone.
  result = await tb.traffic.run([crossing])
  assert not result.timed_out, "read did not complete"
  assert len(result.r) == 8, f"alone: {len(result.r)} beats"
  expect_crossing_burst(result.r, 0, 7, 0x1000, 0x2000)

  # With reads queued behind it, and a second crossing read in the middle.
  result = await tb.traffic.run([crossing, before, crossing, after, before])
  assert not result.timed_out, "reads did not complete"
  assert len(result.r) == 8 + 4 + 8 + 4 + 4, f"queued: {len(result.r)} beats"
  expect_crossing_burst(result.r, 0, 7, 0x1000, 0x2000)
  expect_okay_burst(result.r, 8, 4, 1, 0x1000, 1)
  expect_crossing_burst(result.r, 12, 7, 0x1000, 0x2000)
  expect_okay_burst(result.r, 20, 4, 2, 0x2000, 1)
  expect_okay_burst(result.r, 24, 4, 1, 0x1000, 1)


@tb_test
async def crossing_read_then_untagged_read_then_tagged_read(tb):
  """A crossing read, an untagged read, then a tagged read, each with its own tags. The crossing
  read takes two tag responses and the untagged one none."""
  layout = await bring_up_serving(tb)
  for w in (
    burst_write(3, layout.cap(192), 0x3000, [1, 0]),
    burst_write(2, UNTAGGED_BASE, 0x2000, [0, 0]),
    burst_write(1, layout.cap(62), 0x1000, [1, 1]),
  ):
    expect_all_okay_b(await tb.traffic.run([w]), [w])

  for latency in (0, 8):
    tb.mem.rd.reconfigure(latency=latency)
    result = await tb.traffic.run(
      [
        burst_read(7, layout.cap(62), 4),
        burst_read(2, UNTAGGED_BASE, 2),
        burst_read(3, layout.cap(192), 2),
      ],
    )
    where = f"read latency {latency}"
    assert not result.timed_out, f"{where}: reads did not complete"
    assert len(result.r) == 8 + 4 + 4, f"{where}: {len(result.r)} beats"
    expect_crossing_burst(result.r, 0, 7, 0x1000, None)
    expect_okay_burst(result.r, 8, 4, 2, 0x2000, 0)
    expect_burst_beats(result.r, 12, 3, [0x3000 + i for i in range(4)], [1, 1, 0, 0])


# ---- read orderings ----

# X is a crossing read, U an untagged read, L a tagged read inside one flit. Every ordering of 2
# or 3 reads is one test case.
_KINDS = "XUL"
_ORDERINGS = ["".join(k) for n in (2, 3) for k in itertools.product(_KINDS, repeat=n)]


@tb_test
@cocotb.parametrize(ordering=_ORDERINGS)
async def read_ordering(tb, ordering):
  """Reads in the given order each return their own beats."""
  await check_read_ordering(tb, tuple(ordering))
