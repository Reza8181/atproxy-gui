"""
atproxy GUI v1.0.0

Graphical front-end for `atproxy` (https://github.com/tonghuaroot/atproxy),
a Go binary that performs a transparent TCP-to-SOCKS5 relay on rooted
Android devices using iptables REDIRECT + SO_ORIGINAL_DST.

Features:
  - "Test root": runs `su -c "id"` and verifies uid=0.
  - Multi-app target list (package name or numeric UID), with an optional
    "Pick installed apps" dialog that lists packages via `pm list packages`
    and has a live search/filter box.
  - Start/Stop atproxy: the bundled `bin/atproxy` is copied to
    /data/local/tmp/atproxy (chmod 755) and run with nohup; its log file
    /data/local/tmp/atproxy.log is tailed into the GUI log every 1.5s.
  - Apply/Clear iptables rules for every resolved UID in the app list.
  - Persistent storage: proxy, scheme, target apps and recent log history
    are saved to JSON/text files in Kivy's user_data_dir and restored on
    startup.
  - Proxy scheme selector (socks5:// or http://) with URL validation.
  - About / Support popup with clickable project and upstream links.

Run locally for testing:
    python main.py
"""

import json
import os
import re
import shlex
import subprocess
import threading
import time
import webbrowser
from urllib.parse import urlparse

from kivy.app import App
from kivy.clock import Clock
from kivy.lang import Builder
from kivy.properties import StringProperty
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.checkbox import CheckBox
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput


# Full paths to su, tried in this order (Android devices vary).
SU_CANDIDATES = ("/system/bin/su", "/system/xbin/su")

# Timeout (seconds) for short su commands so the GUI never hangs forever.
SU_TIMEOUT = 30

# Remote locations on the Android device (writable/executable by root).
ATPROXY_REMOTE = "/data/local/tmp/atproxy"
ATPROXY_LOG = "/data/local/tmp/atproxy.log"
ATPROXY_PID = "/data/local/tmp/atproxy.pid"

# Local listen port for atproxy (iptables REDIRECT target).
ATPROXY_PORT = 8118

# How often (seconds) the atproxy log file is tailed into the GUI log.
LOG_TAIL_INTERVAL = 1.5

# Persistent storage file names (inside Kivy's user_data_dir).
CONFIG_FILENAME = "config.json"
LOG_HISTORY_FILENAME = "last_log.txt"

# How many recent log lines to restore on startup / keep when trimming.
MAX_LOG_HISTORY_LINES = 200

# Proxy schemes offered in the scheme spinner.
PROXY_SCHEMES = ("socks5://", "http://")

# App version shown in the About / Support popup.
# Keep in sync with `version` in buildozer.spec.
APP_VERSION = "1.0.0"

# Project / upstream links shown in the About / Support popup.
PROJECT_URL = "https://github.com/Reza8181/atproxy-gui"
ISSUES_URL = "https://github.com/Reza8181/atproxy-gui/issues"
UPSTREAM_URL = "https://github.com/tonghuaroot/atproxy"


def open_url(url):
    """
    Open a URL in the device browser.

    On Android this uses a jnius Intent (ACTION_VIEW + Uri.parse); on
    desktop (or if jnius is unavailable) it falls back to webbrowser.open.
    Returns True if the URL was opened, False on failure.
    """
    try:
        # Android path: jnius is only available inside the APK build.
        from jnius import autoclass  # noqa: F401 (import inside try)
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        PythonActivity.mActivity.startActivity(intent)
        return True
    except Exception:
        pass
    try:
        # Desktop fallback.
        return bool(webbrowser.open(url))
    except Exception:
        return False


def find_su_path():
    """
    Return the first existing, executable su binary from SU_CANDIDATES,
    or None if no su is available (e.g. when running on desktop).
    """
    for path in SU_CANDIDATES:
        if os.path.exists(path) and os.access(path, os.X_OK):
            return path
    return None


def run_su_command(command, timeout=SU_TIMEOUT):
    """
    Run a shell command as root via `su -c <command>`.

    The command is passed as a SINGLE string argument to `su -c`
    (argv: [su_path, "-c", command]) - never split into separate argv
    elements, because su's -c expects one shell command string.

    stdout and stderr are merged (stderr=STDOUT) so the caller sees
    everything in one captured output string.

    Returns a dict:
        {"ok": bool, "su_path": str|None, "returncode": int|None,
         "output": str, "error": str|None}
    """
    su_path = find_su_path()
    if su_path is None:
        return {
            "ok": False,
            "su_path": None,
            "returncode": None,
            "output": "",
            "error": "su binary not found (tried: {})".format(
                ", ".join(SU_CANDIDATES)
            ),
        }

    try:
        # Capture both stdout and stderr into a single stream.
        proc = subprocess.run(
            [su_path, "-c", command],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return {
            "ok": proc.returncode == 0,
            "su_path": su_path,
            "returncode": proc.returncode,
            "output": (proc.stdout or "").strip(),
            "error": None if proc.returncode == 0 else
                     "su exited with code {}".format(proc.returncode),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "su_path": su_path,
            "returncode": None,
            "output": "",
            "error": "command timed out after {}s (did the su prompt block?)".format(
                timeout
            ),
        }
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "su_path": su_path,
            "returncode": None,
            "output": "",
            "error": "failed to run su: {}".format(exc),
        }


class AppRow(BoxLayout):
    """One row in the target-app list: app name + Remove button."""
    app_name = StringProperty("")


class AtproxyGuiApp(App):
    """Main Kivy application class."""

    # Status text shown in the header (bound to the .kv file).
    status_text = StringProperty("Idle")

    def build(self):
        self.title = "atproxy GUI"

        # Target apps: list of package names or numeric UIDs.
        self.apps = []

        # atproxy runtime state.
        self._atproxy_running = False
        self._log_tail_offset = 1        # next byte offset for `tail -c +N`
        self._log_tail_event = None      # Clock interval handle
        self._tail_busy = False          # avoid overlapping tail threads

        # Load the declarative layout from atproxy.kv (same folder as this file).
        kv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "atproxy.kv")
        root = Builder.load_file(kv_path)

        # Once the widget tree is attached (self.root set), restore saved
        # config + recent log history and render the app list.
        Clock.schedule_once(lambda dt: self._load_persisted_state(), 0)
        return root

    # ------------------------------------------------------------------
    # Thread-safe logging / status helpers
    # ------------------------------------------------------------------
    def log(self, message):
        """Append a timestamped line to the scrollable log area (thread-safe)."""
        # Kivy widgets must only be touched on the main thread.
        if threading.current_thread() is not threading.main_thread():
            Clock.schedule_once(lambda dt: self.log(message), 0)
            return

        timestamp = time.strftime("%H:%M:%S")
        line = "[{}] {}\n".format(timestamp, message)

        root = self.root
        if root is not None:
            log_label = root.ids.get("log_label")
            if log_label is not None:
                log_label.text += line

            # Auto-scroll the log view to the bottom (scroll_y=0 is the bottom).
            log_scroll = root.ids.get("log_scroll")
            if log_scroll is not None:
                log_scroll.scroll_y = 0

        # Persist the line so recent history survives app restarts.
        self._append_log_file(line)

        # Mirror to stdout so it is visible when running on desktop.
        print(line, end="")

    def set_status(self, text):
        """Update the header status line (thread-safe)."""
        if threading.current_thread() is not threading.main_thread():
            Clock.schedule_once(lambda dt: self.set_status(text), 0)
            return
        self.status_text = text

    def _log_output(self, prefix, output):
        """Log multi-line command output, one line per log entry."""
        if not output:
            return
        for line in output.splitlines():
            self.log("{}{}".format(prefix, line))

    # ------------------------------------------------------------------
    # Persistent storage (config.json + last_log.txt in user_data_dir)
    # ------------------------------------------------------------------
    def _storage_dir(self):
        """Return (and create) the app's private storage directory."""
        directory = self.user_data_dir
        try:
            os.makedirs(directory, exist_ok=True)
        except Exception:
            pass
        return directory

    def _config_path(self):
        return os.path.join(self._storage_dir(), CONFIG_FILENAME)

    def _log_history_path(self):
        return os.path.join(self._storage_dir(), LOG_HISTORY_FILENAME)

    def _append_log_file(self, line):
        """Append a log line to last_log.txt, keeping the file bounded."""
        try:
            path = self._log_history_path()
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
            # Trim the file if it grows too large (keep the most recent lines).
            if os.path.getsize(path) > 256 * 1024:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()[-MAX_LOG_HISTORY_LINES:]
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
        except Exception:
            # Persistence must never break logging.
            pass

    def _save_config(self):
        """Save proxy, scheme and target apps to config.json (atomic write)."""
        if self.root is None:
            return
        try:
            proxy_input = self.root.ids.get("proxy_input")
            spinner = self.root.ids.get("proxy_scheme")
            data = {
                "proxy": (proxy_input.text or "").strip() if proxy_input else "",
                "scheme": spinner.text if spinner else PROXY_SCHEMES[0],
                "apps": list(self.apps),
            }
            path = self._config_path()
            tmp_path = path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, path)
        except Exception as exc:
            self.log("WARNING: could not save config: {}".format(exc))

    def _load_persisted_state(self):
        """Restore saved proxy/scheme/apps and recent log history on startup."""
        root = self.root
        if root is None:
            return

        # --- 1. Restore recent log history ---
        try:
            path = self._log_history_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()[-MAX_LOG_HISTORY_LINES:]
                if lines:
                    log_label = root.ids.get("log_label")
                    if log_label is not None:
                        log_label.text = "\n".join(lines) + "\n"
        except Exception as exc:
            self.log("WARNING: could not load log history: {}".format(exc))

        # --- 2. Restore config (proxy, scheme, apps) ---
        restored = False
        try:
            path = self._config_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                proxy = data.get("proxy", "")
                scheme = data.get("scheme", PROXY_SCHEMES[0])
                apps = data.get("apps", [])

                proxy_input = root.ids.get("proxy_input")
                if proxy_input is not None and isinstance(proxy, str) and proxy:
                    proxy_input.text = proxy

                spinner = root.ids.get("proxy_scheme")
                if spinner is not None and scheme in PROXY_SCHEMES:
                    spinner.text = scheme

                if isinstance(apps, list):
                    self.apps = [str(a).strip() for a in apps if str(a).strip()]
                restored = True
        except Exception as exc:
            self.log("WARNING: could not load saved config: {}".format(exc))

        # Render the restored app list.
        self._rebuild_app_list()

        # Save automatically whenever the proxy or scheme changes.
        proxy_input = root.ids.get("proxy_input")
        if proxy_input is not None:
            proxy_input.bind(text=lambda inst, val: self._save_config())
        spinner = root.ids.get("proxy_scheme")
        if spinner is not None:
            spinner.bind(text=lambda inst, val: self._save_config())

        if restored:
            self.log("Restored saved config: {} app(s), proxy={!r}.".format(
                len(self.apps),
                (proxy_input.text if proxy_input else "")))

    # ------------------------------------------------------------------
    # Proxy scheme / validation helpers
    # ------------------------------------------------------------------
    def _selected_scheme(self):
        """Return the currently selected proxy scheme (default socks5://)."""
        spinner = self.root.ids.get("proxy_scheme") if self.root else None
        text = spinner.text if spinner else PROXY_SCHEMES[0]
        return text if text in PROXY_SCHEMES else PROXY_SCHEMES[0]

    def _effective_proxy(self):
        """
        Build and validate the effective upstream proxy URL.

        If the user typed a full URL (contains "://"), it is respected as-is;
        otherwise the selected scheme is prepended. Returns (url, error).
        """
        proxy_input = self.root.ids.get("proxy_input") if self.root else None
        raw = (proxy_input.text or "").strip() if proxy_input else ""
        if not raw:
            return None, "upstream proxy is empty (e.g. 192.168.1.10:7897)"

        if "://" in raw:
            candidate = raw
        else:
            candidate = self._selected_scheme() + raw

        try:
            parsed = urlparse(candidate)
            port = parsed.port
        except ValueError as exc:
            return None, "invalid proxy URL {!r}: {}".format(candidate, exc)

        if parsed.scheme not in ("socks5", "socks5h", "http", "https"):
            return None, "unsupported proxy scheme {!r} (use socks5:// or http://)".format(
                parsed.scheme)
        if not parsed.hostname:
            return None, "proxy is missing a host: {!r}".format(candidate)
        if port is None:
            return None, "proxy is missing a port (e.g. host:7897): {!r}".format(candidate)
        if not (1 <= port <= 65535):
            return None, "proxy port out of range: {}".format(port)
        return candidate, None

    # ------------------------------------------------------------------
    # Multi-app target list
    # ------------------------------------------------------------------
    def on_add_app(self):
        """Add the package name / UID currently typed in the input field."""
        target_input = self.root.ids.get("target_input")
        value = (target_input.text or "").strip() if target_input else ""
        if not value:
            self.log("ERROR: enter a package name or numeric UID first.")
            return
        if value in self.apps:
            self.log("App already in list: {}".format(value))
            return
        self.apps.append(value)
        if target_input is not None:
            target_input.text = ""
        self._rebuild_app_list()
        self.log("Added app: {}".format(value))
        self._save_config()

    def on_remove_app(self, name):
        """Remove an app from the target list."""
        if name in self.apps:
            self.apps.remove(name)
            self._rebuild_app_list()
            self.log("Removed app: {}".format(name))
            self._save_config()

    def _rebuild_app_list(self):
        """Rebuild the visible list of added apps."""
        box = self.root.ids.get("app_list_box")
        if box is None:
            return
        box.clear_widgets()
        if not self.apps:
            placeholder = Label(
                text="No apps added yet",
                size_hint_y=None,
                height="30dp",
                font_size="12sp",
                color=(0.55, 0.55, 0.58, 1),
            )
            box.add_widget(placeholder)
            return
        for name in self.apps:
            box.add_widget(AppRow(app_name=name))

    def on_pick_apps(self):
        """List installed packages via `pm list packages` and show a picker."""
        self.set_status("Loading installed apps...")
        self.log("Loading installed packages: su -c \"pm list packages\" ...")

        def worker():
            result = run_su_command("pm list packages")
            Clock.schedule_once(lambda dt: self._show_pick_popup(result), 0)

        threading.Thread(target=worker, daemon=True).start()

    def _show_pick_popup(self, result):
        """Show a multi-select popup of installed packages."""
        if not result["ok"]:
            self.log("ERROR: could not list packages: {}".format(result["error"]))
            self._log_output("  ", result["output"])
            self.set_status("Package list failed")
            return

        packages = sorted({
            line.strip()[len("package:"):]
            for line in result["output"].splitlines()
            if line.strip().startswith("package:")
        })
        if not packages:
            self.log("ERROR: no packages returned by pm list packages.")
            self.set_status("No packages found")
            return

        self.log("Found {} installed packages.".format(len(packages)))

        content = BoxLayout(orientation="vertical", spacing=8, padding=8)

        # Live search box: filters the package list as the user types.
        search_input = TextInput(
            hint_text="Search packages...",
            multiline=False,
            size_hint_y=None,
            height="40dp",
            padding=[10, 10],
        )
        content.add_widget(search_input)

        scroll = ScrollView(do_scroll_x=False)
        listbox = BoxLayout(orientation="vertical", size_hint_y=None, spacing=4)
        listbox.bind(minimum_height=listbox.setter("height"))

        rows = []  # (package_name, CheckBox, row_widget)
        for pkg in packages:
            row = BoxLayout(size_hint_y=None, height="36dp", spacing=8)
            cb = CheckBox(size_hint_x=None, width="40dp")
            if pkg in self.apps:
                cb.active = True
            lbl = Label(text=pkg, halign="left", valign="middle", font_size="12sp")
            lbl.bind(size=lambda l, s: setattr(l, "text_size", s))
            row.add_widget(cb)
            row.add_widget(lbl)
            listbox.add_widget(row)
            rows.append((pkg, cb, row))

        scroll.add_widget(listbox)
        content.add_widget(scroll)

        def apply_filter(text):
            """Show only packages containing the query (case-insensitive)."""
            query = (text or "").strip().lower()
            for pkg, _cb, row in rows:
                match = (not query) or (query in pkg.lower())
                row.height = "36dp" if match else 0
                row.opacity = 1 if match else 0
                row.disabled = not match

        search_input.bind(text=lambda inst, val: apply_filter(val))

        btn_row = BoxLayout(size_hint_y=None, height="44dp", spacing=8)
        add_btn = Button(text="Add selected", bold=True)
        cancel_btn = Button(text="Cancel")
        btn_row.add_widget(add_btn)
        btn_row.add_widget(cancel_btn)
        content.add_widget(btn_row)

        popup = Popup(title="Pick installed apps", content=content,
                      size_hint=(0.92, 0.9), auto_dismiss=False)

        def add_selected(_btn):
            added = 0
            for pkg, cb, _row in rows:
                if cb.active and pkg not in self.apps:
                    self.apps.append(pkg)
                    added += 1
            self._rebuild_app_list()
            self.log("Added {} app(s) from picker.".format(added))
            self._save_config()
            popup.dismiss()

        add_btn.bind(on_release=add_selected)
        cancel_btn.bind(on_release=lambda _btn: popup.dismiss())
        popup.open()

    # ------------------------------------------------------------------
    # atproxy binary handling
    # ------------------------------------------------------------------
    def _bundled_atproxy_path(self):
        """
        Return the path of the bundled atproxy binary.

        On Android, p4a extracts the app's source (including bin/atproxy)
        into the app's private files directory; main.py runs from there, so
        the binary sits next to this script at <app_dir>/bin/atproxy.
        On desktop it is the project's bin/atproxy.
        """
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = [os.path.join(here, "bin", "atproxy")]
        try:
            user_dir = self.user_data_dir
        except Exception:
            user_dir = None
        if user_dir:
            candidates.append(os.path.join(user_dir, "bin", "atproxy"))
            candidates.append(os.path.join(user_dir, "app", "bin", "atproxy"))
        for path in candidates:
            if os.path.exists(path):
                return path
        # Return the primary candidate so callers can report the expected path.
        return candidates[0]

    def _install_atproxy_binary(self):
        """
        Copy the bundled atproxy binary to /data/local/tmp/atproxy and
        chmod 755 (the APK's private dir cannot be executed directly).

        Returns (ok, message).
        """
        src = self._bundled_atproxy_path()
        if not os.path.exists(src):
            return False, "bundled atproxy binary not found at {}".format(src)

        cmd = "cp {} {} && chmod 755 {}".format(
            shlex.quote(src), ATPROXY_REMOTE, ATPROXY_REMOTE)
        res = run_su_command(cmd)
        if not res["ok"]:
            return False, "failed to copy/chmod atproxy: {} {}".format(
                res["error"], res["output"])
        return True, "atproxy installed to {} (chmod 755)".format(ATPROXY_REMOTE)

    # ------------------------------------------------------------------
    # Start / stop atproxy
    # ------------------------------------------------------------------
    def on_start_atproxy(self):
        """Validate inputs, install the binary, and start atproxy in background."""
        proxy, error = self._effective_proxy()
        if proxy is None:
            self.log("ERROR: {}".format(error))
            self.set_status("Error: invalid proxy")
            return

        self._save_config()
        self.set_status("Starting atproxy...")
        self.log("Starting atproxy with proxy {} on port {} ...".format(
            proxy, ATPROXY_PORT))

        def worker():
            ok, msg = self._install_atproxy_binary()
            self.log(msg)
            if not ok:
                self.log("ERROR: cannot start atproxy (binary missing or copy failed).")
                self.set_status("Start failed")
                return

            # Run in background (nohup ... &), log to ATPROXY_LOG, save PID.
            start_cmd = (
                "nohup {bin} -p {proxy} -l :{port} > {log} 2>&1 < /dev/null & "
                "echo $! > {pid}; cat {pid}"
            ).format(
                bin=ATPROXY_REMOTE,
                proxy=shlex.quote(proxy),
                port=ATPROXY_PORT,
                log=ATPROXY_LOG,
                pid=ATPROXY_PID,
            )
            self.log("su -c \"{}\"".format(start_cmd))
            res = run_su_command(start_cmd, timeout=20)
            self._log_output("  ", res["output"])
            if not res["ok"]:
                self.log("ERROR: failed to start atproxy: {}".format(res["error"]))
                self.set_status("Start failed")
                return

            pid = res["output"].strip().splitlines()[-1] if res["output"] else ""
            if pid:
                self.log("atproxy started (PID {}).".format(pid))
            else:
                self.log("atproxy started (PID unavailable).")

            self._atproxy_running = True
            self._log_tail_offset = 1  # start reading log from the beginning
            self.set_status("atproxy running")
            Clock.schedule_once(lambda dt: self._start_log_tail(), 0)

        threading.Thread(target=worker, daemon=True).start()

    def on_stop_atproxy(self):
        """Stop atproxy via pkill."""
        self.set_status("Stopping atproxy...")
        self.log("Stopping atproxy: su -c \"pkill -f {}\" ...".format(ATPROXY_REMOTE))

        def worker():
            res = run_su_command("pkill -f {}".format(ATPROXY_REMOTE), timeout=15)
            self._log_output("  ", res["output"])
            if res["ok"]:
                self.log("atproxy stopped.")
            else:
                self.log("NOTE: pkill returned {} (atproxy may not be running).".format(
                    res["error"]))

            self._atproxy_running = False
            Clock.schedule_once(lambda dt: self._stop_log_tail(), 0)
            self.set_status("atproxy stopped")

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # atproxy log tailing (Clock.schedule_interval every 1.5s)
    # ------------------------------------------------------------------
    def _start_log_tail(self):
        """Start the periodic log-tail timer if not already running."""
        if self._log_tail_event is None:
            self._log_tail_event = Clock.schedule_interval(
                self._tail_atproxy_log, LOG_TAIL_INTERVAL)
            self.log("Tailing {} every {}s ...".format(
                ATPROXY_LOG, LOG_TAIL_INTERVAL))

    def _stop_log_tail(self):
        """Stop the periodic log-tail timer."""
        if self._log_tail_event is not None:
            Clock.unschedule(self._log_tail_event)
            self._log_tail_event = None

    def _tail_atproxy_log(self, _dt):
        """Read new bytes from the remote atproxy log and append them to the GUI."""
        if not self._atproxy_running or self._tail_busy:
            return
        self._tail_busy = True
        offset = self._log_tail_offset

        def worker():
            # `tail -c +N` starts at 1-based byte offset N.
            cmd = "tail -c +{} {} 2>/dev/null".format(offset, ATPROXY_LOG)
            res = run_su_command(cmd, timeout=10)
            new_text = res["output"] if res["ok"] else ""
            if new_text:
                # Advance the byte offset by the size of what we read.
                self._log_tail_offset = offset + len(
                    new_text.encode("utf-8", errors="replace"))
                for line in new_text.splitlines():
                    self.log("[atproxy] " + line)
            self._tail_busy = False

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # UID resolution
    # ------------------------------------------------------------------
    def _resolve_uid(self, entry):
        """
        Resolve one target entry to a numeric UID string.

        Numeric entries are used as-is. Package names are resolved with:
            su -c "pm list packages -U | grep -F 'package:<pkg> '"
        which returns lines like "package:org.telegram.messenger uid:10123".

        Returns (uid, error_message).
        """
        if entry.isdigit():
            return entry, None

        # Trailing space ensures an exact package match (not a prefix match).
        pattern = "package:{} ".format(entry)
        cmd = "pm list packages -U | grep -F {}".format(shlex.quote(pattern))
        res = run_su_command(cmd)
        if not res["ok"]:
            return None, "package not found or pm failed ({} {})".format(
                res["error"], res["output"])

        # Parse "package:<name> uid:<digits>" and require the exact package.
        uid_re = re.compile(r"^package:(\S+)\s+uid:(\d+)\s*$")
        for line in res["output"].splitlines():
            match = uid_re.match(line.strip())
            if match and match.group(1) == entry:
                return match.group(2), None
        return None, "could not parse UID from output: {!r}".format(res["output"])

    # ------------------------------------------------------------------
    # iptables apply / clear
    # ------------------------------------------------------------------
    def on_apply_iptables(self):
        """
        Resolve all target apps to UIDs and add REDIRECT rules for ports
        443 and 80.

        If ANY app fails to resolve, the whole apply is aborted (no partial
        rules) so the device never ends up with rules for only some apps.
        """
        if not self.apps:
            self.log("ERROR: no target apps in the list; add at least one app.")
            self.set_status("Error: empty app list")
            return

        apps_snapshot = list(self.apps)
        self.set_status("Applying iptables rules...")
        self.log("Applying iptables rules for {} app(s): {}".format(
            len(apps_snapshot), ", ".join(apps_snapshot)))

        def worker():
            # --- 1. Resolve every app to a UID ---
            resolved = []  # list of (entry, uid)
            failed = []
            for entry in apps_snapshot:
                uid, err = self._resolve_uid(entry)
                if uid is None:
                    failed.append(entry)
                    self.log("ERROR: failed to resolve {}: {}".format(entry, err))
                else:
                    resolved.append((entry, uid))
                    self.log("Resolved {} -> uid {}".format(entry, uid))

            if failed:
                self.log("ERROR: aborting iptables apply; unresolved app(s): {}".format(
                    ", ".join(failed)))
                self.set_status("Apply failed: unresolved app")
                return

            # --- 2. Apply REDIRECT rules for each UID and port ---
            failures = 0
            for entry, uid in resolved:
                for port in (443, 80):
                    cmd = (
                        "iptables -t nat -A OUTPUT -p tcp --dport {port} "
                        "-m owner --uid-owner {uid} "
                        "-j REDIRECT --to-ports {redir}"
                    ).format(port=port, uid=uid, redir=ATPROXY_PORT)
                    self.log("su -c \"{}\"".format(cmd))
                    res = run_su_command(cmd)
                    self._log_output("  ", res["output"])
                    if res["ok"]:
                        self.log("  OK ({} uid {} port {})".format(entry, uid, port))
                    else:
                        failures += 1
                        self.log("ERROR: iptables failed for {} (uid {}, port {}): {}".format(
                            entry, uid, port, res["error"]))

            if failures:
                self.log("iptables apply finished with {} error(s).".format(failures))
                self.set_status("Apply finished with errors")
            else:
                self.log("iptables rules applied for {} app(s).".format(len(resolved)))
                self.set_status("Rules applied")

        threading.Thread(target=worker, daemon=True).start()

    def on_clear_iptables(self):
        """Flush all nat OUTPUT rules: su -c "iptables -t nat -F OUTPUT"."""
        self.set_status("Clearing iptables rules...")
        self.log("Clearing iptables: su -c \"iptables -t nat -F OUTPUT\" ...")

        def worker():
            res = run_su_command("iptables -t nat -F OUTPUT")
            self._log_output("  ", res["output"])
            if res["ok"]:
                self.log("iptables nat OUTPUT chain cleared.")
                self.set_status("Rules cleared")
            else:
                self.log("ERROR: failed to clear iptables rules: {}".format(
                    res["error"]))
                self.set_status("Clear failed")

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # su verification test (Phase 2, Step 1)
    # ------------------------------------------------------------------
    def on_test_root(self):
        """
        Run `su -c "id"` in a background thread and log the result.

        The subprocess runs off the UI thread because su may show a root
        permission prompt and block; UI updates are marshalled back to the
        Kivy main thread via Clock.schedule_once.
        """
        self.status_text = "Testing root..."
        self.log('Testing root: su -c "id" ...')

        # Disable the button while the test is running to avoid double taps.
        test_btn = self.root.ids.get("test_root_button")
        if test_btn is not None:
            test_btn.disabled = True

        def worker():
            result = run_su_command("id")
            # UI updates must happen on the main thread.
            Clock.schedule_once(lambda dt: self._on_test_root_result(result), 0)

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_root_result(self, result):
        """Handle the finished `su -c "id"` result on the UI thread."""
        test_btn = self.root.ids.get("test_root_button")
        if test_btn is not None:
            test_btn.disabled = False

        if result["su_path"]:
            self.log("Using su: {}".format(result["su_path"]))
        else:
            self.log("ERROR: su binary not found. Tried: {}".format(
                ", ".join(SU_CANDIDATES)))
            self.log("(This is expected on a desktop; run on your rooted Android device.)")
            self.status_text = "su not found"
            return

        if result["output"]:
            # Log each output line separately for readability.
            for line in result["output"].splitlines():
                self.log("  " + line)
        else:
            self.log("  (no output)")

        if result["error"]:
            self.log("ERROR: {}".format(result["error"]))

        # Verify the expected root identity appears in the output.
        if result["ok"] and "uid=0" in result["output"]:
            self.log("SUCCESS: root access confirmed (uid=0 found).")
            self.status_text = "Root OK (uid=0)"
        else:
            self.log("FAILURE: root access NOT confirmed (uid=0 not found).")
            self.status_text = "Root test failed"

    # ------------------------------------------------------------------
    # Log helper
    # ------------------------------------------------------------------
    def on_clear_log(self):
        """Clear the log area (pure UI helper)."""
        log_label = self.root.ids.get("log_label")
        if log_label is not None:
            log_label.text = ""
        # Also clear the persisted log history.
        try:
            with open(self._log_history_path(), "w", encoding="utf-8"):
                pass
        except Exception:
            pass
        self.log("Log cleared")

    # ------------------------------------------------------------------
    # About / Support popup
    # ------------------------------------------------------------------
    def on_about(self):
        """Show the About / Support popup with clickable project links."""
        content = BoxLayout(orientation="vertical", spacing=8, padding=12)

        def add_label(text, **kwargs):
            lbl = Label(text=text, size_hint_y=None, halign="left",
                        valign="middle", **kwargs)
            lbl.bind(size=lambda l, s: setattr(l, "text_size", s))
            content.add_widget(lbl)
            return lbl

        add_label("atproxy GUI", height="30dp", font_size="20sp", bold=True,
                  color=(0.35, 0.72, 1, 1))
        add_label("Version: {}".format(APP_VERSION), height="22dp",
                  font_size="13sp")
        add_label("Author: @Reza8181", height="22dp", font_size="13sp")
        add_label(
            "This app wraps atproxy by tonghuaroot. "
            "atproxy is licensed under MIT.",
            height="40dp", font_size="12sp", color=(0.80, 0.80, 0.84, 1))

        # Clickable link buttons (jnius Intent on Android, webbrowser fallback).
        def add_link(label, url):
            btn = Button(
                text=label,
                size_hint_y=None,
                height="38dp",
                background_normal="",
                background_down="",
                background_color=(0.20, 0.42, 0.72, 1),
                color=(1, 1, 1, 1),
                font_size="12sp",
            )
            btn.bind(on_release=lambda _b: open_url(url))
            content.add_widget(btn)

        add_link("GitHub: github.com/Reza8181/atproxy-gui", PROJECT_URL)
        add_link("Report an Issue", ISSUES_URL)
        add_link("Upstream atproxy (MIT): github.com/tonghuaroot/atproxy",
                 UPSTREAM_URL)

        close_btn = Button(
            text="Close",
            size_hint_y=None,
            height="42dp",
            background_normal="",
            background_down="",
            background_color=(0.30, 0.30, 0.34, 1),
            color=(1, 1, 1, 1),
            bold=True,
        )
        content.add_widget(close_btn)

        popup = Popup(
            title="About / Support",
            content=content,
            size_hint=(0.92, None),
            height="330dp",
            auto_dismiss=True,
        )
        close_btn.bind(on_release=lambda _b: popup.dismiss())
        popup.open()


if __name__ == "__main__":
    AtproxyGuiApp().run()