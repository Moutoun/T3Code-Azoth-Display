# T3Code Azoth Display

Shows the AI usage you have left in [T3 Code](https://t3.codes) on the OLED screen of an ASUS ROG Azoth keyboard: Codex, Claude, Gemini (Antigravity) and any other service whose limits T3 Code tracks.

![The screen showing Codex, Claude and Gemini usage left for 5 hours and 7 days](docs/screen.png)

This is an unofficial project, not affiliated with T3 Code, ASUS or any AI provider.

## Requirements

- Windows and Python 3.10 or later
- T3 Code, signed in to the services you want to see
- A ROG Azoth connected through the ROG Omni Receiver (USB ID `0b05:1ace`). This is the only setup tested.

## Install

```powershell
git clone https://github.com/Moutoun/T3Code-Azoth-Display.git
cd T3Code-Azoth-Display
python -m pip install -r requirements.txt
python t3code_azoth_display.py --once
```

If the screen updates, make it start with Windows:

```powershell
python t3code_azoth_display.py --install
```

It starts the next time you sign in. To start it now, run `pythonw t3code_azoth_display.py`. Undo with `--uninstall`.

## Options

| Option | What it does |
| --- | --- |
| `--once` | Update the screen once, then exit |
| `--preview FILE.png` | Save the screen as an image; no keyboard needed |
| `--show codex claude` | Show only these T3 Code services |
| `--lang fr` | Use French labels (default: `en`) |
| `--t3-home FOLDER` | T3 Code's data folder (default: `~/.t3`) |
| `--product-id 1ace` | Try another USB product ID |
| `--install`, `--uninstall` | Start with Windows, or stop doing so |

Add your other options to `--install` to keep them, for example `--install --lang fr`.

## How it works

T3 Code saves each service's usage limits in `~/.t3/caches`. T3Code Azoth Display reads those files every 30 seconds and draws up to four rows. It makes no network requests, reads no passwords or tokens, and starts no other programs.

The numbers are only as recent as T3 Code's last check, so keep T3 Code open. These files are internal to T3 Code (tested with 0.1.17), so an update could change them.

## Troubleshooting

The log is in `%LOCALAPPDATA%\T3CodeAzothDisplay\display.log`.

- **`--` instead of a number:** the service has no such limit, the limit has just reset, or T3 Code hasn't checked it for over an hour.
- **A service is missing:** check that it is enabled in T3 Code and that T3 Code shows its usage limits.
- **`no answer; it is probably asleep`:** press a key. The script tries again within about 30 seconds.
- **`receiver not found`:** check that the receiver is plugged in. Other models may use another USB ID or protocol.

## Development

```powershell
python -m pip install pytest
python -m pytest
```

## License

[MIT](LICENSE)
