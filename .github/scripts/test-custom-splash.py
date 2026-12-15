#!/usr/bin/env python3
"""Exercise custom-splash conversion and incremental builds with synthetic BMPs."""

import argparse
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[2]
CUSTOM_SPLASH_TOOL = ROOT / "tools/custom_splash.pl"
WIDTH = 138
ORDINARY_HEIGHT = 46
FULL_HEIGHT = 110
ROW_BYTES = (WIDTH + 3) // 4
GRAY_LEVELS = (255, 170, 85, 0)
PIXEL_ARRAY = re.compile(
    r"const unsigned char rockboxlogo\[\] = \{(.*?)\n\};", re.DOTALL
)


def write_bmp(path, width, height, variant=0, truncate=False):
    """Write an uncompressed 8-bit BMP with a four-level grayscale palette."""
    row_size = (width + 3) & ~3
    palette = b"".join(bytes((gray, gray, gray, 0)) for gray in GRAY_LEVELS)
    rows = []
    for y in range(height):
        row = bytes((x + y + variant) % 4 for x in range(width))
        rows.append(row + bytes(row_size - width))
    pixels = b"".join(reversed(rows))  # Positive BMP heights store bottom row first.
    pixel_offset = 14 + 40 + len(palette)
    info_header = struct_pack_info(width, height, len(pixels))
    file_size = pixel_offset + len(pixels)
    file_header = struct_pack_file(file_size, pixel_offset)
    data = file_header + info_header + palette + pixels
    path.write_bytes(data[:-8] if truncate else data)
    return path


def struct_pack_file(file_size, pixel_offset):
    return struct.pack("<2sIHHI", b"BM", file_size, 0, 0, pixel_offset)


def struct_pack_info(width, height, image_size):
    return struct.pack(
        "<IiiHHIIiiII", 40, width, height, 1, 8, 0, image_size,
        0, 0, len(GRAY_LEVELS), 0,
    )


def expected_pixels(height, variant=0):
    output = bytearray()
    for y in range(height):
        for byte_index in range(ROW_BYTES):
            value = 0
            for pixel_in_byte in range(4):
                x = byte_index * 4 + pixel_in_byte
                if x < WIDTH:
                    gray = GRAY_LEVELS[(x + y + variant) % 4]
                    level = (~gray & 0xC0) >> 6
                    value |= level << (6 - pixel_in_byte * 2)
            output.append(value)
    return bytes(output)


def generated_logo(build_dir):
    header = (build_dir / "bitmaps/rockboxlogo.h").read_text(encoding="utf-8")
    source = (build_dir / "apps/bitmaps/native/rockboxlogo.138x46x2.c").read_text(
        encoding="utf-8"
    )
    width = re.search(r"^#define BMPWIDTH_rockboxlogo (\d+)\s*$", header, re.M)
    height = re.search(r"^#define BMPHEIGHT_rockboxlogo (\d+)\s*$", header, re.M)
    pixels = PIXEL_ARRAY.search(source)
    if not width or not height or not pixels:
        raise AssertionError("generated logo header or pixel array is incomplete")
    values = bytes(
        int(value, 16)
        for value in re.findall(r"0x([0-9a-fA-F]{2})\s*,", pixels.group(1))
    )
    return int(width.group(1)), int(height.group(1)), values


def assert_logo(build_dir, height, expected=None):
    width, actual_height, pixels = generated_logo(build_dir)
    if width != WIDTH or actual_height != height:
        raise AssertionError(
            f"generated logo dimensions are {width}x{actual_height}, "
            f"expected {WIDTH}x{height}"
        )
    expected_size = ROW_BYTES * height
    if len(pixels) != expected_size:
        raise AssertionError(
            f"generated logo contains {len(pixels)} bytes, expected {expected_size}"
        )
    if expected is not None and pixels != expected:
        raise AssertionError("generated native grayscale pixels differ from the BMP")
    return pixels


def test_converter_rejects_mismatched_height(temp_root, full_image):
    converter = temp_root / "faulty-bmp2rb"
    converter.write_text(
        "#!/usr/bin/env python3\n"
        "import os\n"
        "from pathlib import Path\n"
        "import struct\n"
        "import sys\n"
        "header_dir = Path(sys.argv[sys.argv.index('-h') + 1])\n"
        "header_dir.mkdir(parents=True, exist_ok=True)\n"
        "fault = os.environ.get('CUSTOM_SPLASH_FAULT')\n"
        "input_height = struct.unpack_from('<i', Path(sys.argv[-1]).read_bytes(), 22)[0]\n"
        "height = 46 if fault == 'header' else input_height\n"
        "descriptor_height = '46' if fault == 'descriptor' else 'BMPHEIGHT_rockboxlogo'\n"
        "(header_dir / 'rockboxlogo.h').write_text(f'''"
        "#define BMPWIDTH_rockboxlogo 138\\n"
        "#define BMPHEIGHT_rockboxlogo {height}\\n"
        "extern const unsigned char rockboxlogo[] INITDATA_ATTR;\\n"
        "extern const struct bitmap bm_rockboxlogo INITDATA_ATTR;\\n"
        "''')\n"
        "print('#include \\\"rockboxlogo.h\\\"')\n"
        "print('const unsigned char rockboxlogo[] = {')\n"
        "for _ in range(35 * height): print('0x00,')\n"
        "print('};')\n"
        "print('const struct bitmap bm_rockboxlogo = {')\n"
        "print('    .width = BMPWIDTH_rockboxlogo,')\n"
        "print('    .height = %s,' % descriptor_height)\n"
        "print('    .data = (unsigned char*)rockboxlogo,')\n"
        "print('};')\n",
        encoding="utf-8",
    )
    converter.chmod(0o755)

    output_dir = temp_root / "mismatched-converter-output"
    header_dir = output_dir / "headers"
    output_c = output_dir / "rockboxlogo.138x46x2.c"
    header_dir.mkdir(parents=True)
    output_c.parent.mkdir(parents=True, exist_ok=True)
    output_h = header_dir / "rockboxlogo.h"
    output_c.write_text("old source\n", encoding="utf-8")
    output_h.write_text("old header\n", encoding="utf-8")

    for mode, error in (
        ("header", "unexpected logo dimensions"),
        ("descriptor", "did not match the bitmap dimensions"),
    ):
        env = os.environ.copy()
        env["CUSTOM_SPLASH_FAULT"] = mode
        result = subprocess.run(
            [
                "perl", str(CUSTOM_SPLASH_TOOL), "convert", str(converter), "6",
                str(full_image), str(output_dir / "work"), str(header_dir), str(output_c),
            ],
            env=env, text=True, capture_output=True, timeout=30,
        )
        if result.returncode == 0 or error not in result.stderr:
            raise AssertionError(
                f"converter accepted faulty {mode} metadata:\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        if output_c.read_text(encoding="utf-8") != "old source\n" or \
                output_h.read_text(encoding="utf-8") != "old header\n":
            raise AssertionError(f"faulty {mode} output replaced published files")
    print("converter rejects input/header and descriptor dimension mismatches: passed")


def test_partial_publication_recovery(build_dir, full_image, expected, make_args):
    output_c = build_dir / "apps/bitmaps/native/rockboxlogo.138x46x2.c"
    output_h = build_dir / "bitmaps/rockboxlogo.h"
    output_parent = output_c.parent
    original_mode = stat.S_IMODE(output_parent.stat().st_mode)
    old_source = output_c.read_bytes()

    probe_fd = None
    probe_path = None
    mode_change_attempted = False
    try:
        probe_fd, probe_name = tempfile.mkstemp(
            prefix=".custom-splash-write-probe-", dir=output_parent
        )
        probe_path = Path(probe_name)
        fd_to_close = probe_fd
        probe_fd = None
        os.close(fd_to_close)
        probe_path.unlink()
        mode_change_attempted = True
        os.chmod(output_parent, original_mode & ~0o222)
        try:
            probe_fd = os.open(
                probe_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
            )
        except PermissionError:
            mode_bits_block_writes = True
        else:
            mode_bits_block_writes = False
    finally:
        cleanup_errors = []
        if probe_fd is not None:
            fd_to_close = probe_fd
            probe_fd = None
            try:
                os.close(fd_to_close)
            except OSError as error:
                cleanup_errors.append(error)
        if mode_change_attempted:
            try:
                os.chmod(output_parent, original_mode)
            except OSError as error:
                cleanup_errors.append(error)
        if probe_path is not None:
            try:
                probe_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                cleanup_errors.append(error)
        if cleanup_errors:
            details = "; ".join(str(error) for error in cleanup_errors)
            raise RuntimeError(
                f"could not clean up partial-publication permission probe: {details}"
            ) from cleanup_errors[0]

    if not mode_bits_block_writes:
        print(
            "SKIP partial-publication recovery injection: effective process "
            "permissions bypass directory write mode bits"
        )
        return

    try:
        # The converter publishes the header before the C source. Prevent it
        # from creating the replacement C file so the previously published
        # regular source remains beside the new header.
        os.chmod(output_parent, original_mode & ~0o222)
        run_make(
            build_dir, "simulate failed source publication",
            f"CUSTOM_SPLASH={full_image}", *make_args,
            expect_success=False, jobs=1,
        )
        header = output_h.read_text(encoding="utf-8")
        if not re.search(r"^#define BMPHEIGHT_rockboxlogo 110\s*$", header, re.M):
            raise AssertionError("partial publication did not publish the new header")
        if not output_c.is_file() or output_c.read_bytes() != old_source:
            raise AssertionError("partial publication replaced the old C source")
    finally:
        os.chmod(output_parent, original_mode)

    run_make(
        build_dir, "retry after partial source publication",
        f"CUSTOM_SPLASH={full_image}", *make_args,
    )
    assert_logo(build_dir, FULL_HEIGHT, expected)
    print(
        "Make retries with the old regular C source after partial publication: passed"
    )


def run_make(build_dir, label, *arguments, expect_success=True, error_text=None,
             jobs=4):
    env = os.environ.copy()
    env.pop("CUSTOM_SPLASH", None)
    env.pop("HIDE_BOOT_VERSION", None)
    command = ["make", f"-j{jobs}", *arguments]
    result = subprocess.run(
        command, cwd=build_dir, env=env, text=True, capture_output=True,
        timeout=1800,
    )
    output = result.stdout + result.stderr
    if expect_success and result.returncode != 0:
        raise RuntimeError(f"{label} failed ({result.returncode}):\n{output[-12000:]}")
    if not expect_success and result.returncode == 0:
        raise AssertionError(f"{label} unexpectedly succeeded")
    if error_text and error_text not in output:
        raise AssertionError(f"{label} did not report {error_text!r}:\n{output[-6000:]}")
    print(f"{label}: {'passed' if expect_success else 'rejected as expected'}")
    return output


def check_simulator_boot(simulator, temp_root, width, height, y, version_draw_calls):
    root = temp_root / f"sim-root-{height}-{y}-{version_draw_calls}"
    (root / ".rockbox").mkdir(parents=True, exist_ok=True)
    gdb_script = temp_root / f"boot-check-{height}-{y}-{version_draw_calls}.gdb"
    gdb_script.write_text(
        "\n".join((
            "set pagination off",
            "set confirm off",
            "set env SDL_VIDEODRIVER dummy",
            "set env SDL_AUDIODRIVER dummy",
            "handle SIGUSR1 nostop noprint pass",
            "handle SIGUSR2 nostop noprint pass",
            "set $version_draw_calls = 0",
            "break lcd_bmp",
            "commands 1",
            "  silent",
            '  printf "BOOT_BITMAP=%d,%d,%d,%d\\n", x, y, bm->width, bm->height',
            "  continue",
            "end",
            "disable 1",
            "break lcd_putsxy",
            "commands 2",
            "  silent",
            "  set $version_draw_calls = $version_draw_calls + 1",
            "  continue",
            "end",
            "disable 2",
            "break lcd_update",
            "commands 3",
            "  silent",
            '  printf "BOOT_VERSION_DRAW_CALLS=%d\\n", $version_draw_calls',
            "  quit",
            "end",
            "disable 3",
            "break show_logo_boot",
            "commands 4",
            "  silent",
            "  enable 1",
            "  enable 2",
            "  enable 3",
            "  continue",
            "end",
            f"run --root {root} --nobackground",
        )) + "\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["gdb", "-q", "-batch", "-x", str(gdb_script), str(simulator)],
        cwd=temp_root, text=True, capture_output=True, timeout=60,
    )
    if result.returncode:
        raise RuntimeError(
            "simulator startup inspection failed:\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    output = result.stdout + result.stderr
    expected_bitmap = f"BOOT_BITMAP=0,{y},{width},{height}\n"
    expected_draw = f"BOOT_VERSION_DRAW_CALLS={version_draw_calls}\n"
    if expected_bitmap not in output or expected_draw not in output:
        raise AssertionError(
            "simulator startup did not match the expected splash layout:\n"
            f"expected {expected_bitmap.strip()} and {expected_draw.strip()}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    print(
        f"simulator boot {width}x{height} at (0,{y}), "
        f"version draw calls={version_draw_calls}: passed"
    )


def test_simulator(build_dir, make_args):
    simulator = build_dir / "rockboxui"
    if not simulator.is_file():
        raise FileNotFoundError(f"simulator binary not found: {simulator}")

    with tempfile.TemporaryDirectory(prefix="rockbox-custom-splash-") as temp:
        temp_root = Path(temp)
        ordinary = write_bmp(temp_root / "ordinary splash.bmp", WIDTH, ORDINARY_HEIGHT)
        full = write_bmp(temp_root / "full screen splash.bmp", WIDTH, FULL_HEIGHT)
        relative_full = os.path.relpath(full, build_dir)

        try:
            run_make(build_dir, "stock/default splash", *make_args)
            assert_logo(build_dir, ORDINARY_HEIGHT)
            stock_logo = generated_logo(build_dir)

            output_c = build_dir / "apps/bitmaps/native/rockboxlogo.138x46x2.c"
            output_h = build_dir / "bitmaps/rockboxlogo.h"
            for label, missing in (
                ("missing generated header", (output_h,)),
                ("missing generated source", (output_c,)),
                ("missing generated source and header", (output_c, output_h)),
            ):
                for path in missing:
                    path.unlink()
                run_make(build_dir, label, *make_args)
                if generated_logo(build_dir) != stock_logo:
                    raise AssertionError(f"{label} was not regenerated from stock")

            check_simulator_boot(simulator, temp_root, WIDTH, ORDINARY_HEIGHT, 10, 1)

            run_make(
                build_dir, "ordinary custom splash",
                f"CUSTOM_SPLASH={ordinary}", *make_args,
            )
            assert_logo(build_dir, ORDINARY_HEIGHT, expected_pixels(ORDINARY_HEIGHT))
            check_simulator_boot(simulator, temp_root, WIDTH, ORDINARY_HEIGHT, 10, 1)

            run_make(
                build_dir, "ordinary splash with hidden version",
                f"CUSTOM_SPLASH={ordinary}", "HIDE_BOOT_VERSION=1", *make_args,
            )
            assert_logo(build_dir, ORDINARY_HEIGHT, expected_pixels(ORDINARY_HEIGHT))
            check_simulator_boot(simulator, temp_root, WIDTH, ORDINARY_HEIGHT, 10, 0)

            run_make(
                build_dir, "ordinary splash with version restored",
                f"CUSTOM_SPLASH={ordinary}", "HIDE_BOOT_VERSION=0", *make_args,
            )
            check_simulator_boot(simulator, temp_root, WIDTH, ORDINARY_HEIGHT, 10, 1)

            run_make(
                build_dir, "ordinary to full-screen transition",
                f"CUSTOM_SPLASH={relative_full}", *make_args,
            )
            expected_full = expected_pixels(FULL_HEIGHT)
            full_pixels = assert_logo(build_dir, FULL_HEIGHT, expected_full)
            check_simulator_boot(simulator, temp_root, WIDTH, FULL_HEIGHT, 0, 0)

            run_make(
                build_dir, "full-screen with explicit version hiding",
                f"CUSTOM_SPLASH={full}", "HIDE_BOOT_VERSION=1", *make_args,
            )
            assert_logo(build_dir, FULL_HEIGHT, expected_full)
            check_simulator_boot(simulator, temp_root, WIDTH, FULL_HEIGHT, 0, 0)

            write_bmp(full, WIDTH, FULL_HEIGHT, variant=1)
            changed_full = expected_pixels(FULL_HEIGHT, variant=1)
            run_make(
                build_dir, "changed image at the same filename",
                f"CUSTOM_SPLASH={full}", "HIDE_BOOT_VERSION=0", *make_args,
            )
            if full_pixels == changed_full:
                raise AssertionError("synthetic image variants unexpectedly match")
            assert_logo(build_dir, FULL_HEIGHT, changed_full)

            run_make(
                build_dir, "full-screen to ordinary transition",
                f"CUSTOM_SPLASH={ordinary}", *make_args,
            )
            assert_logo(build_dir, ORDINARY_HEIGHT, expected_pixels(ORDINARY_HEIGHT))

            before_failure = generated_logo(build_dir)
            unsupported = write_bmp(temp_root / "unsupported dimensions.bmp", 137, FULL_HEIGHT)
            run_make(
                build_dir, "unsupported dimensions", f"CUSTOM_SPLASH={unsupported}",
                *make_args, expect_success=False,
                error_text="must be exactly 138x46 or 138x110",
            )
            if generated_logo(build_dir) != before_failure:
                raise AssertionError("dimension validation changed published splash outputs")

            malformed = write_bmp(
                temp_root / "truncated image.bmp", WIDTH, FULL_HEIGHT, truncate=True
            )
            run_make(
                build_dir, "truncated BMP", f"CUSTOM_SPLASH={malformed}", *make_args,
                expect_success=False, error_text="has truncated pixel data",
            )
            if generated_logo(build_dir) != before_failure:
                raise AssertionError("malformed BMP changed published splash outputs")

            old_c = output_c.read_bytes()
            old_h = output_h.read_bytes()
            failed_convert = subprocess.run(
                [
                    "perl", str(CUSTOM_SPLASH_TOOL), "convert", "/bin/false", "6",
                    str(full), str(temp_root / "converter-failure"),
                    str(output_h.parent), str(output_c),
                ],
                text=True, capture_output=True, timeout=30,
            )
            if failed_convert.returncode == 0 or "bmp2rb failed" not in failed_convert.stderr:
                raise AssertionError(
                    "converter failure was not reported:\n"
                    f"stdout:\n{failed_convert.stdout}\nstderr:\n{failed_convert.stderr}"
                )
            if output_c.read_bytes() != old_c or output_h.read_bytes() != old_h:
                raise AssertionError("failed conversion published partial splash output")
            print("failed conversion leaves published source/header unchanged: passed")

            test_converter_rejects_mismatched_height(temp_root, full)

            test_partial_publication_recovery(
                build_dir, full, changed_full, make_args,
            )

            run_make(build_dir, "failure recovery and restore stock splash", *make_args)
            assert_logo(build_dir, ORDINARY_HEIGHT)
            if generated_logo(build_dir) != stock_logo:
                raise AssertionError("default splash changed after failure recovery")
            check_simulator_boot(simulator, temp_root, WIDTH, ORDINARY_HEIGHT, 10, 1)

            run_make(
                build_dir, "default to full-screen transition",
                f"CUSTOM_SPLASH={relative_full}", *make_args,
            )
            assert_logo(build_dir, FULL_HEIGHT, changed_full)
            run_make(build_dir, "restore stock after full-screen", *make_args)
            assert_logo(build_dir, ORDINARY_HEIGHT)
            if generated_logo(build_dir) != stock_logo:
                raise AssertionError("default splash was not restored after transitions")
        finally:
            run_make(build_dir, "restore default build state", *make_args)


def test_unaffected_target():
    with tempfile.TemporaryDirectory(prefix="rockbox-splash-isolation-") as temp:
        build_dir = Path(temp) / "ipodmini1g-build"
        build_dir.mkdir()
        configure = subprocess.run(
            [str(ROOT / "tools/configure"), "--target=ipodmini1g", "--type=s"],
            cwd=build_dir, text=True, capture_output=True, timeout=120,
        )
        if configure.returncode:
            raise RuntimeError(
                "ipodmini1g simulator configure failed:\n"
                f"stdout:\n{configure.stdout}\nstderr:\n{configure.stderr}"
            )
        run_make(build_dir, "unaffected ipodmini1g simulator build")
        run_make(
            build_dir, "reject custom splash on ipodmini1g",
            "CUSTOM_SPLASH=unused.bmp", "apps/main.o", expect_success=False,
            error_text="CUSTOM_SPLASH is supported only for ipodmini2g firmware and simulator builds",
        )
        run_make(
            build_dir, "reject boot-version option on ipodmini1g",
            "HIDE_BOOT_VERSION=1", "apps/main.o", expect_success=False,
            error_text="HIDE_BOOT_VERSION is supported only for ipodmini2g firmware and simulator builds",
        )

    with tempfile.TemporaryDirectory(prefix="rockbox-splash-bootloader-") as temp:
        build_dir = Path(temp) / "ipodmini2g-bootloader-build"
        build_dir.mkdir()
        configure = subprocess.run(
            [str(ROOT / "tools/configure"), "--target=ipodmini2g", "--type=b"],
            cwd=build_dir, text=True, capture_output=True, timeout=120,
        )
        if configure.returncode:
            raise RuntimeError(
                "ipodmini2g bootloader configure failed:\n"
                f"stdout:\n{configure.stdout}\nstderr:\n{configure.stderr}"
            )
        run_make(
            build_dir, "reject custom splash in bootloader builds",
            "CUSTOM_SPLASH=unused.bmp", "apps/main.o", expect_success=False,
            error_text="CUSTOM_SPLASH is supported only for ipodmini2g firmware and simulator builds",
        )
        run_make(
            build_dir, "reject boot-version option in bootloader builds",
            "HIDE_BOOT_VERSION=1", "apps/main.o", expect_success=False,
            error_text="HIDE_BOOT_VERSION is supported only for ipodmini2g firmware and simulator builds",
        )


def test_native_package(build_dir, make_args):
    native_make_args = list(make_args)
    if not any(argument.startswith("VERSION=") for argument in native_make_args):
        native_make_args.append("VERSION=custom-splash-regression")

    with tempfile.TemporaryDirectory(prefix="rockbox-custom-splash-package-") as temp:
        temp_root = Path(temp)
        image = write_bmp(temp_root / "package splash.bmp", WIDTH, FULL_HEIGHT)
        run_make(build_dir, "native stock firmware baseline", *native_make_args)
        stock_logo = generated_logo(build_dir)
        assert_logo(build_dir, ORDINARY_HEIGHT)
        stock_firmware = (build_dir / "rockbox.ipod").read_bytes()
        try:
            run_make(
                build_dir, "native full-screen firmware build",
                f"CUSTOM_SPLASH={image}", *native_make_args,
            )
            assert_logo(build_dir, FULL_HEIGHT, expected_pixels(FULL_HEIGHT))
            run_make(
                build_dir, "native full-screen ZIP packaging", "zip",
                f"CUSTOM_SPLASH={image}", *native_make_args,
            )
            firmware = (build_dir / "rockbox.ipod").read_bytes()
            if firmware == stock_firmware:
                raise AssertionError(
                    "native full-screen firmware is identical to the stock baseline"
                )
            if expected_pixels(FULL_HEIGHT) not in firmware:
                raise AssertionError(
                    "native full-screen firmware omits the expected packed splash pixels"
                )
            with zipfile.ZipFile(build_dir / "rockbox.zip") as package:
                packaged_firmware = package.read(".rockbox/rockbox.ipod")
                bad_entry = package.testzip()
            if bad_entry:
                raise AssertionError(f"ZIP CRC failed for {bad_entry}")
            if firmware != packaged_firmware:
                raise AssertionError("ZIP firmware differs from rockbox.ipod")
            print("full-screen firmware ZIP contains the built firmware: passed")
        finally:
            run_make(
                build_dir, "restore default native build state", *native_make_args,
            )
            if generated_logo(build_dir) != stock_logo:
                raise AssertionError("native stock logo was not restored after full-screen test")
            assert_logo(build_dir, ORDINARY_HEIGHT)
            restored_firmware = (build_dir / "rockbox.ipod").read_bytes()
            if restored_firmware != stock_firmware:
                mismatch = next(
                    (index for index, (before, after) in enumerate(
                        zip(stock_firmware, restored_firmware)
                    ) if before != after),
                    min(len(stock_firmware), len(restored_firmware)),
                )
                raise AssertionError(
                    "native stock firmware differs after splash restoration "
                    f"(sizes {len(stock_firmware)}/{len(restored_firmware)}, "
                    f"first difference at 0x{mismatch:x})"
                )
            run_make(
                build_dir, "restore default native ZIP package", "zip",
                *native_make_args,
            )
            with zipfile.ZipFile(build_dir / "rockbox.zip") as package:
                packaged_firmware = package.read(".rockbox/rockbox.ipod")
                bad_entry = package.testzip()
            if bad_entry:
                raise AssertionError(f"restored stock ZIP CRC failed for {bad_entry}")
            if packaged_firmware != stock_firmware:
                raise AssertionError("restored stock ZIP does not contain baseline firmware")

    run_make(
        build_dir, "restore ordinary native firmware build", *make_args,
    )
    assert_logo(build_dir, ORDINARY_HEIGHT)
    run_make(
        build_dir, "restore ordinary native ZIP package", "zip", *make_args,
    )
    ordinary_firmware = (build_dir / "rockbox.ipod").read_bytes()
    ordinary_info = (build_dir / "rockbox-info.txt").read_text(encoding="utf-8")
    if not any(argument.startswith("VERSION=") for argument in make_args):
        if "custom-splash-regression" in ordinary_info:
            raise AssertionError(
                "ordinary native firmware retained the regression-test version"
            )
    with zipfile.ZipFile(build_dir / "rockbox.zip") as package:
        packaged_firmware = package.read(".rockbox/rockbox.ipod")
        packaged_info = package.read(".rockbox/rockbox-info.txt").decode("utf-8")
        bad_entry = package.testzip()
    if bad_entry:
        raise AssertionError(f"ordinary native ZIP CRC failed for {bad_entry}")
    if packaged_firmware != ordinary_firmware:
        raise AssertionError("ordinary native ZIP does not contain the final firmware")
    if packaged_info != ordinary_info:
        raise AssertionError("ordinary native ZIP does not contain the final version info")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument(
        "--native-package", action="store_true",
        help="test a native 138x110 firmware ZIP instead of simulator transitions",
    )
    parser.add_argument(
        "--make-arg", action="append", default=[],
        help="additional Make assignment to preserve (repeatable)",
    )
    args = parser.parse_args()
    build_dir = args.build_dir.resolve(strict=True)
    if not (build_dir / "Makefile").is_file():
        parser.error(f"not a configured Rockbox build directory: {build_dir}")
    if args.native_package:
        test_native_package(build_dir, args.make_arg)
    else:
        test_simulator(build_dir, args.make_arg)
        test_unaffected_target()


if __name__ == "__main__":
    main()
