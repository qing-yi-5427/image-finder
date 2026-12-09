"""Build Node 24.18.0 with ICU 77.1 and the indexed Electron package's ICU data."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import zipfile


def verify(file, expected):
    with file.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected {file.name}")


def unpack(archive, dest, prefix):
    with tarfile.open(archive) as tar:
        for member in tar:
            if not (member.name == prefix or member.name.startswith(prefix + "/")):
                raise ValueError(f"Unexpected archive root: {member.name}")
            if member.name.startswith(prefix + "/test/fixtures/"):
                continue
            tar.extract(member, dest, filter="data")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("node-source", "icu-source", "electron-data", "vs-root", "llvm-root", "nasm"):
        parser.add_argument("--" + key, type=lambda x: Path(x).resolve(strict=True), required=True)
    parser.add_argument("--llvm-props", type=lambda x: Path(x).resolve(strict=True),
                        help="Optional MSBuild Clang toolset VSIX for a private targets directory")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--work", type=Path, required=True, help="New empty build directory")
    args = parser.parse_args()
    if not 1 <= args.jobs <= 32:
        raise ValueError("Expected 1 to 32 compiler jobs")
    verify(args.node_source, "e94afde24db08e0c564ee7110a2d5aab51ee0059382c9fd8233c54eec47b28f9")
    verify(args.icu_source, "588e431f77327c39031ffbb8843c0e3bc122c211374485fa87dc5f3faff24061")
    verify(args.electron_data, "1cf67874b5a87a8363a86fb3f81e3cbbed54d389062dab8fb52308d5cf8c8612")
    work = args.work.resolve()
    work.mkdir()
    unpack(args.node_source, work, "node-v24.18.0")
    unpack(args.icu_source, work, "icu")
    shutil.copyfile(args.electron_data, work / "icu/source/data/in/icudt77l.dat")
    vs = args.vs_root
    targets = vs / "MSBuild/Microsoft/VC/v170"
    if args.llvm_props:
        verify(args.llvm_props, "fcf3526987fa83ef2e1d6757e7e367d0b8a1ec7e79d542967040a76ff8b9cb26")
        private_targets = work / "v170"
        shutil.copytree(targets, private_targets)
        with zipfile.ZipFile(args.llvm_props) as vsix:
            for entry in vsix.namelist():
                start = "Contents/Msbuild/Microsoft/VC/v170/"
                if entry.startswith(start) and not entry.endswith("/"):
                    dst = private_targets / entry.removeprefix(start)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(vsix.read(entry))
        targets = private_targets
    # Feed the developer environment to the compiler child only.
    env = os.environ.copy()
    system = Path(env["WINDIR"])
    env.update({
        "PATH": os.pathsep.join(map(str, (system / "System32", system, system / "System32/WindowsPowerShell/v1.0"))),
        "IF_VC_SETUP": str(vs / "VC/Auxiliary/Build/vcvars64.bat"),
        "IF_COMPILER_PATH": os.pathsep.join(map(str, (args.nasm.parent, args.llvm_root / "bin", Path(sys.executable).parent))),
        "IF_MSBUILD_TARGETS": str(targets), "IF_LLVM": str(args.llvm_root), "IF_JOBS": str(args.jobs),
        "GYP_MSVS_VERSION": "2022", "GYP_MSVS_OVERRIDE_PATH": str(vs),
    })
    script = work / "build-node.cmd"
    script.write_text(r'''@echo off
call "%IF_VC_SETUP%"
if errorlevel 1 exit /b 1
set "PATH=%IF_COMPILER_PATH%;%PATH%"
set "PreferredToolArchitecture=x64"
set "UseMultiToolTask=True"
set "EnforceProcessCountAcrossBuilds=True"
set "MultiProcMaxCount=%IF_JOBS%"
set "VCTargetsPath=%IF_MSBUILD_TARGETS%\"
set "LLVMInstallDir=%IF_LLVM%"
set "LLVMToolsVersion=19.1.7"
set "NUMBER_OF_PROCESSORS=%IF_JOBS%"
python configure.py --dest-cpu=x64 --with-intl=full-icu --with-icu-source=../icu --without-npm --without-corepack --clang-cl=19.1.7 --with-ltcg
if errorlevel 1 exit /b 1
msbuild node.sln /t:node /m:2 /nr:false /lowPriority /p:Configuration=Release /p:Platform=x64 /p:MultiProcMaxCount=%IF_JOBS% /clp:NoItemAndPropertyList;Verbosity=minimal /nologo
exit /b %errorlevel%
''', encoding="ascii")
    src = work / "node-v24.18.0"
    # Avoid reparsing an arbitrary work path as a batch command.
    subprocess.run([env["COMSPEC"], "/d", "/c", r"..\build-node.cmd"], cwd=src, env=env, check=True)
    exe = src / "out/Release/node.exe"
    subprocess.run([exe, "-e", """
        const v = process.versions;
        if (v.node !== '24.18.0' || v.icu !== '77.1' || v.modules !== '137') process.exit(1);
        console.log(JSON.stringify(v));
    """], check=True)
    print(f"{exe}: {exe.stat().st_size} bytes")


if __name__ == "__main__":
    main()
