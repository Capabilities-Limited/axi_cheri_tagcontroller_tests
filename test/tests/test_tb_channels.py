"""Testbench self-tests, not DUT tests: blocking put and get on the tb channels."""

import cocotb
from tb import tb_test
from tb.axi import Ax


@tb_test(reconfigures=False)
async def concurrent_puts_complete_at_their_own_handshake(tb):
  """Two blocking puts started together each return when the DUT takes their own beat."""
  cfg = tb.driver.cfg
  await tb.tick(20)
  first = cocotb.start_soon(cfg.ar(Ax(addr=0x0)))
  second = cocotb.start_soon(cfg.ar(Ax(addr=0x0)))
  await cfg.r()
  assert first.done() and cfg.ar.count >= 1, "put did not return after the DUT took the beat"
  # The port takes the second AR only after the first R was collected.
  await cfg.r()
  await first
  await second
  assert cfg.ar.count == 2
  assert not cfg.r.can_peek()


@tb_test(reconfigures=False)
async def reset_fails_a_blocked_put(tb):
  """A channel reset makes a blocked put raise."""
  cfg = tb.driver.cfg
  await tb.tick(20)
  # The port takes a second AR only after the first R was collected, so the second put blocks.
  first = cocotb.start_soon(cfg.ar(Ax(addr=0x0)))
  second = cocotb.start_soon(cfg.ar(Ax(addr=0x0)))
  await tb.tick(20)
  assert first.done() and not second.done()
  tb.driver.reset_cfg_interface()
  try:
    await second
  except RuntimeError as err:
    assert "reset" in str(err)
  else:
    raise AssertionError("a blocked put survived a channel reset")


@tb_test(reconfigures=False)
async def explicit_views_do_not_block(tb):
  """can_put, put, can_peek, peek and drop return at once."""
  cfg = tb.driver.cfg
  await tb.tick(20)
  cfg.r.demand = False  # R ready follows FIFO space, not a waiting get
  assert cfg.ar.can_put()
  cfg.ar.put(Ax(addr=0x0))  # returns at once, before the DUT takes the beat
  assert cfg.ar.count == 0
  for _ in range(50):
    if cfg.r.can_peek():
      break
    await tb.tick(1)
  assert cfg.r.can_peek(), "no R beat arrived"
  first = cfg.r.peek()
  assert cfg.r.peek() == first, "peek removed the item"
  cfg.r.drop()
  assert not cfg.r.can_peek(), "drop left the item in the FIFO"
