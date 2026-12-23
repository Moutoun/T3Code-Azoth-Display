"""Show remaining Codex and Claude usage on the ROG Azoth's OLED screen."""

import argparse
import ctypes
import json
import logging
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

__version__ = "1.0.0"

APP_NAME = "AzothUsage"
VENDOR_ID = 0x0B05  # ASUS
PRODUCT_ID = 0x1ACE  # ROG Omni Receiver
SCREEN_SIZE = (208, 64)
CHUNK_SIZE = 59
KEYBOARD_RETRY_SECONDS = 30
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
LABELS = {"en": ("LEFT", "5H", "7D"), "fr": ("RESTE", "5H", "7J")}
NO_DATA = (None, None)

log = logging.getLogger("azoth-usage")


class ProviderError(Exception):
    """Usage could not be read from Codex or Claude."""


class KeyboardUnavailable(Exception):
    """The keyboard is unplugged, asleep or not answering."""


# --- Usage providers: each returns (5-hour % left, 7-day % left) ---


def remaining(used):
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    return max(0, min(100, round(100 - used)))


def parse_codex_limits(limits):
    """Sort Codex's windows by duration, since plans can expose different ones."""
    result = [None, None]
    for position, name in enumerate(("primary", "secondary")):
        window = limits.get(name)
        if not window:
            continue
        minutes = window.get("windowDurationMins")
        slot = position if minutes is None else int(minutes > 24 * 60)
        result[slot] = remaining(window.get("usedPercent"))
    return tuple(result)


def stop_process_tree(process):
    """Stop the process and its children.

    npm installs Codex as cmd.exe -> node.exe -> codex.exe. Popen.terminate()
    would only stop cmd.exe and leak the other two on every refresh.
    """
    subprocess.run(
        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        process.stdin.close()  # Codex also exits by itself when its input closes.
    except OSError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()


def codex_usage(timeout=15):
    executable = shutil.which("codex.cmd") or shutil.which("codex.exe")
    if not executable:
        raise ProviderError("Codex CLI not found in PATH")
    process = subprocess.Popen(
        [executable, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    messages = queue.Queue()

    def read_messages():
        with process.stdout:
            for line in process.stdout:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    pass

    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def request(request_id, method, params):
        send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            try:
                message = messages.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise ProviderError(f"Codex did not answer {method}") from None
            if message.get("id") == request_id:
                if "error" in message:
                    raise ProviderError(f"Codex refused {method}; are you signed in?")
                return message.get("result") or {}

    threading.Thread(target=read_messages, daemon=True).start()
    try:
        client = {"name": "azoth-usage", "version": __version__}
        request(1, "initialize", {"clientInfo": client})
        send({"method": "initialized"})
        result = request(2, "account/rateLimits/read", None)
        return parse_codex_limits(result.get("rateLimits") or {})
    except OSError as error:
        raise ProviderError("Codex stopped unexpectedly") from error
    finally:
        stop_process_tree(process)


def claude_usage(timeout=15):
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        credentials = json.loads((config / ".credentials.json").read_text("utf-8"))
        oauth = credentials["claudeAiOauth"]
        token = oauth["accessToken"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ProviderError("Claude Code sign-in not found") from None
    if oauth.get("expiresAt") and oauth["expiresAt"] / 1000 <= time.time():
        raise ProviderError("Claude sign-in expired; open Claude Code to renew it")

    request = urllib.request.Request(
        CLAUDE_USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": f"azoth-usage/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            usage = json.load(response)
    except urllib.error.HTTPError as error:
        raise ProviderError(f"Claude returned HTTP {error.code}") from None
    except (OSError, ValueError) as error:
        raise ProviderError(f"Claude request failed: {type(error).__name__}") from None
    return tuple(
        remaining((usage.get(window) or {}).get("utilization"))
        for window in ("five_hour", "seven_day")
    )


PROVIDERS = {"codex": codex_usage, "claude": claude_usage}


def collect(names):
    rows = []
    for name in names:
        try:
            values = PROVIDERS[name]()
            log.info("%s: %s", name, format_values(values))
        except ProviderError as error:
            values = NO_DATA
            log.warning("%s unavailable: %s", name, error)
        except Exception:
            values = NO_DATA
            log.exception("%s failed unexpectedly", name)
        rows.append((name, values))
    return rows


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
    regular = load_font("consola.ttf", 14)
    bold = load_font("consolab.ttf", 15)
    small = load_font("consola.ttf", 11)

    for x, label in zip((4, 86, 150), LABELS[language]):
        draw.text((x, 1), label, font=small, fill=200)
    draw.line((3, 16, 204, 16), fill=110)
    for y, (name, values) in zip((19, 41), rows):
        draw.text((4, y), name.upper(), font=bold, fill=255)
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
    next_refresh = 0
    payload = None
    pending = False
    last_problem = None
    while True:
        if time.monotonic() >= next_refresh:
            next_refresh = time.monotonic() + options.interval
            payload = encode(render(collect(options.show), options.lang))
            pending = True
        if pending:
            try:
                send_to_keyboard(payload, options.product_id)
                pending = False
                last_problem = None
                log.info("screen updated")
            except KeyboardUnavailable as error:
                # Log each problem once, not on every retry.
                if str(error) != last_problem:
                    last_problem = str(error)
                    log.warning("keyboard unavailable: %s", error)
        delay = max(0, next_refresh - time.monotonic())
        time.sleep(min(delay, KEYBOARD_RETRY_SECONDS) if pending else delay)


def set_autostart(options):
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if options.uninstall:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
            print("Azoth Usage will no longer start with Windows.")
            return
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command(options))
    print("Azoth Usage will start with Windows. Keep this folder where it is.")


def autostart_command(options):
    python = Path(sys.executable).with_name("pythonw.exe")
    return subprocess.list2cmdline(
        [str(python), str(Path(__file__).resolve())]
        + ["--interval", str(options.interval), "--lang", options.lang]
        + ["--product-id", hex(options.product_id), "--show", *options.show]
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
                folder / "azoth-usage.log",
                maxBytes=500_000,
                backupCount=1,
                encoding="utf-8",
            )
        )
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers
    )


def interval_seconds(text):
    value = int(text)
    if value < 60:
        raise argparse.ArgumentTypeError("must be at least 60 seconds")
    return value


def parse_args(arguments=None):
    parser = argparse.ArgumentParser(prog="azoth_usage.py", description=__doc__)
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
        "--show", nargs="+", choices=PROVIDERS, default=list(PROVIDERS),
        help="which rows to show (default: codex claude)",
    )
    parser.add_argument("--lang", choices=LABELS, default="en", help="screen language")
    parser.add_argument(
        "--interval", type=interval_seconds, default=300, metavar="SECONDS",
        help="time between refreshes (default: 300, minimum: 60)",
    )
    parser.add_argument(
        "--product-id", type=lambda text: int(text, 16), default=PRODUCT_ID,
        metavar="HEX", help=f"USB product ID (default: {PRODUCT_ID:04x})",
    )
    options = parser.parse_args(arguments)
    options.show = list(dict.fromkeys(options.show))
    return options


def main():
    options = parse_args()
    if sys.platform != "win32":
        sys.exit("Azoth Usage only supports Windows.")
    if options.install or options.uninstall:
        set_autostart(options)
        return
    one_shot = options.once or options.preview
    set_up_logging(to_file=not one_shot)
    if one_shot:
        image = render(collect(options.show), options.lang)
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
        sys.exit("Azoth Usage is already running.")
    try:
        run_forever(options)
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("stopped by an unexpected error")
        raise


if __name__ == "__main__":
    main()
