"""What writes do to tags: writes smaller than a capability, and random bursts over DRAM."""

import cocotb
from tb import tb_test
from tb.axi import RESP_OKAY
from tb.checks import tag_of
from tb.memory import strb_mask
from tb.scenarios import (
  LEAF_FLIT_CAPS,
  bring_up_serving,
  expect_known_failure,
  run_random_rw_sequence,
  serve_boot_layout,
)

BASE_DATA = 0x1122334455667788
NEW_DATA = 0xA1B2C3D4E5F60718
# name, byte offset in the capability, AxSIZE, byte strobes within the 8-byte lane
SUB_CAP_WRITES = [
  ("lower_8_bytes", 0, 3, 0xFF),
  ("upper_8_bytes", 8, 3, 0xFF),
  ("lower_word_in_lower_half", 0, 2, 0x0F),
  ("upper_word_in_lower_half", 4, 2, 0xF0),
  ("single_byte", 3, 0, 0x08),
  ("partial_strobe_in_upper_half", 8, 3, 0x3C),
]


async def write_tagged_cap(tb, addr):
  assert (await tb.driver.cpu_write(addr, BASE_DATA, 1)).resp == RESP_OKAY


async def sized_write(tb, addr, user, strb, size):
  r = await tb.driver.cpu_write_sized(addr, NEW_DATA, user, strb, size)
  assert r.resp == RESP_OKAY


@tb_test
async def untagged_subcap_write_clears_tag(tb):
  """Overwriting part of a tagged capability with untagged data clears its tag only."""
  layout = await bring_up_serving(tb)
  for i, (name, offset, size, strb) in enumerate(SUB_CAP_WRITES):
    prev, target, nxt = layout.cap(3 * i), layout.cap(3 * i + 1), layout.cap(3 * i + 2)
    for addr in (prev, target, nxt):
      await write_tagged_cap(tb, addr)
    assert await tag_of(tb, target) == 1, f"{name}: setup, target not tagged"

    addr = target + offset
    await sized_write(tb, addr, 0, strb, size)

    assert await tag_of(tb, target) == 0, f"{name}: tag survived a sub-capability untagged write"
    assert await tag_of(tb, prev) == 1, f"{name}: previous capability's tag was disturbed"
    assert await tag_of(tb, nxt) == 1, f"{name}: next capability's tag was disturbed"

    # The written bytes land, and the other bytes of a lower-half word are kept.
    word = await tb.driver.cpu_read(addr & ~7, 3)
    assert word.resp == RESP_OKAY
    mask = strb_mask(strb)
    assert word.data & mask == NEW_DATA & mask, f"{name}: written bytes missing"
    if offset < 8:
      assert word.data & ~mask & (2**64 - 1) == BASE_DATA & ~mask & (2**64 - 1), (
        f"{name}: unwritten bytes were modified"
      )


@tb_test
async def untagged_subcap_write_leaves_untagged_cap_untagged(tb):
  """A sub-capability write without a tag, to a capability without one, leaves it untagged."""
  layout = await bring_up_serving(tb)
  for i, (name, offset, size, strb) in enumerate(SUB_CAP_WRITES):
    target = layout.cap(i)
    await sized_write(tb, target + offset, 0, strb, size)
    assert await tag_of(tb, target) == 0, name


PARTIAL_TAGGED = "tagged sub-capability write is accepted as a tag"


@tb_test
async def tagged_subcap_write_does_not_set_tag(tb):
  """A tagged write that covers less than a capability must not set or keep a tag.

  Known failure: the DUT takes the tag from the write's user bit even for a partial write.
  """
  layout = await bring_up_serving(tb)
  for i, (name, offset, size, strb) in enumerate(SUB_CAP_WRITES):
    fresh, tagged = layout.cap(2 * i), layout.cap(2 * i + 1)
    await sized_write(tb, fresh + offset, 1, strb, size)  # onto an untagged capability
    tag = await tag_of(tb, fresh)
    with expect_known_failure(PARTIAL_TAGGED):
      assert tag == 0, f"{name}: sub-cap tagged write created a tag"

    await write_tagged_cap(tb, tagged)  # onto a tagged one: the partial write must clear it
    await sized_write(tb, tagged + offset, 1, strb, size)
    tag = await tag_of(tb, tagged)
    with expect_known_failure(PARTIAL_TAGGED):
      assert tag == 0, f"{name}: sub-cap tagged write kept a tag"


@tb_test(reconfigures=False)
@cocotb.parametrize(bursts=["in_flit", "any"])
async def random_axi_rw_ops(tb, bursts):
  """Random write bursts over the DRAM range read back with the data and tags written.

  `in_flit` bursts stay inside one tag flit window; `any` bursts may cross one, which fails on a
  DUT that only takes requests inside one window.
  """
  await serve_boot_layout(tb)
  window = LEAF_FLIT_CAPS if bursts == "in_flit" else None
  await run_random_rw_sequence(tb, tb.dram_mem_base, tb.dram_mem_length, window_caps=window)
