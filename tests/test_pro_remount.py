import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace

from sidepulse import device_writer


def test_remount_stale_volume_runs_diskutil_once_per_cooldown(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(device_writer, "_last_remount", {})
    calls = []

    def run(*args):
        calls.append(args)
        out = plistlib.dumps({"DeviceIdentifier": "disk4"}) if args[0] == "info" else b""
        return SimpleNamespace(stdout=out, returncode=0)

    volume = Path("/Volumes/SidePulse")
    assert device_writer.remount_stale_volume(volume, run)
    assert calls == [("info", "-plist", str(volume)), ("unmount", "force", str(volume)), ("mount", "disk4")]
    assert not device_writer.remount_stale_volume(volume, run)  # cooldown
    assert len(calls) == 3
    assert not device_writer.remount_stale_volume(Path("/tmp/x"), run)
