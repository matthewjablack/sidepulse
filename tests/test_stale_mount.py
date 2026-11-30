import errno
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from sidepulse import device_writer, stale_mount

TARGET = Path("/Volumes/SidePulse/LEDS.LED")
PRO = {"MountPoint": "/Volumes/SidePulse", "DeviceIdentifier": "disk4",
       "BusProtocol": "Secure Digital", "VolumeName": "SidePulse"}


def fake_diskutil(info=PRO, unmount=0, mounts=(0,)):
    calls, mounts = [], list(mounts)

    def run(*args, timeout=10):
        calls.append(args)
        if args[0] == "info":
            return SimpleNamespace(stdout=plistlib.dumps(info), returncode=0)
        if args[0] == "unmount":
            return SimpleNamespace(stdout=b"", returncode=unmount)
        return SimpleNamespace(stdout=b"", returncode=mounts.pop(0))
    return run, calls


def test_remounts_after_locked_screen_refusals():
    run, calls = fake_diskutil(mounts=(1, 1, 0))
    assert stale_mount.repair(TARGET, "#FFC800", run=run, sleep=lambda s: None)
    assert calls[1] == ("unmount", "force", "/Volumes/SidePulse")
    assert calls[2:] == [("mount", "disk4")] * 3


def test_gives_up_after_max_attempts(monkeypatch):
    monkeypatch.setattr(stale_mount, "MOUNT_ATTEMPTS", 3)
    run, calls = fake_diskutil(mounts=(1, 1, 1))
    assert not stale_mount.repair(TARGET, "x", run=run, sleep=lambda s: None)
    assert len(calls) == 5


def test_unreadable_disk_info_does_nothing():
    def run(*args, timeout=10):
        return SimpleNamespace(stdout=b"not a plist", returncode=1)
    assert not stale_mount.repair(TARGET, "x", run=run, sleep=lambda s: None)


@pytest.mark.parametrize("info,target", [
    (PRO, Path("/Volumes/SidePulse/sub/LEDS.LED")),                  # a subfolder, not the mount point
    ({**PRO, "BusProtocol": "USB"}, TARGET),                         # a USB stick, not the SD reader
    ({**PRO, "VolumeName": "MyCard", "MountPoint": "/Volumes/MyCard"}, Path("/Volumes/MyCard/LEDS.LED")),
])
def test_never_unmounts_anything_but_a_sidepulse_on_the_sd_reader(info, target):
    run, calls = fake_diskutil(info=info)
    assert not stale_mount.repair(target, "x", run=run, sleep=lambda s: None)
    assert [c[0] for c in calls] == ["info"]


def test_failed_unmount_does_not_try_to_mount():
    run, calls = fake_diskutil(unmount=1)
    assert not stale_mount.repair(TARGET, "x", run=run, sleep=lambda s: None)
    assert [c[0] for c in calls] == ["info", "unmount"]


def test_schedule_is_one_at_a_time_with_cooldown(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(stale_mount, "_active", set())
    monkeypatch.setattr(stale_mount, "_last_attempt", {})
    started = []
    assert not stale_mount.schedule_repair(TARGET, "x", start=lambda: started.append(1))  # CLI: disabled
    monkeypatch.setattr(stale_mount, "enabled", True)
    assert stale_mount.schedule_repair(TARGET, "x", start=lambda: started.append(1))
    assert not stale_mount.schedule_repair(TARGET, "x", start=lambda: started.append(1))
    stale_mount._active.clear()
    assert not stale_mount.schedule_repair(TARGET, "x", start=lambda: started.append(1))  # cooldown
    assert not stale_mount.schedule_repair(Path("/tmp/x/LEDS.LED"), "x", start=lambda: started.append(1))
    assert not stale_mount.schedule_repair(Path("/Volumes/X/sub/LEDS.LED"), "x", start=lambda: started.append(1))
    assert started == [1]


@pytest.mark.parametrize("code,repairs", [(errno.EINVAL, 1), (errno.EIO, 0)])
def test_write_schedules_repair_only_on_einval_and_still_raises(monkeypatch, tmp_path, code, repairs):
    scheduled = []
    monkeypatch.setattr(stale_mount, "schedule_repair", lambda t, p: scheduled.append(t))

    def fail(target, text):
        raise OSError(code, "boom")
    monkeypatch.setattr(device_writer, "write_text_synced", fail)
    with pytest.raises(OSError):
        device_writer.write_led_program("#FF0000", device_path=tmp_path / "LEDS.LED")
    assert len(scheduled) == repairs
