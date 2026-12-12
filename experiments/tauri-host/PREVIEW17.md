# Windows x64 · Tauri Preview 17

## 交付范围

Windows x64 系统已有 WebView2 时，Preview 17 相比同版本 Electron 的应用安装包减少 **71.21%**，程序文件减少 **74.20%**。仍由 Rust 宿主运行 React 界面及独立 Node 图片和任务服务。只改动[主窗口的内存管理](./src/main.rs)。本机日常安装、日常图库和剪贴板没有参与测试。

| 对象 | Electron 0.2.28 | Preview 16 | Preview 17 |
| --- | ---: | ---: | ---: |
| 应用安装包 | 97,900,389 B | 28,187,559 B | 28,188,710 B |
| 程序文件 | 388,307,731 B | 100,167,891 B | 100,176,595 B |
| 实装目录含卸载器 | — | 100,252,819 B | 100,261,523 B |

[安装验收记录](./preview17-install.json)中的安装包 SHA-256 为 `3dd9e0a17dad4bf2759bb2245e7a9e4f05fedeaef82376b56db6af08801397c6`。体积按文件长度统计，排除用户图库、可选模型和共享运行时。缺少 WebView2 且必须离线时，另带[此前核验的 x64 运行时](./webview-prerequisite-measurements.json)总计 322,855,686 B，未达减少 70% 的目标。无运行时的首次安装和启动、真实跨应用粘贴、系统默认查看器及真实账号仍未验收。

## 最小化策略

依据[微软的 WebView2 性能建议](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/performance)，仅在窗口不活跃时请求较低的内存目标。按 [ICoreWebView2_19 接口说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/reference/win32/icorewebview2_19)，浏览器可选择回收缓存或把内存换出，设置只是一项请求，恢复时必须主动切回正常模式。

- 主窗口连续最小化至少 3 秒后，确认仍是同一次最小化，再对主页面做一次只读检查。有图库画布，且没有原图查看器、对话框或模态遮罩时，才请求低内存模式。焦点变化本身不会触发低内存模式。
- 回到窗口就请求正常模式。若恢复请求失败，下次调整窗口或重新获得焦点时重试。恢复、再次最小化及关闭窗口会使旧定时任务和迟到的页面回复失效。
- 旧版 WebView2 不支持接口、无法确认页面状态或调用失败时跳过降内存操作。沿用现有运行时处理延迟任务，没有新增常驻轮询、暂停浏览器脚本或改变后台任务设置。

## 最小化与还原的测法

使用独立桌面、独立浏览器配置和 12 个合成文件的图库。先做 23 步正向、反向浏览以填充图片缓存。原图组重新打开第一张并切到 100%，图库组停留在图库。两组均使用原生默认窗口，不仿真视口，也未临时关闭 Graphite。使用应用标题栏最小化，按操作系统报告的窗口状态计时，分别在最小化后 0.5、5、8 秒取样。未主动清理缓存、要求垃圾回收或压缩工作集。最小化测试保留浏览器的后台节流。前台翻页、启动、绘制和资源分类测试使用 `foreground_timing=True`，在私有进程关闭遮挡和后台节流，减少隔离桌面带来的计时偏差。

用系统命令还原，等待窗口状态变化，再等两次动画帧回调并截取中心区域。原图核对 ID、100% 尺寸及 128 × 128 CSS 像素的区域，图库核对同一张正方形 PNG 缩略图及 96 × 96 CSS 像素的区域。核验时间包含轮询、合成、截图传输和读取截图的开销，不能直接当作实际屏幕延迟。然后在原图组翻到下一张，在图库组打开第一张原图，分别核对加载完成、ID、尺寸和非空画面。

[正式样本](./preview17-minimize.json)在每种场景各剔除一对预热，随后交替运行四对，每次均为新进程。专用内存和工作集均按各进程同一采样时刻求和，后者可能重复计入共享页。工作集下降不等于释放了相同数量的系统内存。数值以十进制 MB 及毫秒表示。每一列独立取中位数，配对差则先对同轮两版求差再取中位数。

初次测图库时，Preview 16 在计时结束后的连续系统最小化和还原检查中超时，未取到完整记录。保留已完成的三条记录，两版均重新测量。复测在三轮后续检查的各次命令之间增加 300 ms 等待，给窗口转换留出时间。等待发生在还原和首张操作计时之后，整机 CPU 统计包括后续检查。超时原因未确定。随后给脚本补充了异常记录，后续检查失败时已取得的计时单独写入 `incomplete.jsonl`，不会加入成功样本。模拟超时与成功两条路径已核对。

## 四对正式样本的结果

### 图库

| 指标 | Preview 16 | Preview 17 | 同轮 17 减 16 的中位数 | 17 更低 |
| --- | ---: | ---: | ---: | ---: |
| 最小化前，专用内存 | 1,294.54 | 1,308.72 | +14.07 | 1 / 4 |
| 0.5 秒，专用内存 | 1,279.20 | 1,308.82 | +34.29 | 1 / 4 |
| 5 秒，专用内存 | 745.76 | 649.67 | -98.89 | 4 / 4 |
| 8 秒，专用内存 | 733.11 | 632.60 | -101.16 | 4 / 4 |
| 8 秒，工作集之和 | 763.86 | 449.58 | -313.97 | 4 / 4 |
| 还原后，专用内存 | 808.46 | 662.18 | -144.31 | 4 / 4 |
| 首个动作后，专用内存 | 896.97 | 834.99 | -60.35 | 4 / 4 |
| 后续切换后，专用内存 | 876.17 | 815.47 | -65.64 | 4 / 4 |
| 窗口还原 | 18.285 | 18.400 | +0.075 | 1 / 4 |
| 还原到截图核验 | 53.790 | 75.035 | +19.575 | 0 / 4 |
| 打开原图 | 199.79 | 203.97 | +11.65 | 1 / 4 |
| 整机 CPU 占用率（%） | 35.10 | 36.25 | +3.45 | 1 / 4 |

两版在最小化后都有自然回落。到第 5 秒，四组的 Preview 17 专用内存均更低。到第 8 秒，配对差中位数为 −101.16 MB，重新打开原图后仍低 60.35 MB。四组从还原到截图确认均变慢，配对差中位数约 +19.6 ms，接下来打开原图约 +11.7 ms。

### 查看原图，100% 尺寸

| 指标 | Preview 16 | Preview 17 | 同轮 17 减 16 的中位数 | 17 更低 |
| --- | ---: | ---: | ---: | ---: |
| 最小化前，专用内存 | 1,313.14 | 1,334.99 | +24.38 | 1 / 4 |
| 0.5 秒，专用内存 | 1,316.34 | 1,336.45 | +22.67 | 1 / 4 |
| 5 秒，专用内存 | 782.49 | 784.79 | +4.78 | 1 / 4 |
| 8 秒，专用内存 | 768.89 | 768.28 | +0.71 | 2 / 4 |
| 8 秒，工作集之和 | 839.90 | 827.23 | -9.14 | 2 / 4 |
| 还原后，专用内存 | 841.89 | 843.50 | +2.23 | 2 / 4 |
| 来回翻页后，专用内存 | 988.52 | 991.48 | +6.99 | 1 / 4 |
| 后续切换后，专用内存 | 950.58 | 953.06 | +9.13 | 1 / 4 |
| 窗口还原 | 18.470 | 18.265 | −0.175 | 4 / 4 |
| 还原到截图核验 | 55.680 | 52.505 | −3.265 | 3 / 4 |
| 切换到下一张 | 197.540 | 201.690 | +4.295 | 1 / 4 |
| 整机 CPU 占用率（%） | 29.85 | 32.25 | +0.30 | 2 / 4 |

两版在第 8 秒的专用内存相近，未重现初版上百毫秒的还原延迟。切换到下一张的配对差中位数约 +4.3 ms。原图还原前后的裁剪区域每个通道一致，图库组最大通道差为 1。所有 20 次启动均通过图片核验，后续各三次系统最小化、还原后进程树及视口保持一致。

这些测量包含正常的系统调度波动。整机 CPU 列按百分比表示，差值为百分点，和应用进程消耗的 CPU 时间不同。小样本能说明本机此次测试的代价和收益，无法证明每台机器的还原速度。

## 前台翻页和启动

[前台翻页记录](./preview17-active.json)使用 1184 × 761、设备像素比 1 的仿真视口。按顺序打开四张原图，再依次往返六步。两版各一次预热及四次正式运行，每次都使用独立配置。每一步等待两个动画帧回调并截取中心区域，检查文件 ID、尺寸和非空画面。首次查看和回看分别合并各自的 16 次和 24 次操作，其余各行按整轮取中位数。

| 项目 | Preview 16 | Preview 17 |
| --- | ---: | ---: |
| 首次查看，ms | 275.150 | 275.165 |
| 回看，ms | 73.955 | 72.925 |
| 回看超过 150 ms 的次数 | 4 / 24 | 4 / 24 |
| 十步用时合计，ms | 1,673.425 | 1,661.305 |
| 任务 CPU 时间，ms | 3,085.94 | 2,968.75 |
| 峰值专用内存，MB | 862.75 | 850.80 |
| 退出查看器 500 ms 后专用内存，MB | 608.59 | 579.14 |
| 整机 CPU 占用率 | 41.40% | 32.45% |

任务 CPU 时间按进程树统计，从图库就绪到退出查看器后 500 ms，可跨多个核心累加。两端前台翻页数据接近，整机负载不同，不能把这次 CPU 和内存差异归功于最小化策略。之前[长序列测试](./PREVIEW16.md)中前台翻页的 CPU 和内存差距仍待解决。

[启动与退出记录](./preview17-startup.json)使用默认窗口和四张合成小图。每版五组配置，每组新建启动一次，用同一配置重新启动一次。各去掉首组预热，下面分别列出四组中位数，单位为 ms。新配置不代表系统冷启动。

| 项目 | 新配置 16 → 17 | 同一配置再开 16 → 17 |
| --- | ---: | ---: |
| 四图解码完成 | 501.10 → 494.40 | 501.95 → 488.80 |
| 再经过两次动画帧回调 | 601.20 → 570.35 | 592.60 → 573.25 |
| 测试端收到截图 | 744.70 → 754.53 | 749.74 → 718.46 |
| 首次打开小图 | 27.30 → 29.60 | 27.10 → 27.00 |
| 请求关闭至宿主退出 | 33.51 → 33.13 | 33.24 → 32.23 |
| 请求关闭至所跟踪的进程全部退出 | 183.85 → 182.73 | 183.71 → 180.06 |

启动前三项均从进程创建算起。截图包含传输开销。新配置收到截图的配对差中位数约 +15 ms，重新打开约 −31 ms。启动时间没有稳定的单向变化。20 次启动均通过四种颜色和每次 12 步的图片 ID、分辨率核验。退出以发送系统关闭消息后进程句柄发出信号为准，未覆盖运行中任务的强制中止。

## 最小化时的页面判断与窗口回归

[行为记录](./preview17-behavior.json)来自独立测试配置。测试页临时记录实际的图库查询和排除条件查询，不改变查询结果。下表时间从发送系统最小化命令前算起。每次还原 220 ms 后再次核对，没有新增查询。

| 同一窗口的操作顺序 | 最小化时长 | 查询图库 | 命中排除条件 |
| --- | ---: | ---: | --- |
| 短暂切换 | 1.65 秒 | 无 | 未检查 |
| 还原后再次短暂切换 | 1.95 秒 | 无 | 未检查 |
| 图库 | 4.2 秒 | 3,014 ms | 否 |
| 原图查看器 | 4.2 秒 | 3,020 ms | 是 |
| 快捷键帮助 | 4.2 秒 | 3,022 ms | 是 |

两次短暂最小化合计超过三秒，但没有触发上一次的延迟查询。查看器和帮助弹窗还原后状态保持。这个检查能确认页面判断，无法单独证明 WebView2 接受了内存请求。内存变化见前述实测。

标题栏最大化、还原、最小化、进度通知、防休眠请求的获取和交还、设置保存、重开和写入失败后的恢复均通过。另在私有图片服务记录响应，连续启动六次，每次均收到四张不同的缩略图，测试图库完整。

## 安装验收

[隔离安装记录](./preview17-install.json)使用已安装的 WebView2 158.0.4370.61。实装包含 442 个程序文件和 84,928 字节的卸载器。文件分配空间合计 101,102,808 字节，未计目录和文件系统元数据。相比 Preview 16，安装包增加 1,151 字节，程序文件合计增加 8,704 字节。

- 静默首装后读回四图、收藏、浅色主题和电源保护设置，再卸载。另从 Preview 16 升级到 17，写入四星评分，再回退至 16。原有图片 ID、收藏、设置和新增评分在回退后仍可读。四次安装均逐文件匹配独立解包清单，两次卸载均清除了测试注册项。
- 仅宿主文件发生变化。其余 441 个程序文件相同，包括 440 个后端文件。打包的四项前端资源与上版一致。Windows 资源区起始相对虚拟地址变化 4,096 字节，十项资源的内容一致。
- Rust release 测试 8 项通过、0 项失败、3 项默认忽略。新增用例覆盖重复窗口事件、迟到的图库回复以及恢复正常内存目标失败后的重试。核对后端输入后沿用[此前通过的 295 项后端测试](./preview15-backend-tests.json)，本次没有重跑该套件。

## 为什么跳过原图

使用[低内存模式的初版改动](./preview17-immediate.patch)验证最小化后立即调整 WebView2 内存目标的效果。[构建记录](./preview17-trial-build.json)保留两次尝试。第一份产物复用了依赖预热时的错误构建脚本记录，缺失 Windows 资源，原生测试也未能启动。清除同名宿主缓存并重新编译后，第二份产物的 7 个图标、图标组、版本和清单与 Preview 16 一致，Rust release 测试 5 项通过、3 项默认跳过。仅用第二份安装包解出的程序做以下实验。该包未安装、未发布。

[初版对照](./preview17-immediate.json)在主窗口最小化时立即向 WebView2 请求低内存模式，还原时恢复正常模式。原图组最小化 15 秒，四对正式样本。图库组最小化 6 秒，三对正式样本。每组另有一对预热。下面各列独立求中位数。

| 场景 | 专用内存，16 → 初版 | 工作集之和，16 → 初版 | 还原到截图核验，16 → 初版 |
| --- | ---: | ---: | ---: |
| 原图 100% | 771.28 → 639.55 MB | 843.75 → 450.72 MB | 57.225 → 261.575 ms |
| 图库 | 766.85 → 649.35 MB | 783.17 → 464.86 MB | 52.19 → 71.74 ms |

原图四组还原都更慢，配对差中位数为 +203.855 ms。系统报告窗口已还原的中位用时仅从 18.29 变为 18.56 ms，延迟主要发生在之后。图库组配对差中位数为 +19.55 ms。两组的等待时间不同，不能仅凭此表断定页面类型是唯一变量。

原图第四对的候选在后续快速切换中等系统最小化超时，未产生完整记录。保留失败说明和未配对基线，使用新配置重测这对并计入四对汇总。图库准备阶段第一张 JPEG 缩略图对比度低，截图在最小化前就未通过非空检查，改为核对同一张正方形 PNG 缩略图后重新开始，两端阈值一致。

## 绘制后端和窗口缩放

[绘制诊断](./preview17-compositor.json)使用 Preview 16 和 Electron 0.2.28，在五组条件下分别轮换三种配置。每组剔除一次预热，随后测三轮。用浏览器 `SystemInfo.getInfo` 核对每个进程的实际状态。两端均在同一块显卡上开启 GPU 合成和光栅化。此机 WebView2 使用 GraphiteDawnD3D11，Electron 使用 GaneshGL。第三种配置对同一 Preview 16 私有进程临时传入 Chromium 的 [`--disable-skia-graphite` 开关](https://chromium.googlesource.com/chromium/src/gpu/+/refs/heads/main/config/gpu_switches.cc)，核对后端已变为 GaneshGL。按[微软对 WebView2 浏览器开关的说明](https://learn.microsoft.com/microsoft-edge/webview2/concepts/webview-features-flags)，此开关仅用于诊断，未加入应用、安装包、注册表或用户环境。

下表是中位数，单位为十进制 MB。每格左侧是整轮进程树专用内存峰值，右侧是关闭查看器 500 ms 后 GPU 进程的专用内存。后者不代表显存。窗口尺寸用 CSS 像素表示。

| 视口和操作 | Electron | Preview 16 | Preview 16 临时切换后端 |
| --- | ---: | ---: | ---: |
| 1184 × 761，像素比 1，四图 | 777 / 261 | 828 / 351 | 770 / 309 |
| 1184 × 761，像素比 1，十二图 | 930 / 440 | 1,135 / 680 | 1,040 / 544 |
| 1600 × 1000，像素比 1，十二图 | 1,018 / 519 | 1,484 / 1,009 | 1,377 / 966 |
| 默认窗口，四图 | 842 / 355 | 1,444 / 763 | 1,288 / 552 |
| 默认窗口，十二图 | 998 / 521 | 1,589 / 1,065 | 1,342 / 988 |

默认窗口均报告 1600 × 1000。此机 WebView2 的设备像素比为 1.5，Electron 为 1。默认窗口下中心裁剪区域均为 128 × 128 CSS 像素，实际返回分别为 192 × 192 和 128 × 128 像素。固定 CSS 尺寸后以浏览器仿真控制像素比，但原生窗口本身未缩放。统一视口后仍可见差距。切换后端使上述五组的峰值中位数下降，仍未追平 Electron 的长序列内存。负载差异、浏览器版本和原生窗口差异均可能影响数据，无法把差值归因于单一因素。

四图测试按顺序查看两张 JPEG、两张 PNG，随后反向、正向各三步。十二图测试包含相同的四种内容，每种三份独立文件，正向打开 12 张后依次返回第一张。每步检查原图 ID、分辨率、两个动画帧回调和中心截图的非空像素。60 次启动的 1,068 次检查都在第一张截图通过。这只排除了空白区域，无法证明两个绘制后端的所有像素一致。

[内存分类诊断](./preview17-resources.json)另起进程，在十二个文件往返、回到图库并等待 500 ms 后取样。每个视口每版测两次，第二次按相反顺序运行。通过 Chromium 内存跟踪接口取 GPU 进程第一份详细样本，只保存指定类别的汇总。以下是两次测量的中位数，单位为 MB。

| 视口和绘制后端 | Skia 图形资源 | 图片等传输缓存 | 传输内存 | GPU 进程专用内存 |
| --- | ---: | ---: | ---: | ---: |
| 1184 × 761，Electron | 284.48 | 263.81 | 26.61 | 443.51 |
| 1184 × 761，Preview 16 | 553.95 | 261.46 | 53.87 | 728.10 |
| 1184 × 761，Preview 16 临时切换后端 | 349.36 | 258.67 | 50.72 | 551.88 |
| 默认窗口，Electron | 321.80 | 253.46 | 41.29 | 518.90 |
| 默认窗口，Preview 16 | 606.31 | 258.35 | 95.81 | 1,067.41 |
| 默认窗口，Preview 16 临时切换后端 | 391.26 | 258.35 | 70.65 | 1,017.90 |

三种配置的传输缓存接近。切换后端时 Skia 图形资源计数在两个视口都下降。各项统计范围可能重叠，不能相加，也不能用一个类别的差值直接解释进程私有内存的变化。采集发生在前台图库，和前文的最小化测试条件不同。

## 复测

依[实验说明](./README.md)准备 Windows x64、Python 依赖和全新测试目录。下例在本目录运行，各版本单独解包。工作目录必须与日常用户配置分离，所有截图在内存中处理。下例中 `$trial` 是从 Preview 16 对应的提交 `993c355` 新建私有副本，在仓库根运行 `git apply` 应用本目录的 `preview17-immediate.patch`，再按[试验构建记录](./preview17-trial-build.json)生成的初版。重新生成时以原始输入和命令为准，安装包字节可能随构建环境改变。

```powershell
$before = 'C:\test\p16\image-finder-tauri-probe.exe'
$trial = 'C:\test\trial\image-finder-tauri-probe.exe'
$after = 'C:\test\p17\image-finder-tauri-probe.exe'
$electron = 'C:\test\electron\Image Finder.exe'
$installer = 'C:\test\Image-Finder-Tauri-Preview17-0.2.28-x64.exe'
$node = 'C:\test\p16\backend\node.exe'
& $node ..\windows-shared-runtime\seed.mjs C:\test\small
& $node ..\windows-shared-runtime\seed.mjs C:\test\large --large
& $node ..\windows-shared-runtime\seed.mjs C:\test\long --large-walk

python -B viewer_compositor_check.py --tauri $before --electron $electron --seed C:\test\long --out C:\test\fixed
python -B viewer_compositor_check.py --tauri $before --electron $electron --seed C:\test\large --short --out C:\test\fixedShort
python -B viewer_compositor_check.py --tauri $before --electron $electron --seed C:\test\long --native --reverse --out C:\test\native
python -B viewer_compositor_check.py --tauri $before --electron $electron --seed C:\test\large --native --reverse --short --out C:\test\nativeShort
python -B viewer_compositor_check.py --tauri $before --electron $electron --seed C:\test\long --match-css --out C:\test\matched
python -B viewer_gpu_resources.py --tauri $before --electron $electron --seed C:\test\long --out C:\test\resources
python -B viewer_gpu_resources.py --tauri $before --electron $electron --seed C:\test\long --native --out C:\test\nativeResources

python -B viewer_minimize_check.py --baseline $before --candidate $trial --seed C:\test\long --idle 15 --pairs 4 --out C:\test\trialImages
# 仅原图第 4 对未完成时重测该对。保留原基线作记录，不计入汇总。
# 将本次的两条 pair=0 改记为 pair=4、retry=true，计入正式样本。
python -B viewer_minimize_check.py --baseline $before --candidate $trial --seed C:\test\long --idle 15 --pairs 0 --out C:\test\trialRetry
python -B viewer_minimize_check.py --baseline $before --candidate $trial --seed C:\test\long --idle 6 --gallery --pairs 3 --out C:\test\trialGallery
# 首轮图库复现时不加 --settle。下列两项正式复测统一使用 0.3 秒。
python -B viewer_minimize_check.py --baseline $before --candidate $after --settle 0.3 --seed C:\test\long --idle 8 --pairs 4 --out C:\test\images
python -B viewer_minimize_check.py --baseline $before --candidate $after --settle 0.3 --seed C:\test\long --idle 8 --gallery --pairs 4 --out C:\test\gallery
python -B viewer_minimize_race.py --tauri $after --seed C:\test\small --out C:\test\race
python -B desktop_check.py --exe $after --seed C:\test\small --out C:\test\desktop
python -B rapid_reopen_check.py --exe $after --seed C:\test\small --count 6 --out C:\test\rapid
python -B viewer_frame_check.py --baseline $before --candidate $after --seed C:\test\large --pairs 4 --out C:\test\active
python -B small_lifecycle.py --seed C:\test\small --tauri $after --baseline-tauri $before --installer $installer --pairs 4 --native-viewport --trace --out C:\test\starts
```
