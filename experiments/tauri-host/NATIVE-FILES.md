# Windows 文件操作与单实例验收

图库右键菜单提供复制文件、复制路径、复制图片、默认打开、定位和移到回收站。Delete 键调用相同的回收操作。拖动图库卡片会拖出当前选中的原文件。详情页打开已绑定作品，搜图队列打开已登记的候选作品。

| 入口 | 宿主行为 | 已验证的范围 |
| --- | --- | --- |
| 复制路径、复制文件 | 原版 FileActions 从图库 ID 解析原始路径，保持顺序并去重，逐项返回错误。路径文本用 CRLF，文件列表用 UTF-16 CF_HDROP。 | 合成图库、部分缺失、原生写入失败回传、Unicode 文本及 Windows DragQueryFileW 对多路径列表的读取。 |
| 复制图片 | 原版 Sharp 解码首帧、应用方向和 sRGB，保留 2500 万像素限制。PNG 通过单次令牌和临时环回连接交给宿主，提供 PNG 与 CF_DIBV5。 | 96 × 64 PNG 从 Node 到 Rust 的原尺寸传输、错误令牌、DIB 的方向、通道顺序和透明像素。 |
| 拖出 | NativeFileDrag 验证整组选中项，Shell IDataObject 提供真实文件，SHDoDragDrop 启动复制拖放。拖动图像使用程序的 32 × 32 图标。 | 图库选中两张图片后，触发卡片的 dragstart。另一进程注册的 Windows IDropTarget 收到 DragEnter 和 Drop，复制两个 Unicode 目录中的原文件，逐项核对 SHA-256。变动原文件、并发请求和 Windows Shell 消费数据对象也有独立用例。 |
| 回收站 | 显示默认取消的原生确认框，确认后重新解析指纹。IFileOperation 在删除前检查回收标记，并在 Windows 确认项目成功后更新 SQLite。 | 从实际图库热键打开确认框、取消、确认期间改文件、去重、缺失项、实际回收、索引缺失标记。从 Windows 回收站只恢复本次合成原件，SHA-256 与回收前一致。 |
| 默认打开、定位 | ShellExecuteExW 选择系统默认关联，SHOpenFolderAndSelectItems 按完整 PIDL 定位原文件。 | 冻结包内的服务把同一图库 ID 解析为正确原图并分别交给 open、reveal。私有进程内嵌的 Windows Explorer 控件选中该原图，读取选区得到唯一的匹配项。默认 Shell 处理器在专用快捷方式用例中生成回执。 |
| 打开作品、打开候选 | 读取对应图库条目或 Sauce 候选，使用正式 boundSourceUrl 生成 Pixiv 链接。 | 用已登记作品和候选得到对应的官方 URL，未绑定或未登记 ID 被拒绝。 |

跨进程拖放使用私有桌面的消息队列。接收程序先完成独立源进程的 COM 对照，再分别接收冻结宿主原生接口和图库卡片投递的原图，每一轮写入单独目录。复现时把程序路径替换为 Preview2 或 Preview3 安装包解出的宿主，为每个版本提供新的输出目录，依次运行。[两个版本的拖放与 Shell 选区记录](native-ole-shell-results.json)

```powershell
python experiments/tauri-host/ole_target_check.py --exe 'D:\test\unpacked\image-finder-tauri-probe.exe' --out D:\test\new-ole-check
```

这台机器的普通桌面共享窗口站剪贴板。支持的 8 种图片扩展名均由 AppX 的 DelegateExecute 代理打开。SHOpenFolderAndSelectItems 接受项目 PIDL，不能指定试验窗体或桌面。真实系统剪贴板跨应用粘贴、用户物理鼠标操作、该函数拉起的 Explorer 窗口，以及默认图片查看器和浏览器的可见界面仍待专用 Windows 会话验收。[Windows 窗口站](https://learn.microsoft.com/en-us/windows/win32/winstation/window-stations) · [SHOpenFolderAndSelectItems 参数](https://learn.microsoft.com/en-us/windows/win32/api/shlobj_core/nf-shlobj_core-shopenfolderandselectitems)

## 单实例

在打开 SQLite 和启动 Node 前，宿主解析 profile 与 catalog 的物理目录，根据大小写归一后的规范路径创建 Windows 命名事件。重叠的目录只登记一次。第二个启动请求唤醒原窗口，窗口尚未创建时唤醒请求由事件保留。Windows 注册的等待回调在收到请求时还原、显示并前置主窗口。

私有桌面测试挂起两个新进程再同时放行，分别用显式路径和大小写不同的 junction 别名打开同一图库，只保留一个宿主和一个 Node 进程。第二个程序即使用不存在的后端路径，也能正常退出并恢复原 HWND。同 profile 不同 catalog 复用首实例。不同 profile 和 catalog 可以同时工作，首实例退出后也能从别名正常重开。显式数据目录中的数据库位置为 `--data-dir` 指定目录下的 `catalog.sqlite`。

## 复现

在实验工作树根目录运行。需要 Windows x64、Rust、Python、pywin32、websockets 15 或更高及 psutil。程序目录需含 prepare-bundle.py 映射的 backend，其中包括 native-files.mjs 和原 dist/src/electron 下的 file-actions.js、file-drag.js、clipboard-image-decode.js。

```powershell
$manifest = 'experiments/tauri-host/Cargo.toml'
cargo test --release --locked --offline --manifest-path $manifest native_files
$artifacts = cargo test --release --locked --offline --manifest-path $manifest --no-run --message-format=json |
    ForEach-Object { $_ | ConvertFrom-Json } |
    Where-Object { $_.reason -eq 'compiler-artifact' -and $_.profile.test -and $_.executable }
$testExe = ($artifacts | Where-Object { $_.target.name -eq 'image-finder-tauri-probe' } | Select-Object -First 1).executable
$hostExe = 'D:\test\unpacked\image-finder-tauri-probe.exe'
python experiments/tauri-host/file_actions_check.py --exe $hostExe --native-tests $testExe --out D:\test\new-file-check
python experiments/tauri-host/instance_check.py --exe $hostExe --out D:\test\new-instance-check
```

两个 Python 入口要求新的输出目录，各写入 result.json。文件检查会自动生成新的四图图库，并触发两项需要专用 fixture 的 Rust 检查。常规 Cargo 测试运行另两项原生数据格式检查。实例检查的数据文件和 WebView 配置全部位于它自己的输出目录。

2026-12-09 在 preview2 安装包解出的宿主上复测通过。宿主 SHA-256 为 `D9983C2A4B5F76471B10DF8B602B9A53D1809F58000506591DE65673B2B09621`。回收还原的合成文件 SHA-256 为 `867b2a71b9885ea9500ca1620f317006534d8a8de430d76f3276bd5cadce4f51`。[文件和实例检查结果](preview2-files-and-instance.json)
