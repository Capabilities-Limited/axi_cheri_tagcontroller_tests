"""The cfg interface: configure, start and stop, the config lock, and a stable R payload."""

from tb import tb_test
from tb.axi import Ax
from tb.scenarios import (
  INIT_START,
  SmallLayout,
  configure_layout,
  leave_boot_state,
  start_and_wait_serving,
)


@tb_test
async def config_interface_lifecycle(tb):
  """After reset the controller zeroes, then serves (with INIT_START). Stop, configure, read back
  and start again."""
  drv = tb.driver
  drv.reset_cfg_interface()
  await tb.tick(20)
  if INIT_START:
    initial_status = await drv.cfg_read(0x000)
    assert (initial_status >> 1) & 1, "expected the ZEROING bit during boot"

  await leave_boot_state(tb)

  layout = SmallLayout(covered_base=0x4000, covered_top=0x8000, tag_table_base=0x100)
  await configure_layout(tb, layout)

  assert await drv.cfg_read(0x010) == layout.covered_base
  assert await drv.cfg_read(0x018) == layout.covered_top
  assert await drv.cfg_read(0x020) == layout.tag_table_base

  status = await drv.cfg_read(0x000)
  assert (status >> 16) & 0xFF == 0, "error field set after configuring"

  await start_and_wait_serving(tb)


STATUS_SERVING, STATUS_ZEROING = 1 << 0, 1 << 1


@tb_test(reconfigures=False, skip=not INIT_START)  # it reads STATUS during the boot zeroing
async def config_read_response_is_stable_while_stalled(tb):
  """AXI requires the R payload to stay stable while R is valid and not ready.

  Read STATUS while the controller zeroes after reset, and hold R ready low until it serves. R
  must report ZEROING, the state when the read was accepted, on every stalled cycle and at the
  handshake.
  """
  drv, dut = tb.driver, tb.dut
  await tb.tick(20)
  await drv.cfg.ar(Ax(addr=0x000))  # R ready stays low until the test calls cfg.r()

  seen = []  # each distinct R data value seen while stalled
  for _ in range(5000):
    await tb.tick(1)
    if int(dut.cfg_r_valid.value):
      data = int(dut.cfg_r_data.value)
      if not seen or seen[-1] != data:
        seen.append(data)
  r = await drv.cfg.r()
  now = await drv.cfg_read(0x000)

  assert now & STATUS_SERVING, f"still not serving after the stall (status {now:#x})"
  assert seen, "R never became valid"
  assert len(seen) == 1, "R data changed while R was valid and not ready: " + ", ".join(
    f"{d:#x}" for d in seen
  )
  assert seen[0] & STATUS_ZEROING, f"status {seen[0]:#x} lacks ZEROING"
  assert r.data == seen[0], f"handshake data {r.data:#x}, stalled data {seen[0]:#x}"


@tb_test
async def config_lock_blocks_mutation(tb):
  """Once the config lock is set, a write to a layout register is ignored."""
  drv = tb.driver
  await leave_boot_state(tb)
  layout = SmallLayout()
  await configure_layout(tb, layout)
  # A valid base, 4 KiB aligned and below the top. Unlocked, the register takes it.
  other_base = layout.covered_base + 0x1000
  await drv.cfg_write(0x010, other_base)
  assert await drv.cfg_read(0x010) == other_base, "control: an unlocked write was ignored"
  await drv.cfg_write(0x010, layout.covered_base)

  await drv.cfg_write(0x008, 0x01000000)
  assert await drv.cfg_read(0x000) & 0x10, "the lock bit is not set"
  await drv.cfg_write(0x010, other_base)
  assert await drv.cfg_read(0x010) == layout.covered_base, "a locked layout register changed"
