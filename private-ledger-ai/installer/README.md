# Building the Windows installer

One command, from the repository folder:

```
python installer/build.py
```

Result: `dist/PrivateLedgerAI-Setup-<version>.exe` (about 100 MB) and `dist/PrivateLedgerAI-Setup-<version>.exe.sha256`.
The version comes from `private_ledger/__init__.py` (`__version__`). A build takes 5 to 10 minutes, almost
all of it compression.

## Tools (install once)

| Build machine | Install |
|---|---|
| Ubuntu or WSL (recommended) | `sudo apt install nsis mingw-w64` and `python3 -m pip install uv`, then `uv python install 3.12` |
| Windows | `winget install NSIS.NSIS`; MSYS2 with `pacman -S mingw-w64-x86_64-gcc` (add its `bin` to PATH); `pip install uv`; `uv python install 3.12` |

The build downloads two things and caches them in `installer/.cache` (not committed):
the official CPython 3.12.10 for Windows x64 from NuGet (checked against a pinned SHA-256), and the
Windows wheels listed in `requirements-windows.txt` (each checked against its pinned hash).

## What the build does

1. Unpacks CPython for Windows and drops what the app never uses (tests, IDLE, Tk, pip).
2. Installs the pinned Windows wheels into the private runtime and refuses any package that is not built
   for Windows x64 / CPython 3.12, or pure Python.
3. Copies the app (`private_ledger`, `README.md`, `WHAT_IT_DOES.md`), the icon and `ABOUT.txt`, and writes
   `app\installed.json` (the "installed" marker the app reads).
4. Compiles the launcher `PrivateLedgerAI.exe` (MinGW-w64: icon, version resource, AppUserModelID).
5. Writes `THIRD-PARTY-NOTICES.txt` from the bundled packages' own metadata.
6. Checks that every module the app imports is bundled, and precompiles everything with CPython 3.12.
7. Compiles `PrivateLedgerAI.nsi` with NSIS, with warnings treated as errors.

Options: `--update-lock` re-resolves `requirements-windows.txt` after `requirements.txt` changes;
`--payload-only` stages `build/installer-payload` without NSIS; `--publisher "Firm name"` sets the company
shown in file properties and Installed apps.

## Files

| File | Purpose |
|---|---|
| `build.py` | the one build command |
| `PrivateLedgerAI.nsi` | the installer and uninstaller (NSIS 3) |
| `launcher/launcher.c`, `.rc`, `.manifest` | `PrivateLedgerAI.exe` |
| `ABOUT.txt` | the installer's "about" page (runs locally; where data is kept) |
| `requirements-desktop.in` | Windows-only additions (pywebview: the app's own window) |
| `requirements-windows.txt` | the pinned, hash-checked Windows dependencies |
| `TEST_CHECKLIST.md` | the manual test on Windows 10 and 11 before each release |

## Installed layout

```
%LOCALAPPDATA%\Programs\PrivateLedgerAI\        (program files: replaced on upgrade, removed on uninstall)
  PrivateLedgerAI.exe        launcher (Start menu and desktop shortcuts point here)
  PrivateLedgerAI.ico        the app icon (shortcuts, Installed apps)
  uninstall.exe
  ABOUT.txt, THIRD-PARTY-NOTICES.txt
  app\private_ledger\...     the app;  app\installed.json  marker (version, per-user / all-users)
  runtime\                   private Python 3.12 with every dependency (pythonw.exe runs the app)

%LOCALAPPDATA%\PrivateLedgerAI\                  (the DATA folder: never touched by install, upgrade or uninstall)
  clients\, archived\, registry.sqlite3, logs\, tmp\ ...
```

The launcher runs `runtime\pythonw.exe -m private_ledger.desktop` with a clean environment (no
`PYTHONPATH`/`PYTHONHOME`, no user site-packages), so a Python installed elsewhere cannot interfere.

## Command-line switches

| Switch | Effect |
|---|---|
| `/S` | silent install (per user) |
| `/DESKTOP`, `/NODESKTOP` | with or without a desktop shortcut (default: as last time; on first install, with) |
| `/ALLUSERS` | install for all users in Program Files; needs an elevated (administrator) prompt |
| `/D=C:\Path\To\Folder` | installation folder (last argument, no quotes) |
| `uninstall.exe /S` | silent uninstall |

Exit codes: 0 done · 3 not 64-bit Windows 10/11 · 4 installer already running · 5 the app is open (close
it) · 6 all-users without administrator rights · 7 refused folder (the data folder, a drive root, or a
non-empty folder that is not an existing installation).

## Signing (when a certificate is available)

The installer and launcher are not signed. To sign later, after `build.py`:
`signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a dist\PrivateLedgerAI-Setup-<v>.exe`
(sign `build\installer-payload\PrivateLedgerAI.exe` before running NSIS too, with `--payload-only` first).
