"""The speculative leaf lookup: cancelled when the root bit is clear, done when it is set."""

from tb import tb_test
from tb.axi import RESP_OKAY
from tb.perf import EVT_LEAF_CACHE_READ_MISS, EVT_LEAF_CACHE_READ_REQ, EVT_ROOT_CACHE_READ_REQ
from tb.scenarios import SmallLayout, bring_up_serving

CTR_LEAF_READ_REQ, CTR_LEAF_READ_MISS, CTR_ROOT_READ_REQ = 0, 1, 2

# A 6 MiB covered region. One root bit and one leaf cache line cover 4 KiB, and leaf lines 512 KiB
# apart share a cache set, so tagging EVICTING_WRITES more pages SET_STRIDE apart evicts the leaf
# line of the first tag.
COVERED_BASE = 0x100000
COVERED_TOP = 0x700000
TABLE_BASE = 0x1000
SET_STRIDE = 0x80000
EVICTING_WRITES = 6


async def sample(tb):
  drv = tb.driver
  return (
    await drv.perf_read(CTR_LEAF_READ_REQ),
    await drv.perf_read(CTR_LEAF_READ_MISS),
    await drv.perf_read(CTR_ROOT_READ_REQ),
  )


async def setup_tagged_region_with_cold_leaf(tb, tagged_addr):
  """Serving, with `tagged_addr` tagged and its leaf line evicted, so its root bit is 1 and its
  leaf is cold. The CTR_* counters count leaf requests, leaf misses and root requests."""
  drv = tb.driver
  layout = SmallLayout(
    covered_base=COVERED_BASE, covered_top=COVERED_TOP, tag_table_base=TABLE_BASE
  )
  await bring_up_serving(tb, layout)

  await drv.perf_select(CTR_LEAF_READ_REQ, EVT_LEAF_CACHE_READ_REQ)
  await drv.perf_select(CTR_LEAF_READ_MISS, EVT_LEAF_CACHE_READ_MISS)
  await drv.perf_select(CTR_ROOT_READ_REQ, EVT_ROOT_CACHE_READ_REQ)

  await drv.cpu_write(tagged_addr, 0x1234, 1)
  for k in range(1, EVICTING_WRITES + 1):
    await drv.cpu_write(tagged_addr + k * SET_STRIDE, 0x1234, 1)


@tb_test
async def leaf_lookup_cancelled_when_root_bit_clear(tb):
  """Root bit 0 cancels the speculative leaf lookup: a read of an untagged page makes one root
  request and no leaf request or miss."""
  await setup_tagged_region_with_cold_leaf(tb, COVERED_BASE)

  untagged_addr = COVERED_BASE + 3 * 0x2000
  before = await sample(tb)
  r = await tb.driver.cpu_read(untagged_addr)
  after = await sample(tb)

  assert r.resp == RESP_OKAY, "read resp"
  assert r.user == 0, "untagged read returned a tag"
  assert after[2] == before[2] + 1, "The read did not reach the root cache"
  assert after[0] == before[0], "Leaf read request issued despite root bit 0"
  assert after[1] == before[1], "Leaf cache miss despite root bit 0"


@tb_test
async def leaf_lookup_performed_when_root_bit_set(tb):
  """Root bit 1 with a cold leaf: the leaf lookup goes ahead, misses, and returns the tag."""
  await setup_tagged_region_with_cold_leaf(tb, COVERED_BASE)

  before = await sample(tb)
  r = await tb.driver.cpu_read(COVERED_BASE)
  after = await sample(tb)

  assert r.resp == RESP_OKAY, "read resp"
  assert r.user == 1, "tagged read did not return the tag"
  assert after[2] == before[2] + 1, "root cache read request count"
  assert after[0] == before[0] + 1, "No leaf read request for root bit 1"
  assert after[1] == before[1] + 1, "Cold leaf did not miss"
