"""Performance counter events and snapshots, for tests that measure the controller.

Event ids are from docs/perf_events.adoc in the DUT repository.
"""

EVT_ONE = 0x01
EVT_TAG_READ_REQ_START = 0x10
EVT_TAG_WRITE_REQ_START = 0x11
EVT_TAG_READ_BLOCKED = 0x13
EVT_TAG_WRITE_BLOCKED = 0x14
EVT_ROOT_CACHE_READ_MISS = 0x41
EVT_ROOT_CACHE_READ_REQ = 0x45
EVT_LEAF_CACHE_READ_MISS = 0x51
EVT_LEAF_CACHE_READ_REQ = 0x55
EVT_STATE_SERVING = 0xF5


class PerfCounters:
  """Counts named events between two points of a test.

  `events` maps a name to an event id, one counter each, in counter order. `select()` sets the
  counters up and takes a first snapshot, `snapshot()` reads them all, and `delta()` returns the
  counts since the last snapshot, by name. The counters are read over the cfg port, so take
  snapshots outside the stretch being measured.
  """

  def __init__(self, tb, events):
    enabled = tb.perf_counters
    assert len(events) <= enabled, f"{len(events)} events for {enabled} counters"
    self.tb = tb
    self.events = dict(events)
    self.last = None

  async def select(self):
    for idx, event in enumerate(self.events.values()):
      await self.tb.driver.perf_select(idx, event)
    await self.tb.driver.perf_set_inhibit(0)
    await self.snapshot()

  async def snapshot(self):
    self.last = [await self.tb.driver.perf_read(idx) for idx in range(len(self.events))]

  async def delta(self):
    before = self.last
    await self.snapshot()
    return {name: after - b for name, after, b in zip(self.events, self.last, before, strict=True)}
