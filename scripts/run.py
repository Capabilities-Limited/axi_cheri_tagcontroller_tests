#!/usr/bin/env python3
"""Build the testharness with Verilator and run the cocotb tests against it.

The DUT is built from its own tree, with its own Bender.yml and Bender.lock, so the dependencies
are the ones that DUT revision declares. This repository adds only the testharness. Each parameter
set and DUT revision gets its own build directory, so they build side by side.

Examples:
  scripts/run.py                                   all tests
  scripts/run.py --tests test_config               one test module
  scripts/run.py --set AXI_ID_WIDTH=8              another parameter set, its own build directory
  scripts/run.py --dut my-branch                   a DUT branch, tag or full sha (default: main)
  scripts/run.py --dut ../axi_cheri_tagcontroller  a local DUT checkout, its own build directory
  scripts/run.py --define TAGCTRL_ECC              a Verilog define, its own build directory
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOP = "tag_ctrl_testharness"
DUT_URL = "https://github.com/Capabilities-Limited/axi_cheri_tagcontroller.git"
HARNESS_DIR = ROOT / "test" / "hdl"
WARNINGS = [
  "-Wno-PINMISSING",
  "-Wno-ENUMVALUE",
  "-Wno-ZEROREPL",
  "-Wno-IMPLICIT",
  "-Wno-fatal",
  "-Werror-USERFATAL",
  "-Wno-PINCONNECTEMPTY",
  "-Wno-ASSIGNDLY",
  "-Wno-DECLFILENAME",
  "-Wno-UNUSED",
  "-Wno-UNOPTFLAT",
  "-Wno-BLKANDNBLK",
  "-Wno-style",
  "-Wall",
]


def dut_source(spec):
  """-> (directory, None) for a local DUT checkout, or (None, revision) for a branch, tag or sha."""
  path = Path(spec)
  if (path / "Bender.yml").is_file():
    return path.resolve(), None
  return None, spec


def build_key(params, spec, waves=False, defines=()):
  parts = [f"{k}={v}" for k, v in sorted(params.items())] or ["default"]
  if waves:  # a traced model, so its own build directory
    parts.append("waves")
  if defines:  # Verilog defines, so their own build directory
    parts.append("D=" + ",".join(sorted(defines)))
  local, rev = dut_source(spec)
  if local:  # a local DUT checkout, so its own build directory
    parts.append(f"dut={local.name}-" + hashlib.sha1(str(local).encode()).hexdigest()[:8])
  else:
    parts.append("dut=" + re.sub(r"[^A-Za-z0-9._-]+", "-", rev)[:40])
  key = "-".join(parts)
  return key if len(key) <= 60 else hashlib.sha1(key.encode()).hexdigest()[:10]


def git(directory, *args, hint=""):
  done = subprocess.run(
    ["git", "-C", str(directory), *args], check=False, capture_output=True, text=True
  )
  if done.returncode:
    sys.exit(f"git {' '.join(args)} failed ({done.returncode}):\n{done.stderr}{hint}")


def fetch_dut(rev, dst):
  """A one-commit checkout of a DUT branch, tag or full sha. It keeps dst/.bender between runs.
  A short sha fails, because git fetch accepts a ref name or a full object id and nothing between."""
  dst.mkdir(parents=True, exist_ok=True)
  if not (dst / ".git").exists():
    git(dst, "init", "-q")
  hint = ""
  if re.fullmatch(r"[0-9a-f]{4,39}", rev):
    hint = f"--dut {rev}: if this is an abbreviated sha, give the full 40-character sha\n"
  git(dst, "fetch", "-q", "--depth", "1", DUT_URL, rev, hint=hint)
  git(dst, "checkout", "-q", "--force", "--detach", "FETCH_HEAD")


def copy_dut(src, dst):
  """A copy of a local DUT checkout, uncommitted changes included. It keeps dst/.bender, so the
  dependencies are not fetched again, and it leaves the checkout itself untouched."""
  dst.mkdir(parents=True, exist_ok=True)
  for entry in dst.iterdir():
    if entry.name == ".bender":
      continue
    if entry.is_dir() and not entry.is_symlink():
      shutil.rmtree(entry)
    else:
      entry.unlink()
  shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git", ".bender"), dirs_exist_ok=True)


def prepare(bdir, spec):
  """Bender root for one build: the DUT's own tree, with its Bender.yml and Bender.lock, plus the
  shallow git wrapper in Bender.local. Returns the root."""
  root = bdir / "dut"
  local, rev = dut_source(spec)
  if local:
    copy_dut(local, root)
  else:
    fetch_dut(rev, root)
  (root / "Bender.local").write_text(f"git: {ROOT / 'scripts' / 'shallow-git'}\n")
  return root


def bender(root, *args):
  done = subprocess.run(
    ["bender", "-d", str(root), *args], check=False, capture_output=True, text=True
  )
  if done.returncode:
    sys.exit(f"bender {' '.join(args)} failed ({done.returncode}):\n{done.stderr}")
  return done.stdout


def file_list(bdir, root):
  """The DUT's sources and those of its dependencies, then the testharness of this repository."""
  out = bender(root, "script", "verilator")
  keep = [
    ln
    for ln in out.splitlines()
    if ln.strip() and not ln.startswith("warning") and not ln.lstrip().startswith("╰")
  ]
  keep += [f"+incdir+{HARNESS_DIR}", str(HARNESS_DIR / "tag_ctrl_testharness.sv")]
  (bdir / "files.f").write_text("\n".join(keep) + "\n")
  return bdir / "files.f"


def main():
  ap = argparse.ArgumentParser(
    description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
  )
  ap.add_argument(
    "--set",
    action="append",
    default=[],
    metavar="KEY=VALUE",
    help="a harness parameter, passed to Verilator as -G (repeatable)",
  )
  ap.add_argument("--tests", default="", help="comma-separated test modules (default: all)")
  ap.add_argument(
    "--dut",
    default="main",
    metavar="REV|DIR",
    help="the DUT to test: a branch, tag or full sha of axi_cheri_tagcontroller, or a local "
    "checkout, uncommitted changes included (default: main). A directory counts as a checkout "
    "when it has a Bender.yml",
  )
  ap.add_argument(
    "--define",
    action="append",
    default=[],
    metavar="NAME[=VALUE]",
    help="a Verilog define for the build, for example TAGCTRL_ECC (repeatable). The tests see "
    "the defines of their build in TAGCTRL_DEFINES",
  )
  ap.add_argument(
    "--build-root", type=Path, default=ROOT / "build", help="where build directories go"
  )
  ap.add_argument(
    "--seed",
    type=int,
    default=0,
    help="seed for every random choice of the testbench (default: 0). Each test derives its own "
    "from it and the test name, so a test draws the same values alone or with others",
  )
  ap.add_argument(
    "--mem",
    action="append",
    default=[],
    metavar="PORT.FIELD=VALUE",
    help="a memory port setting for every test, for example rd.latency=8 or wr.order=by_id "
    "(repeatable). Exported as TAGCTRL_MEM_<PORT>_<FIELD>",
  )
  ap.add_argument(
    "--run-name",
    default=None,
    help="directory under runs/ for the results (default: all, or one per --tests value)",
  )
  ap.add_argument(
    "--no-build", action="store_true", help="skip Bender and Verilator, reuse the build"
  )
  ap.add_argument("--jobs", type=int, default=os.cpu_count(), help="Verilator build jobs")
  ap.add_argument("--rebuild", action="store_true", help="rebuild even if the build is current")
  ap.add_argument(
    "--waves",
    action="store_true",
    help="build with tracing (its own build directory) and write the waveform of the run to "
    "dump.vcd next to its results.xml. Slow: run few tests",
  )
  args = ap.parse_args()

  from cocotb_tools.runner import get_runner

  # The simulator process inherits sys.path, so the tests can import the tb package.
  sys.path.insert(0, str(ROOT / "test"))

  params = dict(s.split("=", 1) for s in args.set)
  bdir = args.build_root / build_key(params, args.dut, args.waves, args.define)
  runner = get_runner("verilator")
  if not args.no_build:
    root = prepare(bdir, args.dut)
    if args.rebuild:  # cocotb_tools ignores `always` for Verilator, so delete the objects
      shutil.rmtree(bdir / "obj", ignore_errors=True)
    t0 = time.time()
    bender(root, "checkout")
    files = file_list(bdir, root)
    build(runner, args, bdir, files, params)
    print(f"build ready in {time.time() - t0:.1f} s: {bdir}", flush=True)
  return test(runner, args, bdir)


def build(runner, args, bdir, files, params):
  build_args = [
    "-f",
    str(files),
    "--top-module",
    TOP,
    "--timing",
    "--unroll-count",
    "256",
    *WARNINGS,
    "-O3",
    "-j",
    str(args.jobs),
    *[f"+define+{d}" for d in args.define],
  ]
  runner.build(
    sources=[],
    hdl_toplevel=TOP,
    build_dir=bdir / "obj",
    parameters=params,
    build_args=build_args,
    waves=args.waves,
  )


def test(runner, args, bdir):
  from cocotb_tools.runner import get_results

  mods = [t for t in args.tests.split(",") if t] or sorted(
    p.stem for p in (ROOT / "test/tests").glob("test_*.py")
  )
  name = args.run_name or (
    "all" if not args.tests else "tests-" + hashlib.sha1(args.tests.encode()).hexdigest()[:8]
  )
  run = bdir / "runs" / name
  run.mkdir(parents=True, exist_ok=True)
  # The simulator inherits the environment, so these settings need no rebuild.
  for setting in args.mem:
    key, sep, value = setting.partition("=")
    port, dot, fld = key.partition(".")
    if not (sep and dot and port and fld):
      sys.exit(f"--mem {setting}: expected PORT.FIELD=VALUE")
    os.environ[f"TAGCTRL_MEM_{port.upper()}_{fld.upper()}"] = value
  # The throughput tests write their sweeps under here (`record_sweep` in test/tb/traffic.py).
  os.environ["TAGCTRL_RUN_DIR"] = str(run)
  # The Verilog defines of the build, for tests that depend on them (see test_ecc.py).
  os.environ["TAGCTRL_DEFINES"] = ",".join(args.define)
  print(f"random seed: {args.seed} (run.py --seed {args.seed} repeats this run)")
  results = runner.test(
    hdl_toplevel=TOP,
    hdl_toplevel_lang="verilog",
    test_module=mods,
    test_dir=ROOT / "test/tests",
    build_dir=bdir / "obj",
    results_xml=run / "results.xml",
    seed=args.seed,
    waves=args.waves,
  )
  print(f"results: {results}")
  if args.waves and (ROOT / "test/tests/dump.vcd").exists():  # written into the test directory
    shutil.move(ROOT / "test/tests/dump.vcd", run / "dump.vcd")
    print(f"waveform: {run / 'dump.vcd'}")
  _, failed = get_results(results)
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
