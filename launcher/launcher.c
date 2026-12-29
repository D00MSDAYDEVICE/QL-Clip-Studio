// Opens QL Clip Studio without a console window. It uses a Python 3.11 or newer that is already on this PC, wherever that was
// installed. If there is none, it offers to use one the person points to, or to fetch the official one from python.org into the app's own data folder: one fixed file, checked against python.org's published SHA-256, no admin
// rights, nothing else on the PC is changed. Everything else is the readable Python code in the app folder.
// Build: x86_64-w64-mingw32-windres launcher.rc -O coff -o r.o && x86_64-w64-mingw32-gcc -Os -s -municode -mwindows launcher.c r.o -o "QL Clip Studio.exe" -lwininet -lbcrypt -lcomctl32 -lcomdlg32
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#include <windows.h>
#include <shellapi.h>
#include <wininet.h>
#include <bcrypt.h>
#include <commctrl.h>
#include <commdlg.h>
#include <wchar.h>
#ifndef PY_URL
#define PY_URL L"https://www.python.org/ftp/python/3.13.13/python-3.13.13-amd64.zip"
#define PY_SHA "5f066036aebfaa3aa9aa4d52f852022f24641e7b5bc52f2bf8bb7acbe7bab958"
#endif
#define APP L"QL Clip Studio"
static HWND win, bar, label;
static int closed;
static int has(const wchar_t *exe, wchar_t *out) { return SearchPathW(NULL, exe, NULL, 1024, out, NULL) > 0; }
static int is_file(const wchar_t *p) { DWORD a = GetFileAttributesW(p); return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY); }
static int say(const wchar_t *t, UINT f) { return MessageBoxW(win, t, APP, f); }
static LRESULT CALLBACK proc(HWND h, UINT m, WPARAM w, LPARAM l) { if (m == WM_CLOSE) { closed = 1; return 0; } return DefWindowProcW(h, m, w, l); }
static void pump(void) { MSG m; while (PeekMessageW(&m, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessageW(&m); } }

static void open_window(HINSTANCE inst) {
    INITCOMMONCONTROLSEX ic = { sizeof ic, ICC_PROGRESS_CLASS }; InitCommonControlsEx(&ic);
    WNDCLASSW c = { 0 }; c.lpfnWndProc = proc; c.hInstance = inst; c.lpszClassName = L"qlcs"; c.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1);
    c.hIcon = LoadIconW(inst, MAKEINTRESOURCEW(1)); c.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW); RegisterClassW(&c);
    int w = 420, h = 140, x = (GetSystemMetrics(SM_CXSCREEN) - w) / 2, y = (GetSystemMetrics(SM_CYSCREEN) - h) / 2;
    win = CreateWindowW(L"qlcs", APP, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU, x, y, w, h, NULL, NULL, inst, NULL);
    label = CreateWindowW(L"STATIC", L"Getting Python from python.org", WS_CHILD | WS_VISIBLE, 20, 18, 370, 20, win, NULL, inst, NULL);
    bar = CreateWindowW(PROGRESS_CLASSW, NULL, WS_CHILD | WS_VISIBLE, 20, 48, 364, 18, win, NULL, inst, NULL);
    HFONT f = (HFONT)GetStockObject(DEFAULT_GUI_FONT); SendMessageW(label, WM_SETFONT, (WPARAM)f, TRUE);
    ShowWindow(win, SW_SHOW); pump();
}

// Downloads to path and returns 1 only if the SHA-256 is the expected one.
static int fetch(const wchar_t *path) {
    int ok = 0; HINTERNET n = InternetOpenW(L"QL Clip Studio", INTERNET_OPEN_TYPE_PRECONFIG, NULL, NULL, 0), u = NULL;
    HANDLE f = INVALID_HANDLE_VALUE; BCRYPT_ALG_HANDLE al = NULL; BCRYPT_HASH_HANDLE hs = NULL;
    static unsigned char b[65536]; unsigned char dg[32]; char hex[65]; DWORD got, len = 0, sz = sizeof len, wr; unsigned long long sum = 0;
    if (n) u = InternetOpenUrlW(n, PY_URL, NULL, 0, INTERNET_FLAG_NO_CACHE_WRITE | INTERNET_FLAG_NO_UI, 0);
    if (u) f = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (f == INVALID_HANDLE_VALUE || BCryptOpenAlgorithmProvider(&al, BCRYPT_SHA256_ALGORITHM, NULL, 0) || BCryptCreateHash(al, &hs, NULL, 0, NULL, 0, 0)) goto end;
    HttpQueryInfoW(u, HTTP_QUERY_CONTENT_LENGTH | HTTP_QUERY_FLAG_NUMBER, &len, &sz, NULL);
    for (;;) {
        if (!InternetReadFile(u, b, sizeof b, &got) || closed) goto end;
        if (!got) break;
        if (!WriteFile(f, b, got, &wr, NULL) || wr != got || BCryptHashData(hs, b, got, 0)) goto end;
        sum += got; if (len) SendMessageW(bar, PBM_SETPOS, (WPARAM)(90 * sum / len), 0); pump();
    }
    if (BCryptFinishHash(hs, dg, 32, 0)) goto end;
    for (int i = 0; i < 32; i++) wsprintfA(hex + 2 * i, "%02x", dg[i]);
    ok = !lstrcmpA(hex, PY_SHA);
end:
    if (hs) BCryptDestroyHash(hs);
    if (al) BCryptCloseAlgorithmProvider(al, 0);
    if (f != INVALID_HANDLE_VALUE) CloseHandle(f);
    if (u) InternetCloseHandle(u);
    if (n) InternetCloseHandle(n);
    return ok;
}

static int run(wchar_t *cmd, const wchar_t *dir, DWORD flags, int wait) {
    STARTUPINFOW si = { sizeof si }; PROCESS_INFORMATION pi; DWORD code = 1;
    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE, flags, NULL, dir, &si, &pi)) return -1;
    if (wait) { while (WaitForSingleObject(pi.hProcess, 50) == WAIT_TIMEOUT) pump(); GetExitCodeProcess(pi.hProcess, &code); } else code = 0;
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess); return (int)code;
}

// Is this really a Python 3.11 or newer, 64-bit?
static int works(const wchar_t *py) {
    static wchar_t cmd[2400]; swprintf(cmd, 2400, L"\"%ls\" -c \"import sys; sys.exit(0 if sys.version_info >= (3, 11) and sys.maxsize > 2**32 else 3)\"", py);
    return is_file(py) && run(cmd, NULL, CREATE_NO_WINDOW, 1) == 0;
}

// Every Python installer writes down where it put itself, also when it was not added to PATH. The newest usable one wins.
static int registered(wchar_t *out) {
    static const struct { HKEY root; REGSAM view; } R[] = { { HKEY_CURRENT_USER, 0 }, { HKEY_LOCAL_MACHINE, KEY_WOW64_64KEY } };
    int best = 10;
    for (int i = 0; i < 2; i++) {
        HKEY all, one, k; wchar_t maker[256], tag[256], sub[600], v[1100], ver[32]; DWORD n, sz;
        if (RegOpenKeyExW(R[i].root, L"Software\\Python", 0, KEY_READ | R[i].view, &all)) continue;
        for (DWORD a = 0; n = 256, !RegEnumKeyExW(all, a, maker, &n, NULL, NULL, NULL, NULL); a++) {
            if (RegOpenKeyExW(all, maker, 0, KEY_READ | R[i].view, &one)) continue;
            for (DWORD b = 0; n = 256, !RegEnumKeyExW(one, b, tag, &n, NULL, NULL, NULL, NULL); b++) {
                sz = sizeof ver; ver[0] = 0;
                if (RegGetValueW(one, tag, L"SysVersion", RRF_RT_REG_SZ, NULL, ver, &sz)) lstrcpynW(ver, tag, 32);
                int major = 0, minor = 0; if (swscanf(ver, L"%d.%d", &major, &minor) != 2 || major != 3 || minor <= best) continue;
                swprintf(sub, 600, L"%ls\\InstallPath", tag);
                if (RegOpenKeyExW(one, sub, 0, KEY_READ | R[i].view, &k)) continue;
                sz = sizeof v; v[0] = 0;
                if (RegGetValueW(k, NULL, L"WindowedExecutablePath", RRF_RT_REG_SZ, NULL, v, &sz) || !is_file(v)) {
                    sz = sizeof v - 40; v[0] = 0; RegGetValueW(k, NULL, NULL, RRF_RT_REG_SZ, NULL, v, &sz);
                    n = lstrlenW(v); if (n && v[n - 1] != L'\\') lstrcatW(v, L"\\"); lstrcatW(v, L"pythonw.exe"); }
                RegCloseKey(k); if (works(v)) { best = minor; lstrcpynW(out, v, 1024); }
            }
            RegCloseKey(one);
        }
        RegCloseKey(all);
    }
    return best > 10;
}

// The Python the person pointed to is remembered in the app's data folder.
static int remembered(const wchar_t *home, wchar_t *py, int save) {
    static wchar_t f[1100]; DWORD n = 0; swprintf(f, 1100, L"%ls\\python.txt", home); CreateDirectoryW(home, NULL);
    HANDLE h = CreateFileW(f, save ? GENERIC_WRITE : GENERIC_READ, FILE_SHARE_READ, NULL, save ? CREATE_ALWAYS : OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return 0;
    if (save) WriteFile(h, py, lstrlenW(py) * 2, &n, NULL); else { ReadFile(h, py, 1023 * 2, &n, NULL); py[n / 2] = 0; }
    CloseHandle(h); return save || is_file(py);
}

static int choose(const wchar_t *home, wchar_t *py) {
    for (;;) {
        wchar_t f[1024] = L""; OPENFILENAMEW o = { sizeof o }; o.lpstrFilter = L"Python\0python.exe;pythonw.exe\0"; o.lpstrFile = f; o.nMaxFile = 1000;
        o.lpstrTitle = L"Choose python.exe"; o.Flags = OFN_FILEMUSTEXIST | OFN_NOCHANGEDIR | OFN_HIDEREADONLY;
        if (!GetOpenFileNameW(&o)) return 0;
        wchar_t w[1024]; lstrcpyW(w, f); wchar_t *s = wcsrchr(w, L'\\'); if (s) lstrcpyW(s + 1, L"pythonw.exe");
        if (works(is_file(w) ? w : f)) { lstrcpyW(py, is_file(w) ? w : f); remembered(home, py, 1); return 1; }
        if (say(L"That is not a 64-bit Python 3.11 or newer. Choose another one?", MB_OKCANCEL | MB_ICONINFORMATION) != IDOK) return 0;
    }
}

// 1 = get Python, 2 = use the one the person has, 0 = neither
static int ask(void) {
    typedef HRESULT (WINAPI *TD)(const TASKDIALOGCONFIG *, int *, int *, BOOL *); int b = 0; HMODULE m = LoadLibraryW(L"comctl32.dll"); TD td = m ? (TD)(void *)GetProcAddress(m, "TaskDialogIndirect") : NULL;
    TASKDIALOG_BUTTON bs[] = { { 101, L"Get Python for this app\nFrom python.org, about 30 MB. It goes into the app's own folder and changes nothing else on this PC." },
                               { 102, L"Use the Python I already have\nShow the app where python.exe is. It has to be version 3.11 or newer." } };
    TASKDIALOGCONFIG c = { sizeof c }; c.dwFlags = TDF_USE_COMMAND_LINKS | TDF_ALLOW_DIALOG_CANCELLATION; c.dwCommonButtons = TDCBF_CANCEL_BUTTON; c.pszWindowTitle = APP;
    c.pszMainInstruction = L"QL Clip Studio needs Python"; c.pszContent = L"Python is free. No usable version was found on this PC."; c.pButtons = bs; c.cButtons = 2; c.nDefaultButton = 101;
    if (td && SUCCEEDED(td(&c, &b, NULL, NULL))) return b == 101 ? 1 : b == 102 ? 2 : 0;
    b = say(L"QL Clip Studio needs Python, which is free.\n\nYes: get it from python.org (about 30 MB). It goes into the app's own folder and changes nothing else on this PC.\n\nNo: use a Python you already have (3.11 or newer). You show the app where python.exe is.", MB_YESNOCANCEL | MB_ICONINFORMATION);
    return b == IDYES ? 1 : b == IDNO ? 2 : 0;
}

// Python in the app's own data folder. Unpacked beside it first and renamed when complete, so a half-finished one is never used.
static int get_python(HINSTANCE inst, const wchar_t *home, wchar_t *py) {
    static wchar_t zip[1100], tmp[1100], cmd[4096], sys[300], dst[1100];
    int a = ask(); if (!a) return 0; if (a == 2) return choose(home, py);
    CreateDirectoryW(home, NULL); swprintf(zip, 1100, L"%ls\\python.zip", home); swprintf(tmp, 1100, L"%ls\\python_new", home); swprintf(dst, 1100, L"%ls\\python", home);
    open_window(inst);
    if (!fetch(zip)) {
        DeleteFileW(zip); if (!closed && say(L"Python could not be downloaded, or the file was not the expected one, so it was not used.\n\nOpen python.org to install it yourself? Any version from 3.11 works.", MB_OKCANCEL | MB_ICONWARNING) == IDOK)
            ShellExecuteW(NULL, L"open", L"https://www.python.org/downloads/", NULL, NULL, SW_SHOWNORMAL);
        return 0; }
    SetWindowTextW(label, L"Unpacking"); pump();
    GetSystemDirectoryW(sys, 300); CreateDirectoryW(tmp, NULL);
    swprintf(cmd, 4096, L"\"%ls\\tar.exe\" -xf \"%ls\" -C \"%ls\"", sys, zip, tmp);          // part of Windows 10 and 11
    int code = run(cmd, home, CREATE_NO_WINDOW, 1); DeleteFileW(zip); swprintf(cmd, 4096, L"%ls\\pythonw.exe", tmp);
    if (code || !is_file(cmd) || !MoveFileW(tmp, dst)) { say(L"Python could not be unpacked. Restart the PC and try again, or install Python from python.org.", MB_ICONWARNING); return 0; }
    DestroyWindow(win); win = NULL; return is_file(py);
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE b, PWSTR c, int d) {
    static wchar_t dir[2048], script[2200], py[1100], own[1100], home[1000], cmd[4096];
    GetModuleFileNameW(NULL, dir, 2047); wchar_t *s = wcsrchr(dir, L'\\'); if (s) *s = 0;
    swprintf(script, 2200, L"%ls\\app\\studio.py", dir);
    if (!is_file(script)) { say(L"The app folder is missing. Unzip the whole QL Clip Studio folder first, then open it from there.", MB_ICONINFORMATION); return 1; }
    if (!GetEnvironmentVariableW(L"LOCALAPPDATA", home, 900)) lstrcpyW(home, dir);
    lstrcatW(home, L"\\QL Clip Studio"); swprintf(own, 1100, L"%ls\\python\\pythonw.exe", home);
    if (remembered(home, py, 0) && works(py)) {}
    else if (is_file(own)) lstrcpyW(py, own);
    else if (!(has(L"pyw.exe", py) && works(py)) && !(has(L"pythonw.exe", py) && works(py)) && !registered(py)) { lstrcpyW(py, own); if (!get_python(inst, home, py)) return 1; }
    swprintf(cmd, 4096, L"\"%ls\" \"%ls\"", py, script);
    if (run(cmd, dir, 0, 0)) { say(L"Python could not be started.", MB_ICONERROR); return 1; }
    return 0;
}
