"""Build the Windows installer: ``python installer/build.py``  ->  dist/PrivateLedgerAI-Setup-<version>.exe

One command, from the repository folder. It:

1. downloads the official CPython for Windows x64 (NuGet package published by the CPython team) and
   checks its SHA-256;
2. installs every dependency as a Windows wheel, pinned and hash-checked
   (installer/requirements-windows.txt), into that private runtime;
3. copies the app (the private_ledger package, README, WHAT_IT_DOES) and the icon;
4. compiles the launcher PrivateLedgerAI.exe (icon, version resource, AppUserModelID);
5. writes THIRD-PARTY-NOTICES.txt from the bundled packages' own metadata;
6. compiles installer/PrivateLedgerAI.nsi with NSIS into one setup .exe, and prints its SHA-256.

Tools it needs (once):
  Linux / WSL (Ubuntu):  sudo apt install nsis mingw-w64   and   python3 -m pip install uv
  Windows:               winget install NSIS.NSIS  ;  MSYS2 with  pacman -S mingw-w64-x86_64-gcc  ;  pip install uv
Downloads are cached in installer/.cache (not committed). Nothing here touches any data folder.

Options:
  --update-lock     re-resolve installer/requirements-windows.txt (after changing requirements.txt)
  --payload-only    stage the files in build/installer-payload but do not run NSIS
  --publisher NAME  company shown in file properties and Installed apps (default: Private Ledger AI)
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "installer"
CACHE = HERE / ".cache"
BUILD = ROOT / "build" / "installer-payload"
DIST = ROOT / "dist"

PYTHON_VERSION = "3.12.10"
PYTHON_SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"
PYTHON_URL = f"https://api.nuget.org/v3-flatcontainer/python/{PYTHON_VERSION}/python.{PYTHON_VERSION}.nupkg"
PLATFORM = "x86_64-pc-windows-msvc"
LOCK = HERE / "requirements-windows.txt"
LOCK_INPUTS = [ROOT / "requirements.txt", HERE / "requirements-desktop.in"]

# Parts of the runtime the app never uses (smaller download, nothing to patch).
RUNTIME_DROP = ["Lib/test", "Lib/idlelib", "Lib/tkinter", "Lib/turtledemo", "Lib/ensurepip", "Lib/lib2to3",
                "Lib/site-packages/pip", "tcl", "DLLs/_tkinter.pyd", "DLLs/tcl86t.dll", "DLLs/tk86t.dll",
                "Tools", "Scripts", "include", "libs"]
APP_FILES = ["README.md", "WHAT_IT_DOES.md"]


def say(text: str) -> None:
    print(f"[build] {text}", flush=True)


def version() -> str:
    text = (ROOT / "private_ledger" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__ = "(\d+\.\d+\.\d+)"', text)
    if not m:
        sys.exit("private_ledger/__init__.py has no __version__ = \"x.y.z\"")
    return m.group(1)


def tool(*names: str) -> str:
    for n in names:
        found = shutil.which(n)
        if found:
            return found
    sys.exit(f"Missing build tool: {' or '.join(names)}. See the top of installer/build.py for how to install it.")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch_python() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"python.{PYTHON_VERSION}.nupkg"
    if not path.exists() or sha256(path) != PYTHON_SHA256:
        say(f"Downloading Python {PYTHON_VERSION} for Windows x64 (NuGet, official CPython build)")
        tmp = path.with_suffix(".part")
        with urllib.request.urlopen(PYTHON_URL, timeout=300) as r, open(tmp, "wb") as f:   # noqa: S310 (pinned https)
            shutil.copyfileobj(r, f)
        if sha256(tmp) != PYTHON_SHA256:
            tmp.unlink()
            sys.exit("The downloaded Python package does not match the expected SHA-256; refusing to build.")
        tmp.replace(path)
    return path


def update_lock(uv: str) -> None:
    say("Resolving the Windows dependency lock (requirements-windows.txt)")
    subprocess.run([uv, "pip", "compile", "--quiet", "--python-platform", PLATFORM, "--python-version", "3.12",
                    "--generate-hashes", "--no-header", *map(str, LOCK_INPUTS), "-o", str(LOCK)], check=True, cwd=ROOT)
    body = LOCK.read_text(encoding="utf-8")
    LOCK.write_text("# Windows dependencies of the installed app, pinned with hashes. Regenerate with:\n"
                    "#   python installer/build.py --update-lock\n" + body, encoding="utf-8")


def stage_runtime(nupkg: Path, uv: str) -> None:
    runtime = BUILD / "runtime"
    say("Unpacking the Python runtime")
    with zipfile.ZipFile(nupkg) as z:
        for info in z.infolist():
            if info.filename.startswith("tools/") and not info.is_dir():
                target = runtime / info.filename[len("tools/"):]
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    for rel in RUNTIME_DROP:
        p = runtime / rel
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    for p in list((runtime / "Lib" / "site-packages").glob("pip-*.dist-info")):
        shutil.rmtree(p)
    site = runtime / "Lib" / "site-packages"
    say("Installing the pinned Windows wheels (hash-checked)")
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(site), "--python-platform", PLATFORM,
                    "--python-version", "3.12", "--no-deps", "--require-hashes", "-r", str(LOCK)],
                   check=True, cwd=ROOT)
    check_wheel_tags(site)
    shutil.rmtree(site / "bin", ignore_errors=True)                 # console scripts: not used
    for cache in site.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    # The app lives next to the runtime (..\..\..\app from site-packages): no PYTHONPATH needed.
    (site / "private_ledger_app.pth").write_text("../../../app\n", encoding="utf-8")


def tag_ok(tag: str) -> bool:
    """A wheel tag (interpreter-abi-platform) that runs on CPython 3.12 for Windows x64."""
    interps, abi, plat = tag.split("-")
    if plat == "any":
        return abi == "none"
    if plat != "win_amd64":
        return False
    for interp in interps.split("."):
        if interp == "cp312" or (abi == "none" and interp in ("py3", "py2")):
            return True
        if abi == "abi3" and interp.startswith("cp3") and int(interp[3:]) <= 12:   # stable ABI, built for <= 3.12
            return True
    return False


def check_wheel_tags(site: Path) -> None:
    """Every installed package must be built for Windows x64 / CPython 3.12, or be pure Python. (A package
    published only as source, such as proxy-tools, is built here; that is safe only when it is pure Python.)"""
    bad = []
    for wheel in site.glob("*.dist-info/WHEEL"):
        tags = [line.split(":", 1)[1].strip() for line in wheel.read_text(encoding="utf-8").splitlines()
                if line.startswith("Tag:")]
        ok = bool(tags) and all(tag_ok(t) for t in tags)
        if not ok:
            bad.append(f"{wheel.parent.name}: {tags}")
    if bad:
        sys.exit("Packages not built for Windows x64 / CPython 3.12 (refusing to ship them):\n  " + "\n  ".join(bad))


def stage_app(ver: str) -> None:
    app = BUILD / "app"
    say("Copying the app")
    shutil.copytree(ROOT / "private_ledger", app / "private_ledger",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    for name in APP_FILES:
        shutil.copy2(ROOT / name, app / name)
    # Marker (the installer rewrites it with the install mode). Its presence = "installed" wording.
    (app / "installed.json").write_text(f'{{"version": "{ver}", "mode": "per-user", "installer": "nsis"}}\n',
                                        encoding="utf-8")
    shutil.copy2(ROOT / "private_ledger" / "ui" / "assets" / "icon.ico", BUILD / "PrivateLedgerAI.ico")
    shutil.copy2(HERE / "ABOUT.txt", BUILD / "ABOUT.txt")


def build_launcher(ver: str, publisher: str, out_dir: Path) -> Path:
    gcc = tool("x86_64-w64-mingw32-gcc", "gcc")
    windres = tool("x86_64-w64-mingw32-windres", "windres")
    work = ROOT / "build" / "launcher"
    work.mkdir(parents=True, exist_ok=True)
    for name in ("launcher.c", "launcher.rc", "launcher.manifest"):
        shutil.copy2(HERE / "launcher" / name, work / name)
    shutil.copy2(ROOT / "private_ledger" / "ui" / "assets" / "icon.ico", work / "icon.ico")
    major, minor, patch = ver.split(".")
    say("Compiling the launcher PrivateLedgerAI.exe")
    subprocess.run([windres, f"-DVERSION_MAJOR={major}", f"-DVERSION_MINOR={minor}", f"-DVERSION_PATCH={patch}",
                    f'-DVERSION_STRING=\\"{ver}\\"', f'-DCOMPANY=\\"{publisher}\\"', f'-DCOPYRIGHT=\\"{publisher}\\"',
                    "launcher.rc", "-O", "coff", "-o", "launcher.res"], check=True, cwd=work)
    out = out_dir / "PrivateLedgerAI.exe"
    subprocess.run([gcc, "-municode", "-mwindows", "-O2", "-s", "-Wall", "-Wextra", "-Werror", "-o", str(out),
                    "launcher.c", "launcher.res", "-lole32", "-luuid", "-lshell32", "-static"], check=True, cwd=work)
    return out


def notices() -> None:
    say("Writing THIRD-PARTY-NOTICES.txt")
    site = BUILD / "runtime" / "Lib" / "site-packages"
    rows = []
    for meta in sorted(site.glob("*.dist-info/METADATA")):
        fields: dict[str, str] = {}
        classifiers = []
        for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                break                                   # headers end at the first blank line
            key, _, value = line.partition(":")
            if key == "Classifier" and value.strip().startswith("License ::"):
                classifiers.append(value.strip().split("::")[-1].strip())
            elif key in ("Name", "Version", "License-Expression", "License", "Home-page") and key not in fields:
                fields[key] = value.strip()
        lic = fields.get("License-Expression") or (fields.get("License") or "").split("\n")[0][:80] or \
            ", ".join(classifiers) or "see the package"
        rows.append(f"{fields.get('Name', meta.parent.name)} {fields.get('Version', '')} - {lic}")
    text = ("Private Ledger AI includes the following third-party software. Each component's full license text is in "
            "its folder under runtime\\Lib\\site-packages (the *.dist-info folders).\n\n"
            f"Python {PYTHON_VERSION} - Python Software Foundation License (runtime\\LICENSE.txt)\n"
            + "\n".join(rows) + "\n")
    (BUILD / "THIRD-PARTY-NOTICES.txt").write_text(text, encoding="utf-8")


def check_imports() -> None:
    """Every module the app imports is in the standard library or the bundled runtime: a missing
    dependency fails the build, never a bookkeeper's first start."""
    import ast
    std = set(sys.stdlib_module_names) | {"winreg", "msvcrt", "_winapi", "winsound", "nt", "_overlapped"}
    site = BUILD / "runtime" / "Lib" / "site-packages"
    lib = BUILD / "runtime" / "Lib"
    missing = set()
    for py in (BUILD / "app" / "private_ledger").rglob("*.py"):
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else []
            for name in names:
                top = name.split(".")[0]
                if top in std or top == "private_ledger":
                    continue
                if any((base / top).exists() or (base / f"{top}.py").exists() or list(base.glob(f"{top}.*.pyd"))
                       for base in (site, lib)):
                    continue
                missing.add(f"{top} (imported by {py.relative_to(BUILD / 'app')})")
    if missing:
        sys.exit("The app imports modules that are not in the bundled runtime:\n  " + "\n  ".join(sorted(missing)))
    say("Every module the app imports is bundled")


def precompile() -> None:
    """Byte-compile the runtime and the app with CPython 3.12 (bytecode is the same on every platform within
    3.12): the first start is fast, and a read-only Program Files install never needs to write .pyc files."""
    py312 = shutil.which("python3.12")
    if py312 is None:
        try:
            py312 = subprocess.run([tool("uv"), "python", "find", "3.12"], check=True, capture_output=True,
                                   text=True).stdout.strip()
        except subprocess.CalledProcessError:
            py312 = ""
    if not py312:
        sys.exit("CPython 3.12 is needed to precompile the bundle: run  uv python install 3.12")
    say("Precompiling (CPython 3.12 bytecode)")
    for folder in (BUILD / "runtime" / "Lib", BUILD / "app"):
        subprocess.run([py312, "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash",
                        "-s", str(BUILD), "-p", "PrivateLedgerAI", str(folder)], check=False)


def build_installer(ver: str, publisher: str) -> Path:
    makensis = tool("makensis")
    DIST.mkdir(parents=True, exist_ok=True)
    out = DIST / f"PrivateLedgerAI-Setup-{ver}.exe"
    say(f"Compiling the installer with NSIS -> {out.relative_to(ROOT)} (a few minutes: maximum compression)")
    subprocess.run([makensis, "-V2", "-WX", f"-DVERSION={ver}", f"-DPAYLOAD={BUILD}", f"-DOUTFILE={out}",
                    f"-DPUBLISHER={publisher}", str(HERE / "PrivateLedgerAI.nsi")], check=True, cwd=HERE)
    digest = sha256(out)
    (out.with_suffix(".exe.sha256")).write_text(f"{digest}  {out.name}\n", encoding="utf-8")
    say(f"Done: {out.name}  {out.stat().st_size / 1_048_576:,.1f} MB  SHA-256 {digest}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the Private Ledger AI Windows installer.")
    ap.add_argument("--update-lock", action="store_true")
    ap.add_argument("--payload-only", action="store_true")
    ap.add_argument("--publisher", default=os.environ.get("PLA_PUBLISHER", "Private Ledger AI"))
    args = ap.parse_args(argv)
    ver = version()
    uv = tool("uv")
    if args.update_lock or not LOCK.exists():
        update_lock(uv)
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True)
    stage_runtime(fetch_python(), uv)
    stage_app(ver)
    build_launcher(ver, args.publisher, BUILD)
    notices()
    check_imports()
    precompile()
    if args.payload_only:
        say(f"Payload staged in {BUILD}")
        return 0
    build_installer(ver, args.publisher)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
