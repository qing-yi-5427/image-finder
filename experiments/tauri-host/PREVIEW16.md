# Windows x64 · Tauri Preview 16

## 交付和使用范围

系统已有 WebView2 时，x64 应用安装包比 Electron 0.2.28 小 **71.21%**，程序文件小 **74.20%**。仍使用系统 WebView2、Rust 宿主、React 界面和独立 Node 服务。以下数字均为文件长度，排除用户数据及可选模型。

| 对象 | Electron 0.2.28 | Preview 15 | Preview 16 |
| --- | ---: | ---: | ---: |
| 应用安装包 | 97,900,389 B | 28,186,037 B | 28,187,559 B |
| 程序文件 | 388,307,731 B | 100,167,379 B | 100,167,891 B |
| 实装目录含卸载器 | — | 100,252,307 B | 100,252,819 B |

[安装验收记录](./preview16-install.json)中的安装包 SHA-256 为 `35b60c6427f3c57a5b3af0bf9aebaa7275ff9de15cb667a80b0e735d7a8709fd`。442 个程序文件中仅宿主增加 512 B，其他 441 个文件和四个内嵌 UI 资源一致。若无 WebView2 且必须完全离线，另带[已核对的独立运行时](./webview-prerequisite-measurements.json)合计 322,854,535 B，未达到减重 70% 的目标。

## 为什么调整保留时机

[Preview 15](./PREVIEW15.md)在四图往返时减少了重复解码，但浏览 12 个文件后一路返回时，三轮峰值专用内存中位数比 Preview 14 多 132.36 MB。这个差值在不同轮次有波动。

[进程内存对照](./preview16-memory.json)对比了 Preview 14、Preview 15 和仅在诊断时跳过额外图像对象地址赋值的 Preview 15。后一项保留文件核验、正在显示的原图以及浏览器自身的缓存。每种条件剔除一次预热，随后三轮轮换顺序。下表用十进制 MB，均为整轮指标的中位数。专用内存按样本时刻汇总实测进程，GPU 进程一栏是该进程的专用内存，不能视为显存用量。

| 操作和指标 | Preview 14 | Preview 15 | Preview 15 不给额外对象赋图 |
| --- | ---: | ---: | ---: |
| 四图 10 次截图用时之和 | 2,078 ms | 1,589 ms | 2,130 ms |
| 四图峰值 | 999.6 MB | 953.8 MB | 987.2 MB |
| 十二图峰值 | 1,282.2 MB | 1,306.9 MB | 1,215.3 MB |
| 十二图关闭后渲染进程 | 119.9 MB | 150.4 MB | 88.4 MB |
| 十二图关闭后 GPU 进程 | 740.0 MB | 736.2 MB | 743.8 MB |

十二图表格取第二批。第一批的整机 CPU 占用中位数为 92.0% 至 99.5%，最长采样间隔超过 400 ms，三组峰值分别为 1,103.2、1,124.4 和 1,148.1 MB。保留了两批记录。第二批整机 CPU 占用中位数为 39.9% 至 50.4%。额外引用能否减少峰值随路径和负载变化，不宜把某次峰值差全部归因于它。逐步峰值只统计点击到截图核对结束，整轮还包括关闭及其后的 500 ms。

### 策略

仅修改[宿主内嵌脚本](./src/bridge.js)。沿用上版的文件版本核验及数量、字节和像素上限。短距离来回查看仍立即保留。连续看到第五个不同地址时，清空额外图像引用、暂停保留，只跟踪最近四个地址。第一次回到其中一个地址时重新计数。在新的四个地址范围内再次遇到重复，才恢复保留。若又连续出现五个不同地址，重新暂停。因此一路向前又一路后退的长序列不再为反向过程额外保留图像。

按完整地址识别，重试和文件版本变化可能让同一文件按新地址处理。关闭查看器或最后一张符合条件的原图加载完成 5 秒后重置状态。五秒计时和数量上限只约束脚本保留的额外引用，WebView2 仍可能持有底层资源。

## 用实装包对照

从三份安装包独立解包。各端使用同一批合成图、单独的预建图库和浏览器配置。每次启动均在隔离的 Windows 桌面，视口为 1184 × 761、缩放 1。长、短序列分别各跑两批。每批每版剔除一次预热，随后轮换三个宿主跑六轮。第二批按相反的程序顺序轮换，合计 12 轮，六种宿主排列各出现两次。一次操作从触发打开或翻页开始，等待原图加载和两个动画帧回调后，截取合成表面中心 128 × 128 像素检查亮度和变化范围。逐步核对图库 ID、原始分辨率和操作顺序。截图只能排查空白，不能证明所有像素一致。用时包含自动化和截图往返。

首次与回看分别汇总相应操作取中位数，时间合计、CPU 和内存先按轮统计，再取中位数。图库缩略图就绪后开始测量，关闭查看器 500 ms 后结束。CPU 时间为同一组进程的用户和内核时间之和。专用内存采样目标间隔为 18 ms，逐次合计后取峰值。各项中位数不能直接相加。

### 先后查看十二个文件，随后原路返回

[长序列记录](./preview16-long.json)使用四种原图内容，每种三份独立文件及图库记录。每轮共 23 步，12 轮每版共 144 次首次查看和 132 次回看。

| 中位数 | Electron | Preview 15 | Preview 16 |
| --- | ---: | ---: | ---: |
| 首次查看 | 218.82 ms | 254.84 ms | 254.06 ms |
| 回看 | 198.65 ms | 211.02 ms | 204.14 ms |
| 23 次操作合计 | 4,821.87 ms | 5,485.46 ms | 5,304.24 ms |
| 进程树 CPU 时间 | 6,710.94 ms | 9,148.44 ms | 8,804.68 ms |
| 峰值专用内存 | 873.13 MB | 1,214.28 MB | 1,134.10 MB |
| 关闭后专用内存 | 772.39 MB | 912.34 MB | 919.97 MB |
| 关闭后渲染进程 | 102.33 MB | 66.97 MB | 81.51 MB |
| 关闭后 GPU 进程 | 440.03 MB | 685.51 MB | 680.09 MB |
| 整机 CPU 占用 | 51.45% | 46.40% | 55.95% |

对照 Preview 15，每批各有 5 轮峰值更低。合计 12 轮，峰值中位数下降 80.17 MB（约 6.6%），同轮配对差的中位数为 −77.58 MB。关闭后专用内存中位数反而多 7.62 MB，配对中有六次更低，未观察到稳定的关闭后收益。

| 每批六轮 | 整机 CPU 中位数，15 → 16 | 23 次合计，15 → 16 | 进程树 CPU 时间，15 → 16 | 峰值，15 → 16 |
| --- | ---: | ---: | ---: | ---: |
| 第一批 | 33.25% → 37.05% | 5,090.09 → 5,093.29 ms | 8,171.88 → 8,382.82 ms | 1,275.76 → 1,162.98 MB |
| 第二批 | 75.20% → 70.25% | 5,737.52 → 5,530.43 ms | 9,726.56 → 9,351.56 ms | 1,177.54 → 1,104.65 MB |

第二批的首轮两版整机 CPU 均超过 99%，各自耗时超过 20 秒。包含这轮在内，Preview 16 在 12 轮中有六轮用时更短，六轮 CPU 时间更低。配对差中位数分别为 −111.57 ms 和 −23.44 ms。两批速度变化方向不同，无法确认稳定的速度收益。

对照 Electron，Preview 16 的 23 次合计用时在 11 轮更长，配对差中位数为 +452.56 ms，平均到每步约 20 ms。进程树 CPU 时间、峰值和关闭后专用内存每轮都较高。

### 在四张大图之间连续切换

[短序列记录](./preview16-frames.json)使用两张 JPEG 和两张 PNG。每轮首次查看四张，随后反向、正向各三步。12 轮每版共 48 次首次查看和 72 次回看。

| 中位数 | Electron | Preview 15 | Preview 16 |
| --- | ---: | ---: | ---: |
| 首次查看 | 208.57 ms | 279.38 ms | 279.30 ms |
| 回看 | 179.07 ms | 74.55 ms | 79.00 ms |
| 10 次操作合计 | 1,779.71 ms | 1,715.62 ms | 1,727.14 ms |
| 进程树 CPU 时间 | 2,492.19 ms | 3,031.26 ms | 3,132.81 ms |
| 峰值专用内存 | 780.19 MB | 888.08 MB | 846.22 MB |
| 关闭后专用内存 | 569.16 MB | 613.46 MB | 616.47 MB |
| 整机 CPU 占用 | 35.45% | 41.65% | 43.85% |

短序列中，Preview 16 相比 Preview 15 首次查看中位数减少 0.08 ms，回看增加 4.45 ms，十次合计增加 11.52 ms。同轮用时有六次更低，配对差中位数为 +17.80 ms。第一批十次合计中位数由 1,667.70 降至 1,650.07 ms，第二批由 1,743.82 升至 1,783.59 ms。进程树 CPU 时间中位数增加约 3.4%，12 轮中有八轮更高。两批都没有触发长序列的暂停条件，这组数据不支持承诺完全无损。

相比 Electron，Preview 16 首次查看慢约 71 ms，回看快约 100 ms，十次合计有七轮更快。长短序列每一步均在第一张裁剪截图通过非空检查。

### 保持图库开启，重复三轮

[重复查看和空闲记录](./preview16-cycles.json)在每个版本各启动一次，保持同一组进程，连续进行三轮 12 张原图往返。逐步核对 ID、分辨率和非空截图。每轮返回图库 500 ms 后取样。第三轮后再空闲 5 秒和 15 秒。未主动触发垃圾回收。

| 进程树专用内存 | Electron | Preview 15 | Preview 16 |
| --- | ---: | ---: | ---: |
| 第一轮后 | 759.5 MB | 921.2 MB | 878.0 MB |
| 第二轮后 | 898.9 MB | 1,293.3 MB | 1,113.0 MB |
| 第三轮后 | 799.0 MB | 1,162.2 MB | 1,174.2 MB |
| 第三轮取样后空闲 5 秒 | 740.5 MB | 871.9 MB | 851.3 MB |
| 第三轮取样后空闲 15 秒 | 684.4 MB | 845.8 MB | 824.4 MB |
| 其中 GPU 进程 | 452.8 MB | 637.5 MB | 617.8 MB |

三端都有回落。Preview 16 仍比 Electron 高 140.0 MB，GPU 进程高 165.0 MB。各版依次运行，这一组未轮换顺序，也未剔除首轮。Preview 16 的整机 CPU 占用在 66.2% 至 94.7% 之间，高于其他两版。这项观察不足以证明稳定的性能差异或排除长期内存增长。

## 首次打开与截图开销

[分段诊断](./preview16-phases.json)在改动前使用 Preview 15 和 Electron，每项预热后各三轮。每组使用新配置和相同的合成原图。比较图库就绪后立即打开、等 500 ms 再打开、在同一段等待期间先截取一次图库区域再打开。等待只用于诊断。各列独立求首张图中位数，单位为毫秒。

| 版本和时机 | 点击至加载回复 | 再等两帧并定位 | 请求及收到截图 | 点击至收到截图 |
| --- | ---: | ---: | ---: | ---: |
| Preview 15 立即打开 | 73.45 | 32.69 | 209.26 | 316.59 |
| Preview 15 等待 | 66.01 | 20.10 | 138.33 | 224.74 |
| Preview 15 等待并预先截图 | 70.11 | 22.24 | 125.21 | 218.22 |
| Electron 立即打开 | 73.19 | 7.14 | 131.01 | 209.11 |
| Electron 等待 | 69.88 | 5.37 | 127.32 | 200.84 |
| Electron 等待并预先截图 | 62.90 | 8.12 | 127.85 | 195.47 |

首次立即打开时，两端加载回复相近，较大的差异在其后。截图往返也会等待尚未完成的绘制工作，单凭这些数据无法分离渲染与传输，更无法推出物理屏幕延迟。

另在 12 文件序列中，截图组关闭查看器 500 ms 后，Preview 15 和 Electron 的 GPU 进程专用内存分别为 683.27 和 442.38 MB。跳过截图，在两次动画帧回调及定位完成后固定等待 80 ms，结果为 677.43 和 438.59 MB。这组未核验画面，只用于观察内存。诊断轮换了测试条件，但宿主顺序未完全平衡，长序列截图组均先跑 Tauri，跳过截图组均先跑 Electron。

## 行为和安装回归

- [额外引用和图片服务](./preview16-guards.json)在独立窗口用弱引用观察额外图像对象。仅此检查主动触发垃圾回收。前七张观察到 1、2、3、3、0、0、0 个额外对象。继续到第十二张，再原路返回，并向前、向后各走一步，18 次均为零。接着向前一步恢复一个。空闲 5.25 秒后和关闭查看器后均归零。服务通过 24 路并发、8 路取消、传输中改变文件大小、条件与范围请求、10 种短读场景等检查。
- [文件改写和晚到回复](./preview16-revision.json)在独立副本真实翻页，观察到 27 次版本核验，两次失败后恢复文件并点击重试都成功。将 PNG 原地改写为绿色纯色图，保持文件标识、大小、修改时间和分辨率不变。旧版本的条件请求被拒绝，画面中心 RGB 由 (127, 127, 126) 变为 (16, 204, 60)。延迟回复没有覆盖新选中的图片或同一图片的新版本。四个文件和数据库完整性均已恢复和核对。
- [构建与安装](./preview16-install.json)在隔离目录首装及 Preview 15 → 16 → 15，保持四条图库记录、收藏、阻眠和亮色主题。Preview 16 改为四星，回退后读回仍为四星。两次卸载均退出成功，实验注册项和目录已清除。实装含 84,928 B 卸载器，共 443 个文件，磁盘分配总量仍为 101,094,616 B。Rust release 测试 5 项通过，3 项默认跳过。核对 Node 可执行文件、后端源码及编译文件、测试源码及编译文件、运行依赖后，沿用[上版的后端 295 项通过记录](./preview15-backend-tests.json)，本轮未重跑该套件。
- 本轮没有替换日常安装。缺少 WebView2 时的首次安装和启动、真实跨应用粘贴、系统默认查看器、真实账号等仍未验收。

## 复测

参照 [README](./README.md) 准备 Windows x64 环境及 Python 依赖。在本目录运行，三个版本分别解包。下例使用全新的测试目录。每次启动都有独立数据、浏览器配置和 Windows 桌面。诊断不使用日常图库、账号或系统剪贴板。

```powershell
$p14 = 'C:\test\p14\image-finder-tauri-probe.exe'
$p15 = 'C:\test\p15\image-finder-tauri-probe.exe'
$p16 = 'C:\test\p16\image-finder-tauri-probe.exe'
$electron = 'C:\test\electron\Image Finder.exe'
$node = 'C:\test\p16\backend\node.exe'
& $node ..\windows-shared-runtime\seed.mjs C:\test\large --large
& $node ..\windows-shared-runtime\seed.mjs C:\test\long --large-walk

python -B viewer_memory_check.py --prior $p14 --current $p15 --seed C:\test\long --out C:\test\diaglong
python -B viewer_memory_check.py --prior $p14 --current $p15 --seed C:\test\long --out C:\test\repeat
python -B viewer_memory_check.py --prior $p14 --current $p15 --seed C:\test\large --short --out C:\test\diaglarge
python -B viewer_phases.py --tauri $p15 --electron $electron --seed C:\test\large --out C:\test\phlarge
python -B viewer_phases.py --tauri $p15 --electron $electron --seed C:\test\long --long --out C:\test\phlong

python -B viewer_frame_check.py --baseline $p15 --candidate $p16 --electron $electron --seed C:\test\long --pairs 6 --long-walk --track-memory --out C:\test\longrun
python -B viewer_frame_check.py --baseline $p15 --candidate $p16 --electron $electron --seed C:\test\long --pairs 6 --long-walk --track-memory --out C:\test\longrun2 --reverse-hosts
python -B viewer_frame_check.py --baseline $p15 --candidate $p16 --electron $electron --seed C:\test\large --pairs 6 --out C:\test\frames
python -B viewer_frame_check.py --baseline $p15 --candidate $p16 --electron $electron --seed C:\test\large --pairs 6 --out C:\test\frames2 --reverse-hosts
python -B viewer_cycles.py --baseline $p15 --candidate $p16 --electron $electron --seed C:\test\long --cycles 3 --out C:\test\cycles
python -B viewer_retention_check.py --tauri $p16 --seed C:\test\long --scan --out C:\test\retain
python -B viewer_revision_check.py --tauri $p16 --seed C:\test\large --out C:\test\revision
python -B media_check.py $p16 C:\test\large C:\test\protocol --check-resize
& $node viewer_guards_check.mjs C:\test\guards C:\test\p16\backend\media-server.mjs
& $node media_read_check.mjs C:\test\read
```
