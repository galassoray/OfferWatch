"""The Windows installer and the installed app: data-folder safety rules in the installer script, identifiers
that must agree across files, real compiles of the launcher and the installer (when MinGW / NSIS are
present), and the installed-mode behaviour of the app (wording, logging, start-up, second start)."""

import importlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "installer"
NSI = (INSTALLER / "PrivateLedgerAI.nsi").read_text(encoding="utf-8")
LAUNCHER = (INSTALLER / "launcher" / "launcher.c").read_text(encoding="utf-8")


def code_lines(text: str) -> list[str]:
    """NSIS statements without comments (a ';' outside quotes starts a comment)."""
    out = []
    for line in text.splitlines():
        quoted, buf = None, []
        for ch in line:
            if quoted:
                buf.append(ch)
                if ch == quoted:
                    quoted = None
            elif ch in "\"'`":
                quoted = ch
                buf.append(ch)
            elif ch in ";#":
                break
            else:
                buf.append(ch)
        if "".join(buf).strip():
            out.append("".join(buf).strip())
    return out


def section(name: str) -> list[str]:
    lines = code_lines(NSI)
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f'Section "{name}"'))
    end = next(i for i in range(start, len(lines)) if lines[i] == "SectionEnd")
    return lines[start:end]


FILE_OPS = ("Delete", "RMDir", "Rename", "CopyFiles", "SetOutPath", "File ", "FileOpen", "WriteUninstaller",
            "CreateDirectory")


# ------------------------------------------------------------------ data safety, by construction
def test_no_file_operation_ever_names_the_data_folder():
    for ln in code_lines(NSI):
        if ln.startswith(FILE_OPS):
            assert "$DataDir" not in ln and "PLA_DATA_DIR" not in ln, ln
            assert not re.search(r"\$LOCALAPPDATA\\PrivateLedgerAI(\\|\"|$)", ln), ln


def test_only_the_programs_own_folders_are_ever_removed_recursively():
    recursive = [ln for ln in code_lines(NSI) if ln.startswith("RMDir /r")]
    assert recursive and set(recursive) == {'RMDir /r "$INSTDIR\\app"', 'RMDir /r "$INSTDIR\\runtime"'}
    plain = [ln for ln in code_lines(NSI) if ln.startswith("RMDir ") and not ln.startswith("RMDir /r")]
    assert set(plain) == {'RMDir "$INSTDIR"', 'RMDir "${SMDIR}"'}          # removed only when already empty


def test_uninstall_removes_exactly_the_installed_items():
    lines = section("Uninstall")
    deleted = sorted(ln for ln in lines if ln.startswith(("Delete ", "RMDir")))
    assert deleted == sorted([
        'Delete "${SMDIR}\\${APPNAME}.lnk"', 'Delete "${SMDIR}\\Check the installation.lnk"', 'RMDir "${SMDIR}"',
        'Delete "$DESKTOP\\${APPNAME}.lnk"', 'RMDir /r "$INSTDIR\\app"', 'RMDir /r "$INSTDIR\\runtime"',
        'Delete "$INSTDIR\\${APPEXE}"', 'Delete "$INSTDIR\\${APPICO}"', 'Delete "$INSTDIR\\ABOUT.txt"',
        'Delete "$INSTDIR\\THIRD-PARTY-NOTICES.txt"', 'Delete "$INSTDIR\\${UNINSTEXE}"', 'RMDir "$INSTDIR"'])
    regs = [ln for ln in lines if ln.startswith("DeleteRegKey")]
    assert regs and all("${UNINSTKEY}" in r or "${SETTINGSKEY}" in r or "/ifempty" in r for r in regs)
    # Nothing is removed before the folder is proven to be this program's (marker) and not the data folder.
    first_delete = next(i for i, ln in enumerate(lines) if ln.startswith(("Delete ", "RMDir")))
    guard = next(i for i, ln in enumerate(lines) if "app\\installed.json" in ln)
    assert guard < first_delete and any("IsInside" in ln for ln in lines[:first_delete])


def test_upgrade_replaces_program_folders_only_after_the_ownership_check():
    lines = section("${APPNAME} (required)")
    check = lines.index("Call CheckFolder")
    removals = [i for i, ln in enumerate(lines) if ln.startswith("RMDir /r")]
    assert removals and all(i > check for i in removals)
    check_fn = NSI[NSI.index("Function CheckFolder"):NSI.index("FunctionEnd", NSI.index("Function CheckFolder"))]
    assert '"$INSTDIR\\app\\installed.json"' in check_fn and "already contains other files" in check_fn
    assert "is (or contains) your data folder" in check_fn


def test_install_is_per_user_without_admin_rights_by_default():
    assert "RequestExecutionLevel user" in NSI
    assert 'InstallDir "$LOCALAPPDATA\\Programs\\${APPKEY}"' in NSI
    assert '"/ALLUSERS"' in NSI and "$PROGRAMFILES64" in NSI and 'UserInfo::GetAccountType' in NSI


def test_silent_mode_never_waits_for_a_click():
    boxes = [ln for ln in code_lines(NSI) if "MessageBox" in ln]
    assert boxes and all("/SD" in b for b in boxes), [b for b in boxes if "/SD" not in b]


def test_pages_and_finish_texts():
    for page in ("MUI_PAGE_WELCOME", "MUI_PAGE_LICENSE", "MUI_PAGE_DIRECTORY", "MUI_PAGE_COMPONENTS",
                 "MUI_PAGE_INSTFILES", "MUI_PAGE_FINISH", "MUI_UNPAGE_CONFIRM", "MUI_UNPAGE_FINISH"):
        assert page in NSI, page
    assert '!define MUI_FINISHPAGE_RUN_TEXT "Launch ${APPNAME}"' in NSI
    un_finish = NSI[NSI.index("MUI_UNPAGE_INSTFILES"):NSI.index('!insertmacro MUI_LANGUAGE')]
    assert "data folder was preserved" in un_finish and "$DataDir" in un_finish
    about = (INSTALLER / "ABOUT.txt").read_text(encoding="utf-8")
    assert "EVERYTHING RUNS ON THIS COMPUTER" in about and "never reads, moves, changes or deletes" in about


def test_identifiers_agree_across_the_launcher_the_app_and_the_installer():
    from private_ledger import desktop, install
    assert f'#define APP_ID L"{install.APP_ID}"' in LAUNCHER
    assert 'L"Local\\\\PrivateLedgerAI.Running"' in LAUNCHER and desktop.MUTEX == "Local\\PrivateLedgerAI.Running"
    assert '!define RUNNING_MUTEX "Local\\PrivateLedgerAI.Running"' in NSI
    assert 'L" \\x00B7 Private Ledger AI"' in LAUNCHER                    # same window title rule as desktop.py
    # every app shortcut gets the AppUserModelID (taskbar pinning and grouping)
    for lnk in ('${SMDIR}\\${APPNAME}.lnk', '$DESKTOP\\${APPNAME}.lnk'):
        assert f'--set-shortcut-id "{lnk}"' in NSI, lnk
    assert "${APPICO}" in NSI and (ROOT / "private_ledger" / "ui" / "assets" / "icon.ico").stat().st_size > 1000


def test_versions_and_the_lock_file_agree():
    sys.path.insert(0, str(INSTALLER))
    try:
        build = importlib.import_module("build")
    finally:
        sys.path.remove(str(INSTALLER))
    import private_ledger
    assert build.version() == private_ledger.__version__
    lock = (INSTALLER / "requirements-windows.txt").read_text(encoding="utf-8").lower()
    for req in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        name = re.split(r"[<>=!~ ;#]", req.strip())[0].lower()
        if name and not req.strip().startswith(("#", "-")):
            assert f"\n{name}==" in lock, name
    assert "\npywebview==" in lock and "--hash=sha256:" in lock
    assert build.tag_ok("cp312-cp312-win_amd64") and build.tag_ok("cp310-abi3-win_amd64")
    assert build.tag_ok("py3-none-any") and not build.tag_ok("cp312-cp312-manylinux_2_17_x86_64")
    assert not build.tag_ok("cp313-cp313-win_amd64")


# ------------------------------------------------------------------ real compiles (when the tools are installed)
def _pe(path):
    pefile = pytest.importorskip("pefile")
    pe = pefile.PE(str(path))
    strings = {}
    for fi in pe.FileInfo[0]:
        if fi.Key == b"StringFileInfo":
            for st in fi.StringTable:
                strings.update({k.decode(): v.decode() for k, v in st.entries.items()})
    resources = {e.id for e in pe.DIRECTORY_ENTRY_RESOURCE.entries}
    return pe, strings, resources


@pytest.fixture(scope="module")
def launcher(tmp_path_factory):
    if not shutil.which("x86_64-w64-mingw32-gcc"):
        pytest.skip("MinGW-w64 is not installed (apt install mingw-w64)")
    sys.path.insert(0, str(INSTALLER))
    try:
        build = importlib.import_module("build")
    finally:
        sys.path.remove(str(INSTALLER))
    out = tmp_path_factory.mktemp("launcher")
    return build.build_launcher("0.2.0", "Private Ledger AI", out)


def test_launcher_compiles_with_icon_version_and_no_console(launcher):
    pe, strings, resources = _pe(launcher)
    assert pe.FILE_HEADER.Machine == 0x8664 and pe.OPTIONAL_HEADER.Subsystem == 2      # x64, GUI (no console)
    assert strings["ProductName"] == "Private Ledger AI" and strings["FileVersion"] == "0.2.0"
    assert strings["CompanyName"] and strings["OriginalFilename"] == "PrivateLedgerAI.exe"
    assert {3, 14, 24} <= resources                                                     # icon, icon group, manifest


def test_installer_compiles_warning_free_with_version_resource(launcher, tmp_path):
    if not shutil.which("makensis"):
        pytest.skip("NSIS is not installed (apt install nsis)")
    pay = tmp_path / "payload"
    (pay / "app").mkdir(parents=True)
    (pay / "runtime").mkdir()
    shutil.copy2(launcher, pay / "PrivateLedgerAI.exe")
    shutil.copy2(ROOT / "private_ledger" / "ui" / "assets" / "icon.ico", pay / "PrivateLedgerAI.ico")
    shutil.copy2(INSTALLER / "ABOUT.txt", pay / "ABOUT.txt")
    (pay / "THIRD-PARTY-NOTICES.txt").write_text("test", encoding="utf-8")
    (pay / "app" / "installed.json").write_text("{}", encoding="utf-8")
    (pay / "runtime" / "pythonw.exe").write_text("stand-in", encoding="utf-8")
    out = tmp_path / "PrivateLedgerAI-Setup-0.2.0.exe"
    run = subprocess.run(["makensis", "-V2", "-WX", "-DVERSION=0.2.0", f"-DPAYLOAD={pay}", f"-DOUTFILE={out}",
                          str(INSTALLER / "PrivateLedgerAI.nsi")], capture_output=True, text=True, cwd=INSTALLER)
    assert run.returncode == 0, run.stdout + run.stderr
    _, strings, resources = _pe(out)
    assert strings["ProductName"] == "Private Ledger AI" and strings["ProductVersion"] == "0.2.0"
    assert strings["FileDescription"] == "Private Ledger AI Setup" and {14, 24} <= resources


# ------------------------------------------------------------------ the installed app
@pytest.fixture
def installed(monkeypatch, tmp_path):
    from private_ledger import install
    app = tmp_path / "Programs" / "PrivateLedgerAI" / "app"
    app.mkdir(parents=True)
    (app / "installed.json").write_text(json.dumps({"version": "0.2.0", "mode": "per-user"}), encoding="utf-8")
    monkeypatch.setattr(install, "app_root", lambda: app)
    install.installed.cache_clear()
    yield install
    install.installed.cache_clear()


def test_source_checkout_keeps_the_developer_wording():
    from private_ledger import install
    install.installed.cache_clear()
    assert not install.is_installed() and install.start_hint() == "run run.bat"
    assert "setup.bat" in install.repair_hint() and "verify.bat" in install.check_hint()


def test_installed_copy_speaks_of_the_start_menu_and_the_installer(installed):
    from private_ledger import doctor, plain, startup
    assert installed.is_installed() and installed.install_folder().name == "PrivateLedgerAI"
    texts = [installed.start_hint(), installed.check_hint(), installed.repair_hint(),
             startup.data_folder_problem(Path("/dev/null/data")),
             startup.choose_port.__doc__ or "", plain.explain(PermissionError("x")), doctor._fix("setup.bat")]
    joined = " ".join(texts)
    assert "Start menu" in joined and "installer again" in joined and "setx PLA_DATA_DIR" in joined
    for dev in ("run.bat", "setup.bat", "verify.bat"):
        assert dev not in " ".join(texts[:4] + texts[5:]), dev


def test_desktop_logs_instead_of_a_console_and_creates_the_data_folder(monkeypatch, tmp_path):
    from private_ledger import desktop
    data = tmp_path / "fresh-data"
    monkeypatch.setenv("PLA_DATA_DIR", str(data))
    out, err = sys.stdout, sys.stderr
    try:
        path = desktop.redirect_output()
        print("hello from the installed app")
    finally:
        sys.stdout.flush()
        sys.stdout, sys.stderr = out, err
    assert path is not None and path.parent == data / "logs" and path.name.startswith("app-")
    assert "hello from the installed app" in path.read_text(encoding="utf-8")


def test_start_up_problems_reach_the_reporter_not_a_console(monkeypatch, tmp_path):
    from private_ledger.__main__ import main
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PLA_DATA_DIR", str(blocker / "data"))
    seen = []

    class Reporter:
        def info(self, text): seen.append(("info", text))
        def problem(self, text): seen.append(("problem", text))
        def already_running(self, url, message): seen.append(("running", url))

    assert main(reporter=Reporter()) == 4
    assert seen and seen[-1][0] == "problem" and "cannot save files" in seen[-1][1]


def test_second_start_activates_or_opens_the_running_copy(monkeypatch):
    from private_ledger import desktop
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    monkeypatch.setattr(desktop, "activate_window", lambda: True)
    desktop.Dialogs().already_running("http://127.0.0.1:7860", "already open")
    assert opened == []                                   # the window came to the front
    monkeypatch.setattr(desktop, "activate_window", lambda: False)
    desktop.Dialogs().already_running("http://127.0.0.1:7860", "already open")
    assert opened == ["http://127.0.0.1:7860"]            # browser mode: open the running copy
    assert desktop.is_app_title("Private Ledger AI") and desktop.is_app_title("Acme · Private Ledger AI")
    assert not desktop.is_app_title("Acme · Private Ledger AI - Profile 1 - Microsoft Edge")


def test_window_falls_back_to_the_browser(monkeypatch):
    from private_ledger import desktop
    monkeypatch.setattr(desktop, "IS_WINDOWS", True)
    monkeypatch.setenv("PLA_UI", "browser")
    assert not desktop.want_window()
    monkeypatch.delenv("PLA_UI")
    assert desktop.want_window()
    monkeypatch.setattr(desktop, "IS_WINDOWS", False)
    assert not desktop.want_window()
