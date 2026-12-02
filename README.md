# axi_cheri_tagcontroller_tests

This work has been assisted by an LLM.

cocotb tests for [`axi_cheri_tagcontroller`](https://github.com/Capabilities-Limited/axi_cheri_tagcontroller),
simulated with Verilator. The tests started as a GoogleTest suite in the DUT repository. They
moved here from GoogleTest to cocotb, and this repository extends them.

## Getting started

You need [Nix](https://nixos.org/download/) with flakes enabled
(`experimental-features = nix-command flakes` in `~/.config/nix/nix.conf`). Nix provides every
other tool: Verilator, Bender, gcc, Python and uv. uv installs cocotb from `uv.lock`.

```
git clone git@github.com:Capabilities-Limited/axi_cheri_tagcontroller_tests.git
cd axi_cheri_tagcontroller_tests
nix develop                                   # enter the dev shell with all the tools
uv run python scripts/run.py                  # fetch DUT main, build the simulator, run every test
```

The first run fetches the DUT's `main` branch, builds the Verilator model, then runs all the
tests. It prints a summary table and exits non-zero if a test fails. A test that a parameter set
cannot run is skipped: with `INIT_LOCKED=1`, for example, every test that configures its own
layout.

Then, to work on some tests without rebuilding:

```
uv run python scripts/run.py --tests test_config,test_flush_resume --no-build
```

Results are in `<build dir>/runs/<run name>/results.xml`, so `build/default-dut=main/runs/all/`
for a full run with the default parameters against DUT `main`. A `--tests` run gets its own run
name, or the one given by `--run-name`.

### Without entering the dev shell

`nix run` does the same from anywhere in the checkout, with the same arguments after `--`:

```
nix run                                       # run every test
nix run . -- --tests test_config --no-build
```

| `nix run .#<app>` | Does |
|---|---|
| `test` (the default) | build the harness and run the tests: `scripts/run.py` |
| `ci` | clean, then run one CI leg: `scripts/ci.sh` |
| `clean` | remove `build/` |
| `test-report` | turn `results.xml` files into a Markdown summary |
| `throughput-report` | tabulate and compare throughput sweeps |
| `diff-handshakes` | compare the pin traces of two testbench revisions |
| `diagrams` | render `docs/resources/*.d2` to SVG |

`nix flake show` lists them too.

## Running the tests

```
uv run python scripts/run.py --tests <module>,...       # some test modules (default: all)
uv run python scripts/run.py --no-build                 # reuse the last build
uv run python scripts/run.py --set LEAF_FLIT_BITS=16    # another DUT parameter set
uv run python scripts/run.py --mem rd.latency=8         # another memory shape, for every test
uv run python scripts/run.py --dut my-branch            # a DUT branch, tag or full sha
uv run python scripts/run.py --dut ../axi_cheri_tagcontroller   # a local DUT checkout
uv run python scripts/run.py --define TAGCTRL_ECC       # a Verilog define, its own build directory
uv run python scripts/run.py --seed 7                   # other random values (default: 0)
uv run python scripts/run.py --tests <module> --waves   # also write a waveform (dump.vcd)
uv run python scripts/run.py --help                     # every option
./scripts/clean.sh                                      # remove build/
```

Each parameter set and DUT revision builds in its own directory under `build/`, named
`<params>-dut=<DUT>`, such as `build/default-dut=main/`, so they can sit side by side. A name
longer than 60 characters is replaced by a hash.

Every random choice of the testbench (random traffic, memory jitter and stalls) comes from
`--seed`, which the log prints at the start. Each test derives its own seed from it and the test
name, so a test draws the same values whether it runs alone or with others.

## Choosing the DUT revision

- `run.py --dut <branch|tag|full sha>` tests that revision of the DUT. The default is `main`. A
  short sha fails, because the remote resolves ref names and full object ids only. The error
  says so.
- `run.py --dut <dir>` tests a local checkout of the DUT, uncommitted changes included. A
  directory counts as a checkout when it has a `Bender.yml`. The build uses a copy, so the
  checkout stays untouched.

This repository has no `Bender.yml` or `Bender.lock`. Bender runs in the DUT's own tree, so the
dependencies are the ones that DUT revision declares in its `Bender.yml` and `Bender.lock`. This
repository adds only the testharness, `test/hdl/tag_ctrl_testharness.sv`, to the file list. A DUT
revision whose `Bender.lock` is out of date fails to build, and the fix belongs in the DUT.

Requests that span several tag flits are legal AXI, and the tests send them. A DUT that only
takes requests inside one tag flit fails those tests: the crossing tests in
`test_flit_windows.py`, `test_read_tags.py` (including the read orderings with an X),
`test_tag_errors.py`, and `random_axi_rw_ops/bursts=any` in `test_tags.py`.

## ECC tests

`test/tests/test_ecc.py` tests SECDED ECC in the tag caches. It needs a DUT with the `ecc_en`
parameter, such as the DUT `ecc` branch, built with the Verilog define `TAGCTRL_ECC`, which sets
`ecc_en` in the testharness. Without the define the tests skip, and so they skip in CI, which
does not pass it.

```
uv run python scripts/run.py --dut ecc --define TAGCTRL_ECC --tests test_ecc
```

The DUT's own `Bender.yml` and `Bender.lock` pin an HPDcache with ECC, so no other checkout is
needed. `--define NAME[=VALUE]` passes any Verilog define to Verilator and gives the build its own
directory. The tests read the defines of their build in `TAGCTRL_DEFINES`, comma separated.

The tests flip bits in the SRAM models of the root and leaf tag caches through VPI
(`test/tb/ecc.py`, which handles an HPDcache with one SRAM per word and one with ECC over a whole
row). They check that single-bit errors are corrected, that double-bit errors in clean lines are
recovered by a refetch, that double-bit errors in dirty lines are reported (SLVERR, tag cleared),
and that no read returns a tag that was not written.

## Architecture

How the repository builds and runs the tests:

![Repository and build](docs/resources/repo_build.svg)

How the cocotb testbench is put together:

![Testbench](docs/resources/testbench.svg)

The diagrams follow your light or dark theme. To change one, edit its `.d2` source in
`docs/resources/` and run `nix run .#diagrams`.

## Writing tests

Tests live in `test/tests/`. A test is an `async` function decorated with `@tb_test`, which hands
it `tb`, the testbench, after a reset:

- `tb.driver` sends one request at a time (`cpu_read`, `cpu_write`) and accesses the cfg registers
  (`cfg_write`, `cfg_read`, `perf_select`, ...).
- `tb.traffic.run(txns, window=None)` sends many requests at once, at most `window` outstanding,
  and returns every response and its timing. Build `txns` with `cap_read`, `cap_write`,
  `burst_read` and `burst_write` from `tb.traffic`.
- `tb.mem` is the memory behind the controller: `peek64`, `poke64`, a log of the requests each
  port accepted, and each port's timing (`tb.mem.rd.reconfigure(latency=8)`).

`test/tb/scenarios.py` brings the controller up (`bring_up_serving`), and `test/tb/checks.py`
holds shared checks. For a known bug or parameter-dependent behaviour, wrap the failing part of a
test in `with expect_failure_if(cond, reason):`. The test passes while that part fails, and fails
once it passes, so the expectation gets revisited. `expect_known_failure(reason)` is the same
with `cond` true.

Each module covers one area of the controller. Put a new test in the module of the behaviour it
checks, whatever number of requests it sends:

| Module | Covers |
|---|---|
| `test_config.py` | the cfg interface: configure, start, stop, the config lock |
| `test_flush_resume.py` | stop, resume and flush, with and without the lock |
| `test_tags.py` | what writes do to tags: sub-capability writes, random bursts |
| `test_flit_windows.py` | requests inside, at the edges of, and across tag flit windows |
| `test_write_pipeline.py` | writes in flight together: their tags, and how they reach memory |
| `test_read_tags.py` | each read burst returns its own tags, whatever is queued around it |
| `test_tag_store_protection.py` | CPU requests to the tag table, and requests queued behind them |
| `test_tag_errors.py` | memory errors on tag table reads, on bursts inside and across flits |
| `test_ecc.py` | ECC in the tag caches: bit flips injected through VPI (skipped without `--define TAGCTRL_ECC`) |
| `test_leaf_cancel.py` | the speculative leaf lookup |
| `test_perf_counters.py` | the performance counters |
| `test_throughput.py` | throughput and latency (see below) |
| `test_tb_channels.py` | the testbench's own channels, not the DUT |

The dev shell has ruff: run `ruff check test scripts` and `ruff format test scripts` before
committing.

## Throughput

`test/tests/test_throughput.py` measures throughput and latency at 1 to 16 outstanding requests
against a pipelined memory. It checks every response but never fails on a slow controller, and
writes each sweep to `<build dir>/runs/<run name>/throughput/`. To compare two DUT revisions,
run it against each, then:

```
scripts/throughput-report.py before=build/<a>/runs/<name> after=build/<b>/runs/<name>
```

## Environment variables

| Variable | Effect |
|---|---|
| `TAGCTRL_INIT_START`, `TAGCTRL_INIT_LOCKED`, `TAGCTRL_ALLOW_RESUME`, `TAGCTRL_ALLOW_FLUSH_WHEN_LOCKED`, `TAGCTRL_ROOT_FLIT_BITS`, `TAGCTRL_LEAF_FLIT_BITS`, `TAGCTRL_GROUPING_FACTOR` | DUT parameters, read by `scripts/ci.sh` only, which passes them to `run.py` as `--set` |
| `TAGCTRL_MEM_<RD\|WR>_<FIELD>` | a memory port setting for every test, as `run.py --mem` sets it (the fields of `ReadPortCfg` and `WritePortCfg` in `test/tb/memory.py`) |
| `TAGCTRL_DEFINES` | the Verilog defines of the build, comma separated. `run.py --define` sets it and the tests read it (`test_ecc.py` skips without `TAGCTRL_ECC`) |
| `HSDUMP_DIR`, `HSDUMP_STACK` | record every pin handshake of each test to `$HSDUMP_DIR/<stack>/` (`HSDUMP_STACK`, default `tb`), to compare two testbench revisions with `scripts/diff_handshakes.py` |

## CI

The GitHub workflow has no push or pull request trigger. It runs in two cases:

- The DUT repository calls it on each push to one of its branches, as a reusable workflow
  (`workflow_call`), with the pushed sha as `dut_rev`. The workflow file and the tests come from
  `main` of this repository. A caller may pass `tests_ref` to take the tests from another branch,
  tag or sha of this repository, and the DUT workflow does not.
- Someone starts it with Run workflow in the Actions tab. It takes an optional `dut_rev` (a
  branch, tag or full sha, default `main`) and tests the sources of the ref chosen in the tab.

Every run covers every combination of `TAGCTRL_ALLOW_RESUME` and
`TAGCTRL_ALLOW_FLUSH_WHEN_LOCKED`. Each leg runs `nix run` apps you can run locally:
`nix run .#ci -- --dut <branch>` with the leg's `TAGCTRL_*` variables set, then
`nix run .#test-report` for its summary. A last job puts every leg in one table.
