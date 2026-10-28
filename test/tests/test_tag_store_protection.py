"""The tag table is out of the CPU's reach.

The controller answers a CPU request to the tag table with DECERR. The request never reaches
memory, and the legal requests queued behind it are unaffected.
"""

from tb import tb_test
from tb.axi import RESP_DECERR, RESP_OKAY
from tb.checks import expect_all_okay_b, expect_burst
from tb.scenarios import RandomRwExpectations, bring_up_serving, run_random_rw_sequence
from tb.traffic import burst_read, burst_write, cap_read, cap_write

FORGED = 0x5EEDF00D5EEDF00D  # never a tag table word: only cap 0 is tagged here


@tb_test
async def tag_store_aliasing_access(tb):
  """CPU accesses to the tag table get DECERR, and none of the writes reaches the memory."""
  drv = tb.driver
  layout = await bring_up_serving(tb)
  tb.mem.clear_log()

  exp = RandomRwExpectations(
    expect_user_tag=False, expected_b_resp=RESP_DECERR, expected_r_resp=RESP_DECERR, repetitions=10
  )
  # The table: one leaf bit per cap, then the root line.
  table_bytes = layout.covered_caps // 8 + 64
  await run_random_rw_sequence(tb, layout.tag_table_base, table_bytes, exp)
  assert not tb.mem.wr.log, f"{len(tb.mem.wr.log)} rejected writes reached the memory"

  status = await drv.cfg_read(0x000)
  assert status & 0x1, "FSM left SERVING state during aliasing test"

  # Tag cap 0, so its root bit is 1 and its leaf word is read, then try to overwrite the start of
  # the tag table, where its leaf word lives, and every word of the table's root line.
  data_addr = layout.covered_base
  assert (await drv.cpu_write(data_addr, 0xDEADBEEF, 1)).resp == RESP_OKAY, "tagged write"
  tag_base = await drv.cfg_read(0x020)
  root_line = tag_base + layout.covered_caps // 8
  for addr in [tag_base] + [root_line + 8 * i for i in range(8)]:
    forged = await drv.cpu_write(addr, FORGED, 0)
    assert forged.resp == RESP_DECERR, f"forged tag write at {addr:#x} was not rejected"
  stored = [b for t in tb.mem.wr.log for b in t.beats if b[0] == FORGED]
  assert not stored, "a forged tag write reached the memory"

  after = await drv.cpu_read(data_addr)
  assert after.resp == RESP_OKAY, "read after forgery, resp"
  assert after.user == 1, "read after forgery, tag"
  assert after.data == 0xDEADBEEF, "read after forgery, data"


@tb_test
async def legal_write_behind_illegal_write_is_not_redirected(tb):
  """A write to the tag table, then a legal write. Only the legal one reaches memory.

  The AX unit used to judge legality from its input instead of from the request it held, so a
  legal request right behind an illegal one sent the illegal one to memory, with the legal
  write's data.
  """
  layout = await bring_up_serving(tb)

  tag_store_addr = layout.tag_table_base
  writes = [
    cap_write(7, tag_store_addr, 0xBAD0BAD0BAD0BAD0, 0),
    burst_write(9, layout.cap(0), 0x9000, [1, 1]),
  ]
  result = await tb.traffic.run(writes)
  assert not result.timed_out, "writes did not complete"
  assert len(result.b) == 2, f"{len(result.b)} B beats"
  assert result.b[0].id == 7, "B 0 id"
  assert result.b[0].resp == RESP_DECERR, "B 0 resp"
  assert result.b[1].id == 9, "B 1 id"
  assert result.b[1].resp == RESP_OKAY, "B 1 resp"

  await expect_burst(tb, 1, layout.cap(0), 0x9000, 2, 1)
  for txn in tb.mem.wr.log:
    assert not (txn.addr == tag_store_addr and txn.beats and txn.beats[0][0] == 0x9000), (
      "the legal write's data was sent to the illegal address"
    )
  assert tb.mem.peek64(tag_store_addr) != 0x9000, "legal data landed in the tag store"
  assert tb.mem.peek64(tag_store_addr) != 0xBAD0BAD0BAD0BAD0, "illegal data landed in the tag store"


@tb_test
async def legal_read_behind_illegal_read_gets_its_own_data(tb):
  """Same for reads. A stray read of the tag table would put its beat in the R data FIFO,
  ahead of the legal read's data."""
  layout = await bring_up_serving(tb)
  w = burst_write(1, layout.cap(0), 0x9000, [1, 1])
  expect_all_okay_b(await tb.traffic.run([w]), [w])

  tag_store_addr = layout.tag_table_base
  tb.mem.poke64(tag_store_addr, 0x5EC0DE5EC0DE5EC0)
  result = await tb.traffic.run([cap_read(7, tag_store_addr), burst_read(9, layout.cap(0), 2)])
  assert not result.timed_out, "reads did not complete"
  assert len(result.r) == 5, f"{len(result.r)} beats"
  assert result.r[0].id == 7, "illegal read id"
  assert result.r[0].resp == RESP_DECERR, "illegal read resp"
  assert result.r[0].user == 0, "illegal read tag"
  for i in range(4):
    r = result.r[1 + i]
    assert r.id == 9, f"beat {i} id"
    assert r.resp == RESP_OKAY, f"beat {i} resp"
    assert r.data == 0x9000 + i, f"beat {i} data"
    assert r.user == 1, f"beat {i} tag"
