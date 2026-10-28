"""Checks shared by the tests.

The burst checks compare read beats with the data and tags written. `Shadow` and `check_txns`
check every transaction of a `tb.traffic` run against the expected contents.
"""

from .axi import RESP_OKAY
from .scenarios import UNTAGGED_BASE, bring_up_serving
from .traffic import BEAT_BYTES, CAP_BYTES, WRITE, burst_read, burst_write


async def tag_of(tb, cap_addr):
  r = await tb.driver.cpu_read(cap_addr)
  assert r.resp == RESP_OKAY, f"read of cap at {cap_addr:#x} not OKAY"
  return r.user


def expect_all_okay_b(result, writes):
  assert not result.timed_out, "writes did not complete"
  assert len(result.b) == len(writes), f"{len(result.b)} B beats for {len(writes)} writes"
  for i, write in enumerate(writes):
    assert result.b[i].id == write.id, f"B {i} id"
    assert result.b[i].resp == RESP_OKAY, f"B {i} resp"


async def expect_burst(tb, id, addr, seed, caps, tag):
  """Read `caps` capabilities at `addr` and check data (seed + beat) and the tag of every beat."""
  result = await tb.traffic.run([burst_read(id, addr, caps)])
  where = f"read of {caps} caps at {addr:#x}"
  assert not result.timed_out, f"{where}: read did not complete"
  assert len(result.r) == 2 * caps, f"{where}: {len(result.r)} beats"
  for i, r in enumerate(result.r):
    assert r.resp == RESP_OKAY, f"{where}: beat {i} resp"
    assert r.data == seed + i, f"{where}: beat {i} data"
    assert r.user == tag, f"{where}: beat {i} tag"


async def expect_caps_one_by_one(tb, layout, first_cap, seed, tags):
  """Read every capability of a burst on its own, so only the stored tags are checked."""
  for i, tag in enumerate(tags):
    await expect_burst(tb, 1, layout.cap(first_cap + i), seed + 2 * i, 1, tag)


def expect_burst_beats(r, first, id, data, tags):
  """The beats from `first` are one OKAY burst with this id, data and tag per beat."""
  assert first + len(data) <= len(r), f"burst id {id}: only {len(r)} beats"
  for i in range(len(data)):
    where = f"burst id {id} beat {i}"
    assert r[first + i].id == id, f"{where}: id"
    assert r[first + i].resp == RESP_OKAY, f"{where}: resp"
    assert r[first + i].data == data[i], f"{where}: data"
    assert r[first + i].user == tags[i], f"{where}: tag"
    assert r[first + i].last == int(i + 1 == len(data)), f"{where}: last"


def expect_crossing_burst(r, first, id, lo, hi):
  """The 8 beats of a read of two caps on each side of a window boundary, all four tagged.

  The caps below the boundary were written with seed `lo`, those above with seed `hi`. With `hi`
  None the caps above were never written, so they read zero data and clear tags.
  """
  data = [lo + i for i in range(4)] + [0 if hi is None else hi + i for i in range(4)]
  tags = [1] * 8
  if hi is None:
    tags[4:] = [0] * 4
  expect_burst_beats(r, first, id, data, tags)


def expect_okay_burst(r, first, beats, id, seed, tag):
  assert first + beats <= len(r), f"burst id {id}: only {len(r)} beats"
  expect_burst_beats(r, first, id, [seed + i for i in range(beats)], [tag] * beats)


# Read kinds for check_read_ordering: X crosses a window boundary, U is untagged, L is tagged and
# inside one window.
X, U, L = "X", "U", "L"
_ORDER_IDS = {X: 7, U: 2, L: 3}
_ORDER_BEATS = {X: 8, U: 4, L: 4}


async def check_read_ordering(tb, ordering):
  """Reads in the given order, back to back, on a freshly configured controller.

  Each read must return its own beats: a crossing read the data and tags of both windows, an
  untagged read its data with clear tags, a tagged read its data and tags. A hang wedges the
  controller, so each ordering is its own test.
  """
  layout = await bring_up_serving(tb)
  for w in (
    burst_write(1, layout.cap(62), 0x1000, [1, 1]),
    burst_write(1, layout.cap(64), 0x1010, [1, 1]),
    burst_write(3, layout.cap(192), 0x3000, [1, 0]),
    burst_write(2, UNTAGGED_BASE, 0x2000, [0, 0]),
  ):
    expect_all_okay_b(await tb.traffic.run([w]), [w])

  reads = []
  total = 0
  for k in ordering:
    if k == X:
      reads.append(burst_read(_ORDER_IDS[k], layout.cap(62), 4))
    elif k == U:
      reads.append(burst_read(_ORDER_IDS[k], UNTAGGED_BASE, 2))
    else:
      reads.append(burst_read(_ORDER_IDS[k], layout.cap(192), 2))
    total += _ORDER_BEATS[k]

  for latency in (0, 8):
    tb.mem.rd.reconfigure(latency=latency)
    where = f"{''.join(ordering)}, read latency {latency}"
    result = await tb.traffic.run(reads, max_cycles=3000)
    assert not result.timed_out, (
      f"{where}: reads did not complete: {len(result.r)} of {total} beats"
    )
    assert len(result.r) == total, f"{where}: {len(result.r)} beats, expected {total}"
    first = 0
    for k in ordering:
      id_, beats = _ORDER_IDS[k], _ORDER_BEATS[k]
      if k == X:
        expect_crossing_burst(result.r, first, id_, 0x1000, 0x1010)
      elif k == U:
        expect_okay_burst(result.r, first, beats, id_, 0x2000, 0)
      else:
        expect_burst_beats(
          result.r,
          first,
          id_,
          [0x3000 + i for i in range(beats)],
          [int(i < 2) for i in range(beats)],
        )
      first += beats


# ---- expected contents ----


class Shadow:
  """The data of every 8-byte word and the tag of every capability the cpu port should read.

  Words and tags never written read as zero. Tags are kept only in [covered_base, covered_top).
  """

  def __init__(self, covered_base, covered_top):
    self.covered = range(covered_base, covered_top)
    self.data = {}
    self.tags = {}

  def write(self, txn):
    for i, beat in enumerate(txn.w):
      addr = txn.addr + i * BEAT_BYTES
      self.data[addr] = beat.data
      if addr in self.covered:
        self.tags[addr // CAP_BYTES] = beat.user

  def poke(self, tb, addr, data):
    """Data written straight into the memory model. Leaves the tags alone."""
    tb.mem.poke64(addr, data)
    self.data[addr] = data

  def expected(self, txn):
    """(data, tag) for every beat of a read."""
    beats = []
    for i in range(txn.beats):
      addr = txn.addr + i * BEAT_BYTES
      beats.append((self.data.get(addr, 0), self.tags.get(addr // CAP_BYTES, 0)))
    return beats


def check_txns(result, shadow, where):
  """Every transaction completed with OKAY, and every read with the expected beats. A response
  with an ID no transaction was waiting for already failed the run (`Traffic.run`)."""
  assert not result.timed_out, (
    f"{where}: did not complete, {sum(t.done >= 0 for t in result.txns)} of "
    f"{len(result.txns)} transactions done"
  )
  for n, txn in enumerate(result.txns):
    what = f"{where}: {txn.kind} {n} at {txn.addr:#x}"
    if txn.kind == WRITE:
      assert txn.b.resp == RESP_OKAY, f"{what}: B resp {txn.b.resp}"
      continue
    assert len(txn.r) == txn.beats, f"{what}: {len(txn.r)} of {txn.beats} beats"
    for i, (r, (data, tag)) in enumerate(zip(txn.r, shadow.expected(txn), strict=True)):
      assert r.resp == RESP_OKAY, f"{what} beat {i}: resp {r.resp}"
      assert r.last == int(i + 1 == txn.beats), f"{what} beat {i}: last {r.last}"
      assert r.data == data, f"{what} beat {i}: data {r.data:#x} != {data:#x}"
      assert r.user == tag, f"{what} beat {i}: tag {r.user} != {tag}"
