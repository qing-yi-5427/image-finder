# Unicode compatibility experiment

The Electron 41.10.7 service uses Chromium ICU 77.1 data. Official Node 24.18.0 uses ICU 78.3 and has different tag keys and Chinese filename ordering. This experiment preserves the original data and the same two product call sites on the Node backend.

## Rebuild

Use Python 3.12+, 7-Zip and an x64 Native Tools Command Prompt for VS 2022 Build Tools. Use a fresh destination outside the output of `../make-node-layout.py`. Obtain the following inputs before an offline build.

| Argument | Input |
|---|---|
| `--icu-sdk` | [ICU 77.1 Windows x64 SDK](https://github.com/unicode-org/icu/releases/download/release-77-1/icu4c-77_1-Win64-MSVC2022.zip) |
| `--electron-data` | `icudtl.dat` shipped with Image Finder 0.2.28 for x64 |
| `--node-headers` | [Node 24.18.0 headers](https://nodejs.org/dist/v24.18.0/node-v24.18.0-headers.tar.gz) |
| `--node-lib` | [Node 24.18.0 Windows x64 import library](https://nodejs.org/dist/v24.18.0/win-x64/node.lib) |
| `--vs-root` | Build Tools installation with MSVC 14.44.35207 and the 14.44.35112 redistributables |
| `--chromium-license` | Optional offline copy of the [Chromium ICU license at the pinned revision](https://chromium.googlesource.com/chromium/deps/icu/+/a86a32e67b8d1384b33f8fa48c83a6079b86f8cd/LICENSE?format=TEXT), decoded from base64 |

```bat
python build.py C:\lab\plain C:\lab\corrected ^
  --icu-sdk C:\inputs\icu4c-77_1-Win64-MSVC2022.zip ^
  --electron-data C:\inputs\icudtl.dat ^
  --node-headers C:\inputs\node-v24.18.0-headers.tar.gz ^
  --node-lib C:\inputs\node.lib ^
  --vs-root "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools" ^
  --chromium-license C:\inputs\Chromium-ICU-LICENSE.txt
```

`build-icu-assets.py` checks the source and redistribution hashes, retains eight original ICU data entries, builds the compact data DLL and collects both ICU notices and the app-local VC runtime and notices. `build.py` then compiles `legacy-intl.cc` as a Node-API addon with a statically linked C++ runtime. The original Node layout stays available for comparison.

## Product checks and scope

The service's `src/core/directories.ts` compares folder names using Chinese pinyin with numeric collation. The non-ASCII branch of `src/core/catalog.ts` applies NFKC, JavaScript whitespace trimming, then undetermined-locale lowercase to form stored tag and alias keys. The builder patches only their compiled 0.2.28 call sites. It rejects an unexpected source layout. The addon owns a collator per Node environment and uses the private ICU DLLs.

On the 21-folder fixture, Electron lists 囍 before 鱚. Plain Node reverses them. Electron allows both ꟱ (U+A7F1) and `s` as separate tags. Plain Node gives both the key `s`, and searching for ꟱ in an Electron-created catalog can return the other tag. The corrected worker passed both operations, including searches in a reopened copy of the older catalog. Its ordering of the 119,617 test code points and its per-code-point NFKC/lowercase mapping from U+0020 to U+10FFFF matched the Electron output. The 84-image test also matched file metadata and thumbnail bytes.

Other lowercase, locale comparison and rendering paths still depend on their respective runtime or system locale. These measurements cover the two named product call sites and do not establish whole-application internationalization or performance parity.

On the test machine both default locales resolved to zh-CN. The unqualified expression `"囍".localeCompare("鱚")` returned −1 in Electron and +1 in corrected Node. `catalog.ts` orders organization undo snapshots using the default comparator; `library-migration.ts` orders migration entries by name; `pixiv-batch.ts` orders artwork IDs. The observed directory-name counterexample demonstrates the underlying comparator difference. It was not observed in numeric Pixiv IDs. Plain `"\uA7CE".toLowerCase()` retained U+A7CE in Electron and produced U+A7CF in Node. `Catalog.addRoot` compares resolved directory paths with this method, so the tag-key fix does not establish identical path deduplication for those Unicode names.
