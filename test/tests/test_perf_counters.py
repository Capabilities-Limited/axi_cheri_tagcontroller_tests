"""The performance counters: event selection, inhibit, and the registers past the enabled ones."""

from tb import tb_test
from tb.axi import RESP_OKAY
from tb.driver import PERF_COUNTERS
from tb.perf import EVT_ROOT_CACHE_READ_REQ, EVT_STATE_SERVING, EVT_TAG_READ_REQ_START
from tb.scenarios import SmallLayout, bring_up_serving


@tb_test
async def perf_counter_counts_selected_events(tb):
  """Each counter counts the event selected for it."""
  drv = tb.driver
  await bring_up_serving(tb)
  layout = SmallLayout()

  await drv.perf_select(0, EVT_STATE_SERVING)
  await drv.perf_select(1, EVT_TAG_READ_REQ_START)
  await drv.perf_select(2, EVT_ROOT_CACHE_READ_REQ)
  assert await drv.perf_get_select(0) == EVT_STATE_SERVING, "select 0 readback"
  assert await drv.perf_get_select(1) == EVT_TAG_READ_REQ_START, "select 1 readback"
  assert await drv.perf_get_select(2) == EVT_ROOT_CACHE_READ_REQ, "select 2 readback"

  serving_before = await drv.perf_read(0)
  tag_reads_before = await drv.perf_read(1)
  root_reads_before = await drv.perf_read(2)

  await tb.tick(100)
  beat = await drv.cpu_read(layout.covered_base)
  assert beat.resp == RESP_OKAY, "covered read did not return OKAY"

  assert await drv.perf_read(0) >= serving_before + 100, "StateServing should count every cycle"
  assert await drv.perf_read(1) > tag_reads_before, "TagReadReqStart did not count a read"
  assert await drv.perf_read(2) > root_reads_before, "RootCacheReadReq did not count a read"


@tb_test
async def perf_inhibit_pauses_counter(tb):
  """An inhibited counter stops counting but stays writable, and resumes when uninhibited."""
  drv = tb.driver
  await bring_up_serving(tb)

  await drv.perf_select(0, EVT_STATE_SERVING)
  await drv.perf_set_inhibit(0x1)
  assert await drv.perf_get_inhibit() == 0x1, "inhibit readback"

  paused = await drv.perf_read(0)
  await tb.tick(100)
  assert await drv.perf_read(0) == paused, "inhibited counter kept counting"

  await drv.perf_write(0, 1000)
  assert await drv.perf_read(0) == 1000, "inhibited counter not writable"

  await drv.perf_set_inhibit(0x0)
  await tb.tick(100)
  assert await drv.perf_read(0) >= 1100, "counter did not resume after inhibit cleared"


@tb_test
async def perf_registers_past_enabled_count_read_zero(tb):
  """The select, counter and inhibit registers past the enabled counters read zero."""
  drv = tb.driver
  enabled = tb.perf_counters
  await bring_up_serving(tb)

  for idx in range(enabled, PERF_COUNTERS):
    await drv.perf_select(idx, EVT_STATE_SERVING)
    await drv.perf_write(idx, 0xFFFF)
  await drv.perf_set_inhibit(0xFFFFFFFF)
  await tb.tick(100)

  for idx in range(enabled, PERF_COUNTERS):
    assert await drv.perf_get_select(idx) == 0, f"select {idx} not read-only zero"
    assert await drv.perf_read(idx) == 0, f"counter {idx} not read-only zero"
  assert await drv.perf_get_inhibit() == (1 << enabled) - 1, "inhibit bits past the enabled count"
