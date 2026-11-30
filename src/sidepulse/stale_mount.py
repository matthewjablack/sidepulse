"""Self-repair for a stale SidePulse Pro mount on macOS.

After sleep the built-in SD reader can drop the Pro while macOS keeps the old mount at
/Volumes/SidePulse, and every LED write fails with EINVAL until it is remounted. When that
happens, a background thread checks the volume really is a SidePulse on the SD reader,
force-unmounts it, and retries mounting it (mounts are refused while the screen is locked, so
it keeps trying for about 30 minutes). Once mounted, it writes the program that failed.
"""
from __future__ import annotations

import plistlib
import subprocess
import sys
import threading
import time
from pathlib import Path

DISKUTIL = "/usr/sbin/diskutil"
COOLDOWN_SECONDS = 60.0
MOUNT_ATTEMPTS = 60
MOUNT_RETRY_SECONDS = 30.0

_lock = threading.Lock()
_active: set[Path] = set()
_last_attempt: dict[Path, float] = {}


def diskutil(*args: str, timeout: float = 10) -> subprocess.CompletedProcess:
    return subprocess.run([DISKUTIL, *args], capture_output=True, timeout=timeout)


def is_stale_sidepulse(info: dict, volume: Path) -> bool:
    """Only ever touch the volume's own mount point, on the SD reader, named like a SidePulse."""
    mount = info.get("MountPoint")
    return (bool(mount) and Path(mount).resolve() == volume.resolve()
            and info.get("BusProtocol") == "Secure Digital"
            and bool(info.get("DeviceIdentifier"))
            and "sidepulse" in (info.get("VolumeName") or volume.name).lower().replace(" ", ""))


def schedule_repair(target: Path, program: str, *, start=None) -> bool:
    """Start one background repair per volume, at most once a minute. Returns True if started."""
    volume = target.parent
    if sys.platform != "darwin" or volume.parent != Path("/Volumes"):
        return False
    now = time.monotonic()
    with _lock:
        if volume in _active or now - _last_attempt.get(volume, float("-inf")) < COOLDOWN_SECONDS:
            return False
        _active.add(volume)
        _last_attempt[volume] = now
    (start or (lambda: threading.Thread(target=repair, args=(target, program), daemon=True).start()))()
    return True


def repair(target: Path, program: str, *, run=diskutil, sleep=time.sleep, write=None) -> bool:
    volume = target.parent
    try:
        try:
            info = plistlib.loads(run("info", "-plist", str(volume), timeout=5).stdout)
        except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
            return False
        if not is_stale_sidepulse(info, volume):
            return False
        disk = info["DeviceIdentifier"]
        if run("unmount", "force", str(volume)).returncode != 0:
            _log(f"could not unmount stale {volume} ({disk})")
            return False
        for attempt in range(MOUNT_ATTEMPTS):
            try:
                if run("mount", disk).returncode == 0:
                    _log(f"remounted stale {volume} ({disk}) after {attempt + 1} attempt(s)")
                    try:
                        (write or _write)(program, target)
                    except Exception as exc:  # the service's next change retries anyway
                        _log(f"rewrite after remount failed: {exc}")
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
            sleep(MOUNT_RETRY_SECONDS)
        _log(f"gave up remounting {volume} ({disk}); reseat the SidePulse Pro")
        return False
    finally:
        with _lock:
            _active.discard(volume)


def _write(program: str, target: Path) -> None:
    from .device_writer import write_led_program
    write_led_program(program, device_path=target)


def _log(message: str) -> None:
    print(f"sidepulse service: {message}", file=sys.stderr, flush=True)
