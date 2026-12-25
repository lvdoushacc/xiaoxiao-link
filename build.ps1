# 打包：在本文件夹里运行  .\build.ps1
# 成品是 dist\小小互联 整个文件夹：exe 和旁边的 uxplay（投屏组件）要放在一起
Set-Location $PSScriptRoot
python -m pip install -r requirements.txt
python make_icon.py
python -m PyInstaller --noconfirm --onefile --windowed --name "小小互联" --icon icon.ico --version-file version_info.txt --add-data "web;web" --add-data "icon.ico;." --distpath "dist\小小互联" main.py
if ($LASTEXITCODE) { throw "打包失败" }
Copy-Item uxplay "dist\小小互联" -Recurse -Force
Remove-Item build, "小小互联.spec" -Recurse -Force  # 打包时的临时文件
Write-Host "完成：dist\小小互联\小小互联.exe"

# 再做成能选安装位置的安装包，需要 Inno Setup（https://jrsoftware.org）
$inno = Get-ItemProperty HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*, HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*, HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\* -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -like "Inno Setup*" } | Select-Object -First 1
if (-not $inno) { Write-Host "没找到 Inno Setup，跳过安装包"; return }
& (Join-Path $inno.InstallLocation "ISCC.exe") /Q installer\setup.iss
if ($LASTEXITCODE) { throw "安装包没做成" }
Write-Host "完成：dist\小小互联安装包.exe"
# 投屏组件的汉化版（只需要做一次，组件升级后再做一次）：python patch_uxplay.py
