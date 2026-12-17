#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 lyra XE1POC
"""Build the MD-UV390 port and package the codec-free firmware for each power variant."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
WORK = ROOT / ".build"
SOURCE_URL = "https://github.com/donttellmeimcute/DM32-nxdn-p25.git"
SOURCE_COMMIT = "f72c12bdd51845379db373ddcb5a7e7f4395e67c"
SHARED_ENHANCEMENTS_COMMIT = "82dc0e338316430a7db650a18bfd5a26917e370d"
RFOUNDRY_COMMIT = "e89121e97a314f0ddd0475f848713ba10710d7db"
BOARD = "mduv380"
POWER_OPTIONS = ("5w", "10w")
STM32_SUBMODULES = ("cmsis-core", "cmsis-device-f4", "stm32f4xx-hal-driver", "tinyusb")
BUILD_FEATURES = {
    "CONFIG_MONITOR_SCAN": "y",
    "CONFIG_CW": "y",
    "CONFIG_SATELLITE_TLE": "y",
    "CONFIG_DSTAR": "y",
    "CONFIG_DSTAR_TX_EQ": "y",
    "CONFIG_M17": "y",
    "CONFIG_M17_HIFI_DEC": "n",
    "CONFIG_MDC1200": "y",
    "CONFIG_SFR": "n",
    "CONFIG_USB_NETWORK": "n",
    "CONFIG_HOTSPOT_SPLIT": "n",
}


def run(*command, cwd=ROOT, env=None):
    subprocess.run(command, cwd=cwd, env=env, check=True)


def revision(tree, *args):
    return subprocess.check_output(("git", *args), cwd=tree, text=True).strip()


def prepare(extended_fm=False, extended_tx=False):
    source = WORK / "dm32-source"
    tree = WORK / "firmware"
    if not (source / ".git").is_dir():
        source.mkdir(parents=True, exist_ok=True)
        if any(source.iterdir()):
            raise SystemExit(f"{source} must be empty before the first build")
        run("git", "init", "-q", cwd=source)
    head = subprocess.run(("git", "rev-parse", "--verify", "--quiet", "HEAD"), cwd=source,
                          capture_output=True, text=True)
    if head.returncode == 1:
        run("git", "fetch", "-q", "--depth=1", SOURCE_URL, SOURCE_COMMIT, cwd=source)
        run("git", "checkout", "-q", "--detach", SOURCE_COMMIT, cwd=source)
    elif head.returncode != 0 or head.stdout.strip() != SOURCE_COMMIT:
        raise SystemExit("The build source checkout is at the wrong revision")
    if revision(source, "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("The build source checkout has local changes")
    run(sys.executable, "-c", "from pathlib import Path; import sys; "
        "from tools.build_current import PIN, prepare; "
        "assert PIN == sys.argv[2], 'RadioFoundry pin changed'; "
        "prepare(Path(sys.argv[1]), dstar=True)", str(tree), RFOUNDRY_COMMIT, cwd=source)
    run("git", "submodule", "update", "--init", "--depth=1", "--jobs=4",
        *(f"third_party/{name}" for name in STM32_SUBMODULES), cwd=tree)
    for patch in sorted((ROOT / "patches").glob("*.patch")):
        run("git", "apply", "-C1" if patch.name.startswith("01-") else "--binary", patch, cwd=tree)
    if extended_fm or extended_tx:
        run("git", "apply", "--binary", ROOT / "extended-fm.patch", cwd=tree)
    if extended_tx:
        run("git", "apply", "--binary", ROOT / "extended-tx.patch", cwd=tree)
    run(sys.executable, "tools/i18n.py", "--sync", cwd=tree)
    shutil.copyfile(ROOT / "AUTHORS", tree / "AUTHORS")
    return source, tree


def package_variant(tree, out, power, commit, git_time, jobs, env, extended_fm=False, extended_tx=False):
    version = commit[:8] + ("-xtx" if extended_tx else "-xfm" if extended_fm else "")
    build = f"build/uv390-{power}"
    if env.get("CONFIG_AIR_RAW") == "y":
        build += "-air-raw"
    if extended_fm or extended_tx:
        build += "-ext-tx" if extended_tx else "-ext-fm"
    suffix = "-10w" if power == "10w" else ""
    run("make", "--no-print-directory", "-s", f"-j{jobs}", f"BOARD={BOARD}", f"POWER={power}",
        f"BUILD={build}", f"GITVERSION={version}", "GITDIRTY=", f"RFOUNDRY_GIT_TIME={git_time}",
        "all", "stack-check", cwd=tree, env=env)
    run(sys.executable, "tools/release.py", "--board", BOARD, "--build-option", f"POWER={power}",
        "--version", f"uv390-{version}", "--git", commit,
        "--bin", f"{build}/rfoundry_{BOARD}{suffix}.bin", "--out", out, cwd=tree, env=env)
    manifest = json.loads((out / f"rfoundry-{BOARD}{suffix}-uv390-{version}.json").read_text())
    if env.get("CONFIG_AIR_RAW") == "y" and "AIR_RAW" not in manifest["features"].split(","):
        raise SystemExit("Diagnostic image missing AIR_RAW")
    if (manifest["board"] != BOARD or manifest["build_options"]["POWER"] != power
            or not {"MONITOR_SCAN", "CW", "SATELLITE_TLE", "P25_ADP"}.issubset(manifest["features"].split(","))):
        raise SystemExit(f"The {power} package is missing its standard signal tools or has the wrong board")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--power", choices=POWER_OPTIONS, help="Build one power class. The default builds both.")
    parser.add_argument("--cross", default=os.environ.get("CROSS", "arm-none-eabi-"))
    parser.add_argument("--jobs", type=int, default=min(os.cpu_count() or 2, 8))
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--air-raw", action="store_true", help="build the optional AIR_RAW diagnostic image")
    extended = parser.add_mutually_exclusive_group()
    extended.add_argument("--extended-tx", action="store_true", help="experimental multimode RX/TX, 200-260 MHz")
    extended.add_argument("--extended-fm", action="store_true", help="experimental manual narrow FM, 200-260 MHz")
    args = parser.parse_args()
    compiler = shutil.which(args.cross + "gcc")
    if compiler is None:
        parser.error(f"{args.cross}gcc is missing. Install Arm GNU Toolchain or pass --cross.")
    if args.jobs < 1:
        parser.error("--jobs must be positive")

    if args.air_raw:
        BUILD_FEATURES.update(CONFIG_AIR_RAW="y", CONFIG_DEBUGLINK="y")
    source, tree = prepare(args.extended_fm, args.extended_tx)
    commit = revision(ROOT, "rev-parse", "HEAD")
    git_time = revision(ROOT, "show", "-s", "--format=%ct", commit)
    run("git", "fetch", "-q", "--depth=1", ROOT, commit, cwd=tree)
    env = {**os.environ, **BUILD_FEATURES, "CROSS": str(Path(compiler).absolute())[:-3]}
    out = args.out.resolve() / "air-raw" if args.air_raw else args.out.resolve()
    if args.extended_fm or args.extended_tx:
        out /= "extended-tx" if args.extended_tx else "extended-fm"
    powers = (args.power,) if args.power else POWER_OPTIONS
    for power in powers:
        package_variant(tree, out, power, commit, git_time, args.jobs, env, args.extended_fm, args.extended_tx)

    shutil.copyfile(source / "LICENSE", out / "LICENSE-GPL.txt")
    shutil.copyfile(tree / "LICENSE", out / "LICENSE-RadioFoundry.txt")
    for name in ("AUTHORS", "CONTRIBUTORS"):
        if (tree / name).is_file():
            shutil.copyfile(tree / name, out / name)
    notices = out / "third-party-notices"
    shutil.copytree(tree / "LICENSES", notices, dirs_exist_ok=True)
    shutil.copyfile(tree / "platform" / "stm32f4" / "THIRD_PARTY", notices / "STM32F4.txt")
    for name in ("codec2", "mbe"):
        shutil.copyfile(tree / "core" / name / "THIRD_PARTY", notices / f"{name}.txt")
    provenance = {"port": commit, "dm32-nxdn-p25": SOURCE_COMMIT,
                  "shared_enhancements": SHARED_ENHANCEMENTS_COMMIT, "radiofoundry": RFOUNDRY_COMMIT,
                  "arm_gcc": subprocess.check_output((compiler, "--version"), text=True).splitlines()[0],
                  "power": powers, "feature_overrides": BUILD_FEATURES, "extended_fm": args.extended_fm,
                  "extended_tx": args.extended_tx, "radio_tested": False}
    (out / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
