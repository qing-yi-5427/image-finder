# Windows x64 · Tauri Preview 14

## 交付范围

在已有系统 WebView2 的 Windows x64 机器上，这个 Rust/Tauri 样机的安装包比 Electron 0.2.28 小 **71.21%**，程序文件小 **74.20%**。两者均保留 React 界面。样机通过独立 Node 进程运行图库、图片处理及任务服务。本次优化位于前端和查询服务，Rust 宿主源码没有改动。

| 项目 | Electron 0.2.28 | Preview 13 | Preview 14 |
| --- | ---: | ---: | ---: |
| 应用安装包 | 97,900,389 B | 28,181,520 B | 28,180,795 B |
| 程序文件总长 | 388,307,731 B | 100,164,077 B | 100,164,216 B |
| 实装目录含卸载器 | — | 100,249,005 B | 100,249,144 B |

两版实装均为 443 个文件，含 84,928 B 卸载器，文件分配量均为 101,094,616 B。安装包减少 725 B，实装增加 139 B。442 个程序文件中 439 个逐字节相同，变更的是嵌入界面的宿主、编译后的图库服务和对应源码映射。[安装、文件校验与回退记录](./preview14-install.json)中列出源码及二进制摘要。安装包 SHA-256 为 `6823256bdccdc0724024f8923550d1f2378c8fb9084ab015086022661a351757`。

以上口径均不含用户数据、可选模型及系统共享运行时。若全新电脑缺少 WebView2 且必须离线安装，另带[已核验的 x64 运行时](./webview-prerequisite-measurements.json)后总计 **322,847,771 B**，未达减重 70%。无 WebView2 的首次启动、跨应用真实粘贴、系统默认查看器和真实账号流程仍待验收。样机使用独立标识，日常程序和剪贴板没有参与测试。参见[迁移说明](./PROFILE-IMPORT.md)。

## 缩略图加载

- [图库](../../renderer/Gallery.tsx)对虚拟窗口中已有缩略图键的卡片立即发起加载。窗口外的文件不会因此挂载。还没有键的卡片保留懒加载，避免提前触发大量生成。键存在但文件已丢失时，访问仍会触发重建。原图和其他位置的[图片组件](../../renderer/Art.tsx)沿用原有默认行为。宽、高、滚动位置都相同时保留原视口状态。
- [图库服务](../../src/core/service.ts)按实例首次使用时准备一次查询语句。每次请求仍查询当前可见记录并检查磁盘文件，不缓存结果。[新增用例](../../tests/service.test.ts)覆盖换键、隐藏路径、回滚、恢复备份和清缓存。旧实现准备 13 次，新实现 1 次。

## 滚动测量

在隔离 Windows 桌面上轮换三个宿主，使用同一批已索引的 120 张不同 WebP，共 5,557,372 B。窗口为 1600 × 1000，缩放 1。每轮从顶部开始，随后按可见高度的 85% 逐步向下，共 8 个位置。每步等待两次动画帧回调并逐项核验可见图的 ID、键、宽高和解码。所有轮次都覆盖 120 项。表内为毫秒中位数，含浏览器自动化开销，未测量物理屏幕刷新。

| 场景 | Electron | Preview 13 | Preview 14 |
| --- | ---: | ---: | ---: |
| 新配置，列表就绪后首屏检查 | 81.60 | 148.40 | 127.55 |
| 新配置，从列表就绪滚到底 | 277.69 | 412.66 | 413.42 |
| 新配置，从进程创建到滚完 | 930.39 | 898.95 | 890.80 |
| 新配置，启动及滚动进程树 CPU | 2,156.25 | 3,164.06 | 3,226.56 |
| 重开同一配置，从列表就绪滚到底 | 272.79 | 436.15 | 402.01 |
| 重开同一配置，从进程创建到滚完 | 960.98 | 922.70 | 914.62 |
| 首屏加载后再等 500 ms，滚动用时 | 187.27 | 189.42 | 166.83 |
| 同上，只计滚动的进程树 CPU | 671.88 | 765.63 | 742.19 |

[新配置](./preview14-scroll.json)分两批各 6 轮，每批剔除预热。首屏检查的配对差中位数为 −21.75 ms，12 轮有 8 轮更快。滚完整页的两版中位数相差不到 1 ms，进程创建到滚完各有 6 轮更快。与 Electron 相比，样机较早取得列表，但列表就绪后还要多花约 136 ms 滚完。启动和滚动合计 CPU 时间高约 50%。Preview 14 的 WebView2 GPU 进程、浏览器进程和 Rust 宿主分别用时 922、758 和 109 ms。各进程中位数不可直接相加。三组整机 CPU 占用中位数依表头顺序为 34.2%、40.2% 和 45.7%。

[重开](./preview14-reopen.json)让每个宿主沿用各自预热时的独立配置。6 轮中有 5 轮的列表滚动更快，配对差中位数为 −21.73 ms。从启动到滚完的配对差中位数约 +0.56 ms，双方各快 3 轮。

[首屏稳定后](./preview14-settled.json)等已挂载图片加载完，再等 500 ms，只计算此后的滚动与 CPU 时间。两批共 12 轮，Preview 14 比 Preview 13 快 12 轮，比 Electron 快 11 轮。相对 Preview 13，滚动耗时中位数下降 11.9%，配对差中位数为 −24.64 ms。此时 CPU 时间仍高于 Electron 约 10.5%。三组整机负载中位数为 25.8%、31.7% 和 29.1%。

## 加载时序和跳页

[分段诊断](./preview14-stages.json)只在两份临时程序副本上增加响应时序头和查询记录，未用于上表计时。首屏初次挂载 30 张，实际可见 20 张。相对于滚动脚本开始时刻，首个请求开始的中位数从提前 3.5 ms 变为提前 23.3 ms，首屏最后一个响应从开始后 43.1 ms 变为 16.6 ms。两版每轮均记录到 120 个不同请求。两版都查询了两次第 0 页，第二次服务端用时约 1–1.4 ms，暂保留这次数据复核。

[跳页试验](./preview14-jump.json)在首屏 21 张可见图均未加载完成时，直接跳到中间或底部，再往返共六个位置。含预热共 20 次启动，120 次截图，2,720 项可见图检查，每轮 109 个不同请求，无重复、取消或错误。截图裁块用于检查非空，文件身份、缩略图键和尺寸另行核对。每个起点剔除预热后测 4 对。首跳至可见图解码并再过两帧的中位数，中段为 222.60 → 211.90 ms，底部为 218.65 → 220.20 ms。底部配对差中位数 +17.55 ms，2 快 2 慢，尚无一致改善。

## 其他验收

[小图库](./preview14-startup.json)在默认窗口做 28 次启动，每次检查截图的四个色块和 12 次原图查看。每组 6 对正式样本中新配置四图解码从 474.5 降到 446.0 ms，重开从 496.9 降到 446.35 ms。等两次动画帧回调后，新配置为 602.75 → 612.65 ms，重开为 613.20 → 558.75 ms。新版本测试期间整机负载更低，不能将全部差值归因于代码。

[密集图库](./preview14-cards.json)渲染 187 张卡片，每次切换单选仍只构造两次缩略图地址。3 对样本中，96 次切换中位数从 58.8 增到 63.9 ms，平均每次约多 0.05 ms。多选、菜单、收藏撤销和查看器导航通过。拖拽只核验传输前的文件 ID。

[大图翻页](./preview14-large.json)每轮打开四张 18–53 MB 的合成原图，再回看六次。两批各测 6 轮，按操作统计解码中位数。CPU 时间从缩略图就绪后的查看器测试开始，统计到关闭查看器后 500 ms。峰值专用内存按各进程在同一采样点的总量计算。

| 中位数 | Electron | Preview 13 | Preview 14 |
| --- | ---: | ---: | ---: |
| 首看 | 277.45 ms | 181.55 ms | 184.40 ms |
| 回看 | 136.75 ms | 33.85 ms | 38.15 ms |
| 进程树 CPU | 2,968.76 ms | 3,046.88 ms | 3,414.06 ms |
| 峰值专用内存 | 1,539 MB | 1,374 MB | 1,378 MB |

与 Preview 13 相比，回看 72 次中超过 100 ms 的次数从 24 增至 31。CPU 时间中位数增加 12.1%，逐轮配对差中位数为 +140.63 ms。若从进程启动计起，到关闭查看器后 500 ms，配对差中位数仍有 +101.56 ms。

[另测等 500 ms 再看图](./preview14-large-settled.json)，6 轮中两版的整机 CPU 占用中位数分别为 71.9% 和 73.8%，单轮最高 99%。Preview 13 → 14 的首看为 260.65 → 224.10 ms，回看为 202.70 → 204.15 ms，进程树 CPU 时间为 4,617 → 5,391 ms，6 轮有 5 轮升高。延后计时仍观察到额外开销。整机负载与前两批不同，这组单列，不能确定原因。高负载下 Electron 回看中位数为 172.70 ms，快于两个样机。大图 CPU 开销仍是性能验收的未通过项。

[图片协议回归](./preview14-protocol.json)检查范围请求、条件请求、24 路并发、8 路取消和端口释放。在传输途中增大文件仍只发送原定的 53,166,296 B，截短则在收到 26,583,148 B 后断开。

[行为回归](./preview14-behavior.json)覆盖 8 次连续重开、13 组收藏与撤销、7 组逐像素相同的作品导航截图。另在四图私有目录测试有效缓存、已驱逐且无键、键在但文件丢失、文件损坏。两种缺失项均自动重建。损坏项显示重试入口，在测试脚本还原该文件后点击重试即可显示。退出后四个文件哈希、数据库键和一致性检查通过。

[测试记录](./preview14-backend-tests.json)中后端 295 项全过，Rust release 5 项通过，3 项默认跳过。隔离实装覆盖首装、Preview 13 → 14 → 13 和两次卸载。图库、收藏、主题、防休眠及新写入的评分均保留，两次卸载均未留下实验安装目录或注册项。

## 复测

使用 [README](./README.md) 所列依赖，在本目录下运行。示例假设 C:\test 已有三个完整解包目录和待测安装包。所有种子与输出路径必须为新的独立路径。两批测试各使用自己的输出目录。程序均从其原有目录启动，只有分段诊断与连续重开脚本会另建带记录的私有副本。

```powershell
$old = 'C:\test\p13\image-finder-tauri-probe.exe'
$new = 'C:\test\p14\image-finder-tauri-probe.exe'
$electron = 'C:\test\electron\Image Finder.exe'
$node = 'C:\test\p13\backend\node.exe'
$installer = 'C:\test\Image-Finder-Tauri-Preview14-0.2.28-x64.exe'
& $node ..\windows-shared-runtime\seed.mjs C:\test\small
& $node ..\windows-shared-runtime\seed.mjs C:\test\scroll --scroll
& $node ..\windows-shared-runtime\seed.mjs C:\test\large --large
foreach ($batch in 1, 2) {
    python -B thumbnail_scroll_check.py --seed C:\test\scroll --baseline $old --candidate $new --electron $electron --out "C:\test\walk$batch"
    python -B thumbnail_scroll_check.py --seed C:\test\scroll --baseline $old --candidate $new --electron $electron --out "C:\test\settled$batch" --settled
    python -B large_gallery.py --seed C:\test\large --electron $electron --stream $old --candidate $new --pairs 6 --out "C:\test\flips$batch"
}
python -B thumbnail_scroll_check.py --seed C:\test\scroll --baseline $old --candidate $new --electron $electron --out C:\test\reopen --reopen
python -B large_gallery.py --seed C:\test\large --electron $electron --stream $old --candidate $new --pairs 6 --out C:\test\flipsettled --settled
python -B thumbnail_jump_check.py --seed C:\test\scroll --baseline $old --candidate $new --out C:\test\jump --pairs 4
python -B thumbnail_stages.py --seed C:\test\scroll --baseline $old --candidate $new --out C:\test\stages --pairs 6
python -B thumbnail_repair_check.py --seed C:\test\small --baseline $old --candidate $new --out C:\test\repair
python -B small_lifecycle.py --seed C:\test\small --tauri $new --baseline-tauri $old --installer $installer --pairs 6 --native-viewport --trace --out C:\test\starts
python -B gallery_card_check.py --baseline $old --candidate $new --pairs 3 --out C:\test\cards
python -B rapid_reopen_check.py --exe $new --seed C:\test\small --out C:\test\rapid --count 8
python -B gallery_artwork_check.py --baseline $old --candidate $new --seed C:\test\small --out C:\test\artwork
python -B favorite_snapshot_check.py --exe $new --seed C:\test\small --out C:\test\favorites --expect optimized
python -B media_check.py $new C:\test\large C:\test\protocol --check-resize
```
