/*
 * PrivateLedgerAI.exe - the installed program's entry point (Windows).
 *
 *   PrivateLedgerAI.exe                       start the app, or bring its open window to the front
 *   PrivateLedgerAI.exe --check               installation check in a console window (read-only)
 *   PrivateLedgerAI.exe --set-shortcut-id L   give shortcut L the app's AppUserModelID (used by the installer)
 *
 * It starts the bundled Python (runtime\pythonw.exe -m private_ledger.desktop) with a clean
 * environment, so a Python installed elsewhere on the computer can never interfere. It never
 * reads or writes the data folder. Built with MinGW-w64: see installer/build.py.
 */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#define INITGUID
#include <windows.h>
#include <shellapi.h>
#include <shlobj.h>
#include <shobjidl.h>
#include <propkey.h>
#include <propsys.h>
#include <wchar.h>

#define APP_ID L"PrivateLedgerAI.Desktop"
#define TITLE L"Private Ledger AI"
#define MUTEX_NAME L"Local\\PrivateLedgerAI.Running"
#define TITLE_SUFFIX L" \x00B7 Private Ledger AI"   /* "<client> · Private Ledger AI" */

typedef HRESULT (WINAPI *SetAppIdFn)(PCWSTR);

static void set_app_id(void) {
    HMODULE shell32 = LoadLibraryW(L"shell32.dll");
    if (!shell32) return;
    SetAppIdFn fn = (SetAppIdFn)(void *)GetProcAddress(shell32, "SetCurrentProcessExplicitAppUserModelID");
    if (fn) fn(APP_ID);
}

static int is_app_title(const wchar_t *t) {
    size_t n = wcslen(t), s = wcslen(TITLE_SUFFIX);
    if (wcscmp(t, TITLE) == 0) return 1;
    return n > s && wcscmp(t + n - s, TITLE_SUFFIX) == 0;
}

static BOOL CALLBACK find_window(HWND hwnd, LPARAM out) {
    wchar_t title[512];
    if (!IsWindowVisible(hwnd)) return TRUE;
    if (GetWindowTextW(hwnd, title, 512) > 0 && is_app_title(title)) {
        *(HWND *)out = hwnd;
        return FALSE;
    }
    return TRUE;
}

/* 1 if a running copy's window was brought to the front. */
static int activate_running_copy(void) {
    HANDLE m = OpenMutexW(SYNCHRONIZE, FALSE, MUTEX_NAME);
    HWND hwnd = NULL;
    if (!m) return 0;
    CloseHandle(m);
    EnumWindows(find_window, (LPARAM)&hwnd);
    if (!hwnd) return 0;            /* running in the browser: the app itself opens a tab */
    if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
    SetForegroundWindow(hwnd);
    return 1;
}

static void here(wchar_t *dir, DWORD size) {
    GetModuleFileNameW(NULL, dir, size);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;
}

static int fail(const wchar_t *text) {
    MessageBoxW(NULL, text, TITLE, MB_OK | MB_ICONERROR);
    return 1;
}

static int start_python(const wchar_t *exe, const wchar_t *args, int console) {
    wchar_t dir[MAX_PATH], python[MAX_PATH], cmd[2 * MAX_PATH + 128];
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    here(dir, MAX_PATH);
    if (swprintf(python, MAX_PATH, L"%ls\\runtime\\%ls", dir, exe) < 0) return 1;
    if (GetFileAttributesW(python) == INVALID_FILE_ATTRIBUTES)
        return fail(L"Private Ledger AI is not installed completely (its runtime folder is missing).\n\n"
                    L"Next step: run the Private Ledger AI installer again. It repairs the program and never "
                    L"touches your client data.");
    swprintf(cmd, sizeof cmd / sizeof cmd[0], L"\"%ls\" %ls", python, args);
    /* A clean Python: nothing from another Python installation or the user's site-packages. */
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    SetEnvironmentVariableW(L"PYTHONSTARTUP", NULL);
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");
    SetEnvironmentVariableW(L"PYTHONUTF8", L"1");
    ZeroMemory(&si, sizeof si);
    si.cb = sizeof si;
    AllowSetForegroundWindow(ASFW_ANY);
    if (!CreateProcessW(python, cmd, NULL, NULL, FALSE, console ? CREATE_NEW_CONSOLE : 0, NULL, dir, &si, &pi))
        return fail(L"Private Ledger AI could not start its runtime.\n\nNext step: run the Private Ledger AI "
                    L"installer again (it never touches your client data). If this keeps happening, your "
                    L"antivirus may be blocking the program folder.");
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}

/* Give a shortcut (.lnk) the app's AppUserModelID, so the window groups and pins with it. */
static int set_shortcut_id(const wchar_t *lnk) {
    IShellLinkW *link = NULL;
    IPersistFile *file = NULL;
    IPropertyStore *store = NULL;
    PROPVARIANT pv;
    HRESULT hr = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    int ok = 0;
    if (FAILED(hr)) return 2;
    if (SUCCEEDED(CoCreateInstance(&CLSID_ShellLink, NULL, CLSCTX_INPROC_SERVER, &IID_IShellLinkW, (void **)&link))
        && SUCCEEDED(IShellLinkW_QueryInterface(link, &IID_IPersistFile, (void **)&file))
        && SUCCEEDED(IPersistFile_Load(file, lnk, STGM_READWRITE))
        && SUCCEEDED(IShellLinkW_QueryInterface(link, &IID_IPropertyStore, (void **)&store))) {
        PropVariantInit(&pv);
        pv.vt = VT_LPWSTR;
        pv.pwszVal = (LPWSTR)CoTaskMemAlloc((wcslen(APP_ID) + 1) * sizeof(wchar_t));
        if (pv.pwszVal) {
            wcscpy(pv.pwszVal, APP_ID);
            if (SUCCEEDED(IPropertyStore_SetValue(store, &PKEY_AppUserModel_ID, &pv))
                && SUCCEEDED(IPropertyStore_Commit(store))
                && SUCCEEDED(IPersistFile_Save(file, lnk, TRUE)))
                ok = 1;
            PropVariantClear(&pv);
        }
    }
    if (store) IPropertyStore_Release(store);
    if (file) IPersistFile_Release(file);
    if (link) IShellLinkW_Release(link);
    CoUninitialize();
    return ok ? 0 : 3;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show) {
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    (void)inst; (void)prev; (void)cmdline; (void)show;
    set_app_id();
    if (argv && argc >= 3 && wcscmp(argv[1], L"--set-shortcut-id") == 0) {
        int rc = set_shortcut_id(argv[2]);
        LocalFree(argv);
        return rc;
    }
    if (argv && argc >= 2 && wcscmp(argv[1], L"--check") == 0) {
        LocalFree(argv);
        return start_python(L"python.exe", L"-m private_ledger.doctor --pause", 1);
    }
    if (argv) LocalFree(argv);
    if (activate_running_copy())
        return 0;
    return start_python(L"pythonw.exe", L"-m private_ledger.desktop", 0);
}
