# Media Manager & Resilient Background Uploader

A chunked, resumable media uploader that automatically prefers **USB ADB port-forwarding** (`16 MB` chunks) when a USB cable is connected, and seamlessly falls back to **Wi-Fi** (`8 MB` chunks) with Windows sleep prevention and automatic retry/resume on disconnects.

## Optional USB Acceleration
1. Download [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools).
2. Place `adb.exe`, `AdbWinApi.dll`, and `AdbWinUsbApi.dll` inside `client/media-manager/adb/` (or add `adb` to your system `PATH`).
3. Run `launch-media-manager.bat` or `upload-background.bat`.
