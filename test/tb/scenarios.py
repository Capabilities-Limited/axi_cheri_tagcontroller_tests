"""Layout, bring-up, random traffic and expected-failure helpers."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass

import cocotb

from .axi import RESP_OKAY
from .loop import ResetError

# Capabilities per leaf flit (one tag bit per capability). Read from the DUT at import time.
LEAF_FLIT_CAPS = int(cocotb.top.LeafFlitBits.value)
# Whether the controller boots serving (else UNCONFIGURED), and with the config locked.
INIT_START = bool(int(cocotb.top.InitStart.value))
INIT_LOCKED = bool(int(cocotb.top.InitLocked.value))
CAP_DATA = 0xC0DE0000C0DE0000

# Outside both the covered region and the tag table, so bursts here are untagged.
UNTAGGED_BASE = 0x10000

# Capabilities per root bit, and so per leaf line.
GROUPING_FACTOR = int(cocotb.top.GroupingFactor.value)

# Boundaries a request can cross, as the first cap above them. "flit" is the first tag flit window
# boundary. "two_kib" is the first 2 KiB boundary in the covered region; 2 KiB is the longest burst
# of 8-byte beats. It is also a window boundary for every leaf flit width the cache accepts (at
# most 64 caps). "root" is the first root bit (and leaf line) boundary. AXI forbids crossing
# 4 KiB, so it is only there when a root bit covers less than 4 KiB.
BOUNDARY_CAPS = {"flit": LEAF_FLIT_CAPS, "two_kib": 2048 // 16}
if GROUPING_FACTOR * 16 < 4096:
  BOUNDARY_CAPS["root"] = GROUPING_FACTOR


def boundary_cap(layout, boundary):
  """The cap at `boundary`, checking that it is a window boundary and, for "two_kib", that its
  address is 2 KiB aligned. The covered base is aligned to a root bit, so "root" needs no check."""
  cap = BOUNDARY_CAPS[boundary]
  assert cap % LEAF_FLIT_CAPS == 0, f"cap {cap} is not a window boundary"
  if boundary == "two_kib":
    assert layout.cap(cap) % 2048 == 0, f"cap {cap} at {layout.cap(cap):#x} is not 2 KiB aligned"
  return cap


@dataclass
class SmallLayout:
  covered_base: int = 0x4000
  covered_top: int = 0x6000
  tag_table_base: int = 0x1000

  @property
  def covered_caps(self):
    return (self.covered_top - self.covered_base) // 16

  def cap(self, n):
    return self.covered_base + n * 16


async def wait_until_serving(tb, max_polls=10000):
  """Zeroing takes time in proportion to the root bits of the layout: covered size / grouping."""
  assert await tb.driver.wait_for_status_bit(0, True, max_polls), "timed out waiting for SERVING"


async def leave_boot_state(tb):
  """To UNCONFIGURED, from reset or from serving: wait for the controller to serve or be
  UNCONFIGURED (as it boots with INIT_START=0), and stop it if it serves. Needs an unlocked
  config (INIT_LOCKED=0)."""
  tb.driver.reset_cpu_interface()
  tb.driver.reset_cfg_interface()
  await tb.tick(20)
  for _ in range(10000):  # boot zeroing covers the whole boot layout, so it can take a while
    status = await tb.driver.cfg_read(0x000)
    if status & 0x1:
      await stop_and_wait_unconfigured(tb)
      return
    if status & 0x8:
      return
    await tb.tick(10)
  raise AssertionError(f"neither SERVING nor UNCONFIGURED (status {status:#x})")


async def serve_boot_layout(tb):
  """Serving with the layout the controller boots with, started here with INIT_START=0."""
  tb.driver.reset_cpu_interface()
  tb.driver.reset_cfg_interface()
  await tb.tick(20)
  if not INIT_START:
    await tb.driver.cfg_write(0x008, 0x1)
  await wait_until_serving(tb)


async def stop_and_wait_unconfigured(tb):
  await tb.driver.cfg_write(0x008, 0x10000)
  await tb.tick(1)
  assert await tb.driver.wait_for_status_bit(3), "timed out waiting for UNCONFIGURED"


async def configure_layout(tb, layout):
  await tb.driver.cfg_write(0x010, layout.covered_base)
  await tb.driver.cfg_write(0x018, layout.covered_top)
  await tb.driver.cfg_write(0x020, layout.tag_table_base)


async def start_and_wait_serving(tb):
  await tb.driver.cfg_write(0x008, 0x1)
  await tb.tick(1)
  await wait_until_serving(tb)  # after zeroing the root table


async def bring_up_serving(tb, layout=None):
  """From reset to a controller serving `layout` (SmallLayout by default)."""
  layout = layout or SmallLayout()
  await leave_boot_state(tb)
  await configure_layout(tb, layout)
  await start_and_wait_serving(tb)
  return layout


@dataclass
class RandomRwExpectations:
  expect_user_tag: bool = True
  expected_b_resp: int = RESP_OKAY
  expected_r_resp: int = RESP_OKAY
  repetitions: int = 1000


async def run_random_rw_sequence(tb, base, length, expectations=None, window_caps=None):
  """Write a random burst, then read it back and compare, `repetitions` times. With
  `window_caps`, no burst crosses a window of that many caps."""
  exp = expectations or RandomRwExpectations()
  driver = tb.driver
  writes = deque()
  for rep in range(exp.repetitions):
    ar = aw = driver.random_ax_beat(base, length, window_caps)
    where = f"rep {rep} ({aw.len + 1} beats at {aw.addr:#x})"

    driver.reset_cpu_interface()
    await driver.cpu.aw(aw)

    for beat in range(aw.len + 1):
      w = driver.random_w_beat(beat == aw.len, base, length)
      # Both beats of a capability carry the same tag bit.
      if beat > 0 and (
        tb.cap_addr_for(aw.addr + (beat - 1) * 8) == tb.cap_addr_for(aw.addr + beat * 8)
      ):
        w.user = writes[-1].user
      await driver.cpu.w(w)
      writes.append(w)

    b = await driver.cpu.b()
    assert b.id == aw.id, f"{where}: B id {b.id} != AW id {aw.id}"
    assert b.resp == exp.expected_b_resp, f"{where}: B resp {b.resp}"

    await driver.cpu.ar(ar)
    for beat in range(ar.len + 1):
      r = await driver.cpu.r()
      expected = writes.popleft()
      assert r.id == ar.id, f"{where} beat {beat}: R id {r.id} != {ar.id}"
      assert r.resp == exp.expected_r_resp, f"{where} beat {beat}: R resp {r.resp}"
      assert r.last == (1 if beat == ar.len else 0), f"{where} beat {beat}: R last {r.last}"
      if exp.expected_r_resp == RESP_OKAY:
        assert r.data == expected.data, (
          f"{where} beat {beat}: R data {r.data:#x} != {expected.data:#x}"
        )
      expected_user = expected.user if exp.expect_user_tag else 0
      assert r.user == expected_user, f"{where} beat {beat}: R user {r.user} != {expected_user}"


@contextmanager
def expect_failure_if(expected, reason):
  """Run the body of a `with` block. If `expected`, the body must fail.

  A failure is an AssertionError, or a TimeoutError or ResetError from a blocked channel call. It
  is logged and swallowed, so the known behaviour stays visible without failing the run. A body
  that passes raises, so a stale expectation gets revisited. Put only the expected failure inside
  the block, so a broken bring-up still fails the test. With `expected` false the block is
  ordinary.
  """
  if not expected:
    yield
    return
  try:
    yield
  except (AssertionError, TimeoutError, ResetError) as err:
    first = str(err).splitlines()[0] if str(err) else "assertion failed"
    cocotb.log.info("expected failure: %s (first: %s)", reason, first)
    return
  raise AssertionError(f"expected to fail ({reason}) but passed. Remove or update the expectation.")


def expect_known_failure(reason):
  """A bug that fails in every configuration. See `expect_failure_if`."""
  return expect_failure_if(True, reason)
