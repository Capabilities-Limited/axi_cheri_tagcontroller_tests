"""Fault injection in the SRAMs of the tag caches, for DUTs built with ECC (TAGCTRL_ECC).

The tests flip bits directly in the memory arrays of the behavioral ECC SRAM models of the root
and leaf tag caches (HPDcache instances), through VPI. Each SRAM entry holds one codeword (in
the data SRAMs of the tag caches one 1-bit word, or one whole row of words with row ECC, and in
the directory SRAMs one directory entry), so flipping one bit of an entry is a correctable error
and flipping two bits of an entry is an uncorrectable (detected) error.
"""

import random

CACHES = ("root", "leaf")


def memctrl(tb, cache):
  """The memory controller of the HPDcache of the root or leaf tag cache."""
  engine = tb.dut.i_axi_tagctrl_top.i_tag_lookup_engine
  wrapper = getattr(engine, f"i_{cache}_tag_cache_wrapper")
  return wrapper.i_hpdcache.hpdcache_ctrl_i.hpdcache_memctrl_i


def has_ecc(tb):
  """Whether the DUT was built with ECC in the tag caches."""
  try:
    _ = memctrl(tb, "leaf").gen_dir_sram[0].dir_sram.gen_sram_ecc  # raises without ECC
  except AttributeError:
    return False
  return True


def data_srams(tb, cache):
  """The data SRAM instances of a tag cache. The HPDcache has one per word of an access row, or,
  with ECC over whole rows, one per row. Older revisions have the word SRAMs outside a scope."""
  mc = memctrl(tb, cache)
  try:
    rows = mc.gen_data_sram_rows_ecc.gen_data_sram_row_ecc
  except AttributeError:
    pass
  else:
    for row in rows:
      yield row.data_sram
    return
  try:
    rows = mc.gen_data_sram_words.gen_data_sram_row
  except AttributeError:
    rows = mc.gen_data_sram_row
  for row in rows:
    for col in row.gen_data_sram_col:
      yield col.data_sram


def data_arrays(tb, cache):
  """The memory arrays of the data SRAMs of a tag cache."""
  for sram in data_srams(tb, cache):
    yield sram.gen_sram_ecc.ram_i.i_sram.mem


def dir_arrays(tb, cache):
  """The memory arrays of the directory SRAMs of a tag cache (one per way)."""
  mc = memctrl(tb, cache)
  for way in mc.gen_dir_sram:
    yield way.dir_sram.gen_sram_ecc.i_sram.i_sram.mem


def flip(mem, nbits, rng):
  """Flip `nbits` distinct random bits in every entry (codeword) of a memory array."""
  width = len(mem[0])
  for i in range(len(mem)):
    mask = 0
    for b in rng.sample(range(width), nbits):
      mask |= 1 << b
    mem[i].value = int(mem[i].value) ^ mask


def inject(tb, nbits, caches=CACHES, data=True, directory=True, seed=None):
  """Flip `nbits` bits in every codeword of the data and/or directory SRAMs of the tag caches.
  Returns the number of codewords hit."""
  rng = random.Random(seed)
  count = 0
  for cache in caches:
    arrays = []
    if data:
      arrays += list(data_arrays(tb, cache))
    if directory:
      arrays += list(dir_arrays(tb, cache))
    for mem in arrays:
      flip(mem, nbits, rng)
      count += len(mem)
  return count
