"""Throughput and latency at several levels of outstanding requests, against a pipelined memory.

Each test brings the controller up on a 4 MiB covered region and writes, untimed, the contents
it will read. It then runs the same kind of traffic at each number of outstanding requests in
WINDOWS, in line-sized bursts (64 bytes, or one leaf flit if smaller), or in the longest bursts
for `long_tagged_bursts`. Every response is checked
against the expected data and tags, and every write is read back. Each level records
throughput, latency and the tag lookup and tag cache counters. The memory is pipelined like a
DRAM controller, with MEM_LATENCY cycles to the first R beat and to B.

The numbers go to the log and to <run dir>/throughput/<test>.json. `scripts/throughput-report.py`
prints them as tables and compares runs, for instance before and after a change to the controller.

The tests fail on wrong data, wrong tags, wrong IDs, hangs and measurements that cannot be right.
They do not fail on a slow controller, because CI runs DUT revisions that overlap requests to
different degrees.

Every outstanding request has its own AXI ID, so a controller that completes requests out of
order can do so here. `untagged_reads_jittered_memory` gives each memory request a latency of
JITTER_BASE to JITTER_BASE + JITTER cycles, so responses to different IDs return out of order and
an in-order controller waits for the slowest.
"""

from dataclasses import fields

import cocotb
from tb import tb_test
from tb.checks import Shadow, check_txns
from tb.memory import Order, ReadPortCfg, WritePortCfg
from tb.perf import (
  EVT_LEAF_CACHE_READ_MISS,
  EVT_LEAF_CACHE_READ_REQ,
  EVT_ROOT_CACHE_READ_MISS,
  EVT_ROOT_CACHE_READ_REQ,
  EVT_TAG_READ_BLOCKED,
  EVT_TAG_READ_REQ_START,
  EVT_TAG_WRITE_BLOCKED,
  EVT_TAG_WRITE_REQ_START,
  PerfCounters,
)
from tb.scenarios import LEAF_FLIT_CAPS, SmallLayout, bring_up_serving
from tb.traffic import (
  BEAT_BYTES,
  CAP_BYTES,
  WRITE,
  Stats,
  burst_read,
  burst_write,
  record_sweep,
)

WINDOWS = (1, 2, 4, 8, 16)
REQUESTS = 64  # per level
MEM_LATENCY = 50
JITTER_BASE, JITTER = 40, 20  # 40 to 60 cycles, 50 on average
MEM_DEPTH = 32  # requests the pipelined memory takes at once, on each port
MAX_CYCLES = 200000  # per run, for setup and each level

PAGE = 4096  # the data one leaf cache line covers, and one root bit
LINE_BYTES = min(64, LEAF_FLIT_CAPS * CAP_BYTES)  # a tagged burst stays within one leaf flit
LINE_BEATS = LINE_BYTES // BEAT_BYTES
CAPS_PER_LINE = LINE_BYTES // CAP_BYTES
LINES_PER_PAGE = PAGE // LINE_BYTES
LONG_BYTES = min(2048, 256 * BEAT_BYTES)  # the longest burst, within one page
LONG_REQUESTS = 16  # per level

LAYOUT = SmallLayout(covered_base=0x10_0000, covered_top=0x50_0000, tag_table_base=0x1000)
UNTAGGED = 0x60_0000  # above the covered region, clear of the tag table

# Pages of the covered region, by role. The leaf cache has 128 sets of 4 ways and a line per page,
# so pages 128 apart share a set (the tag table base is 4 KiB aligned).
HOT_READ_PAGE = 1000
WRITE_PAGES = 1001  # one per level
MIXED_WRITE_PAGES = 1010  # one per level
LONG_PAGES = 200  # from here, the long bursts: the reads, or LONG_REQUESTS writes per level
COLD_EVERY = 20  # one tagged read in COLD_EVERY goes to a page out of the leaf cache: 95 % hit
EVICT_WAYS = 5  # pages written after a cold page in its set, to push it out of the leaf cache

EVENTS = {
  "tag_rd": EVT_TAG_READ_REQ_START,
  "tag_rd_blocked": EVT_TAG_READ_BLOCKED,
  "tag_wr": EVT_TAG_WRITE_REQ_START,
  "tag_wr_blocked": EVT_TAG_WRITE_BLOCKED,
  "root_rd": EVT_ROOT_CACHE_READ_REQ,
  "root_rd_miss": EVT_ROOT_CACHE_READ_MISS,
  "leaf_rd": EVT_LEAF_CACHE_READ_REQ,
  "leaf_rd_miss": EVT_LEAF_CACHE_READ_MISS,
}


def page(n):
  return LAYOUT.covered_base + n * PAGE


def line(base, n):
  return base + n * LINE_BYTES


def line_tags(seed, caps=CAPS_PER_LINE):
  """Tags per capability of a line, differing between neighbours and between lines."""
  return [int((seed + c) % 3 != 1) for c in range(caps)]


def line_write(addr, seed, tagged=True):
  """A line write whose ID the run assigns. The data of beat i is (seed << 16) + i."""
  tags = line_tags(seed) if tagged else [0] * CAPS_PER_LINE
  return burst_write(None, addr, seed << 16, tags)


def line_read(addr):
  return burst_read(None, addr, CAPS_PER_LINE)


class Sweep:
  """The controller brought up for one test, with its counters and the expected contents."""

  def __init__(self, tb, name):
    self.tb = tb
    self.name = name
    self.shadow = Shadow(LAYOUT.covered_base, LAYOUT.covered_top)
    self.counters = PerfCounters(tb, EVENTS)

  async def bring_up(self):
    await bring_up_serving(self.tb, LAYOUT)
    await self.counters.select()
    await self.memory(0)  # setup runs fast

  async def memory(self, latency=MEM_LATENCY, jitter=0):
    """Make both memory ports pipelined, like a DRAM controller.

    Each port takes MEM_DEPTH requests at once, each with its own `latency` plus 0 to `jitter`
    cycles: from the AR to the first R beat, and from the last W beat to the B. A response may
    overtake an older one with another ID, never one with its own.
    """
    shape = {
      "depth": MEM_DEPTH,
      "servers": MEM_DEPTH,
      "latency": latency,
      "jitter": jitter,
      "order": Order.BY_ID,
    }
    await reconfigure_memory(self.tb, shape, shape)
    return {"mem_latency": latency, "mem_jitter": jitter}

  async def prepare(self, txns, window=1, max_cycles=MAX_CYCLES):
    """Write contents through the controller, untimed, and expect them back later.

    One write at a time by default, so setup does not depend on how the controller overlaps
    writes (see dirty_leaf_evictions_with_write_at_a_time_memory).
    """
    result = await self.tb.traffic.run(txns, window, max_cycles)
    check_txns(result, self.shadow, f"{self.name} setup")
    for txn in txns:
      self.shadow.write(txn)

  async def run(self, txns_for_level, params, min_latency):
    """Run `txns_for_level(level)` at every window, check it, and record the sweep."""
    points = []
    for level, window in enumerate(WINDOWS):
      txns = txns_for_level(level)
      where = f"{self.name} window {window}"
      await self.counters.snapshot()
      result = await self.tb.traffic.run(txns, window, MAX_CYCLES)
      perf = await self.counters.delta()
      check_txns(result, self.shadow, where)
      written = [t for t in txns if t.kind == WRITE]
      for txn in written:
        self.shadow.write(txn)
      await self.read_back(written, where)
      stats = Stats.of(result, perf)
      assert stats.first_beat.min >= min_latency, (
        f"{where}: a response after {stats.first_beat.min} cycles, memory latency {min_latency}"
      )
      points.append(stats)
    params = {
      **params,
      "requests": len(txns_for_level(0)),
      "line_bytes": LINE_BYTES,
      "leaf_flit_caps": LEAF_FLIT_CAPS,
    }
    record_sweep(self.name, params, points)
    return points

  async def read_back(self, written, where):
    if not written:
      return
    reads = [burst_read(None, t.addr, t.beats // 2) for t in written]
    result = await self.tb.traffic.run(reads, 8, MAX_CYCLES)
    check_txns(result, self.shadow, f"{where} read back")


async def reconfigure_memory(tb, rd, wr, timeout=10000):
  """Wait for the controller's memory traffic to drain, then change both memory ports."""
  mem = tb.mem
  await tb.bench.until(lambda: mem.rd.idle and mem.wr.idle, timeout, "memory traffic did not drain")
  mem.rd.reconfigure(**rd)
  mem.wr.reconfigure(**wr)


def default_shape(cfg):
  return {f.name: getattr(cfg, f.name) for f in fields(cfg)}


def hot_read_lines(lines=16):
  return [line_write(line(page(HOT_READ_PAGE), n), 0x100 + n) for n in range(lines)]


async def evict_from_leaf_cache(sweep, pages, window=1, max_cycles=MAX_CYCLES):
  """Tag a line in each page, then EVICT_WAYS later pages in the same leaf cache set as each.

  The pages leave the leaf cache, dirty, so this also writes leaf lines back to memory.
  """
  await sweep.prepare(
    [line_write(addr, 0x200 + n) for n, addr in enumerate(pages)], window, max_cycles
  )
  first = (pages[0] - LAYOUT.covered_base) // PAGE
  evictors = [
    line_write(page(first + n + 128 * way), 0x300 + n)
    for way in range(1, EVICT_WAYS + 1)
    for n in range(len(pages))
  ]
  await sweep.prepare(evictors, window, max_cycles)


# ---- reads ----


@tb_test
async def untagged_reads(tb):
  """Line reads outside the covered region. No tag lookups, so this bounds every other test."""
  sweep = Sweep(tb, "untagged_reads")
  await sweep.bring_up()
  for n in range(REQUESTS):
    for i in range(LINE_BEATS):
      sweep.shadow.poke(tb, line(UNTAGGED, n) + i * BEAT_BYTES, (n << 16) + i)
  params = await sweep.memory()
  await sweep.run(
    lambda level: [line_read(line(UNTAGGED, n)) for n in range(REQUESTS)],
    params,
    MEM_LATENCY,
  )


@tb_test
async def untagged_reads_jittered_memory(tb):
  """Untagged line reads, each memory request taking 40 to 60 cycles.

  Responses for different IDs overtake each other in memory, so a controller that can complete
  requests out of order gains here over one that cannot.
  """
  sweep = Sweep(tb, "untagged_reads_jittered_memory")
  await sweep.bring_up()
  for n in range(REQUESTS):
    for i in range(LINE_BEATS):
      sweep.shadow.poke(tb, line(UNTAGGED, n) + i * BEAT_BYTES, (n << 16) + i)
  params = await sweep.memory(JITTER_BASE, JITTER)
  await sweep.run(
    lambda level: [line_read(line(UNTAGGED, n)) for n in range(REQUESTS)],
    params,
    JITTER_BASE,
  )


@tb_test
async def tagged_reads_all_hit(tb):
  """Line reads over 16 tagged lines of one page. Every tag lookup hits in the tag caches."""
  sweep = Sweep(tb, "tagged_reads_all_hit")
  await sweep.bring_up()
  hot = hot_read_lines()
  await sweep.prepare(hot)
  params = await sweep.memory()
  await sweep.run(
    lambda level: [line_read(hot[n % len(hot)].addr) for n in range(REQUESTS)],
    params,
    MEM_LATENCY,
  )


@tb_test
async def tagged_reads_mostly_hit(tb):
  """Tagged line reads where one in COLD_EVERY goes to a page out of the leaf cache (95 % hits).

  Each level reads its own cold pages once each. The measured misses are in the perf columns.
  """
  sweep = Sweep(tb, "tagged_reads_mostly_hit")
  await sweep.bring_up()
  requests = 4 * COLD_EVERY
  cold_per_level = requests // COLD_EVERY
  cold = [page(n) for n in range(cold_per_level * len(WINDOWS))]
  await evict_from_leaf_cache(sweep, cold)
  hot = hot_read_lines()
  await sweep.prepare(hot)
  params = {**(await sweep.memory()), "cold_every": COLD_EVERY}

  def level_txns(level):
    txns = []
    for n in range(requests):
      if n % COLD_EVERY == 0:
        txns.append(line_read(cold[level * cold_per_level + n // COLD_EVERY]))
      else:
        txns.append(line_read(hot[n % len(hot)].addr))
    return txns

  points = await sweep.run(level_txns, params, MEM_LATENCY)
  for p in points:
    if p.perf["leaf_rd_miss"] < cold_per_level:
      cocotb.log.warning(
        "window %d: %d leaf cache read misses for %d cold reads, the cold pages were cached",
        p.window,
        p.perf["leaf_rd_miss"],
        cold_per_level,
      )


# ---- writes ----


@tb_test
async def untagged_writes(tb):
  """Line writes outside the covered region, each to its own line. No tag writes."""
  sweep = Sweep(tb, "untagged_writes")
  await sweep.bring_up()
  params = await sweep.memory()
  base = UNTAGGED + 0x10_0000
  await sweep.run(
    lambda level: [
      line_write(line(base + level * PAGE * 2, n), 0x400 + n, tagged=False) for n in range(REQUESTS)
    ],
    params,
    MEM_LATENCY,
  )


@tb_test
async def tagged_writes(tb):
  """Line writes with tags, each to its own line of one page per level."""
  sweep = Sweep(tb, "tagged_writes")
  await sweep.bring_up()
  params = await sweep.memory()
  assert REQUESTS <= LINES_PER_PAGE
  await sweep.run(
    lambda level: [
      line_write(line(page(WRITE_PAGES + level), n), 0x500 + n) for n in range(REQUESTS)
    ],
    params,
    MEM_LATENCY,
  )


@tb_test
async def mixed_tagged_reads_and_writes(tb):
  """Tagged line reads and writes alternating, the reads over hot lines, the writes to new ones."""
  sweep = Sweep(tb, "mixed_tagged_reads_and_writes")
  await sweep.bring_up()
  hot = hot_read_lines()
  await sweep.prepare(hot)
  params = await sweep.memory()

  def level_txns(level):
    txns = []
    for n in range(REQUESTS):
      if n % 2:
        addr = line(page(MIXED_WRITE_PAGES + level), n // 2)
        txns.append(line_write(addr, 0x600 + n))
      else:
        txns.append(line_read(hot[(n // 2) % len(hot)].addr))
    return txns

  await sweep.run(level_txns, params, MEM_LATENCY)


# ---- long bursts ----


@tb_test
@cocotb.parametrize(kind=["reads", "writes"])
async def long_tagged_bursts(tb, kind):
  """Tagged bursts of LONG_BEATS beats (2 KiB at 64 bits), over many leaf flits, with mixed tags.

  The line-sized tests never split a burst over several tag flits, nor make the controller cut
  one up. Reads go over LONG_REQUESTS bursts written first; writes go to new pages at each level.
  A controller that only takes requests inside one leaf flit answers DECERR, and this fails.
  """
  sweep = Sweep(tb, f"long_tagged_{kind}")
  await sweep.bring_up()
  caps = LONG_BYTES // CAP_BYTES

  def long_write(addr, seed):
    return burst_write(None, addr, seed << 16, line_tags(seed, caps))

  def bursts(first_page):
    return [first_page + n * LONG_BYTES for n in range(LONG_REQUESTS)]

  if kind == "reads":
    written = [long_write(addr, 0x700 + n) for n, addr in enumerate(bursts(page(LONG_PAGES)))]
    await sweep.prepare(written)

    def level_txns(level):
      return [burst_read(None, t.addr, caps) for t in written]
  else:

    def level_txns(level):
      first = page(LONG_PAGES + level * LONG_REQUESTS * LONG_BYTES // PAGE)
      return [long_write(addr, 0x800 + n) for n, addr in enumerate(bursts(first))]

  params = {**(await sweep.memory()), "burst_bytes": LONG_BYTES}
  await sweep.run(level_txns, params, MEM_LATENCY)


# ---- found by these tests ----


@tb_test
async def dirty_leaf_evictions_with_write_at_a_time_memory(tb):
  """Not a throughput test. Eight outstanding tagged writes that evict dirty leaf lines, against
  the default memory, which takes one write at a time.

  A CPU write's memory B can wait on its tag write, which needs a dirty leaf line written back,
  which the memory does not accept until that B is taken. Controllers before DUT f463ac6
  deadlock here; that commit buffers memory B responses in axi_tagctrl_w. The setup of the other
  tests writes one at a time, so it does not depend on this.
  """
  sweep = Sweep(tb, "dirty_leaf_evictions")
  await sweep.bring_up()
  await reconfigure_memory(tb, default_shape(ReadPortCfg()), default_shape(WritePortCfg()))
  await evict_from_leaf_cache(sweep, [page(n) for n in range(8)], 8, max_cycles=20000)
