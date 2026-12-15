#!/usr/bin/env python3
"""Run focused tests against the PWM state machine in firmware/backlight.c."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, required=True,
                        help="configured ipodmini2g simulator build")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    build_dir = args.build_dir.resolve(strict=True)
    source = Path(__file__).with_name("backlight-pwm-test.c")
    include_dirs = (
        build_dir,
        root / "apps",
        root / "apps/gui",
        root / "apps/recorder",
        root / "firmware",
        root / "firmware/export",
        root / "firmware/include",
        root / "firmware/kernel/include",
        root / "firmware/asm",
        root / "firmware/target/arm/ipod/mini2g",
        root / "firmware/target/arm/ipod",
        root / "firmware/target/arm/pp",
        root / "firmware/target/arm",
        root / "firmware/target/hosted/sdl",
        root / "firmware/target/hosted",
        root / "uisimulator/sdl",
        root / "uisimulator/common",
        root / "lib/rbcodec/metadata",
        root / "lib/rbcodec/dsp",
        root / "lib/rbcodec",
        root / "lib/skin_parser",
        root / "lib",
    )

    with tempfile.TemporaryDirectory(prefix="rockbox-backlight-pwm-") as temp:
        executable = Path(temp) / "backlight-pwm-test"
        command = [
            os.environ.get("CC", "cc"),
            "-std=gnu11",
            "-ffunction-sections",
            "-fdata-sections",
            "-Wl,--gc-sections",
            "-DDEBUG",
            "-DIPOD_MINI2G",
            "-DSIMULATOR",
            "-DHAVE_TEST_PLUGINS",
            "-DOS_USE_BYTESWAP_H",
        ]
        command.extend(f"-I{directory}" for directory in include_dirs)
        command.extend((str(source), "-o", str(executable)))
        subprocess.run(command, cwd=root, check=True)
        subprocess.run([str(executable)], cwd=root, check=True)


if __name__ == "__main__":
    main()
