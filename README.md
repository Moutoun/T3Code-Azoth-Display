# Azoth Usage

Shows how much of your Codex and Claude usage is left on the OLED screen of an ASUS ROG Azoth keyboard.

![The screen showing Codex and Claude usage left for 5 hours and 7 days](docs/screen.png)

This is an unofficial project, not affiliated with ASUS, OpenAI or Anthropic.

## Requirements

- Windows and Python 3.10 or later
- A ROG Azoth connected through the ROG Omni Receiver (USB ID `0b05:1ace`). This is the only setup tested.
- [Codex CLI](https://github.com/openai/codex), signed in, for the Codex row
- [Claude Code](https://claude.com/claude-code), signed in with a Claude subscription, for the Claude row

## Install

```powershell
git clone https://github.com/Moutoun/azoth-usage.git
cd azoth-usage
python -m pip install -r requirements.txt
python azoth_usage.py --once
```

If the screen updates, make it start with Windows:

```powershell
python azoth_usage.py --install
```

It starts the next time you sign in. To start it now, run `pythonw azoth_usage.py`. Undo with `--uninstall`.

## Options

| Option | What it does |
| --- | --- |
| `--once` | Update the screen once, then exit |
| `--preview FILE.png` | Save the screen as an image; no keyboard needed |
| `--show codex` | Show only one service (`codex` or `claude`) |
| `--lang fr` | Use French labels (default: `en`) |
| `--interval 600` | Seconds between refreshes (default: 300, minimum: 60) |
| `--product-id 1ace` | Try another USB product ID |
| `--install`, `--uninstall` | Start with Windows, or stop doing so |

Add your other options to `--install` to keep them, for example `--install --lang fr`.

## Privacy

- **Codex:** the script asks your local Codex CLI and never reads its credentials.
- **Claude:** the script reads the access token that Claude Code stores in `~/.claude/.credentials.json` and sends it only to `api.anthropic.com`. It never logs or changes it. The usage endpoint is undocumented and may stop working. To avoid this entirely, use `--show codex`.

## Troubleshooting

The log is in `%LOCALAPPDATA%\AzothUsage\azoth-usage.log`.

- **`no answer; it is probably asleep`:** press a key. The script retries every 30 seconds.
- **`receiver not found`:** check that the receiver is plugged in. Other models may use another USB ID or protocol.
- **`Claude sign-in expired`:** open Claude Code and send a message to renew it.
- **A row shows `--`:** that value was unavailable; the log says why.

## Development

```powershell
python -m pip install pytest
python -m pytest
```

## License

[MIT](LICENSE)
