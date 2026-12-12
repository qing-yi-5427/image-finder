# Image Finder 的 Windows Tauri 性能样机

Tauri 使用系统 WebView2 显示 0.2.28 的 React 前端。SQLite、sharp 和任务服务使用原版业务代码；独立的 Node 24.18.0 进程使用与原 Electron 相同的 ICU 77.1 数据。图片以图库 ID 访问，服务在本机回环地址按块传输文件。样机使用自己的 Windows 应用标识和配置目录。

## 当前交付 · Preview 17

Windows x64 安装包为 28,188,710 字节。系统已有 WebView2 时，安装包比同版 Electron 小 71.21%，程序文件小 74.20%。缺少 WebView2 且需离线安装时，带上运行时共 322,855,686 字节，未达减重目标。

图库连续最小化 3 秒后，Rust 宿主会请求 WebView2 降低内存占用。查看原图、打开对话框或短暂切换窗口时跳过。十二图往返后最小化 8 秒，四组对照中专用内存均低于 Preview 16，配对差中位数为 −101.16 MB。还原到截图确认增加约 19.6 ms。前台连续翻页的 CPU 和内存开销仍需优化。[测试数据、适用范围和安装回退](./PREVIEW17.md)

## Preview 16

Windows x64 安装包为 28,187,559 字节。使用系统 WebView2 时，安装包比同版 Electron 小 71.21%，程序文件小 74.20%。长距离翻页后原路返回，查看器会等到短距离循环时再恢复保留图片。12 轮测试中有 10 轮峰值专用内存低于 Preview 15，中位数减少 80.17 MB。关闭后的内存没有稳定改善。连续翻页的 CPU 和内存开销仍高于 Electron。缺少 WebView2 时，携带离线运行时的总体积未达目标。[两批计时、内存分布和安装回退](./PREVIEW16.md)

## Preview 15

Windows x64 安装包为 28,186,037 字节。使用系统 WebView2 时，安装包比同版 Electron 小 71.21%，程序文件小 74.20%。查看器每次打开大图时核对文件版本，短暂保留最近看过的图像。四图往返时，点击到截图确认的回看中位数从 Preview 14 的 194.13 ms 降至 70.20 ms。连续浏览十二张再折返时，峰值专用内存增加 132.36 MB。首次查看和 CPU 时间仍落后于 Electron。缺少 WebView2 时，携带离线运行时的总量未达减重目标。[测试方法、适用范围和安装验收](./PREVIEW15.md)

## Preview 14

Windows x64 安装包为 28,180,795 字节，使用系统 WebView2 时比同版本 Electron 小 71.21%。虚拟图库提前加载已有缩略图键的卡片，查询服务复用预编译语句。首屏加载完再滚动 120 张图片，12 轮中位数从 Preview 13 的 189.42 ms 降至 166.83 ms。刚启动就连续滚动的两版用时接近，CPU 时间仍高于 Electron。[滚动、跳页、缓存恢复与安装验收](./PREVIEW14.md)

## Preview 13

Windows x64 安装包为 28,181,520 字节，使用系统 WebView2 时比同版本 Electron 小 71.21%。密集图库里连续切换选中项 96 次，渲染任务中位数从 Preview 12 的 554.29 ms 降至 112.11 ms。修复图片在传输途中变长时超出声明长度、截短时客户端等待的问题。刚启动就滚动的 CPU 时间仍高于 Electron。[性能、文件传输与安装验收](./PREVIEW13.md)

## Preview 12

Windows x64 安装包为 28,189,274 字节，使用系统 WebView2 时比同版本 Electron 小 71.21%。浏览器和本地图片服务现在并行启动。在默认窗口下，与 Preview 11 交替测试 6 对，启动到四张缩略图解码完成的配对时间中位数缩短 159 ms，重开缩短 55 ms。无法加载 WebView2 或图片服务时会提示原因。[性能、故障检查与安装验收](./PREVIEW12.md)

## Preview 11

Windows x64 安装包为 28,188,464 字节，使用系统 WebView2 时比同版本 Electron 小 71.21%。在 3 万条图库的普通列表中加载 1.2 万条后，收藏到心形改变的中位数从 Preview 10 的 272.65 ms 降至 6.90 ms。Rust 宿主复用回复缓冲区，减少了批量操作时的内存分配。[实窗测试、安装与限制](./PREVIEW11.md)

## Preview 10

Windows x64 安装包为 28,178,870 字节。Rust 宿主现在直接转发每秒更新的图库进度。在 500 个目录的后端样本上，每次处理从 5,076 次分配降至 10 次。安装、回退和托盘暂停都已用实包验证。[窗口实测、程序体积与验收](./PREVIEW10.md)

## Preview 9

Windows x64 安装包为 28,182,062 字节。添加图库、备份和恢复时可继续使用主窗口。在 AI 目录选择期间，状态查询仍可读取，设置写入会立即得到维护提示。实包八种选择器的打开时间比 Electron 同版本多 1.79 至 5.48 ms。[窗口交互、性能和安装验收](./PREVIEW9.md)

## Preview 8

Windows x64 安装包为 28,177,957 字节。复制 2400 万像素图片时，Rust 准备 PNG 和 Windows 位图的峰值私有内存减少约 92 MiB。两组大图的准备时间也有缩短，256 × 160 小图的两版中位数相差 0.32 ms。[性能、体积与回退验收](./PREVIEW8.md)

## Preview 7

Windows x64 安装包为 28,181,778 字节。重开已有的 AI 环境时，启动过程重复改写七个辅助文件的次数从 14 次降至 0 次。宿主准备环境与服务构造的合计中位数从 26.73 ms 降至 8.27 ms。实际打开图库时，四图解码的中位数为首开 501 ms、重开 492 ms。[体积、性能与回退验收](./PREVIEW7.md)

## Preview 6

Windows x64 安装包为 28,175,043 字节。多目录启动时会把需要补入的扫描目录一次写入数据库；已排队的目录直接复用。500 个目录的实包重开测试中，从进程创建到四张缩略图解码完成的中位数从 564 ms 降到 547 ms，首次补建队列时从 546 ms 变为 553 ms。[启动、升级及回退验收](./PREVIEW6.md)

## Preview 5

Windows x64 安装包为 28,181,679 字节。打开常规设置后的 10 秒内，前端发起的业务请求从 21 次降到 3 次。首次进入来源、AI 或存储分类多等约 5–9 ms。浏览同一组图片时，作品成员查询从 11 次降至 6 次。[对照数据与升级验收](./PREVIEW5.md)

## Preview 4

Windows x64 安装包为 28,182,614 字节，实装含卸载器为 100,219,278 字节。第四版加快中文关键词检索，新增安装前 WebView2 检查，支持从第三版原位升级。3 万条索引中首次输入中文到显示正确结果的中位数从 73.35 ms 降至 25.95 ms。[安装、性能和验收范围](./PREVIEW4.md)

## Preview 3

Windows x64 安装包为 28,185,278 字节，实装含卸载器为 100,215,484 字节。第三版缩短了分页和分析中退出的等待时间。默认启动使用预览版自己的图库和 AI 环境，支持从第二版原位升级。[性能、安装大小和功能验收](./PREVIEW3.md)

## Preview 2

Windows x64 安装包为 28,175,351 字节，程序文件为 100,124,115 字节，相对同版本 Electron 分别减少 71.22% 和 74.22%。第二版补齐原生文件操作、来源请求、真实 AI 推理验证、独立图库迁移和同一图库的单实例保护。已有账号需要在新端重新登录，SauceNAO 密钥需要重新输入。[体积、性能及验收范围](./PREVIEW2.md)

## 第一版体积基线

| 构建 | NSIS 安装包 | 解包后的程序文件 |
| --- | ---: | ---: |
| Electron 0.2.27 | 112,044,848 B | 434,147,425 B |
| Electron 0.2.28 | 97,900,389 B | 388,307,731 B |
| Tauri 性能样机 | 27,959,723 B | 99,115,774 B |

相对同版本 Electron，安装包减少 71.44%，程序文件减少 74.47%。当前包含 437 个程序及许可文件，Rust 宿主为 3,921,408 字节。安装包 SHA-256 为 `217e5f5377ca70d1c9b0f89f2c45c9290b0b60c8e42f609710679cd672135ba7`。三行都排除卸载器、用户图库、缓存以及另行下载的 AI 模型。对 Tauri 的两项统计也排除系统 WebView2。安装包采用标准 NSIS 在线引导模式，离线且尚未安装 WebView2 的设备需要另备微软的独立运行时。[WebView2 分发说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)

## 第一版性能基线

大图验收使用 4 张 1260 万至 2440 万像素的 PNG/JPEG，分别测量首次打开、连续回翻、进程树峰值私有内存和累计 CPU。图片服务只在应用存活时监听本机地址，复用已有缓存，支持按范围读取及条件请求。图片默认以 1 MiB 数据块按需读取。[大图测试、分组指标和原始数据](./MEDIA.md)

最终安装包解出的程序另做了六组四张小图测试。启动到所有缩略图解码的中位数从 598.8 ms 降至 528.1 ms。图库就绪后首次打开其余三张小图，从 7.4 ms 增至 8.5 ms，重复打开从 2.9 ms 降至 2.7 ms。读取详情为 0.75 → 1.40 ms。关闭查看器后立即调用私有接口，收到拒绝的时间为 0.9 → 39.2 ms。[小图分轮记录](./final-small-measurements.json)

在最终 Tauri 包上轮换关闭查看器后的第一条请求，正常读取详情、读取不存在的图片和拒绝私有调用的中位数分别为 40.1、39.7、39.6 ms，每项 24 次。图库空闲时同样三种请求分别为 1.3、1.1、1.0 ms，每项 288 次。改用另一种 Rust 错误传递方式后，关闭查看器后的等待仍约 40 ms，两种方式返回相同的业务结果和错误。交付包保留原实现。[关闭查看器后的对照记录](./post-close-measurements.json)

Rust 与图库后端之间使用有界写队列及异步回复。默认最多 4 个 Rust 异步调度线程，UI、图片处理和 AI 各有独立执行环境。在同一份定制 Node 后端、四图 SQLite 种子与六组交错测试中，并发 32 个文件详情请求后的宿主线程数中位数从 68 降到 34。单请求为 1.40 → 1.35 ms，8 个并发请求整批为 3.15 → 3.03 ms，32 个为 7.38 → 7.55 ms。每批验证每个回复的文件 ID。终止隔离的图库子进程后，64 个等待请求及后续请求均正确返回错误，窗口正常关闭。[IPC 分轮记录](./transport-measurements.json)

## 第一版验收记录

- 添加图库、重定位原图、导出 JSON、备份及恢复 SQLite、导入 SauceNAO 账本。使用实际 Windows 文件对话框，验证取消、受信任的路径选择、备份完整性和恢复后的图库内容。
- 缩略图缓存迁移后，四个缓存文件逐一核对哈希。AI 环境默认目录、原生选择目录、跨重启读取和清理均通过合成文件测试。清理保留用户另外放入的文件。普通启动使用应用设置，测试可显式传入 `--start-paused`。
- 窗口、托盘、后台任务事件与防休眠均有独立桌面验收。Pixiv 队列使用正式界面及独立测试会话验证任务缩略图、代理和会话状态。[桌面测试](./DESKTOP.md) · [队列与网络测试](./PIXIV-NETWORK.md)
- 新 Node 使用原有 SQLite 和 sharp 二进制模块，原 283 项测试全部通过。已对照 Unicode 归一化和中文排序，并测试本地 TLS、AI 下载器的断点续传和 worker_threads。[后端构建与测试](../electron-icu-node/README.md)
- 对最终安装包执行了实际安装、同版覆盖安装和卸载。前两次均逐一核对 437 个文件的大小和 SHA-256。实际安装目录含 84,823 B 卸载器，共 99,200,597 B。卸载后独立实验目录和注册项已清理。[安装记录](./install-measurements.json)

第一版验收后，后续工作转向原生文件操作、登录和来源请求、AI 模型与图库迁移。第二版的实测结果及仍需用户环境验证的项目见 [Preview 2](./PREVIEW2.md)。

## 复建和复测

按相邻的 electron-icu-node 实验说明，从原版 0.2.28 安装包和固定的源码输入构建 x64 后端布局。下例将生成的完整布局放在 C:\test\native-node-layout。使用 Windows x64、MSVC Rust 工具链、Python 3.12+ 和 Tauri CLI 2.13.0。

```powershell
Push-Location ../..
npm ci --ignore-scripts
npm run build
Pop-Location
python prepare-ui.py
python prepare-bundle.py C:\test\native-node-layout
cargo build --release --locked
tauri bundle --bundles nsis --config artifacts/bundle.json --no-sign --ci
```

解出 NSIS 安装包并保留宿主旁边的 backend 目录。以下脚本使用新建的四图种子、独立用户配置和私有 Windows 桌面。Python 环境需安装 pywin32、websockets 15+ 和 psutil。

```powershell
C:\test\native-node-layout\node.exe ..\windows-shared-runtime\seed.mjs C:\test\fixture
python dialog_check.py tauri C:\test\unpacked\image-finder-tauri-probe.exe C:\test\fixture C:\test\dialog-run
python storage_check.py tauri C:\test\unpacked\image-finder-tauri-probe.exe C:\test\fixture C:\test\storage-run
python paired_run.py --seed C:\test\fixture --electron "C:\test\electron\Image Finder.exe" --tauri C:\test\unpacked\image-finder-tauri-probe.exe --out C:\test\paired
```

早期使用原版 Node 与单独 ICU 兼容库时，安装包为 36,121,116 B，程序文件为 130,827,550 B；该阶段的性能数据仍可查阅。[早期记录](./paired-measurements.json)
