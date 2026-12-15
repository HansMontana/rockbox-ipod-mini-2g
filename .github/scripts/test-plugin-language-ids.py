#!/usr/bin/env python3
"""Check target-specific plugin language ID compatibility."""

import argparse
from pathlib import Path
import re


# Generated from incorporated upstream 14abb81c for native ipodmini2g,
# including its PWM-fading features but excluding the fork-only brightness
# feature.
UPSTREAM_IDS = {
    "LANG_DITHERING": 73,
    "LANG_CONTRAST": 158,
    "LANG_MENU_DISPLAY_OPTIONS": 616,
    "LANG_SLIDESHOW_MODE": 652,
    "LANG_HIDE_INFO": 718,
    "LANG_EQUALIZER_OPTIMIZER": 872,
}

FORK_IDS = {
    "LANG_BACKLIGHT_DAY_START": 873,
    "LANG_BACKLIGHT_NIGHT_START": 874,
    "LANG_DAY_BRIGHTNESS": 875,
    "LANG_NIGHT_BRIGHTNESS": 876,
    "LANG_SAME_AS_DAY": 877,
    "LANG_STOP_AFTER_CURRENT_TRACK": 878,
    "LANG_KEEP_CURRENT_TRACK_CONFIRM_1": 879,
    "LANG_KEEP_CURRENT_TRACK_CONFIRM_2": 880,
}

IPODVIDEO_IDS = {
    "LANG_STOP_AFTER_CURRENT_TRACK": 394,
    "LANG_MENU_SET_RATING": 395,
    "LANG_SLIDESHOW_MODE": 715,
    "LANG_BACKLIGHT_BRIGHTNESS": 730,
    "LANG_HIDE_INFO": 782,
    "LANG_EQUALIZER_OPTIMIZER": 939,
}


def read_enum(path):
    text = path.read_text(encoding="utf-8")
    return {
        name: int(value)
        for name, value in re.findall(
            r"^\s*(LANG_[A-Z0-9_]+),\s*/\*\s*(\d+)\s*\*/",
            text,
            re.MULTILINE,
        )
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        choices=("ipodmini2g", "ipodvideo"),
        default="ipodmini2g",
        help="target mapping to check (default: ipodmini2g)",
    )
    parser.add_argument("lang_enum", type=Path, help="generated lang_enum.h")
    args = parser.parse_args()
    ids = read_enum(args.lang_enum.resolve(strict=True))

    errors = []
    expected_ids = (
        {**UPSTREAM_IDS, **FORK_IDS}
        if args.target == "ipodmini2g"
        else IPODVIDEO_IDS
    )
    for name, expected in expected_ids.items():
        actual = ids.get(name)
        if actual != expected:
            errors.append(f"{name}: expected {expected}, got {actual}")

    if args.target == "ipodmini2g":
        if "LANG_BRIGHTNESS" in ids:
            errors.append("LANG_BRIGHTNESS must remain absent for the upstream target")

        # The first fork-only phrase follows the final upstream core phrase.
        last_upstream_id = UPSTREAM_IDS["LANG_EQUALIZER_OPTIMIZER"]
        if ids.get("LANG_BACKLIGHT_DAY_START", -1) <= last_upstream_id:
            errors.append("fork-only phrases must follow the upstream core phrase IDs")

    if errors:
        details = "\n  ".join(errors)
        raise SystemExit(
            f"{args.target} plugin language ID compatibility failed:\n  {details}"
        )

    print(f"{args.target} plugin language IDs are preserved")


if __name__ == "__main__":
    main()
