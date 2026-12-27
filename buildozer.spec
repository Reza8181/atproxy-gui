[app]

# App title shown on the device launcher.
title = atproxy GUI

# Package identifier: package.domain + package.name = org.reza.atproxygui
package.name = atproxygui
package.domain = org.reza

# Project source directory (relative to this spec file).
source.dir = .

# Application source: Python + Kivy language files.
source.include_exts = py,kv

# Exclude local build/test artifacts from the APK source.
# NOTE: `bin` is NOT excluded because bin/atproxy must be bundled.
source.exclude_dirs = .buildozer,__pycache__
source.exclude_patterns = _smoke_*.py,*.pyc,*.log,bin/*.apk

# Bundle the extensionless ARM64 atproxy binary (source.include_exts only
# matches files WITH an extension, so an explicit pattern is required).
source.include_patterns = bin/atproxy

# Python + Kivy requirements (atproxy is a bundled binary, not a pip package).
requirements = python3,kivy

# App version (keep in sync with APP_VERSION in main.py).
version = 1.0.0

# Portrait orientation on phones.
orientation = portrait

# Network access (used by atproxy relay; the app itself makes no requests).
android.permissions = android.permission.INTERNET

# Target modern ARM64 devices (matches the bundled ARM64 atproxy binary).
android.archs = arm64-v8a

# Align with the toolchain already cached in WSL (~/.buildozer):
# Android SDK platform 36, NDK r29, python-for-android develop branch.
android.api = 36
android.minapi = 24
android.ndk = 29
android.ndk_api = 24
android.accept_sdk_license = True
p4a.branch = develop

# Debug build artifact format: apk (valid values: apk, aab, aar).
android.debug_artifact = apk

[buildozer]

# Log level: 2 = normal, 1 = verbose.
log_level = 2

# Warn if the build directory grows above this size (MB).
warn_on_root = 1