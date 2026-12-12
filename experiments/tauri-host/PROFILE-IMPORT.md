# 采用旧版 Image Finder 的图库

首次从 Electron 迁移时，先把程序安装到 `%LOCALAPPDATA%\Programs\Image Finder Tauri Probe` 或另一个独立程序目录。若安装向导推荐 `%LOCALAPPDATA%\Image Finder Tauri Probe`，请更改它。该路径也是默认的数据目录，导入器会拒绝写入已有目录。安装完成后取消立即启动。如果已经安装或打开过新版，请保留现有数据，按下文的自定义目录方法导入。

退出 Electron 和 Tauri 两个程序。如果 Tauri 预览版还没有建立图库，在安装目录双击 `Import Electron Library.cmd`。它从 `%APPDATA%\image-finder` 导入当前 Windows 用户的 Electron 图库，然后打开 Tauri。以后可以从开始菜单照常启动。预览版仅在收到明确的导入请求后读取 Electron 目录。

从 Preview 3 开始，即使电脑为 Electron 设置了 `IMAGE_FINDER_DATA_DIR` 和 `IMAGE_FINDER_AI_HOME`，从开始菜单启动仍会使用预览版自己的图库和 AI 环境。预览版的数据默认位于 `%LOCALAPPDATA%\Image Finder Tauri Probe`。可在预览版设置中选择其 AI 环境，或为单次实验设置 `IMAGE_FINDER_PROBE_AI_HOME`。

有独立 Electron 索引目录、已有 Tauri 预览图库，或希望选择另一块磁盘时，从安装目录打开 PowerShell。以下命令把旧索引导入新的目录，并让 Tauri 使用它。

```powershell
$env:IMAGE_FINDER_PROBE_DATA = 'D:\Image Finder Imported'
& '.\backend\node.exe' '.\backend\import-electron.mjs' --source 'D:\Old Profile' --catalog 'E:\Old Index' --destination $env:IMAGE_FINDER_PROBE_DATA
if ($LASTEXITCODE -eq 0) { & '.\image-finder-tauri-probe.exe' }
```

目标的父目录须存在。这个例子的目标目录须为新的目录。以后可用设置了相同环境变量的 PowerShell 或启动脚本打开它。已有的目标图库受保护。再次使用同一组参数导入时，工具会识别之前的成功记录并保留后来在 Tauri 中的修改。旧版使用默认索引位置时可省略 `--catalog`。

SQLite 索引、尚在 WAL 中的已提交记录、整理历史、任务配置、代理、防休眠、主题、密度、布局、缩略图宽度和侧栏宽度会迁移。Pixiv 需要重新登录，SauceNAO 密钥需要重新输入。导入器仅读取五项公开的显示偏好。浏览器分区、Cookie、其他浏览器存储和独立的加密密钥文件均留在旧版。

缩略图和受应用管理的 AI 环境默认复制到新图库的 `profile` 中。目标盘需预留索引、缩略图和 AI 模型的空间。Windows 临时目录还需能容纳一份索引及其日志，以便检查已提交的修改。添加 `--skip-cache` 会略过缩略图，并让应用依照原有任务设置重新生成缺失项。添加 `--skip-ai` 可略过旧模型和 Python 环境。已有的 AI 识别结果仍随索引保留，之后运行本机推理需要在设置中安装 AI 资源。自定义缓存或 AI 磁盘离线时，可重新连接或显式使用相应的跳过选项。

新索引沿用原图根目录，导入不会移动或复制原图。以后在任一程序中对原图执行整理、重命名或回收操作，均会影响该磁盘文件。导入结束前会检查源文件状态以及副本的 SQLite 完整性。通过校验后才发布新目录。原版配置和索引仍可供 Electron 使用。
