#include <atomic>
#include <condition_variable>
#include <deque>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>
#include <winrt/Windows.Data.Json.h>
#include <winrt/Windows.Foundation.Collections.h>
namespace json = winrt::Windows::Data::Json;
const UINT PIPE_MESSAGE = WM_APP + 19;
struct Backend {
  HANDLE proc = nullptr, job = nullptr, readPipe = nullptr, writePipe = nullptr;
  std::thread reader, writer;
  std::mutex lock;
  std::condition_variable wake;
  std::deque<std::string> writes;
  bool stopping = false;
  static std::wstring quote(const std::wstring &s) {
    std::wstring r = L"\"";
    size_t n = 0;
    for (auto ch : s) {
      if (ch == L'\\') {
        ++n;
        continue;
      }
      if (ch == L'"') {
        r.append(n * 2 + 1, L'\\');
        r += ch;
      } else {
        r.append(n, L'\\');
        r += ch;
      }
      n = 0;
    }
    r.append(n * 2, L'\\');
    return r + L"\"";
  }
  bool start(int argc, wchar_t **argv) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
    HANDLE childRead = nullptr, childWrite = nullptr;
    if (!CreatePipe(&childRead, &writePipe, &sa, 0) ||
        !CreatePipe(&readPipe, &childWrite, &sa, 0))
      return false;
    SetHandleInformation(writePipe, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(readPipe, HANDLE_FLAG_INHERIT, 0);
    HANDLE err = CreateFileW((run / L"backend-stderr.log").c_str(),
                             GENERIC_WRITE, FILE_SHARE_READ, &sa, CREATE_ALWAYS,
                             FILE_ATTRIBUTE_NORMAL, nullptr);
    STARTUPINFOEXW si{};
    si.StartupInfo.cb = sizeof(si);
    si.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    si.StartupInfo.hStdInput = childRead;
    si.StartupInfo.hStdOutput = childWrite;
    si.StartupInfo.hStdError = err;
    SIZE_T required = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &required);
    std::vector<BYTE> attrs(required);
    si.lpAttributeList = (PPROC_THREAD_ATTRIBUTE_LIST)attrs.data();
    HANDLE allowed[] = {childRead, childWrite, err};
    if (!InitializeProcThreadAttributeList(si.lpAttributeList, 1, 0,
                                           &required) ||
        !UpdateProcThreadAttribute(si.lpAttributeList, 0,
                                   PROC_THREAD_ATTRIBUTE_HANDLE_LIST, allowed,
                                   sizeof(allowed), nullptr, nullptr))
      return false;
    std::wstring command;
    for (int i = 4; i < argc; i++) {
      if (i > 4)
        command += L" ";
      command += quote(argv[i]);
    }
    PROCESS_INFORMATION pi{};
    BOOL ok = CreateProcessW(argv[4], command.data(), nullptr, nullptr, TRUE,
                             CREATE_NO_WINDOW | CREATE_SUSPENDED |
                                 EXTENDED_STARTUPINFO_PRESENT,
                             nullptr, run.c_str(), &si.StartupInfo, &pi);
    DeleteProcThreadAttributeList(si.lpAttributeList);
    CloseHandle(childRead);
    CloseHandle(childWrite);
    CloseHandle(err);
    if (!ok)
      return false;
    proc = pi.hProcess;
    job = CreateJobObjectW(nullptr, nullptr);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION j{};
    j.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!job ||
        !SetInformationJobObject(job, JobObjectExtendedLimitInformation, &j,
                                 sizeof(j)) ||
        !AssignProcessToJobObject(job, proc)) {
      TerminateProcess(proc, 2);
      CloseHandle(pi.hThread);
      return false;
    }
    ResumeThread(pi.hThread);
    CloseHandle(pi.hThread);
    reader = std::thread([this] {
      std::string buf;
      char block[8192];
      DWORD n;
      while (ReadFile(readPipe, block, sizeof(block), &n, nullptr) && n) {
        buf.append(block, n);
        size_t pos;
        while ((pos = buf.find('\n')) != buf.npos) {
          auto line = std::make_unique<std::string>(buf.substr(0, pos));
          buf.erase(0, pos + 1);
          if (PostMessage(windowHandle, PIPE_MESSAGE, 0, (LPARAM)line.get()))
            line.release();
        }
        if (buf.size() > 64 * 1024 * 1024)
          break;
      }
    });
    writer = std::thread([this] {
      for (;;) {
        std::string v;
        {
          std::unique_lock<std::mutex> g(lock);
          wake.wait(g, [this] { return stopping || !writes.empty(); });
          if (stopping)
            break;
          v = std::move(writes.front());
          writes.pop_front();
        }
        DWORD n = 0;
        size_t off = 0;
        while (off < v.size()) {
          if (!WriteFile(writePipe, v.data() + off, (DWORD)(v.size() - off), &n,
                         nullptr) ||
              !n)
            return;
          off += n;
        }
      }
    });
    return true;
  }
  void send(const json::JsonObject &obj) {
    std::lock_guard<std::mutex> g(lock);
    if (!stopping) {
      writes.push_back(utf8(std::wstring(obj.Stringify())) + "\n");
      wake.notify_one();
    }
  }
  void stop() {
    if (!proc)
      return;
    {
      std::lock_guard<std::mutex> g(lock);
      stopping = true;
      wake.notify_all();
    }
    if (writer.joinable())
      writer.join();
    CloseHandle(writePipe);
    if (WaitForSingleObject(proc, 2000) == WAIT_TIMEOUT && job)
      TerminateJobObject(job, 0);
    if (job)
      CloseHandle(job);
    if (reader.joinable())
      reader.join();
    CloseHandle(readPipe);
    CloseHandle(proc);
    proc = nullptr;
  }
};
Backend backend;
ComPtr<ICoreWebView2Environment> webEnvironment;
std::map<long long,
         std::pair<ComPtr<ICoreWebView2WebResourceRequestedEventArgs>,
                   ComPtr<ICoreWebView2Deferral>>>
    images;
long long imageSequence = 0;
HRESULT imageResponse(ICoreWebView2WebResourceRequestedEventArgs *ev,
                      const std::wstring &path) {
  const wchar_t *mime = L"application/octet-stream";
  auto ext = fs::path(path).extension().wstring();
  if (!_wcsicmp(ext.c_str(), L".webp"))
    mime = L"image/webp";
  else if (!_wcsicmp(ext.c_str(), L".png"))
    mime = L"image/png";
  else if (!_wcsicmp(ext.c_str(), L".jpg") || !_wcsicmp(ext.c_str(), L".jpeg"))
    mime = L"image/jpeg";
  else if (!_wcsicmp(ext.c_str(), L".gif"))
    mime = L"image/gif";
  else if (!_wcsicmp(ext.c_str(), L".avif"))
    mime = L"image/avif";
  else if (!_wcsicmp(ext.c_str(), L".bmp"))
    mime = L"image/bmp";
  ComPtr<IStream> stream;
  if (!path.empty())
    SHCreateStreamOnFileEx(path.c_str(), STGM_READ | STGM_SHARE_DENY_NONE,
                           FILE_ATTRIBUTE_NORMAL, FALSE, nullptr, &stream);
  std::wstring headers = L"Content-Type: ";
  headers += mime;
  headers += L"\r\nX-Content-Type-Options: nosniff\r\n";
  ComPtr<ICoreWebView2WebResourceResponse> response;
  HRESULT hr = webEnvironment->CreateWebResourceResponse(
      stream.Get(), stream ? 200 : 404, stream ? L"OK" : L"Not Found",
      headers.c_str(), &response);
  return SUCCEEDED(hr) ? ev->put_Response(response.Get()) : hr;
}
HRESULT setupImages() {
  auto h = view->AddWebResourceRequestedFilter(
      L"image-finder://*", COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL);
  if (FAILED(h))
    return h;
  EventRegistrationToken token{};
  return view->add_WebResourceRequested(
      Callback<ICoreWebView2WebResourceRequestedEventHandler>(
          [](ICoreWebView2 *sender,
             ICoreWebView2WebResourceRequestedEventArgs *ev) -> HRESULT {
            ComPtr<ICoreWebView2WebResourceRequest> req;
            ev->get_Request(&req);
            LPWSTR u = nullptr;
            req->get_Uri(&u);
            std::wstring address = u ? u : L"";
            CoTaskMemFree(u);
            COREWEBVIEW2_WEB_RESOURCE_CONTEXT context;
            ev->get_ResourceContext(&context);
            LPWSTR top = nullptr;
            sender->get_Source(&top);
            bool trusted = top && url == top;
            CoTaskMemFree(top);
            const std::wstring prefix = L"image-finder://image/";
            size_t q = address.find(L'?');
            if (!trusted ||
                context != COREWEBVIEW2_WEB_RESOURCE_CONTEXT_IMAGE ||
                address.rfind(prefix, 0) != 0 || q == address.npos ||
                q <= prefix.size())
              return imageResponse(ev, L"");
            auto fileId = address.substr(prefix.size(), q - prefix.size());
            auto tail = address.substr(q + 1);
            tail = tail.substr(0, tail.find(L'&'));
            if (fileId.size() > 128 ||
                fileId.find_first_not_of(L"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"
                                         L"klmnopqrstuvwxyz0123456789-_") !=
                    fileId.npos ||
                (tail != L"variant=thumbnail" && tail != L"variant=original"))
              return imageResponse(ev, L"");
            long long id = --imageSequence;
            ComPtr<ICoreWebView2Deferral> def;
            HRESULT r = ev->GetDeferral(&def);
            if (FAILED(r))
              return r;
            ComPtr<ICoreWebView2WebResourceRequestedEventArgs> held = ev;
            images.emplace(id, std::make_pair(held, def));
            json::JsonObject msg;
            msg.Insert(L"id", json::JsonValue::CreateNumberValue((double)id));
            msg.Insert(L"kind", json::JsonValue::CreateStringValue(L"image"));
            msg.Insert(L"fileId", json::JsonValue::CreateStringValue(fileId));
            msg.Insert(L"variant",
                       json::JsonValue::CreateStringValue(tail.substr(8)));
            backend.send(msg);
            return S_OK;
          })
          .Get(),
      &token);
}
void receiveLine(const std::string &line) {
  try {
    auto obj = json::JsonObject::Parse(wide(line));
    auto id = (long long)obj.GetNamedNumber(L"id", 0);
    if (id < 0) {
      auto it = images.find(id);
      if (it != images.end()) {
        std::wstring p;
        if (obj.HasKey(L"result"))
          p = obj.GetNamedObject(L"result").GetNamedString(L"path", L"");
        imageResponse(it->second.first.Get(), p);
        it->second.second->Complete();
        images.erase(it);
      }
      return;
    }
    if (view)
      view->PostWebMessageAsJson(obj.Stringify().c_str());
  } catch (const winrt::hresult_error &) {
    std::ofstream(run / "backend-notice.txt", std::ios::app)
        << "Malformed response\n";
  }
}
HRESULT forwardCall(const std::wstring &body) {
  try {
    auto obj = json::JsonObject::Parse(body);
    auto id = obj.GetNamedNumber(L"id");
    if (id <= 0 || id > 2147483647 || id != (int)id)
      return S_OK;
    auto method = obj.GetNamedString(L"method");
    if (method.size() > 90 || method.empty())
      return S_OK;
    json::JsonObject msg;
    msg.Insert(L"id", json::JsonValue::CreateNumberValue(id));
    msg.Insert(L"method", json::JsonValue::CreateStringValue(method));
    msg.Insert(L"payload", obj.GetNamedObject(L"payload"));
    backend.send(msg);
  } catch (const winrt::hresult_error &) {
  }
  return S_OK;
}
