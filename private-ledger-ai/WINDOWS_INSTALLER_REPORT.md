# Windows Installer Report

Private Ledger AI 0.2.0 now installs like ordinary Windows software:
- a single `PrivateLedgerAI-Setup-0.2.0.exe` (110 MB) with a private Python runtime;
- Start-menu and optional desktop shortcuts, and the app in its own window;
- upgrade in place, and a standard uninstall.

No administrator rights are needed. The data folder is never touched by install, upgrade or uninstall.

This was packaging only. No schema change; the validator, triggers, audit chain, period lock, client
isolation and every agent behave exactly as before. No new path posts, matches or locks.

## Read this first: what was and was not verified

- **Built and inspected here (Linux):** the launcher and the installer are compiled for real (MinGW-w64,
  NSIS 3.09, warnings as errors), and their version resources, icons, manifests and payload were inspected.
- **Run here:** the staged installed app ran from its install layout (with Linux libraries). The
  installed-mode code, logging, first-launch data-folder creation, start-up and second start all worked.
- **Not run on Windows.** Wine could not start in this build environment (its loader aborts before any
  Windows code runs), so neither the installer, the uninstaller, the launcher, the bundled Windows Python
  nor the WebView2 window has executed yet.
- **Before releasing:** run `installer/TEST_CHECKLIST.md` on Windows 10 and Windows 11.

## Technology and why

**NSIS 3**, rather than Inno Setup or WiX/MSI.
- **Verifiable:** the Inno Setup compiler could not be downloaded in this environment, so an Inno script
  would have shipped uncompiled and untested. NSIS builds the same kind of single setup.exe on Linux,
  WSL or Windows, and every change here was compiled with warnings treated as errors.
- **Maintainable by one person:** one ~470-line script (mostly comments and messages) and one build command. No WiX toolset, no MSI
  tables.
- **Covers the requirements:** per-user install without a UAC prompt, optional all-users mode,
  standard pages, silent install and uninstall, version resources, and an Installed-apps entry.
- **The trade-off:** there is no MSI for Group Policy-only deployment (see *Limitations*).

**Runtime: bundled, not detected.** The official CPython 3.12.10 for Windows x64 is the NuGet package
published by the CPython team, pinned by SHA-256. Every dependency is a Windows wheel pinned with hashes
(`installer/requirements-windows.txt`, 113 packages). The build refuses any package not built for
Windows x64 / CPython 3.12, checks that every module the app imports is bundled, and precompiles all
bytecode. The bookkeeper needs no Python.

**Launcher: `PrivateLedgerAI.exe`** (C, ~90 KB, MinGW-w64):
- icon, version resource, Windows 10/11 manifest and `asInvoker` (never asks for administrator rights);
- sets the AppUserModelID `PrivateLedgerAI.Desktop`;
- brings an open window to the front instead of starting a second copy;
- otherwise starts `runtime\pythonw.exe -m private_ledger.desktop` with a clean environment (no
  `PYTHONPATH`, `PYTHONHOME` or user site-packages), so another Python on the computer cannot interfere;
- `--check` runs the read-only installation check in a console (Start menu → Check the installation);
- `--set-shortcut-id` stamps the AppUserModelID onto the shortcuts, which NSIS cannot do itself.

**The app's own window:**
- `private_ledger/desktop.py` shows the interface in a native window (pywebview on Windows' built-in
  WebView2). It is titled "Private Ledger AI" (following the client name), with the app icon.
- It runs in our own process with the same AppUserModelID as the shortcuts, so it groups and pins with
  them on the taskbar. A browser tab would group under the browser.
- Closing the window stops the app.
- If the window cannot be created (no WebView2 or .NET), the app opens in the default browser, exactly as
  when run from source. `PLA_UI=browser` forces this for troubleshooting.

## Data safety (non-negotiable), and how it is enforced

| Rule | Where it is enforced |
|---|---|
| Program files and data are separate folders | Program: `%LOCALAPPDATA%\Programs\PrivateLedgerAI`. Data: `%LOCALAPPDATA%\PrivateLedgerAI` or `PLA_DATA_DIR`. |
| The installer and uninstaller never name the data folder in a file operation | `test_no_file_operation_ever_names_the_data_folder` (static check of every Delete/RMDir/Rename/CopyFiles/SetOutPath/File/FileOpen line). |
| Only the program's own items are removed | `RMDir /r` appears exactly twice, for `$INSTDIR\app` and `$INSTDIR\runtime`. The folder itself is removed only if empty. Enforced by tests. |
| Nothing is removed before the folder is proven to be this program's | Uninstall and upgrade require `app\installed.json` first. Installing into a non-empty folder that is not an existing installation is refused. |
| The program folder can never be (or contain, or sit inside) the data folder | Checked on the folder page and again before any file is written, case-insensitively and by whole folder names. Also checked at uninstall. |
| Upgrade or uninstall never runs while the app is open | Detected via the app's named mutex: "Close its window, then click Retry". Silent mode exits with code 5. |
| Shown to the person | The uninstall confirmation page and finish page both name the data folder, say it was preserved and say how to delete it manually. The README says the same. |

The safety tests were mutation-checked: injecting `RMDir /r "$DataDir"`, `RMDir /r "$INSTDIR"`, a delete
inside `%LOCALAPPDATA%\PrivateLedgerAI`, or a prompt without a silent default makes them fail.

## Installed-mode integration

- **Detection:** `app\installed.json` (written by the installer: version, per-user / all-users) switches
  every fix-it message from `run.bat` / `setup.bat` / `verify.bat` to the Start menu, "run the installer
  again" and "Check the installation". Running from source keeps the developer wording exactly
  (`private_ledger/install.py`).
- **No console:** start-up output goes to `<data folder>\logs\app-<date>.log`. Problems that stop the
  start (unwritable data folder, all ports busy, unexpected crash) appear in a message box with one next
  step.
- **Start-up recovery is shared:** `__main__.main` and the desktop entry run the same steps through a
  small reporter interface, so already-running detection, automatic port fallback, the local-AI messages
  and the data-folder messages are unchanged. Console output from `run.bat` is the same, except that the last-resort crash message now starts "Next step: run run.bat again".
- `run.bat`'s preflight no longer refuses to start on a busy port (the app moves to the next free one);
  `setup.bat`, `run.bat`, `verify.bat` and `restore.bat` otherwise work as before.

## Build

`python installer/build.py` → `dist/PrivateLedgerAI-Setup-0.2.0.exe` plus a `.sha256` file. Tools and
options are in `installer/README.md`.

| This build | |
|---|---|
| Installer | 110.3 MB; payload 22,487 files, 648 MB unpacked, 8,474 precompiled modules |
| SHA-256 | `30c5866e6df9670a0cddcd71a53ef128b0280f34baeca2f6dbfece24b8b442d3` |
| Setup properties | Private Ledger AI Setup 0.2.0, company "Private Ledger AI", icon, `asInvoker`, Windows 10/11 |
| Launcher properties | Private Ledger AI 0.2.0, x64 GUI (no console), icon, manifest |

## Tests

- **478 pass**, 17 of them new (`tests/test_installer.py`):
  - installer-script safety rules;
  - identifiers shared by launcher, app and installer;
  - versions and the lock file;
  - real compiles of the launcher and the installer with resource checks (skipped with a reason when
    MinGW/NSIS are absent);
  - installed-mode wording, logging, start-up reporting, second-start handling and the browser fallback.
- `pefile` added to `requirements-dev.txt` for the resource checks.
- No existing test was changed or weakened in this pass.

## Limitations and follow-up

- **Not yet run on Windows** (see the top). This is the first release gate.
- **Not code-signed:** Edge and SmartScreen warn on first run. The steps are in the README; the
  `signtool` command for later is in `installer/README.md`.
- **No automatic updates:** by design (the app never contacts the internet). Install the new version over
  the old one.
- **No MSI:** silent and all-users installs work with most deployment tools; Group-Policy-only MSI
  deployment is not supported.
- **WebView2:** Windows 11 includes it, and Windows 10 receives it with Edge. Without it, the app falls
  back to the browser.
- **All-users mode** (`/ALLUSERS`, elevated) installs program files for everyone; each user's data stays
  in their own profile. Running the per-user installer "as administrator" installs into the
  administrator's profile, as with any per-user installer.
- **Size:** 110 MB, mostly the search index (chromadb, onnxruntime) and the web interface (gradio). Not
  trimmed further, to avoid shipping a dependency set that differs from the tested one.
