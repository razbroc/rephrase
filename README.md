# Rephrase

Highlight text in any app, press a shortcut, and paste a better version. Uses the Google Gemini API (free tier available).

| Shortcut | What it does |
|---|---|
| **Ctrl+Alt+R** | Better wording, same meaning, same language |
| **Ctrl+Alt+M** | Pick a tone first (Work, Friendly, Shorter, …) |

The result goes to the **clipboard**; paste it over your text with Ctrl+V.

## Requirements

- Python 3.9 or newer
- A Gemini API key: create one at <https://aistudio.google.com/apikey>
- **Linux:** GNOME on X11 is what it was built on. The installer offers to install `xclip`, `zenity` and `libnotify`.
- **Windows 10/11:** Python from <https://www.python.org/downloads/> (keep "tcl/tk" checked). No other packages.

## Install

Download the repo (**Code → Download ZIP**, then extract it) or `git clone` it.

**Linux**
```sh
./install.sh
```

**Windows:** double-click `install.cmd`.

The installer copies the program, sets up both shortcuts and asks for your API key (typing is hidden, and the key is checked before it is saved). To update, download the new version and run the installer again.

## Your API key

- Add or change it at any time:
  - Linux: `python3 ~/.local/share/rephrase/rephrase.py set-key`
  - Windows: `py "%LOCALAPPDATA%\Rephrase\rephrase.py" set-key`
- If you skip it during install, the first shortcut press asks for it.
- It is stored in plain text in your user profile: `~/.config/rephrase/api_key` (readable only by you) or `%APPDATA%\rephrase\api_key`.
- The `GEMINI_API_KEY` environment variable, if set, takes priority.

## Configure

Files are in `~/.config/rephrase/` (Linux) or `%APPDATA%\rephrase\` (Windows).

| File | Content |
|---|---|
| `tones` | One tone per line: `Name = how it should sound`. A leading `!` stops it being pre-selected. Created the first time you use the picker. |
| `model` | A Gemini model name. Default: `gemini-flash-lite-latest`. |
| `hotkeys` | **Windows only.** For example `fix=ctrl+alt+r` and `tone=ctrl+shift+m`, one per line. Run `install.cmd` again to apply. |

**Linux shortcuts:** change them in *Settings → Keyboard → Custom shortcuts*, or install with
`REPHRASE_KEY_FIX='<Super>r' REPHRASE_KEY_TONE='<Super>t' ./install.sh`.
On desktops other than GNOME, the installer prints the two commands to bind yourself.

## Privacy

The highlighted text is sent to Google's Gemini API. Don't use it on anything you aren't allowed to share with Google; free-tier data may be used by Google to improve its products. Text that looks like a Gemini API key is never sent.

## Troubleshooting

- **"Nothing selected" / "Highlight the text again":** select the text again, then press the shortcut.
- **Linux, Wayland:** not tested. Global selection and clipboard access are limited there; an "Xorg" session is the reliable choice.
- **Windows, nothing happens:** run `install.cmd` again and check `%APPDATA%\rephrase\error.log`.
- **Windows, apps run as administrator:** the shortcut can't copy from them.
- **Windows, AltGr keyboard layouts:** Ctrl+Alt is the same as AltGr. If a shortcut clashes with a character you type, change it in `hotkeys`.
- **Windows clipboard:** if you cancel or something fails, only the previous *text* clipboard can be restored.

## Uninstall

`./install.sh --uninstall` or `install.cmd --uninstall`. Your settings and key are kept.

## Development

```sh
python3 -m unittest discover -s tests
```

## Credits

Thanks to [xZoomie](https://github.com/xZoomie).

## License

[MIT](LICENSE)
