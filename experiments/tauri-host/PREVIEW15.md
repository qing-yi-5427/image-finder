# Windows x64 · Tauri Preview 15

## 交付范围

依赖系统已有 WebView2 的 Windows x64 环境中，安装包比同版本 Electron 小 **71.21%**，程序文件小 **74.20%**。

| 对象 | Electron 0.2.28 | Preview 14 | Preview 15 |
| --- | ---: | ---: | ---: |
| 应用安装包 | 97,900,389 B | 28,180,795 B | 28,186,037 B |
| 程序文件总长 | 388,307,731 B | 100,164,216 B | 100,167,379 B |
| 含卸载器的实装目录 | — | 100,249,144 B | 100,252,307 B |

安装包增加 5,242 B，程序文件增加 3,163 B。442 个程序文件中 439 个与上版相同，变更的是嵌入界面和桥接脚本的宿主、后台入口与媒体服务。两次实装对照均统计 443 个文件，含 84,928 B 卸载器，总分配量仍为 101,094,616 B。 [安装验收和 SHA-256 校验](./preview15-install.json)

安装包 SHA-256 为 `0c44a686dcbd5bb3a818bdf7d8b8507cab510451557d52609eb997de0da2a8dc`。若电脑缺少 WebView2 且要求完全离线，另带[已核验的 x64 运行时](./webview-prerequisite-measurements.json)合计 **322,853,013 B**，未达减少 70% 的目标。

应用使用系统 WebView2，保留 React 界面和独立 Node 服务。此次变更涉及 Rust 宿主嵌入的桥接脚本、查看器和图片服务。体积对照排除共享运行时、用户数据和可选模型。未替换日常安装。无运行时的首次启动、真实跨应用粘贴、系统默认查看器及真实账号仍需另行验收。[登录及密钥迁移说明](./PROFILE-IMPORT.md)

## 回看大图的变化

上版回看大图时 CPU 时间上升。扩大磁盘缓存[曾减少重传](./PREVIEW12.md)，却没能稳定减少解码工作。这次针对用户在同一查看器中来回翻几张原图的操作。

- [查看器](../../renderer/Art.tsx)只在宿主提供对应接口时对 8–64 MiB 的 JPEG 和 PNG 启用这条路径。打开或翻页时，[主界面](../../renderer/App.tsx)把文件核验与查询详情并行。详情和核验都通过才显示图片。手动重试重新核验，快速翻页按本次打开请求识别晚到的回复。小文件、缩略图、其他格式和 Electron 均沿用原有加载方式。
- [服务](../windows-shared-runtime/sidecar.mjs)按图库 ID 重新查可见记录、解析路径、打开文件并核对身份。版本由设备和文件标识、长度、创建时间、修改时间及变更时间生成，使用本次服务的随机密钥。它比较文件元数据，未对整份原图做内容哈希。如果文件系统未报告任一变化，无法保证检测出等长改写。
- [图片服务](../windows-shared-runtime/media-server.mjs)收到请求时仍重新打开原图，版本不符在处理条件请求前即返回空的 404 响应。未放宽来源检查和 HTTP 缓存策略。原有不带版本的请求仍按原来的规则读取。
- [桌面桥接脚本](./src/bridge.js)在图片成功载入后短暂保留独立浏览器图像对象。按最近使用顺序，最多四个、文件总长不超过 144 MiB、像素总数不超过 83,886,080，单图超过 33,554,432 像素也不保留。连续遇到第五张不同大图时停止额外保留，直至用户回看最近四张中的一张。五秒无新操作或[关闭查看器](../../renderer/App.tsx)即清除额外引用。上述限制只管额外引用，进程还会分配其他内存。

[首版试验](./preview15-trial.json)先显示查看器再核验，每次都按同样的上限保留。四图来回翻页有改善，但连续查看十二个文件再回头，三轮均比 Preview 14 慢，每轮中位数由 5,943 增至 6,539 ms。峰值专用内存从 1,097 增至 1,319 MB。因此没有交付首版。以下数据来自调整后的第二次构建，每项都与 Preview 14 同批对照。

## 大图验证

使用同一批合成图和独立 Windows 桌面。每个样本均从新的预建索引及独立 WebView2 或 Electron 配置启动。窗口为 1184 × 761，缩放 1。四个文件为两张 JPEG 和两张 PNG，18.2–53.2 MB，约 1,258 万至 2,439 万像素。逐次核对索引 ID 和原图分辨率。三端轮换顺序，剔除各自一次预热后测六轮。每轮先正向打开四张，再反向、正向各翻三次。首次及回看的中位数分别来自 24 和 36 次操作，CPU 和内存中位数按轮计算。

进程树 CPU 是图库缩略图就绪后到关闭查看器再等 500 ms 之间，固定进程集合的用户和内核时间之和。峰值专用内存按同一采样点求和再取峰值，采样间隔目标为 18 ms。CPU 时间不代表墙钟时间、GPU 利用率或整机功耗。

### 从点击到截图确认

[合成画面检查](./preview15-frames.json)通过界面按钮打开或切换图片。加载完成后等两次动画帧回调，在浏览器合成表面截取中心 128 × 128 像素，并检查亮度与变化范围。每一步第一张截图都通过，未额外调用 `img.decode()`。耗时含自动化和截图传输，不能当成物理屏幕延迟。截图用来排查空白区域，文件身份另行核对。

| 中位数 | Electron | Preview 14 | Preview 15 |
| --- | ---: | ---: | ---: |
| 首次查看 | 208.44 ms | 299.97 ms | 271.33 ms |
| 回看 | 177.72 ms | 194.13 ms | 70.20 ms |
| 十次操作用时之和 | 1,703.29 ms | 2,339.01 ms | 1,588.77 ms |
| 进程树 CPU 时间 | 2,320.32 ms | 3,867.18 ms | 2,968.75 ms |
| 峰值专用内存 | 754.90 MB | 854.72 MB | 838.92 MB |
| 关闭查看器 500 ms 后专用内存 | 580.06 MB | 708.12 MB | 567.05 MB |
| 采样期间整机 CPU 占用 | 46.85% | 47.00% | 43.15% |

对照 Preview 14，首次查看减少 28.64 ms，回看减少 123.94 ms，36 次回看中超过 150 ms 的次数由 32 降至 6。每轮十次操作之和在 6 轮均有改善，配对差中位数为 −764.96 ms。进程树 CPU 时间中位数降低 23.2%，6 轮均更低。

与 Electron 相比，十次操作合计 6 轮均更快，配对差中位数为 −63.12 ms。但首次查看慢 62.89 ms，CPU 时间中位数高约 28%，每一轮峰值内存和 CPU 时间都高于 Electron。

### 原有解码基准

[原有大图测试](./preview15-large.json)在网页报告加载完成后调用 `img.decode()`，不等截图。它测量解码接口完成的时间，起止点与上表不同。

| 中位数 | Electron | Preview 14 | Preview 15 |
| --- | ---: | ---: | ---: |
| 首次查看 | 284.00 ms | 201.50 ms | 218.65 ms |
| 回看 | 166.30 ms | 37.25 ms | 37.60 ms |
| 进程树 CPU 时间 | 3,187.50 ms | 3,093.76 ms | 3,031.25 ms |
| 峰值专用内存 | 1,552.60 MB | 1,309.01 MB | 1,181.72 MB |
| 采样期间整机 CPU 占用 | 35.00% | 42.15% | 43.10% |

在这组测试中，Preview 15 相比 Preview 14 首看增加 17.15 ms，回看增加 0.35 ms。进程树 CPU 时间中位数降低 2.0%，六轮有四轮更低，配对差中位数为 −226.57 ms。与 Electron 对比，六轮有三轮 CPU 时间更低。主动解码这组没有复现截图测试的大幅回看收益。

### 连续翻页超过保留上限

[长距离往返](./preview15-long.json)每轮正向浏览 12 个文件，再依次反向回到第一张，共检查 23 次画面。样本采用四种图像内容，每种三份独立文件和图库 ID。两版各一次预热、三轮正式测试。每一轮新版本的总用时都更短，配对差中位数为 −201.54 ms。每轮 CPU 时间中位数相近，但峰值及关闭后的专用内存都更高。

| 中位数 | Preview 14 | Preview 15 |
| --- | ---: | ---: |
| 首看 | 264.68 ms | 262.33 ms |
| 回看 | 245.74 ms | 231.11 ms |
| 23 次用时之和 | 6,316.61 ms | 5,951.79 ms |
| 进程树 CPU 时间 | 10,125.00 ms | 10,109.37 ms |
| 峰值专用内存 | 1,132.56 MB | 1,264.92 MB |
| 关闭查看器 500 ms 后专用内存 | 900.19 MB | 943.53 MB |
| 采样期间整机 CPU 占用 | 68.6% | 72.0% |

三对样本的峰值专用内存均上升。两版中位数相差 132.36 MB，关闭查看器后仍相差 43.34 MB。这一项尚未达到无额外开销的要求。

### 浏览器解码跟踪

[诊断记录](./preview15-trace.json)使用独立的图片服务副本记录响应，另用浏览器跟踪记录各次翻页中的 `Decode Image` 事件。每种方法额外测两对，每版共 12 次回看。下表按 Preview 14 → 15 汇总，响应字节计入首次和回看。

| 测法 | 回看时解码事件数 | 出现解码的回看次数 | 图片响应正文总长 |
| --- | ---: | ---: | ---: |
| 等截图 | 22 → 2 | 12 → 2 | 369,050,192 → 262,717,600 B |
| 主动解码 | 15 → 4 | 6 → 2 | 262,717,600 → 262,717,600 B |

两组都观察到更少的重复解码事件。事件可能重叠，次数无法直接换算成 CPU 时间。计时表使用未插桩的程序，诊断样本不参与其中。

## 其他验收

[文件变化实窗测试](./preview15-revision.json)使用四张合成原图的独立副本。观察到 27 次核验。移走文件和临时变更索引路径时，页面均显示失败占位，恢复后点击重试成功。把 PNG 原地改写成绿色纯色图，文件标识、长度、修改时间和分辨率保持不变。旧地址的条件请求被拒绝，重开后截图中心由 RGB (126, 127, 127) 变为 (16, 204, 60)。快速切换时故意延迟两次验证的真实回复，分别模拟打开其他文件和返回同一文件的新版本。两份旧回复都未覆盖当前选择。恢复后四张原图的 SHA-256 及数据库一致性检查通过。

[图片服务和引用释放](./preview15-guards.json)核对相同尺寸改写、移动、无权访问、范围与条件请求、24 路并发、8 路取消、传输中长度变化及 10 种短读等情形。在独立实例中通过弱引用和主动垃圾回收观察额外图像对象。连续打开七张后各次存活数为 1、2、3、3、0、0、0。折返时保留一个，空闲 5.25 秒后和关闭查看器后均为零。此结果只验证脚本引用已释放，无法限定 WebView2 自身的缓存和进程内存。

[后端和原生测试](./preview15-backend-tests.json)保留两轮结果。首轮 294/295 通过，模拟 AI 工作进程恢复的 500 ms 超时用例失败。临近首轮测试的一次整机 CPU 采样为 95%。使用原测试阈值和相同编译输入，在全新私有目录以低于正常的优先级复跑 295/295 通过。第二次构建重新生成的 118 个后端文件和 90 个测试文件与已测输入逐字节一致，沿用这套后端结果。第二次构建的 Rust release 测试 5 项通过，3 项默认跳过。首装、Preview 14 → 15 → 14 和两次卸载通过。图库、收藏、阻眠、亮色与新增评分保留，实验安装路径和注册项均已清除。

[启动和退出](./preview15-startup.json)使用原生默认窗口，新配置和重开各测六对，另各一对预热，共 28 次启动。每次核对四张缩略图的截图颜色和 12 次原图操作。新配置下解码四图后再经过两帧回调的中位数由 836.80 降至 802.20 ms，重开由 766.10 升至 855.45 ms。重开时六对中有四对变慢。首张小图打开中位数在两种配置下分别增加 0.10 和 0.75 ms。新配置下进程树退出中位数由 221.59 升至 250.66 ms。各组整机 CPU 占用中位数为 86.85% 至 90.00%，需要低负载复测才能判断启动差异能否稳定复现。

[卡片操作](./preview15-cards.json)在 240 个文件、187 张渲染卡片下检查多选、右键、模拟拖动、收藏撤销和翻页。每轮连续选择 96 次，预热后测两对，进程树 CPU 时间中位数由 296.88 降至 187.50 ms。样本较小，尚未验证跨程序原生拖动。

[回归记录](./preview15-behavior.json)包含八次快速重开、13 个收藏及撤销场景、同作品切换和过期响应检查。七处截图逐像素相同。缩略图缺失、损坏及恢复后点击重试均按预期工作，四个文件和索引完整性通过检查。


## 复测

在 Windows x64 依照 [README](./README.md) 准备 Python 及依赖。下例在本目录运行，假设 C:\test 下已有三个解包目录和安装包。请给每个测试传新的工作路径。诊断会话可在独立副本里记录请求或手动触发垃圾回收，计时对照使用未经修改的解包文件。

```powershell
$old = 'C:\test\p14\image-finder-tauri-probe.exe'
$new = 'C:\test\p15\image-finder-tauri-probe.exe'
$electron = 'C:\test\electron\Image Finder.exe'
$node = 'C:\test\p15\backend\node.exe'
$installer = 'C:\test\Image-Finder-Tauri-Preview15-0.2.28-x64.exe'
& $node ..\windows-shared-runtime\seed.mjs C:\test\small
& $node ..\windows-shared-runtime\seed.mjs C:\test\large --large
& $node ..\windows-shared-runtime\seed.mjs C:\test\long --large-walk
python -B viewer_revision_check.py --tauri $new --seed C:\test\large --out C:\test\revision
python -B viewer_frame_check.py --baseline $old --candidate $new --electron $electron --seed 'C:\test\large' --pairs 6 --out 'C:\test\frames'
python -B large_gallery.py --stream $old --candidate $new --electron $electron --seed 'C:\test\large' --pairs 6 --out 'C:\test\flips'
python -B viewer_frame_check.py --baseline $old --candidate $new --seed 'C:\test\long' --pairs 3 --long-walk --out 'C:\test\longrun'
python -B viewer_retention_check.py --tauri $new --seed 'C:\test\long' --out 'C:\test\retain'
python -B viewer_trace.py --baseline $old --candidate $new --seed 'C:\test\large' --pairs 2 --out 'C:\test\trace'
python -B viewer_trace.py --baseline $old --candidate $new --seed 'C:\test\large' --pairs 2 --screens --out 'C:\test\screenTrace'
python -B thumbnail_repair_check.py --baseline $old --candidate $new --seed C:\test\small --out 'C:\test\repair'
python -B gallery_artwork_check.py --baseline $old --candidate $new --seed C:\test\small --out 'C:\test\artwork'
python -B gallery_card_check.py --baseline $old --candidate $new --pairs 2 --out 'C:\test\cards'
python -B small_lifecycle.py --seed C:\test\small --tauri $new --baseline-tauri $old --installer $installer --pairs 6 --native-viewport --trace --out 'C:\test\starts'
python -B rapid_reopen_check.py --exe $new --seed C:\test\small --count 8 --out 'C:\test\rapid'
python -B favorite_snapshot_check.py --exe $new --seed C:\test\small --expect optimized --out 'C:\test\favorites'
python -B media_check.py $new 'C:\test\large' 'C:\test\protocol' --check-resize
& $node viewer_guards_check.mjs 'C:\test\guards' 'C:\test\p15\backend\media-server.mjs'
& $node media_read_check.mjs 'C:\test\read'
```
