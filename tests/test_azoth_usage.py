import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import azoth_usage as app

# Answers like Codex, but ignores closed input so that only a real
# process-tree stop can end it.
FAKE_CODEX = """
import json, os, sys, time
open(sys.argv[1], "w").write(str(os.getpid()))
for line in sys.stdin:
    message = json.loads(line)
    if message.get("id") == 1:
        print(json.dumps({"id": 1, "result": {}}), flush=True)
    if message.get("id") == 2:
        limits = {"primary": {"usedPercent": 25, "windowDurationMins": 300},
                  "secondary": {"usedPercent": 60, "windowDurationMins": 10080}}
        print(json.dumps({"id": 2, "result": {"rateLimits": limits}}), flush=True)
time.sleep(60)
"""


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


def is_running(pid):
    output = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH", "/FI", f"PID eq {pid}"],
        capture_output=True, text=True,
    ).stdout
    return f'"{pid}"' in output


@pytest.mark.parametrize(
    "used, left", [(0, 100), (4.4, 96), (130, 0), (None, None), (True, None)]
)
def test_remaining(used, left):
    assert app.remaining(used) == left


def test_codex_windows_are_sorted_by_duration():
    weekly = {"usedPercent": 10, "windowDurationMins": 10080}
    assert app.parse_codex_limits({"primary": weekly, "secondary": None}) == (None, 90)
    assert app.parse_codex_limits({"primary": {"usedPercent": 10}}) == (90, None)


def test_codex_leaves_no_process_behind(tmp_path, monkeypatch):
    script, pid_file = tmp_path / "fake.py", tmp_path / "pid"
    script.write_text(FAKE_CODEX)
    launcher = tmp_path / "codex.cmd"
    launcher.write_text(f'@"{sys.executable}" "{script}" "{pid_file}"\n')
    monkeypatch.setattr(app.shutil, "which", lambda name: str(launcher))

    assert app.codex_usage() == (75, 40)
    assert not is_running(int(pid_file.read_text()))


def test_expired_claude_sign_in_is_not_sent(tmp_path, monkeypatch):
    (tmp_path / ".credentials.json").write_text(
        '{"claudeAiOauth": {"accessToken": "x", "expiresAt": 1000}}'
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(
        app.urllib.request, "urlopen", lambda *a, **k: pytest.fail("request sent")
    )
    with pytest.raises(app.ProviderError, match="expired"):
        app.claude_usage()


def test_upload_sends_the_whole_image():
    payload = app.encode(app.render([("codex", (100, None)), ("claude", (0, 50))]))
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
