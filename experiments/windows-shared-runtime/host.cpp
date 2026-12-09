#define UNICODE
#define _UNICODE
#include <windows.h>
#include <wrl.h>

#include <WebView2.h>
#include <WebView2EnvironmentOptions.h>
#include <filesystem>
#include <fstream>
#include <map>
#include <shlwapi.h>
#include <sstream>
#include <string>
using Microsoft::WRL::Callback;
using Microsoft::WRL::ComPtr;
namespace fs = std::filesystem;
const std::wstring url = L"https://app.image-finder.test/index.html";
fs::path run, page, bootstrap;
HWND windowHandle;
ComPtr<ICoreWebView2Controller> controller;
ComPtr<ICoreWebView2> view;
std::string utf8(const std::wstring &s) {
  int n = WideCharToMultiByte(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0,
                              nullptr, nullptr);
  std::string out(n, 0);
  WideCharToMultiByte(CP_UTF8, 0, s.data(), (int)s.size(), out.data(), n,
                      nullptr, nullptr);
  return out;
}
std::wstring wide(const std::string &s) {
  int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
  std::wstring out(n, 0);
  MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), out.data(), n);
  return out;
}
HRESULT fail(const char *stage, HRESULT hr) {
  std::ofstream out(run / "error.txt");
  out << stage << " " << std::hex << hr;
  PostQuitMessage(2);
  return S_OK;
}
#include "pipe.inc"
HRESULT init(ICoreWebView2Controller *c) {
  controller = c;
  auto hr = controller->get_CoreWebView2(&view);
  if (FAILED(hr))
    return fail("get webview", hr);
  RECT bounds;
  GetClientRect(windowHandle, &bounds);
  controller->put_Bounds(bounds);
  ComPtr<ICoreWebView2_3> newer;
  if (FAILED(view.As(&newer)))
    return fail("virtual host API", E_NOINTERFACE);
  hr = newer->SetVirtualHostNameToFolderMapping(
      L"app.image-finder.test", page.c_str(),
      COREWEBVIEW2_HOST_RESOURCE_ACCESS_KIND_DENY);
  if (FAILED(hr))
    return fail("map", hr);
  EventRegistrationToken nav{}, msg{};
  view->add_NavigationStarting(
      Callback<ICoreWebView2NavigationStartingEventHandler>(
          [](ICoreWebView2 *, ICoreWebView2NavigationStartingEventArgs *ev) {
            LPWSTR raw = nullptr;
            ev->get_Uri(&raw);
            bool ok = raw && url == raw;
            CoTaskMemFree(raw);
            if (!ok)
              ev->put_Cancel(TRUE);
            return S_OK;
          })
          .Get(),
      &nav);
  view->add_WebMessageReceived(
      Callback<ICoreWebView2WebMessageReceivedEventHandler>(
          [](ICoreWebView2 *sender,
             ICoreWebView2WebMessageReceivedEventArgs *event) -> HRESULT {
            LPWSTR raw = nullptr;
            event->get_Source(&raw);
            bool trusted = raw && url == raw;
            CoTaskMemFree(raw);
            if (!trusted)
              return S_OK;
            LPWSTR arg = nullptr;
            HRESULT h = event->TryGetWebMessageAsString(&arg);
            if (FAILED(h) || !arg)
              return S_OK;
            std::wstring s(arg);
            CoTaskMemFree(arg);
            if (s.size() <= 100512 && s.rfind(L"rpcjson:", 0) == 0)
              return forwardCall(s.substr(8));
            return S_OK;
          })
          .Get(),
      &msg);
  if (backend.proc) {
    auto r = setupImages();
    if (FAILED(r))
      return fail("image scheme", r);
  }
  EventRegistrationToken popup{};
  view->add_NewWindowRequested(
      Callback<ICoreWebView2NewWindowRequestedEventHandler>(
          [](ICoreWebView2 *, ICoreWebView2NewWindowRequestedEventArgs *args) {
            return args->put_Handled(TRUE);
          })
          .Get(),
      &popup);
  std::ifstream f(bootstrap, std::ios::binary);
  if (!f)
    return fail("bridge script missing",
                HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND));
  std::stringstream ss;
  ss << f.rdbuf();
  const auto js = wide(ss.str());
  return view->AddScriptToExecuteOnDocumentCreated(
      js.c_str(),
      Callback<
          ICoreWebView2AddScriptToExecuteOnDocumentCreatedCompletedHandler>(
          [](HRESULT h, LPCWSTR) -> HRESULT {
            if (FAILED(h))
              return fail("inject", h);
            return view->Navigate(url.c_str());
          })
          .Get());
}
LRESULT CALLBACK wnd(HWND h, UINT m, WPARAM w, LPARAM l) {
  if (m == PIPE_MESSAGE) {
    std::unique_ptr<std::string> line((std::string *)l);
    receiveLine(*line);
    return 0;
  }
  if (m == WM_SIZE && controller) {
    RECT r;
    GetClientRect(h, &r);
    controller->put_Bounds(r);
  }
  if (m == WM_DESTROY) {
    PostQuitMessage(0);
    return 0;
  }
  return DefWindowProc(h, m, w, l);
}
int wmain(int argc, wchar_t **argv) {
  if (argc < 6)
    return 1;
  run = fs::absolute(argv[1]);
  page = fs::absolute(argv[2]);
  bootstrap = fs::absolute(argv[3]);
  CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
  WNDCLASS wc{};
  wc.lpfnWndProc = wnd;
  wc.hInstance = GetModuleHandle(nullptr);
  wc.lpszClassName = L"ImageFinderWebViewProbe";
  RegisterClass(&wc);
  windowHandle =
      CreateWindow(wc.lpszClassName, L"Image Finder", WS_OVERLAPPEDWINDOW, 20,
                   20, 1200, 800, nullptr, nullptr, wc.hInstance, nullptr);
  if (!windowHandle)
    return 1;
  ShowWindow(windowHandle, SW_SHOW);
  if (!backend.start(argc, argv)) {
    fail("backend", HRESULT_FROM_WIN32(GetLastError()));
    return 2;
  }
  auto options = Microsoft::WRL::Make<CoreWebView2EnvironmentOptions>();
  auto scheme = Microsoft::WRL::Make<CoreWebView2CustomSchemeRegistration>(
      L"image-finder");
  scheme->put_TreatAsSecure(TRUE);
  scheme->put_HasAuthorityComponent(TRUE);
  LPCWSTR origins[] = {L"https://app.image-finder.test"};
  scheme->SetAllowedOrigins(1, origins);
  ICoreWebView2CustomSchemeRegistration *schemes[] = {scheme.Get()};
  ComPtr<ICoreWebView2EnvironmentOptions4> opts4;
  options.As(&opts4);
  opts4->SetCustomSchemeRegistrations(1, schemes);
  HRESULT status = CreateCoreWebView2EnvironmentWithOptions(
      nullptr, (run / L"profile").c_str(), options.Get(),
      Callback<ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler>(
          [](HRESULT h, ICoreWebView2Environment *environment) -> HRESULT {
            webEnvironment = environment;
            if (FAILED(h))
              return fail("environment", h);
            return environment->CreateCoreWebView2Controller(
                windowHandle,
                Callback<
                    ICoreWebView2CreateCoreWebView2ControllerCompletedHandler>(
                    [](HRESULT hr, ICoreWebView2Controller *c) -> HRESULT {
                      if (FAILED(hr))
                        return fail("controller", hr);
                      HRESULT r = init(c);
                      if (FAILED(r))
                        return fail("init", r);
                      return S_OK;
                    })
                    .Get());
          })
          .Get());
  if (FAILED(status)) {
    backend.stop();
    return 2;
  }
  MSG msg{};
  while (GetMessage(&msg, nullptr, 0, 0) > 0) {
    TranslateMessage(&msg);
    DispatchMessage(&msg);
  }
  if (controller)
    controller->Close();
  view.Reset();
  controller.Reset();
  webEnvironment.Reset();
  backend.stop();
  CoUninitialize();
  return (int)msg.wParam;
}
