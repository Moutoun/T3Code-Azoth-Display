"""Show the AI usage limits tracked by T3 Code on a ROG Azoth's OLED screen."""

import argparse
import ctypes
import json
import logging
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

__version__ = "1.0.0"

APP_NAME = "T3CodeAzothDisplay"
VENDOR_ID = 0x0B05  # ASUS
PRODUCT_ID = 0x1ACE  # ROG Omni Receiver
SCREEN_SIZE = (208, 64)
CHUNK_SIZE = 59
CHECK_SECONDS = 30  # also how soon a sleeping keyboard is tried again
RESEND_SECONDS = 300  # refresh the screen even if nothing changed
MAX_AGE_SECONDS = 3600  # older data means T3 Code is probably closed
MAX_ROWS = 4
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
LABELS = {"en": ("LEFT", "5H", "7D"), "fr": ("RESTE", "5H", "7J")}
NO_DATA = (None, None)

log = logging.getLogger("t3code-azoth-display")


class KeyboardUnavailable(Exception):
    """The keyboard is unplugged, asleep or not answering."""


# --- Usage: rows of (label, (5-hour % left, 7-day % left)) ---


def remaining(used):
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    return max(0, min(100, round(100 - used)))


def parse_time(text):
    try:
        time_ = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return time_ if time_.tzinfo else time_.replace(tzinfo=timezone.utc)


def service_rows(service, now):
    """Turn one T3 Code service into rows; empty if it has no usage limits."""
    limits = service.get("usageLimits") or {}
    if not service.get("enabled") or not (
        limits.get("windows") or limits.get("unavailable")
    ):
        return []
    name = str(service.get("displayName") or service["instanceId"]).upper()[:9]
    checked = parse_time(limits.get("checkedAt"))
    if checked is None or (now - checked).total_seconds() > MAX_AGE_SECONDS:
        return [(name, NO_DATA)]

    rows = {}
    for window in limits.get("windows") or []:
        slot = {"session": 0, "weekly": 1}.get(window.get("kind"))
        if slot is None:
            continue
        # Antigravity has a separate allowance for Claude and GPT models.
        third_party = str(window.get("id")).startswith("3p-")
        row = rows.setdefault("CL/GPT" if third_party else name, [None, None])
        resets = parse_time(window.get("resetsAt"))
        if row[slot] is None and not (resets and resets <= now):
            row[slot] = remaining(window.get("usedPercent"))
    return [(label, tuple(row)) for label, row in rows.items()] or [(name, NO_DATA)]


def collect(t3_home, show=(), now=None):
    """Read the usage limits that T3 Code saves for each service."""
    now = now or datetime.now(timezone.utc)
    rows = []
    for path in sorted((t3_home / "caches").glob("*.json")):
        try:
            service = json.loads(path.read_text("utf-8"))
            if not isinstance(service, dict) or "driver" not in service:
                continue  # another kind of T3 Code cache
            names = {str(service.get(k)).lower() for k in ("instanceId", "displayName")}
            if show and not names & {name.lower() for name in show}:
                continue
            rows += service_rows(service, now)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            log.warning("could not read %s: %s", path.name, type(error).__name__)
    order = {"CODEX": 0, "CLAUDE": 1}
    return sorted(rows, key=lambda row: order.get(row[0], 2))[:MAX_ROWS]


# --- Screen ---


def format_value(value):
    return "--" if value is None else f"{value}%"


def format_values(values):
    return f"5h {format_value(values[0])} left, 7d {format_value(values[1])} left"


def load_font(filename, size):
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    try:
        return ImageFont.truetype(str(fonts / filename), size)
    except OSError:
        return ImageFont.load_default(size)


def render(rows, language="en"):
    image = Image.new("L", SCREEN_SIZE, 0)
    draw = ImageDraw.Draw(image)
    # Shrink the rows so that three or four still fit.
    positions, size = {3: ((18, 33, 48), 13), 4: ((17, 29, 41, 52), 11)}.get(
        len(rows), ((19, 41), 14)
    )
    regular = load_font("consola.ttf", size)
    bold = load_font("consolab.ttf", size + 1 if len(rows) < 3 else size)
    small = load_font("consola.ttf", 11)

    for x, label in zip((4, 86, 150), LABELS[language]):
        draw.text((x, 1), label, font=small, fill=200)
    draw.line((3, 16, 204, 16), fill=110)
    for y, (label, values) in zip(positions, rows):
        draw.text((4, y), label, font=bold, fill=255)
        for x, value in zip((82, 146), values):
            draw.text((x, y), format_value(value), font=regular, fill=255)
    return image


def encode(image):
    """Pack the image as 4-bit grayscale, two pixels per byte."""
    pixels = image.tobytes()
    body = bytes(
        (left // 17) | ((right // 17) << 4)
        for left, right in zip(pixels[::2], pixels[1::2])
    )
    return b"\x01\x00\xe8\x03" + body


# --- Keyboard ---


def transfer(device, data, expected, timeout):
    """Send one 64-byte report and wait for the matching acknowledgement."""
    if device.write(b"\x02" + bytes(data).ljust(63, b"\x00")) < 0:
        raise KeyboardUnavailable("could not write to the keyboard")
    deadline = time.monotonic() + timeout
    while (left := deadline - time.monotonic()) > 0:
        reply = bytes(device.read(64, max(1, int(left * 1000))))
        if reply.startswith(b"\x02" + bytes(expected)):
            return True
    return False


def upload(device, payload):
    count = math.ceil(len(payload) / CHUNK_SIZE)
    start = b"\x61\x01\x00\x00" + count.to_bytes(4, "little")
    if not transfer(device, start, b"\x61\x01", 3):
        raise KeyboardUnavailable("no answer; it is probably asleep")
    for index in range(count):
        chunk = payload[index * CHUNK_SIZE : (index + 1) * CHUNK_SIZE]
        packet = b"\x61\x02" + (count - index - 1).to_bytes(2, "little") + chunk
        if not any(transfer(device, packet, packet[:4], 1.5) for _ in range(3)):
            raise KeyboardUnavailable(f"no answer to packet {index + 1}/{count}")
    if not transfer(device, b"\x61\x03\x00\x00", b"\x61\x03", 3):
        raise KeyboardUnavailable("the image was not confirmed")


def send_to_keyboard(payload, product_id=PRODUCT_ID):
    import hid

    path = next(
        (
            entry["path"]
            for entry in hid.enumerate(VENDOR_ID, product_id)
            if entry["interface_number"] == 2
            and entry["usage_page"] == 0xFF00
            and entry["usage"] == 1
        ),
        None,
    )
    if path is None:
        raise KeyboardUnavailable(f"receiver {VENDOR_ID:04x}:{product_id:04x} not found")
    device = hid.device()
    try:
        device.open_path(path)
        upload(device, payload)
    except (OSError, ValueError) as error:
        raise KeyboardUnavailable(f"USB error: {error}") from error
    finally:
        device.close()


# --- Commands ---


def run_forever(options):
    shown = None
    sent_at = 0
    last_rows = None
    last_problem = None
    while True:
        rows = collect(options.t3_home, options.show)
        if rows != last_rows:
            last_rows = rows
            log_rows(rows, options.t3_home)
        payload = encode(render(rows, options.lang))
        if payload != shown or time.monotonic() - sent_at >= RESEND_SECONDS:
            try:
                send_to_keyboard(payload, options.product_id)
                shown = payload
                sent_at = time.monotonic()
                if last_problem:
                    log.info("keyboard is back")
                last_problem = None
            except KeyboardUnavailable as error:
                # Log each problem once, not on every retry.
                if str(error) != last_problem:
                    last_problem = str(error)
                    log.warning("keyboard unavailable: %s", error)
        time.sleep(CHECK_SECONDS)


def log_rows(rows, t3_home):
    if not rows:
        log.warning("no usage limits found in %s", t3_home / "caches")
    for label, values in rows:
        log.info("%s: %s", label, format_values(values))


def set_autostart(options):
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if options.uninstall:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
            print("T3Code Azoth Display will no longer start with Windows.")
            return
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command(options))
    print("T3Code Azoth Display will start with Windows. Keep this folder where it is.")


def autostart_command(options):
    python = Path(sys.executable).with_name("pythonw.exe")
    return subprocess.list2cmdline(
        [str(python), str(Path(__file__).resolve())]
        + ["--lang", options.lang, "--product-id", hex(options.product_id)]
        + ["--t3-home", str(options.t3_home)]
        + (["--show", *options.show] if options.show else [])
    )


def claim_single_instance():
    """Return a handle to keep open, or None if another copy is running."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_NAME}")
    already_running = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    return None if already_running else handle


def set_up_logging(to_file):
    handlers = []
    if sys.stderr:  # None under pythonw.exe
        handlers.append(logging.StreamHandler())
    if to_file:
        folder = Path(os.environ["LOCALAPPDATA"]) / APP_NAME
        folder.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                folder / "display.log",
                maxBytes=500_000,
                backupCount=1,
                encoding="utf-8",
            )
        )
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers
    )


def parse_args(arguments=None):
    parser = argparse.ArgumentParser(prog="t3code_azoth_display.py", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--once", action="store_true", help="update once, then exit")
    action.add_argument(
        "--preview", metavar="FILE.png", help="save the screen as an image instead"
    )
    action.add_argument("--install", action="store_true", help="start with Windows")
    action.add_argument(
        "--uninstall", action="store_true", help="stop starting with Windows"
    )
    parser.add_argument(
        "--show", nargs="+", metavar="NAME", default=[],
        help="only show these T3 Code services, e.g. codex claude (default: all)",
    )
    parser.add_argument("--lang", choices=LABELS, default="en", help="screen language")
    parser.add_argument(
        "--t3-home", type=lambda text: Path(text).resolve(), metavar="FOLDER",
        default=Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3"),
        help="T3 Code's data folder (default: ~/.t3)",
    )
    parser.add_argument(
        "--product-id", type=lambda text: int(text, 16), default=PRODUCT_ID,
        metavar="HEX", help=f"USB product ID (default: {PRODUCT_ID:04x})",
    )
    return parser.parse_args(arguments)


def main():
    options = parse_args()
    if sys.platform != "win32":
        sys.exit("T3Code Azoth Display only supports Windows.")
    if options.install or options.uninstall:
        set_autostart(options)
        return
    one_shot = options.once or options.preview
    set_up_logging(to_file=not one_shot)
    if one_shot:
        rows = collect(options.t3_home, options.show)
        log_rows(rows, options.t3_home)
        image = render(rows, options.lang)
        if options.preview:
            image.save(options.preview)
            return
        try:
            send_to_keyboard(encode(image), options.product_id)
        except KeyboardUnavailable as error:
            sys.exit(f"Keyboard unavailable: {error}")
        log.info("screen updated")
        return
    instance = claim_single_instance()
    if instance is None:
        sys.exit("T3Code Azoth Display is already running.")
    try:
        run_forever(options)
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("stopped by an unexpected error")
        raise


if __name__ == "__main__":
    main()
