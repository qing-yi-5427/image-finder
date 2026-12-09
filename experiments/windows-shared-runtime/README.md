# Windows 共享运行时实验

这个分支验证 Image Finder 0.2.28 的正式前端和图库服务能否在更小的 Windows 分发包中运行。Win32 窗口使用系统 WebView2，目录内的 Node 24.18.0 运行同一份图库服务。两个进程通过匿名管道通信。图片请求由本机宿主解析为索引中的原图或缩略图。网页只能使用公开调用，无法取得原生图片解析接口。

## 复建和检查

使用 Windows x64、Python 3.11 或更新版本、7-Zip、Visual Studio C++ x64 工具、Windows SDK 和 Microsoft.Web.WebView2 1.0.3719.77 的 NuGet SDK。构建宿主时会将 Microsoft SDK 的两份随附声明放到输出目录。下面的路径是示例，应选用空的测试目录。

```powershell
python make-node-layout.py C:\test\Image-Finder-Setup-0.2.28-x64.exe C:\test\payload --sevenzip "C:\Program Files\7-Zip\7z.exe"
.\build.ps1
```

布局脚本验证 0.2.28 安装包、内嵌资源和供应商输入的 SHA-256。它保留 Vite 产物、SQLite 和 sharp、AI 脚本与词表，以及相关许可。可把固定版本的 node.exe、NODE-LICENSE、sqlite.tar.gz 放在同一目录，用 `--downloads` 从本地复建。默认布局使用官方 Node 的 ICU，后述兼容性检查能识别其与原版的差异。

为含兼容修正的布局生成四张测试图片。脚本只接受全新的目标目录。桌面验证需要 Python 的 websockets 包，使用独立 Windows 桌面、单独的 WebView 配置和合成图库。远程调试仅由测试进程启用，宿主正常启动不启用调试端口。

```powershell
C:\test\payload\node.exe .\seed.mjs C:\test\fixture
python desktop.py C:\test\run .\bootstrap.js C:\test\payload\node.exe .\sidecar.mjs --profile=C:\test\fixture\profile --catalog=C:\test\fixture\catalog --start-paused
```

测试从正式页面查询图库、解码四张缩略图和原图、读取详情、验证网页不能调用宿主私有路径接口、打开设置页核对版本，最后从独立桌面发送正常关闭窗口消息。图库、网页配置、截图和 JSON 结果均位于指定的测试目录。宿主具有显式实验启动参数，不会替换已安装的 Image Finder。

## 已知边界

- 默认 Node 的 ICU 78.3 改变了 `囍` 和 `鱚` 的目录顺序，还会将 U+A7F1 与 `s` 合并为相同标签键。数据兼容试验固定了 ICU 77.1 和 Electron 的相应数据，再从实际目录和标签接口复测。旧版 Node 单独更换 ICU 主版本仍未重现 Electron 的中文排序。
- 用户现有的登录会话、加密配置、原生拖拽/剪贴板和回收站、托盘、防休眠、原生文件选择和完整 AI 环境管理仍需相应宿主实现及回归测试。这个分支没有作为正式安装包发布。
- 本机实验复用已安装的 WebView2。缺少该组件且无法联网的机器还需要微软的独立运行时安装程序。完整离线 Electron 版仍可独立安装。[微软 WebView2 分发说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)
