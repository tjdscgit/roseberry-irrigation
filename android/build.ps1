# Builds the Android app into android\out\roseberry-irrigation.apk
# Tools live in C:\android-build. The signing key + its password live in C:\android-build\keys (never in this repo).
$ErrorActionPreference = 'Stop'
$here  = $PSScriptRoot
$tools = 'C:\android-build'
$bt    = "$tools\sdk\build-tools\36.0.0"
$jar   = "$tools\sdk\platforms\android-36\android.jar"
$jdk   = "$tools\jdk17\bin"
$keys  = "$tools\keys"
$out   = "$here\out"
$env:JAVA_HOME = "$tools\jdk17"

Remove-Item $out -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$out\classes" | Out-Null

& "$bt\aapt2.exe" compile --dir "$here\res" -o "$out\res.zip"
if ($LASTEXITCODE) { throw 'aapt2 compile failed' }
& "$bt\aapt2.exe" link -I $jar --manifest "$here\AndroidManifest.xml" --java "$out\gen" -o "$out\base.apk" "$out\res.zip"
if ($LASTEXITCODE) { throw 'aapt2 link failed' }

$src = @(Get-ChildItem "$here\src", "$out\gen" -Recurse -Filter *.java | ForEach-Object FullName)
& "$jdk\javac.exe" -encoding UTF-8 --release 11 -classpath $jar -d "$out\classes" $src
if ($LASTEXITCODE) { throw 'javac failed' }

$classes = Get-ChildItem "$out\classes" -Recurse -Filter *.class | ForEach-Object FullName
& "$bt\d8.bat" --release --min-api 33 --lib $jar --output $out $classes
if ($LASTEXITCODE) { throw 'd8 failed' }

Push-Location $out
& "$jdk\jar.exe" uf base.apk classes.dex
Pop-Location

& "$bt\zipalign.exe" -f 4 "$out\base.apk" "$out\aligned.apk"
$pw = (Get-Content "$keys\keystore-password.txt" -Raw).Trim()
$env:RB_KS_PW = $pw
& "$bt\apksigner.bat" sign --ks "$keys\release.keystore" --ks-pass env:RB_KS_PW --out "$out\roseberry-irrigation.apk" "$out\aligned.apk"
if ($LASTEXITCODE) { throw 'signing failed' }
Remove-Item Env:RB_KS_PW
Write-Host "Built $out\roseberry-irrigation.apk"
