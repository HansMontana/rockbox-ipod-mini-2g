#!/usr/bin/env python3
"""Test TagCache markers and commit-buffer lifetime with simulator fixtures."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import wave


def wait_for(predicate, process, description, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"simulator exited while waiting for {description}")
        if predicate():
            return
        time.sleep(0.1)
    raise RuntimeError(f"timed out waiting for {description}")


def start_simulator(binary, root):
    env = os.environ.copy()
    env.update(SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
    log = open(root / "simulator.log", "ab")
    process = subprocess.Popen(
        [str(binary), "--root", str(root), "--nobackground"],
        cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    process.log = log
    return process


def stop_simulator(process):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        process.log.close()
        raise RuntimeError("simulator did not terminate")
    process.log.close()


def run_marker_entrypoint_case(database_tool, simulator, parent, entrypoint):
    expected_event = {"update": 3, "rebuild": 5, "autoupdate": 1}[entrypoint]
    api_call = {
        "update": "call tagcache_update()",
        "rebuild": "call tagcache_rebuild()",
        "autoupdate": "call tagcache_start_scan()",
    }[entrypoint]

    for outcome in ("success", "delayed", "failure"):
        root = parent / f"marker-{entrypoint}-{outcome}"
        rockbox = root / ".rockbox"
        rockbox.mkdir(parents=True)
        (rockbox / "database.ignore").touch()
        (rockbox / "config.cfg").write_text(
            "tagcache_ram: on\ntagcache_autoupdate: off\n",
            encoding="utf-8",
        )
        with wave.open(str(root / "initial.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"\0\0" * 8000)
        subprocess.run([str(database_tool)], cwd=root, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.copyfile(root / "initial.wav", root / "new-episode.wav")

        marker = rockbox / "tagcache_update.pending"
        delayed = rockbox / "database_commit.ignore"
        if outcome == "delayed":
            delayed.touch()

        if entrypoint == "autoupdate":
            start_request = [
                "set global_settings.tagcache_autoupdate = 1",
                "call tagcache_start_scan()",
            ]
        else:
            start_request = []

        if outcome == "failure":
            start_request.append("shell mkdir .rockbox/database_tmp.tcd")
            start_request.append("shell touch .rockbox/database_tmp.tcd/blocker")

        start_request.append("shell touch .rockbox/tagcache_update.pending")
        if entrypoint != "autoupdate":
            start_request.append(api_call)

        commands = [
            "set pagination off",
            "set confirm off",
            "set env SDL_VIDEODRIVER dummy",
            "set env SDL_AUDIODRIVER dummy",
            "handle SIGUSR1 nostop noprint pass",
            "handle SIGUSR2 nostop noprint pass",
            "set $phase = 0",
            "set $armed = 0",
            "set $ready_seen = 0",
            "break tagcache_build",
            "commands",
            "silent",
            "up",
            'printf "TAGCACHE_BUILD_EVENT=%d\\n", ev.id',
            "down",
            "continue",
            "end",
            "break load_ramcache",
            "commands",
            "silent",
            "if !$armed",
            "  continue",
            "end",
            "if $phase == 0",
            "  set $phase = 1",
            "  shell python3 -c 'from pathlib import Path; print(\"MARKER_AFTER_FIRST=\" + str(Path(\".rockbox/tagcache_update.pending\").exists()))'",
        ]

        if outcome == "success":
            commands.extend((
                "  quit",
                "end",
            ))
        else:
            if outcome == "delayed":
                commands.append("  shell rm .rockbox/database_commit.ignore")
            else:
                commands.append("  shell rm .rockbox/database_tmp.tcd/blocker")
                commands.append("  shell rmdir .rockbox/database_tmp.tcd")

            if entrypoint == "autoupdate":
                commands.extend((
                    "  shell mv .rockbox/tagcache_update.pending .rockbox/tagcache_update.saved",
                    "  call tagcache_start_scan()",
                    "  shell mv .rockbox/tagcache_update.saved .rockbox/tagcache_update.pending",
                ))
            else:
                commands.append(f"  {api_call}")
            commands.extend((
                "  continue",
                "end",
                'shell python3 -c \'from pathlib import Path; print("MARKER_AFTER_RETRY=" + str(Path(".rockbox/tagcache_update.pending").exists()))\'',
                "quit",
            ))

        commands.extend((
            "end",
            "break backlight_update_scheduled_brightness",
            "commands",
            "silent",
            "if tagcache_is_usable()",
            "  if $ready_seen == 0",
            "    set $ready_seen = 1",
            "    continue",
            "  else",
            "    disable 3",
            *[f"    {line}" for line in start_request],
            "    set $armed = 1",
            "    continue",
            "  end",
            "else",
            "  continue",
            "end",
            "end",
            f"run --root {root} --nobackground",
        ))
        gdb_script = root / "marker-entrypoint.gdb"
        gdb_script.write_text("\n".join(commands) + "\n", encoding="utf-8")
        result = subprocess.run(
            ["gdb", "-q", "-batch", "-x", str(gdb_script), str(simulator)],
            cwd=root, text=True, capture_output=True, timeout=60,
        )
        if result.returncode:
            raise AssertionError(
                f"TagCache {entrypoint} {outcome} case failed\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )

        expected_events = [expected_event]
        if outcome != "success":
            expected_events.append(expected_event)
        actual_events = [int(value) for value in re.findall(
            r"TAGCACHE_BUILD_EVENT=(\d+)", result.stdout
        )]
        if actual_events != expected_events:
            raise AssertionError(
                f"{entrypoint} {outcome} used TagCache events {actual_events}, "
                f"expected {expected_events}\nstdout:\n{result.stdout}"
            )

        if outcome == "success":
            if marker.exists():
                raise AssertionError(f"{entrypoint} did not consume successful marker")
        else:
            if "MARKER_AFTER_FIRST=True" not in result.stdout:
                raise AssertionError(
                    f"{entrypoint} did not retain marker after {outcome}\n"
                    f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
                )
            if marker.exists():
                raise AssertionError(f"{entrypoint} did not consume marker after retry")
        if not (rockbox / "database_idx.tcd").is_file():
            raise AssertionError(f"{entrypoint} lost the database index")
        if b"new-episode.wav" not in (rockbox / "database_4.tcd").read_bytes():
            raise AssertionError(f"{entrypoint} failed to index new media")
        print(f"TagCache {entrypoint} marker: {outcome} and acknowledgement verified")


def run_tempbuf_lifetime_case(database_tool, simulator, parent):
    root = parent / "tempbuf-lifetime"
    rockbox = root / ".rockbox"
    rockbox.mkdir(parents=True)
    (rockbox / "database.ignore").touch()
    (rockbox / "config.cfg").write_text("tagcache_ram: on\n")
    with wave.open(str(root / "initial.wav"), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\0\0" * 8000)
    subprocess.run([str(database_tool)], cwd=root, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    shutil.copyfile(root / "initial.wav", root / "new-episode.wav")
    marker = rockbox / "tagcache_update.pending"
    marker.touch()

    commands = [
        "set pagination off",
        "set confirm off",
        "set env SDL_VIDEODRIVER dummy",
        "set env SDL_AUDIODRIVER dummy",
        "set env TZ UTC",
        "handle SIGUSR1 nostop noprint pass",
        "handle SIGUSR2 nostop noprint pass",
        "break check_dir",
        "commands",
        "silent",
        'printf \"TAGCACHE_SCAN_TEMPBUF=%zu\\n\", tempbuf_size',
        "continue",
        "end",
        "break commit",
        "commands",
        "silent",
        'printf \"TAGCACHE_COMMIT_TEMPBUF=%zu\\n\", tempbuf_size',
        "continue",
        "end",
        "break load_ramcache",
        "commands",
        "silent",
        'printf \"TAGCACHE_AFTER_BUILD_TEMPBUF=%zu\\n\", tempbuf_size',
        "quit",
        "end",
        f"run --root {root} --nobackground",
    ]
    gdb_script = root / "tempbuf-lifetime.gdb"
    gdb_script.write_text("\n".join(commands) + "\n", encoding="utf-8")
    try:
        result = subprocess.run(
            ["gdb", "-q", "-batch", "-x", str(gdb_script), str(simulator)],
            cwd=root, text=True, capture_output=True, timeout=60, check=True,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            "timed out instrumenting TagCache tempbuf lifetime\n"
            f"stdout:\n{error.stdout}\nstderr:\n{error.stderr}"
        ) from error

    scan_sizes = [int(size) for size in re.findall(
        r"TAGCACHE_SCAN_TEMPBUF=(\d+)", result.stdout
    )]
    commit_sizes = [int(size) for size in re.findall(
        r"TAGCACHE_COMMIT_TEMPBUF=(\d+)", result.stdout
    )]
    after_build = re.findall(
        r"TAGCACHE_AFTER_BUILD_TEMPBUF=(\d+)", result.stdout
    )
    if not scan_sizes or any(scan_sizes):
        raise AssertionError(
            "TagCache held its temporary commit buffer during media scanning\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    if not commit_sizes or not any(commit_sizes):
        raise AssertionError(
            "TagCache did not acquire its temporary buffer for commit\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    if after_build != ["0"]:
        raise AssertionError(
            "TagCache did not release its temporary buffer after the build\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    if marker.exists():
        raise AssertionError("successful instrumented update retained its marker")
    print("TagCache tempbuf absent during scan, acquired for commit, released after build")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database_tool", type=Path)
    parser.add_argument("simulator", type=Path)
    args = parser.parse_args()
    database_tool = args.database_tool.resolve(strict=True)
    simulator = args.simulator.resolve(strict=True)

    with tempfile.TemporaryDirectory(prefix="rockbox-marker-") as temp:
        root = Path(temp)
        run_tempbuf_lifetime_case(database_tool, simulator, root)
        rockbox = root / ".rockbox"
        rockbox.mkdir()
        (rockbox / "database.ignore").touch()
        # Simulator disables dircache, so a RAM cache supplies commit memory.
        (rockbox / "config.cfg").write_text("tagcache_ram: on\n")
        with wave.open(str(root / "fixture.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"\0\0" * 8000)
        subprocess.run([str(database_tool)], cwd=root, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not (rockbox / "database_idx.tcd").is_file():
            raise RuntimeError("database tool did not create an index")
        # Add media after the initial build so acknowledgment must follow a scan.
        shutil.copyfile(root / "fixture.wav", root / "new-episode.wav")

        marker = rockbox / "tagcache_update.pending"
        delayed = rockbox / "database_commit.ignore"
        temporary = rockbox / "database_tmp.tcd"
        delayed.touch()
        marker.touch()
        process = start_simulator(simulator, root)
        try:
            wait_for(temporary.is_file, process, "a delayed temporary database")
            # The ignore file prevents commit, so the request must survive.
            time.sleep(2)
            if not marker.is_file():
                raise AssertionError("delayed commit removed the marker")
        finally:
            stop_simulator(process)

        delayed.unlink()
        process = start_simulator(simulator, root)
        try:
            try:
                wait_for(lambda: not marker.exists(), process, "marker acknowledgment")
            except RuntimeError as error:
                log = (root / "simulator.log").read_text(errors="replace")
                files = ", ".join(
                    f"{path.relative_to(root)} ({path.stat().st_size} bytes)"
                    for path in root.rglob("*") if path.is_file()
                )
                raise RuntimeError(
                    f"{error}\nFiles: {files}\nSimulator log:\n{log[-10000:]}"
                ) from error
            if not (rockbox / "database_idx.tcd").is_file():
                raise AssertionError("database index missing after update")
            if b"new-episode.wav" not in (rockbox / "database_4.tcd").read_bytes():
                raise AssertionError("updated filename index does not contain new media")
        finally:
            stop_simulator(process)
        print("TagCache marker retained on delayed commit and removed after retry")
        for entrypoint in ("update", "rebuild", "autoupdate"):
            run_marker_entrypoint_case(database_tool, simulator, root, entrypoint)


if __name__ == "__main__":
    main()
