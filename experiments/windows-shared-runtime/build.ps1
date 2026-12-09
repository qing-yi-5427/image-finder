param(
  [string]$OutputDirectory = (Join-Path $PSScriptRoot 'artifacts'),
  [string]$WebViewSdk
)
$ErrorActionPreference = 'Stop'
if (!$WebViewSdk) {
  $packages = if ($env:NUGET_PACKAGES) { $env:NUGET_PACKAGES } else { Join-Path $env:USERPROFILE '.nuget\packages' }
  $WebViewSdk = Join-Path $packages 'microsoft.web.webview2\1.0.3719.77'
}
$locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$visualStudio = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$visualStudio) { throw 'Visual Studio C++ x64 build tools are required.' }
$toolsVersion = (Get-Content -LiteralPath (Join-Path $visualStudio 'VC\Auxiliary\Build\Microsoft.VCToolsVersion.default.txt') -Raw).Trim()
$vc = Join-Path $visualStudio "VC\Tools\MSVC\$toolsVersion"
$kit = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows Kits\Installed Roots').KitsRoot10
$version = Get-ChildItem -LiteralPath (Join-Path $kit 'Include') -Directory |
  Where-Object { (Test-Path -LiteralPath (Join-Path $_.FullName 'um\windows.h')) -and (Test-Path -LiteralPath (Join-Path $kit "Lib\$($_.Name)\ucrt\x64\ucrt.lib")) } |
  Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1 -ExpandProperty Name
if (!$version) { throw 'A Windows SDK with x64 libraries is required.' }
$web = Join-Path $WebViewSdk 'build\native'
$bin = Join-Path $vc 'bin\Hostx64\x64'
$original = @($env:INCLUDE, $env:LIB, $env:PATH)
try {
  $env:INCLUDE = (@((Join-Path $vc 'include'), (Join-Path $web 'include')) + @('um','shared','ucrt','winrt','cppwinrt' | ForEach-Object { Join-Path $kit "Include\$version\$_" })) -join ';'
  $env:LIB = @((Join-Path $vc 'lib\x64'),(Join-Path $kit "Lib\$version\um\x64"),(Join-Path $kit "Lib\$version\ucrt\x64"),(Join-Path $web 'x64')) -join ';'
  $env:PATH = $bin + ';' + $env:PATH
  $out = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName
  & (Join-Path $bin 'cl.exe') /nologo /utf-8 /std:c++17 /MT /O2 /Gy /EHsc /DWIN32_LEAN_AND_MEAN "/Fe:$out\host.exe" "/Fo:$out\host.obj" (Join-Path $PSScriptRoot 'host.cpp') /link /SUBSYSTEM:WINDOWS /ENTRY:wmainCRTStartup /INCREMENTAL:NO /OPT:REF /OPT:ICF WebView2LoaderStatic.lib windowsapp.lib ole32.lib oleaut32.lib user32.lib shlwapi.lib shell32.lib version.lib advapi32.lib
  if ($LASTEXITCODE -ne 0) { throw 'Native host build failed.' }
  foreach ($notice in @('LICENSE.txt','NOTICE.txt')) { Copy-Item -LiteralPath (Join-Path $WebViewSdk $notice) -Destination (Join-Path $out "WebView2-$notice") }
} finally {
  $env:INCLUDE, $env:LIB, $env:PATH = $original
}
