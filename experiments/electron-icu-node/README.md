# 用 Electron 的 ICU 数据构建图库后端 Node

Image Finder 的压缩、SQLite 原生模块和服务代码都能在 Node 24.18.0 下运行，但 Node 官方发行版的 ICU 78.3 会改变部分中文目录顺序和已有标签的键。这里保留 Node 24.18.0、V8 13.6、模块 ABI 137、全量 Intl、OpenSSL、Worker 和应用快照，改用 ICU 77.1 源码和 Image Finder 0.2.28 配套 Electron 41.10.7 的完整 icudtl.dat。此构建不用单独的 ICU DLL 或兼容插件，目录和标签使用产品原有的 JavaScript 实现。

## 构建

在 Windows x64 使用 Python 3.12、Visual Studio 2022 Build Tools（MSVC v143、Windows SDK）、LLVM 19.1.7 和 NASM 2.16.03。所有第三方下载仅用于开发机上的构建。build.py 会校验 Node、ICU 源包及 Electron 数据的 SHA-256。所用源码包、运行时数据和可选的本地 LLVM/MSBuild 输入如下。

- [Node 24.18.0 源码包](https://nodejs.org/dist/v24.18.0/node-v24.18.0.tar.xz) 和[官方校验值](https://nodejs.org/dist/v24.18.0/SHASUMS256.txt)。
- [ICU 77.1 源码](https://github.com/unicode-org/icu/releases/download/release-77-1/icu4c-77_1-src.tgz)。Electron 的 icudtl.dat 来自本项目 0.2.28 x64 安装包；SHA-256 为 `1cf67874b5a87a8363a86fb3f81e3cbbed54d389062dab8fb52308d5cf8c8612`。
- [LLVM 19.1.7 Windows x64](https://github.com/llvm/llvm-project/releases/download/llvmorg-19.1.7/LLVM-19.1.7-win64.exe) 的 SHA-256 为 `f19ae5bc4823ac69ec01dc2ded503ec80a04ad2208dda1595d1f0413c148ef90`，可用其中的 bin/clang-cl.exe、bin/lld-link.exe、bin/llvm-lib.exe 和 lib/clang/19。
- [NASM 2.16.03 Windows x64](https://www.nasm.us/pub/nasm/releasebuilds/2.16.03/win64/nasm-2.16.03-win64.zip) 的 SHA-256 为 `3ee4782247bcb874378d02f7eab4e294a84d3d15f3f6ee2de2f47a46aa7226e6`。
- 若现有 VS 已安装 ClangCL 的 MSBuild 支持，可省略 --llvm-props。实测机采用[微软 17.14 MSBuild LLVM 工具集的 VSIX](https://download.visualstudio.microsoft.com/download/pr/c8fc9133-40be-4412-8403-7a2525e10208/fcf3526987fa83ef2e1d6757e7e367d0b8a1ec7e79d542967040a76ff8b9cb26/payload.vsix)，在私有构建目录复制 v170 targets 后叠加该组件。

```powershell
python build.py --node-source C:\in\node-v24.18.0.tar.xz --icu-source C:\in\icu4c-77_1-src.tgz --electron-data C:\in\electron\icudtl.dat --vs-root "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools" --llvm-root C:\in\llvm --nasm C:\in\nasm\nasm.exe --llvm-props C:\in\payload.vsix --jobs 4 --work C:\out\node-build
python ..\windows-shared-runtime\make-node-layout.py C:\in\Image-Finder-Setup-0.2.28-x64.exe C:\out\plain --sevenzip "C:\Program Files\7-Zip\7z.exe"
python prepare-layout.py --plain C:\out\plain --node C:\out\node-build\node-v24.18.0\out\Release\node.exe --icu-license C:\out\node-build\icu\LICENSE --out C:\out\native
```

在相邻 tauri-host 目录将 C:\out\native 传给 prepare-ui.py 和 prepare-bundle.py，即可用常规 Tauri NSIS 命令生成安装包。解压全部发生在安装时。运行机不需要系统 Node 或单独的 ICU。本次生成的 Node 可执行文件为 70,012,416 字节，官方同版为 92,534,088 字节；PE 导入表只列 Windows 系统 DLL。安装包保留 Node 自带的多依赖许可证、ICU 源代码和 Chromium 数据的声明，prepare-layout.py 在产品第三方说明中标出运行时的来源。Chromium ICU 数据所用[许可文本](https://chromium.googlesource.com/chromium/deps/icu/+/a86a32e67b8d1384b33f8fa48c83a6079b86f8cd/LICENSE?format=TEXT)解码后与 ICU 77.1 源码包的 LICENSE 逐字节相同。实验包未执行 Authenticode 签名。

## 检查

将 unicode-parity.cjs 分别传给原版 Electron（设置 ELECTRON_RUN_AS_NODE=1）和自编 Node。相同 Windows 区域设置下，全部 1,112,064 个 Unicode 标量的四种归一化、默认及 und 小写、大写和 trim 的结果哈希相同。包含有效 BMP、Han 以及多字符文件名的 134,130 项排序语料，默认排序和 zh-CN 自然排序结果哈希分别为 `83c257c55eb27390e3bddafc94c6569c0d5b266eadd932b83c988befb041466c` 与 `03d0069d04c8bc7f182a80d4881ed4d337b48ff8ee2c4877ebfc2c9dc504e0a5`。

runtime-check.mjs 在独立目录读取 cert.pem 和 key.pem。可用 OpenSSL 生成一天有效的本机测试证书，包含 subjectAltName=IP:127.0.0.1，再将 NODE_EXTRA_CA_CERTS 指向该证书，使用解包后的 backend/node.exe 运行脚本，唯一参数为该独立目录。测试建立 TLS 1.3 连接，使用随包的 ai-download.mjs 从回环地址完整下载、按 Range 续传及重用哈希正确的文件，同时验证 worker_threads、子进程、SQLite 3.53.2 与 libvips 8.18.7 的 PNG/WebP 处理。模型推理及公网服务需要另外验收。

同一后端使用未修改的 0.2.28 服务及测试输入，45 个测试文件中的 283 项测试全部通过。测试保持官方隔离配置，在全新的临时目录内运行。将 IMAGE_FINDER_AI_BOOTSTRAP_DISABLED 强制设为 1 的对照中，37 项测试失败，因此该设置只能用于明确需要禁用 AI 的情况。

以带托盘的 Tauri 宿主进行的阶段性验收得到 29,156,427 字节完整 NSIS 包及 100,600,852 字节程序文件（434 个）。实装额外产生 84,756 字节卸载器。按同一实验标识安装、同版覆盖安装和卸载，前两次的全部文件均与打包输入比对哈希，卸载后注册项和安装目录消失。使用不同宿主构建或产品标识时应重新测量。此包复用系统 WebView2，离线且未安装 WebView2 的机器需具备其独立安装程序。
