# Compile l'APK debug et l'installe sur le telephone par adb (USB, debogage
# USB active). L'APK ne transite jamais par la Jetson (PLAN_DEPORT_VIDEO §8).
$ErrorActionPreference = "Stop"

# Le JBR d'Android Studio est incomplet (jvm.cfg absent) : on utilise le JDK 21
# provisionne par gradle/foojay (celui qui compile sport-app).
$jdk = "$env:USERPROFILE\.gradle\jdks\jetbrains_s_r_o_-21-amd64-windows.2"
if (Test-Path "$jdk\bin\java.exe") { $env:JAVA_HOME = $jdk }

Set-Location "$PSScriptRoot\..\appli-android"
.\gradlew.bat assembleDebug
if ($LASTEXITCODE -ne 0) { exit 1 }
& "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" install -r "app\build\outputs\apk\debug\app-debug.apk"
