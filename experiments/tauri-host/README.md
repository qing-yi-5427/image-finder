# 在 Tauri 中运行 Image Finder 正式前端和图库服务

此实验把 0.2.28 的 React 页面打入 Tauri 可执行文件，用独立 Node 进程运行相同的 SQLite、图像处理与图库服务。Rust 宿主通过匿名管道发送请求，原图和缩略图使用专用 WebView2 协议。独立实验标识和专用数据目录允许在合成图库上验证。

## Windows x64 体积实测

| 构建 | 安装包（字节） | 程序文件（字节） |
| --- | ---: | ---: |
| Electron 0.2.27 | 112,044,848 | 434,147,425 |
| Electron 0.2.28 | 97,900,389 | 388,307,731 |
| Tauri 宿主和兼容 Node 后端 | 36,121,116 | 130,827,550 |

Tauri 程序文件按解包后的主程序和 444 个后端文件相加，未计卸载器、系统 WebView2 和用户数据。主程序为 3,823,616 字节，后端内的 node.exe 为 92,534,088 字节。该次 NSIS 安装包的 SHA-256 为 `96e49763982a34b465d1f3fcba55223562857bcb24d53f061e1a65d272828509`。相对于 0.2.27，安装包缩小 67.76%，程序文件缩小 69.87%。相对于同版本的 Electron 0.2.28，两项分别缩小 63.10% 和 66.31%。

在私有 Windows 桌面，从 NSIS 解出的程序成功显示四张合成图库缩略图，按文件 ID 读取详情和原图，打开设置并显示版本 0.2.28 和四个设置分类，最后正常退出。测试还验证了网页无法调用宿主专有的图片路径解析方法。

## 复建

使用 x64 MSVC Rust 工具链、Python 3.12+、Tauri CLI 2.13.0 及系统 WebView2。在相邻的 windows-shared-runtime 实验中，先用 make-node-layout.py 从 0.2.28 安装包还原服务布局，然后按 unicode-compat 的说明生成带中文目录排序和标签键兼容修正的后端。以下示例中，该后端目录为 C:\test\corrected。

```powershell
python prepare-ui.py C:\test\corrected
python prepare-bundle.py C:\test\corrected
cargo build --release --locked
tauri bundle --bundles nsis --config artifacts/bundle.json --no-sign --ci
```

将生成的 NSIS 安装包解到新目录后，该目录应同时包含 image-finder-tauri-probe.exe 和 backend。可用相邻实验中的脚本在独立桌面复测，Python 需安装 websockets。图库种子脚本只接受全新的目标目录。

```powershell
C:\test\corrected\node.exe ..\windows-shared-runtime\seed.mjs C:\test\fixture
$env:IMAGE_FINDER_PROBE_DATA = 'C:\test\fixture'
python ..\windows-shared-runtime\desktop.py C:\test\run --tauri C:\test\unpacked\image-finder-tauri-probe.exe
```

## 验收范围

托盘、原生文件操作、登录会话、联网来源、任务事件和 AI 环境管理还需要接入并验证。实验的服务从暂停状态启动。图片协议会将文件读入内存，大图和并发预览需要额外测量。发布前还须覆盖大图库扫描、搜索、AI、内存峰值、升级和用户配置迁移。

安装包使用 Tauri 的 WebView2 在线引导模式。系统已装共享运行时时即可使用，缺少运行时的离线机器需要另行提供 WebView2 独立安装程序。[微软的分发说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)
