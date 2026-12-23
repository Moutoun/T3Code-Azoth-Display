import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import t3code_azoth_display as app

NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)


def window(kind, used, id="x", resets="2026-01-01T13:00:00.000Z"):
    return {"id": id, "kind": kind, "usedPercent": used, "resetsAt": resets}


def save(home, name, *windows, checked="2026-01-01T11:55:00.000Z", **extra):
    service = {
        "instanceId": name, "driver": name, "displayName": name.title(),
        "enabled": True, "usageLimits": {"checkedAt": checked, "windows": windows},
    }
    (home / "caches").mkdir(exist_ok=True)
    (home / "caches" / f"{name}.json").write_text(json.dumps(service | extra))


class FakeKeyboard:
    def __init__(self, asleep=False):
        self.asleep = asleep
        self.packets = []

    def write(self, packet):
        self.packets.append(packet)
        return len(packet)

    def read(self, size, timeout_ms):
        if self.asleep:
            time.sleep(timeout_ms / 1000)
            return []
        return list(self.packets[-1])


@pytest.mark.parametrize(
    "used, left", [(0, 100), (4.4, 96), (130, 0), (None, None), (True, None)]
)
def test_remaining(used, left):
    assert app.remaining(used) == left


def test_every_service_with_limits_is_shown(tmp_path):
    save(tmp_path, "antigravity", window("weekly", 12.4, "gemini-weekly"),
         window("session", 50, "3p-5h"), displayName="Gemini")
    save(tmp_path, "claude", window("session", 4), window("weekly", 5))
    save(tmp_path, "codex", window("weekly", 21))
    save(tmp_path, "grok", window("weekly", 1), enabled=False)
    save(tmp_path, "opencode")
    assert app.collect(tmp_path, now=NOW) == [
        ("CODEX", (None, 79)), ("CLAUDE", (96, 95)),
        ("GEMINI", (None, 88)), ("CL/GPT", (50, None)),
    ]
    assert app.collect(tmp_path, ["Codex"], NOW) == [("CODEX", (None, 79))]


def test_outdated_numbers_are_hidden(tmp_path):
    save(tmp_path, "claude", window("session", 4, resets="2026-01-01T11:59:00Z"),
         window("weekly", 5))
    save(tmp_path, "codex", window("weekly", 5), checked="2026-01-01T10:00:00Z")
    rows = [("CODEX", (None, None)), ("CLAUDE", (None, 95))]
    assert app.collect(tmp_path, now=NOW) == rows


def test_unreadable_files_do_not_hide_other_services(tmp_path):
    save(tmp_path, "codex", window("weekly", 5))
    (tmp_path / "caches" / "broken.json").write_text("{")
    (tmp_path / "caches" / "other.json").write_text("[]")
    assert app.collect(tmp_path, now=NOW) == [("CODEX", (None, 95))]
    assert app.collect(tmp_path / "missing", now=NOW) == []


def test_upload_sends_the_whole_image():
    payload = app.encode(app.render([("CODEX", (100, None)), ("CLAUDE", (0, 50))]))
    keyboard = FakeKeyboard()
    app.upload(keyboard, payload)

    assert len(payload) == 4 + 208 * 64 // 2
    assert all(len(packet) == 64 for packet in keyboard.packets)
    chunks = keyboard.packets[1:-1]
    assert b"".join(packet[5:] for packet in chunks)[: len(payload)] == payload
    assert chunks[-1][3:5] == b"\x00\x00"


def test_sleeping_keyboard_is_reported():
    with pytest.raises(app.KeyboardUnavailable, match="asleep"):
        app.upload(FakeKeyboard(asleep=True), b"\x00" * 100)


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_every_row_fits_on_the_screen(count):
    pixels = app.render([("MMMMMMMMM", (100, 100))] * count).load()
    lines = [any(pixels[x, y] for x in range(208)) for y in range(17, 64)]
    starts = sum(now and not before for before, now in zip([False] + lines, lines))
    assert starts == count  # rows are separated by blank lines
    assert not lines[-1]  # and nothing touches the bottom edge
    # The label stays clear of the first number.
    assert not any(pixels[x, y] for x in range(78, 82) for y in range(17, 64))
