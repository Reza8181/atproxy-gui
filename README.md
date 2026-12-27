# atproxy GUI

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-1.0.0-brightgreen.svg)](https://github.com/Reza8181/atproxy-gui/releases)
[![GitHub](https://img.shields.io/badge/GitHub-Reza8181%2Fatproxy--gui-181717?logo=github)](https://github.com/Reza8181/atproxy-gui)
[![Issues](https://img.shields.io/badge/Issues-report%20a%20bug-red)](https://github.com/Reza8181/atproxy-gui/issues)

A clean Kivy GUI for **atproxy** on rooted Android devices. It runs the
bundled ARM64 atproxy binary as root, applies iptables REDIRECT rules for
the apps you select, and relays their TCP traffic to your upstream
SOCKS5/HTTP proxy â€” with multi-app support, persistent settings, and live
logs.

**First public release: v1.0.0**

## Screenshots

> Screenshots will be added here soon.

<!--
![Main screen](docs/screenshots/main.png)
![Pick installed apps](docs/screenshots/picker.png)
![About / Support](docs/screenshots/about.png)
-->

## Requirements

- Rooted Android device (ARM64 / `arm64-v8a`), Android 7.0+ (API 24+)
- Root manager: KernelSU, Magisk, or another `su` provider
- An upstream proxy reachable from the device
  (`socks5://host:port` or `http://host:port`, optionally with
  `user:pass@`)
- For building: WSL2 Ubuntu with Buildozer (see [Building](#building))

## How it works

1. The Kivy GUI bundles the pre-built ARM64 `atproxy` binary at
   `bin/atproxy` inside the APK's private files.
2. On **Start atproxy**, the app copies the binary to
   `/data/local/tmp/atproxy` (the app's private dir is not executable),
   runs `chmod 755`, and launches it as root with `nohup`:

   ```
   /data/local/tmp/atproxy -p <upstream_proxy> -l :8118
   ```

   Its log is written to `/data/local/tmp/atproxy.log` and tailed into the
   GUI every 1.5 seconds.
3. On **Apply iptables rules**, each selected package name is resolved to
   its UID via `pm list packages -U`, then for every UID:

   ```
   iptables -t nat -A OUTPUT -p tcp --dport 443 -m owner --uid-owner <UID> -j REDIRECT --to-ports 8118
   iptables -t nat -A OUTPUT -p tcp --dport 80  -m owner --uid-owner <UID> -j REDIRECT --to-ports 8118
   ```

4. atproxy accepts the redirected connections on `:8118`, reads the
   original destination via `SO_ORIGINAL_DST`, and relays the TCP stream to
   the configured upstream SOCKS5/HTTP proxy.
5. **Clear iptables rules** flushes the nat OUTPUT chain
   (`iptables -t nat -F OUTPUT`), and **Stop atproxy** kills the process
   (`pkill -f /data/local/tmp/atproxy`).

## Building

Buildozer is used to build the debug APK in **WSL2 Ubuntu**:

```bash
# One-time dependencies (Ubuntu)
sudo apt update
sudo apt install -y git zip unzip openjdk-17-jdk python3-pip autoconf libtool \
    pkg-config zlib1g-dev libncurses5-dev libncursesw5-dev libtinfo5 cmake \
    libffi-dev libssl-dev automake
pip3 install --user buildozer cython

# Build
cd atproxy-gui
buildozer android debug
```

The APK is written to:

```
bin/atproxygui-1.0.0-arm64-v8a-debug.apk
```

> Note: the first build downloads the Android SDK/NDK and takes a while.
> `bin/atproxy` is bundled into the APK via `source.include_patterns` in
> `buildozer.spec` (it is an extensionless binary, so it needs an explicit
> pattern rather than `source.include_exts`).

## Install

Via adb:

```bash
adb install -r bin/atproxygui-1.0.0-arm64-v8a-debug.apk
```

Or copy the APK to the device and install it manually (allow installation
from unknown sources).

After installing, open the app and grant **Superuser** permission to
**atproxy GUI** in your root manager (KernelSU / Magisk), then tap
**Test root** â€” the log should show `uid=0` and
`SUCCESS: root access confirmed`.

## Usage

- **Upstream proxy + scheme spinner** â€” enter `host:port` and choose
  `socks5://` or `http://`; a full URL typed with its own scheme is
  respected as-is. The URL is validated (scheme, host, port) before
  starting.
- **Target apps** â€” type a package name or numeric UID and tap **Add app**,
  or tap **Pick installed apps** to multi-select from `pm list packages`
  with a live search box. Each added app has a **Remove** button.
- **Start atproxy / Stop atproxy** â€” installs and runs the bundled binary
  as root; its log is tailed into the GUI log area.
- **Apply iptables rules / Clear iptables rules** â€” adds/removes REDIRECT
  rules for all target apps (ports 443 and 80 â†’ 8118). If any package fails
  to resolve, the whole apply is aborted so no partial rules are left.
- **Test root** â€” runs `su -c "id"` (tries `/system/bin/su`, then
  `/system/xbin/su`) and verifies `uid=0`.
- **Persistent settings** â€” the proxy, scheme, target app list, and recent
  log history are saved in the app's private `user_data_dir`
  (`config.json` and `last_log.txt`) and restored on startup.
- **About / Support** â€” shows the app version, author, and clickable links
  to the project, issue tracker, and upstream atproxy.
- **Clear log** â€” clears the on-screen log and the saved log history.

## Credits / Acknowledgments

- **[tonghuaroot/atproxy](https://github.com/tonghuaroot/atproxy)** â€” the
  upstream atproxy binary that performs the transparent TCP-to-SOCKS5 relay.
  Bundled unmodified under the MIT License. See [NOTICE](NOTICE).
- **[@Reza8181](https://github.com/Reza8181)** â€” atproxy GUI author.
- Built with [Kivy](https://kivy.org/) and
  [python-for-android](https://github.com/kivy/python-for-android) /
  [Buildozer](https://github.com/kivy/buildozer).

## Disclaimer

This app requires **root** access and modifies iptables rules on your
device. Use it at your own risk and only on devices you own or are
authorized to modify. The authors are not responsible for any damage,
data loss, or legal issues resulting from its use. Always clear iptables
rules and stop atproxy when you are done.

## License

This project is licensed under the **MIT License** â€” see [LICENSE](LICENSE).

Bundled atproxy binary from
[https://github.com/tonghuaroot/atproxy](https://github.com/tonghuaroot/atproxy),
MIT License, Copyright (c) tonghuaroot. See [NOTICE](NOTICE).

## Links

- Repository: https://github.com/Reza8181/atproxy-gui
- Report an issue: https://github.com/Reza8181/atproxy-gui/issues
- Upstream atproxy: https://github.com/tonghuaroot/atproxy
