# Windows installer: manual test checklist

Run on **one Windows 10 (22H2) and one Windows 11 (23H2 or later)** machine or VM, as a **standard
(non-administrator) user**, before each release. Use a fresh VM snapshot where marked. Record the
installer's SHA-256 (from `dist\*.sha256`) and tick each line for each OS.

| # | Step | Expected | Win 10 | Win 11 |
|---|---|---|---|---|
| **A. First run of an unsigned installer** | | | | |
| A1 | Download the setup .exe in Edge and open it. | Edge may say it "isn't commonly downloaded": click **…** → **Keep** → **Show more** → **Keep anyway**. | ☐ | ☐ |
| A2 | Run it. | SmartScreen "Windows protected your PC": click **More info** → **Run anyway**. No UAC (administrator) prompt appears. | ☐ | ☐ |
| A3 | Right-click the .exe → Properties → Details. | Product name Private Ledger AI, product version and file version = the release, company shown. | ☐ | ☐ |
| **B. Fresh install, per user** (fresh snapshot) | | | | |
| B1 | Click through Welcome, About, Folder, Components, Install. | Folder defaults to `%LOCALAPPDATA%\Programs\PrivateLedgerAI`; "Desktop shortcut" ticked; the installer shows the app icon. | ☐ | ☐ |
| B2 | Finish page. | "Launch Private Ledger AI" ticked; the data folder path is shown. Click Finish: the app opens in its own window titled Private Ledger AI, with the app icon. | ☐ | ☐ |
| B3 | First screen. | Welcome screen with Create client / practice client / summary. `%LOCALAPPDATA%\PrivateLedgerAI` now exists. | ☐ | ☐ |
| B4 | Click **Open a practice client (sample data)**. | The practice client opens; Home shows step 1 of 5. | ☐ | ☐ |
| B5 | Close the window; start it from **Start → Private Ledger AI**. | Opens again. Taskbar shows the app icon; right-click it → **Pin to taskbar**; close; click the pinned icon. | ☐ | ☐ |
| B6 | Pinned icon while the app is open. | The open window groups under the pinned icon (one taskbar button, not two). | ☐ | ☐ |
| B7 | Desktop shortcut. | Starts the app; shows the app icon. | ☐ | ☐ |
| B8 | Settings → Apps → Installed apps. | "Private Ledger AI", version, publisher, app icon; size shown. | ☐ | ☐ |
| B8a | In the practice client: Bank Reconciliation → Run matching → **Download workpaper (PDF)** and **(Excel)**; Journal Entries → Posted journal → export and **Download**; Audit & Controls → Trial balance and Backup; Close & Review → checklist and month-end pack. | Each one shows "saved to your Downloads folder" with the full path; the file is in Downloads with a readable name; **Show in folder** opens File Explorer with it selected; **Open** opens it (PDF viewer / Excel). Nothing is overwritten (a second copy is named "(2)"). | ☐ | ☐ |
| B8b | Resize the window, move it, close it, start it again; then maximize, close, start again. | It reopens with the same size and position, then maximized. All tabs visible; no button label is cut off. | ☐ | ☐ |
| B8c | Open each Excel download (workpaper, posted journal, trial balance, checklist, month-end pack, close package) in Excel at 100% zoom. | A header block (Client, Period, Prepared by, Generated at, Status) above a blank row; navy section bars; amounts right-aligned with thousands separators and negatives in parentheses; dates are real dates (sortable); totals bold with a double underline; column headers stay visible when scrolling; no sideways scrolling for the normal columns; technical details only in *About this file* at the bottom. | ☐ | ☐ |
| B8d | In the practice client, start on Home and use only the **Next** pointers: the Home button, then the **Next** line at the top of Review Queue, Bank Reconciliation and Close & Review. Switch to dark mode and narrow the window to its minimum. | Home shows one next action with one button, six key figures (each opens its screen) and the workflow strip; each workflow screen marks **You are here**; the Next link always opens the screen it names (with the right filter); the tab bar shows four small group labels and still shows all nine tabs; nothing overlaps in light or dark mode. | ☐ | ☐ |
| B9 | Start → Private Ledger AI → **Check the installation**. | A console window runs the read-only check and waits for Enter. | ☐ | ☐ |
| **C. Running, ports, local AI** | | | | |
| C1 | With the app open, start it again (Start menu). | The existing window comes to the front; no second window, no error. | ☐ | ☐ |
| C2 | Close the app. In PowerShell: `$l=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,7860); $l.Start()`. Start the app. | It opens normally (on port 7861); System → About shows the address with 7861. Then `$l.Stop()`. | ☐ | ☐ |
| C3 | With Ollama not installed or stopped, start the app. | It opens; the header shows "Local AI not running"; System explains how to start it. Starting Ollama clears it within a minute. | ☐ | ☐ |
| C4 | Set `setx PLA_DATA_DIR "C:\Windows\System32\pla-test"` (not writable), start the app; then `reg delete HKCU\Environment /v PLA_DATA_DIR /f`. | A message box says the data folder cannot be written and gives one next step. No crash. | ☐ | ☐ |
| **D. Upgrade** | | | | |
| D1 | With version N installed: create two clients, archive one, export a backup (Audit & Controls → Backup). Note the data folder file list and timestamps: `Get-ChildItem -Recurse $env:LOCALAPPDATA\PrivateLedgerAI | Select FullName,Length,LastWriteTime | Export-Csv before.csv`. | | ☐ | ☐ |
| D2 | Close the app. Run the installer for version N+1 (rebuild with a bumped `__version__` to test). | No folder page (upgrades in place); "Replacing version N"; finish. | ☐ | ☐ |
| D3 | Compare: `... | Export-Csv after.csv` then `Compare-Object (Import-Csv before.csv) (Import-Csv after.csv) -Property FullName,Length,LastWriteTime`. | No differences. | ☐ | ☐ |
| D4 | Start the app (existing shortcuts, including the pinned one). | New version (System → About); both clients, the archived client and the backup are there. What's new appears once (if that version has release notes). | ☐ | ☐ |
| D5 | Run the installer with the app open. | "Private Ledger AI is open. Close its window, then click Retry." | ☐ | ☐ |
| **E. Uninstall** | | | | |
| E1 | Export the data folder listing (as D1) to `before.csv`. | | ☐ | ☐ |
| E2 | Settings → Apps → Private Ledger AI → Uninstall. | Confirmation page names the data folder and says it is not removed; finish page repeats where it is and how to delete it manually. | ☐ | ☐ |
| E3 | Check. | Program folder gone; Start menu and desktop shortcuts gone; Installed apps entry gone; the data folder listing compares equal to `before.csv`. | ☐ | ☐ |
| E4 | Install again. | Clients, archived clients, backups and logs are all there. | ☐ | ☐ |
| **F. Silent** | | | | |
| F1 | `PrivateLedgerAI-Setup-<v>.exe /S` then `echo %errorlevel%` (use `start /wait` in cmd). | 0; installed; shortcuts present; no window shown. | ☐ | ☐ |
| F2 | `start /wait "" "%LOCALAPPDATA%\Programs\PrivateLedgerAI\uninstall.exe" /S`, wait ~10 s. | Removed (as E3); data folder unchanged. | ☐ | ☐ |
| F3 | `/S /NODESKTOP`. | No desktop shortcut. | ☐ | ☐ |
| **G. Optional: all users** (elevated Command Prompt) | | | | |
| G1 | `PrivateLedgerAI-Setup-<v>.exe /S /ALLUSERS` | Installed in `C:\Program Files\PrivateLedgerAI`; Start menu entry for every user; each user's data stays in their own `%LOCALAPPDATA%\PrivateLedgerAI`. | ☐ | ☐ |
| G2 | Same without an elevated prompt. | Refused with a message (exit code 6). | ☐ | ☐ |

**Release only if every line passes on both systems.**
