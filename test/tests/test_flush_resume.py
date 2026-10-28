"""Flush and resume, with and without the config lock.

Some tests depend on the build parameters ALLOW_RESUME and ALLOW_FLUSH_WHEN_LOCKED, which the
module reads from the DUT at import. Their parameter-dependent part sits in `expect_failure_if`,
so it is expected to fail on builds without the feature.
"""

import cocotb
from tb import tb_test
from tb.axi import RESP_OKAY
from tb.scenarios import (
  bring_up_serving,
  expect_failure_if,
  start_and_wait_serving,
  stop_and_wait_unconfigured,
)

CONTROL_ADDR = 0x008
RESUME_CMD = 0x100
STOP_CMD = 0x10000
LOCK_CMD = 0x01000000
START_CMD = 0x1

RESUME_DISABLED = "resume is ignored unless allow_resume is set"
FLUSH_LOCKED_DISABLED = "stop is ignored when locked unless allow_flush_when_locked is set"

ALLOW_RESUME = bool(int(cocotb.top.AllowResume.value))
ALLOW_FLUSH_WHEN_LOCKED = bool(int(cocotb.top.AllowFlushWhenLocked.value))


async def resume_and_wait_serving(tb):
  await tb.driver.cfg_write(CONTROL_ADDR, RESUME_CMD)
  await tb.tick(1)
  assert await tb.driver.wait_for_status_bit(0), "timed out waiting for SERVING after resume"


async def write_tag(tb, addr, data, tag):
  assert (await tb.driver.cpu_write(addr, data, tag)).resp == RESP_OKAY, (
    f"write @{addr:#x} not OKAY"
  )


async def expect_cap(tb, addr, data, tag):
  r = await tb.driver.cpu_read(addr)
  assert r.resp == RESP_OKAY, f"read @{addr:#x} not OKAY"
  assert r.data == data, f"data @{addr:#x}"
  assert r.user == tag, f"tag @{addr:#x}"


def leaf_word0(tb, layout):
  return tb.mem.peek64(layout.tag_table_base)


@tb_test
async def flush_writes_tag_table_to_memory(tb):
  """A stop writes the dirty tag table lines from the tag caches back to memory."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0x1111, 1)
  await write_tag(tb, layout.cap(1), 0x2222, 0)
  await write_tag(tb, layout.cap(2), 0x3333, 1)

  assert leaf_word0(tb, layout) & 0xFF == 0x0, "tags reached memory before the flush"
  await stop_and_wait_unconfigured(tb)
  assert leaf_word0(tb, layout) & 0xFF == 0x5, "tags for caps 0 and 2 not flushed to memory"


@tb_test
async def resume_preserves_tags(tb):
  """A stop then a resume, which does not zero, keeps the tags. Needs allow_resume."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0xAAAA, 1)
  await write_tag(tb, layout.cap(1), 0xBBBB, 0)
  await write_tag(tb, layout.cap(2), 0xCCCC, 1)
  await stop_and_wait_unconfigured(tb)

  with expect_failure_if(not ALLOW_RESUME, RESUME_DISABLED):
    await resume_and_wait_serving(tb)

    await expect_cap(tb, layout.cap(0), 0xAAAA, 1)
    await expect_cap(tb, layout.cap(1), 0xBBBB, 0)
    await expect_cap(tb, layout.cap(2), 0xCCCC, 1)


@tb_test
async def repeated_stop_resume_cycles(tb):
  """Over several stop and resume cycles, resume keeps the tags and each stop flushes those
  written since. Needs allow_resume."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0x10, 1)
  await stop_and_wait_unconfigured(tb)

  with expect_failure_if(not ALLOW_RESUME, RESUME_DISABLED):
    for cycle in range(1, 4):
      await resume_and_wait_serving(tb)
      await expect_cap(tb, layout.cap(0), 0x10, 1)
      await write_tag(tb, layout.cap(cycle), 0x10 + cycle, 1)
      await stop_and_wait_unconfigured(tb)

    assert leaf_word0(tb, layout) & 0xFF == 0xF, "tags written across the cycles not flushed"
    await resume_and_wait_serving(tb)
    for cycle in range(1, 4):
      await expect_cap(tb, layout.cap(cycle), 0x10 + cycle, 1)


@tb_test
async def start_after_stop_clears_tags(tb):
  """Control: a start after a stop, instead of a resume, discards the tags.

  Zeroing only clears the root table, so the stale leaf bits stay in memory but are not read.
  """
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0xAAAA, 1)
  await stop_and_wait_unconfigured(tb)
  assert leaf_word0(tb, layout) & 0xFF == 0x1, "tag not flushed by the stop"

  await start_and_wait_serving(tb)
  await expect_cap(tb, layout.cap(0), 0xAAAA, 0)


@tb_test
async def resume_while_serving_is_ignored(tb):
  """A resume is only accepted while UNCONFIGURED. While serving it changes nothing."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0xAAAA, 1)
  await write_tag(tb, layout.cap(1), 0xBBBB, 0)

  await tb.driver.cfg_write(CONTROL_ADDR, RESUME_CMD)
  await tb.tick(50)

  status = await tb.driver.cfg_read(0x000)
  assert status & 0x1, "left SERVING after a resume while serving"
  assert status & 0x8 == 0, "became UNCONFIGURED after a resume while serving"
  assert leaf_word0(tb, layout) & 0xFF == 0x0, "ignored resume flushed the tag table"
  await expect_cap(tb, layout.cap(0), 0xAAAA, 1)
  await expect_cap(tb, layout.cap(1), 0xBBBB, 0)


@tb_test
async def resume_when_locked_is_ignored(tb):
  """Once locked, control commands are ignored, so a resume after a stop leaves UNCONFIGURED."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0xAAAA, 1)
  await stop_and_wait_unconfigured(tb)

  await tb.driver.cfg_write(CONTROL_ADDR, LOCK_CMD)
  await tb.driver.cfg_write(CONTROL_ADDR, RESUME_CMD)
  await tb.tick(50)

  status = await tb.driver.cfg_read(0x000)
  assert status & 0x8, "left UNCONFIGURED after a resume while locked"
  assert status & 0x1 == 0, "reached SERVING after a resume while locked"


@tb_test
async def resume_without_allow_resume_is_ignored(tb):
  """Without allow_resume, a resume after a stop is ignored and a start still works."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0xAAAA, 1)
  await stop_and_wait_unconfigured(tb)

  with expect_failure_if(ALLOW_RESUME, "resume is accepted when allow_resume is set"):
    await tb.driver.cfg_write(CONTROL_ADDR, RESUME_CMD)
    await tb.tick(50)

    status = await tb.driver.cfg_read(0x000)
    assert status & 0x8, "left UNCONFIGURED after a resume with allow_resume unset"
    assert status & 0x1 == 0, "reached SERVING after a resume with allow_resume unset"

    await start_and_wait_serving(tb)
    await expect_cap(tb, layout.cap(0), 0xAAAA, 0)  # a start (not a resume) discards the tag


@tb_test
async def stop_when_locked_is_ignored_by_default(tb):
  """Without allow_flush_when_locked, a stop while locked is ignored and the controller keeps
  serving."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0xAAAA, 1)
  await tb.driver.cfg_write(CONTROL_ADDR, LOCK_CMD)

  with expect_failure_if(
    ALLOW_FLUSH_WHEN_LOCKED, "stop is accepted when allow_flush_when_locked is set"
  ):
    await tb.driver.cfg_write(CONTROL_ADDR, STOP_CMD)
    await tb.tick(100)

    status = await tb.driver.cfg_read(0x000)
    assert status & 0x1, "left SERVING after a stop while locked"
    assert status & 0x8 == 0, "reached UNCONFIGURED after a stop while locked"
    assert leaf_word0(tb, layout) & 0xFF == 0x0, "tags were flushed by an ignored stop"
    await expect_cap(tb, layout.cap(0), 0xAAAA, 1)  # still serving, tag intact


@tb_test
async def stop_when_locked_flushes_when_allowed(tb):
  """With allow_flush_when_locked, a stop while locked flushes and keeps the lock."""
  layout = await bring_up_serving(tb)

  await write_tag(tb, layout.cap(0), 0x1111, 1)
  await write_tag(tb, layout.cap(1), 0x2222, 0)
  await write_tag(tb, layout.cap(2), 0x3333, 1)
  await tb.driver.cfg_write(CONTROL_ADDR, LOCK_CMD)
  assert leaf_word0(tb, layout) & 0xFF == 0x0, "tags reached memory before the flush"

  with expect_failure_if(not ALLOW_FLUSH_WHEN_LOCKED, FLUSH_LOCKED_DISABLED):
    await stop_and_wait_unconfigured(tb)
    assert leaf_word0(tb, layout) & 0xFF == 0x5, "tags for caps 0 and 2 not flushed to memory"
    assert await tb.driver.cfg_read(0x000) & 0x10, "lock was dropped by the stop"


@tb_test
async def locked_flush_does_not_allow_restart(tb):
  """With allow_flush_when_locked, start and resume after a locked stop are still ignored."""
  await bring_up_serving(tb)

  await tb.driver.cfg_write(CONTROL_ADDR, LOCK_CMD)

  with expect_failure_if(not ALLOW_FLUSH_WHEN_LOCKED, FLUSH_LOCKED_DISABLED):
    await stop_and_wait_unconfigured(tb)

    await tb.driver.cfg_write(CONTROL_ADDR, START_CMD)
    await tb.tick(50)
    await tb.driver.cfg_write(CONTROL_ADDR, RESUME_CMD)
    await tb.tick(50)

    status = await tb.driver.cfg_read(0x000)
    assert status & 0x8, "left UNCONFIGURED while locked"
    assert status & 0x1 == 0, "reached SERVING while locked"
