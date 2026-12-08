// No Python embedding, no Qt linkage, no shell command parsing.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>
#include <filesystem>
#include <iostream>
#include <string>
#include <vector>
#include "quote.hpp"

namespace fs = std::filesystem;

static int launch(bool gui) {
    std::vector<wchar_t> module(32768);
    DWORD n = GetModuleFileNameW(nullptr, module.data(), static_cast<DWORD>(module.size()));
    if (!n || n == module.size()) return 125;
    const fs::path root = fs::path(std::wstring(module.data(), n)).parent_path();
    const fs::path python = root / L"python" / (gui ? L"pythonw.exe" : L"python.exe");
    const fs::path entry = root / L"app" / L"portable_entry.py";
    int argc = 0;
    wchar_t** argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return 125;
    std::wstring command = quote_arg(python.wstring()) + L" -I -B " +
                           quote_arg(entry.wstring()) + (gui ? L" gui" : L" cli");
    for (int i = 1; i < argc; ++i) command += L" " + quote_arg(argv[i]);
    LocalFree(argv);
    wchar_t windows[MAX_PATH], system[MAX_PATH];
    UINT w = GetWindowsDirectoryW(windows, MAX_PATH);
    UINT s = GetSystemDirectoryW(system, MAX_PATH);
    if (!w || w >= MAX_PATH || !s || s >= MAX_PATH) return 125;
    std::wstring path = (root / L"python").wstring() + L";" + system + L";" + windows;
    if (!SetEnvironmentVariableW(L"PATH", path.c_str())) return 125;
    for (const wchar_t* name : {L"PYTHONHOME", L"PYTHONPATH", L"QT_PLUGIN_PATH",
                                L"QML2_IMPORT_PATH", L"OPTIMIZEVDB_RENDERER_PREFIX"}) {
        SetEnvironmentVariableW(name, nullptr);
    }
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION child{};
    // Keep the caller's working directory: relative CLI paths must still work.
    if (!CreateProcessW(python.c_str(), command.data(), nullptr, nullptr,
                        TRUE, 0, nullptr, nullptr, &startup, &child)) {
        DWORD error = GetLastError();
        std::wstring message = L"Cannot start private Python runtime (Windows error " +
                               std::to_wstring(error) + L")";
        if (gui) MessageBoxW(nullptr, message.c_str(), L"OptimizeVDB", MB_ICONERROR);
        else std::wcerr << message << std::endl;
        return 125;
    }
    CloseHandle(child.hThread);
    DWORD status = 125;
    if (WaitForSingleObject(child.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(child.hProcess, &status);
    CloseHandle(child.hProcess);
    return static_cast<int>(status);
}

#ifdef OVDB_GUI
int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) { return launch(true); }
#else
int wmain() { return launch(false); }
#endif
