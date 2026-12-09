# Rust/Tauri 图库读取实验

这个小程序使用 Rust、Tauri 2.12.5 和静态编入的 SQLite 3.54.1，打开 0.2.28 的图库。它以只读方式查询可见文件，读取已有的 WebP 缩略图，显示文件名并返回尺寸和收藏标记。前端只能凭图库文件 ID 请求缩略图，Rust 端核验缓存文件名和实际路径。应用进程无需 Node 或 Electron。

在已安装 WebView2 的 Windows x64 上，release 可执行文件为 4,558,848 字节，Tauri NSIS 安装包为 1,860,019 字节。安装包使用标准的 WebView2 在线引导模式。测试在独立 Windows 桌面打开合成图库，核对了四个文件 ID、四张实际解码的缩略图尺寸及一条收藏标记，然后通过窗口关闭消息正常退出。该尺寸对应已实现的读取功能，完整的扫描、缩略图生成、AI、联网来源和桌面操作还需另行移植和验证。

```powershell
cargo build --release --locked
cargo run --release --locked -- C:\test\catalog\catalog.sqlite C:\test\profile\.image-finder-cache
```

使用 Tauri CLI 2.13.0 在本目录执行 `tauri bundle --bundles nsis` 可重新制作安装包。文件大小会随工具链或输入变化。主程序的数据库、模型和缓存独立于本实验。
