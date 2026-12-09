# 大图读取和连续翻页

Windows x64 实验使用系统 WebView2、Tauri 和 Node 图库服务。图库窗口通过仅绑定到 127.0.0.1 的临时服务读取图片。每次启动重新分配端口及 256 位随机令牌，Rust 从子进程的匿名管道取得地址并将页面的图片内容安全策略限制到本次端口。图片请求只接受索引 ID。服务在打开文件时检查路径和文件身份，并通过带背压的 1 MiB 文件流发送数据。文件移动、图库恢复和缓存目录切换后，后续请求按当前索引重新解析。

## 查看器中的实测

四张固定种子的高熵图像包括两张 JPEG 和两张 PNG，分辨率为 1258 万至 2439 万像素，文件大小为 18.2 至 53.2 MB。每轮启动使用独立 Windows 桌面、相同缓存状态下的 SQLite 副本和全新浏览器配置。打开第一张原图，使用查看器的上一张及下一张按钮连续翻页九次，每次核对 ID、分辨率并等待 img.decode()。同机各预热一轮后轮换三种运行顺序，共测六组。

| 六组测量的中位数 | Electron 0.2.28 | Tauri 256 KiB 流 | Tauri 1 MiB 流 |
| --- | ---: | ---: | ---: |
| 进入查看器并解码首张，6 次 | 176.6 ms | 170.6 ms | 164.2 ms |
| 首次查看每张原图，24 次 | 258.5 ms | 203.4 ms | 186.0 ms |
| 重复翻页并解码，36 次 | 159.7 ms | 26.9 ms | 29.4 ms |
| 整个进程树的私有内存峰值 | 1524.5 MB | 1240.4 MB | 1162.5 MB |
| 整个进程树的工作集之和的峰值 | 2075.4 MB | 1764.0 MB | 1736.9 MB |
| 整个进程树累计 CPU 时间 | 3054.7 ms | 3070.3 ms | 3078.1 ms |

每组仅比较同机同轮的两种流大小，1 MiB 在六轮首次大图浏览和六轮私有内存峰值均占优，Node 累计 CPU 在五轮下降。六轮整树 CPU 范围分别为 2563–3891、2984–3906、2719–3344 ms。其中 Electron 对比 1 MiB 的宿主 CPU 中位数为 352 和 156 ms，渲染器为 2227 和 1656 ms，GPU 进程为 359 和 648 ms。Tauri 的独立 Node 进程为 211 ms。GPU 进程的 CPU 指标计量其处理器时间，显存另有口径。

内存统计每约 18 ms 发起一次采样。每轮先对同一时刻的整个进程树求和，再取峰值，最终比较六轮峰值的中位数。共享页会在进程工作集相加时重复计入。Electron 与 1 MiB Tauri 的宿主私有内存峰值分别为 182.2 和 8.7 MB，渲染器组分别为 316.6 和 282.4 MB。各进程组可在不同时间达到峰值。原始分组 CPU、内存、每次翻页用时及程序哈希见[测量记录](./large-gallery-measurements.json)。

## 从最终 NSIS 包复测

从 27,959,723 字节的 x64 安装包解出程序，再对同一图库交错运行六组。Electron 0.2.28 首次进入查看器的中位数为 176.0 ms，最终 Tauri 为 163.3 ms。每张原图首次查看从 253.3 ms 降至 171.3 ms，重复翻页从 201.8 ms 降至 26.3 ms。两端整树私有内存峰值为 1536.2 和 1162.9 MB，工作集之和峰值为 2106.7 和 1739.0 MB，累计 CPU 为 3054.7 和 3023.4 ms。GPU 进程消耗的 CPU 为 406.3 和 531.3 ms，渲染器消耗的 CPU 为 2273.4 和 1656.3 ms。

包内程序通过了 53,166,296 字节 PNG 的完整哈希、范围和条件请求、索引更新后重新验证及退出释放端口检查。安装包的 SHA-256 为 `217e5f5377ca70d1c9b0f89f2c45c9290b0b60c8e42f609710679cd672135ba7`。最终实测数据保存在同一测量记录的 `final_nsis` 字段中。

## 复测

在全新目录生成合成图库。Python 需要 pywin32、websockets 15+ 和 psutil，测试自动使用临时的用户配置。示例对比 Electron 和待验的 Tauri 包，另传 `--candidate` 可以加入另一组同功能参数。

```powershell
C:\test\corrected\node.exe ..\windows-shared-runtime\seed.mjs C:\test\large-fixture --large
python large_gallery.py --pairs 6 --seed C:\test\large-fixture --electron "C:\test\electron\Image Finder.exe" --stream C:\test\tauri\image-finder-tauri-probe.exe --out C:\test\runs
python media_check.py C:\test\tauri\image-finder-tauri-probe.exe C:\test\large-fixture C:\test\protocol
```

协议检查验证完整文件的 SHA-256、部分读取、HEAD、条件请求、失效范围、来源限制以及持有读取连接时正常关闭并释放端口。测试还会在本轮 SQLite 副本中把原图改指不存在的文件，确认旧 ETag 无法返回旧内容，然后恢复该记录。完整安装交付的 WebView2 前置条件见本目录 README。
