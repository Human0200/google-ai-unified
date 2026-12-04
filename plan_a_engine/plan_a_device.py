#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Функции управления ADB, ROOT, frida-server и Google One для Plan A."""

import lzma
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
PKG = "com.google.android.apps.subscriptions.red"
VENDING = "com.android.vending"
ADB = None
SERIAL = None
FRIDA_PROCESS = None


def _build_adb_candidates():
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.environ.get("ADB_PATH", ""),
        str(BASE / "tools" / "platform-tools" / "adb.exe"),
        str(Path(local_app) / "Android" / "Sdk" / "platform-tools" / "adb.exe") if local_app else "",
    ]
    for drive in ("C:", "D:", "E:"):
        candidates.extend([
            rf"{drive}\Program Files\Netease\MuMuPlayer\nx_main\adb.exe",
            rf"{drive}\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
            rf"{drive}\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
            rf"{drive}\Program Files\Netease\MuMu\nx_main\adb.exe",
            rf"{drive}\Program Files (x86)\Netease\MuMuPlayer-12.0\shell\adb.exe",
            rf"{drive}\MuMu\MuMuPlayer\nx_main\adb.exe",
            rf"{drive}\LDPlayer\LDPlayer9\adb.exe",
            rf"{drive}\platform-tools\adb.exe",
        ])
    candidates.extend([
        "adb.exe",
        "adb",
        os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
        "/opt/homebrew/bin/adb",
        "/usr/local/bin/adb",
        "/usr/bin/adb",
    ])
    return candidates


def find_adb():
    for candidate in _build_adb_candidates():
        if not candidate:
            continue
        if candidate in ("adb", "adb.exe") or Path(candidate).exists():
            try:
                res = subprocess.run([candidate, "version"], capture_output=True, timeout=5)
                if res.returncode == 0:
                    return candidate
            except Exception:
                continue
    sys.exit("ADB не найден. Нажмите «Установить зависимости» или запустите INSTALL_DEPS.bat.")


def sh(*args, timeout=60, check=False):
    command = [ADB] + (["-s", SERIAL] if SERIAL else []) + list(args)
    result = subprocess.run(command, capture_output=True, timeout=timeout)
    if check and result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", "ignore")[:300])
    return result.stdout.decode("utf-8", "ignore").strip()


def note(message):
    print("   %s" % message, flush=True)


def ok(message):
    print("   [OK] %s" % message, flush=True)


def warn(message):
    print("   [!] %s" % message, flush=True)


def pick_device():
    global SERIAL
    preferred = os.environ.get("PLAN_A_SERIAL", "").strip()
    if preferred:
        if ":" in preferred:
            try:
                sh("connect", preferred, timeout=10)
            except Exception:
                pass
        output = sh("devices")
        if any(line.startswith(preferred + "\tdevice") for line in output.splitlines()[1:]):
            SERIAL = preferred
            ok("Устройство подключено: %s" % SERIAL)
            return

    output = sh("devices")
    lines = [line for line in output.splitlines()[1:] if "\tdevice" in line]
    if not lines:
        for port in ("16384", "16416", "16544", "7555", "62001", "21503", "5555"):
            try:
                sh("connect", "127.0.0.1:%s" % port, timeout=10)
            except Exception:
                pass
            output = sh("devices")
            lines = [line for line in output.splitlines()[1:] if "\tdevice" in line]
            if lines:
                note("Подключён эмулятор 127.0.0.1:%s" % port)
                break
    if not lines:
        sys.exit("Устройство не обнаружено. Запустите MuMu Player 12 и включите ADB.")
    SERIAL = lines[0].split("\t")[0]
    ok("Устройство подключено: %s" % SERIAL)


def ensure_root():
    def current_id():
        try:
            return sh("shell", "id", timeout=15)
        except Exception:
            return ""

    uid = current_id()
    if "uid=0" not in uid:
        try:
            sh("root", timeout=20)
            time.sleep(2)
            uid = current_id()
        except Exception:
            pass
    if "uid=0" not in uid:
        try:
            uid = sh("shell", "su -c id", timeout=15)
        except Exception:
            uid = ""
    if "uid=0" not in uid:
        sys.exit("Нет ROOT-прав на устройстве. Включите ROOT в настройках MuMu и перезапустите эмулятор.")


def kill_frida_processes():
    sh("shell", "ps -A | grep frida | awk '{print $2}' | xargs -r kill -9")


def stop_frida_server():
    global FRIDA_PROCESS
    if FRIDA_PROCESS and FRIDA_PROCESS.poll() is None:
        try:
            FRIDA_PROCESS.terminate()
            FRIDA_PROCESS.wait(timeout=3)
        except Exception:
            try:
                FRIDA_PROCESS.kill()
            except Exception:
                pass
    FRIDA_PROCESS = None
    kill_frida_processes()


def ensure_frida_server(port=27042):
    """Запускает на устройстве frida-server точно совпадающей с ПК версии."""
    global FRIDA_PROCESS
    stop_frida_server()
    try:
        import frida
        version = frida.__version__
    except Exception:
        sys.exit("Frida не установлена на ПК. Нажмите «Установить зависимости» или запустите INSTALL_DEPS.bat.")

    remote = "/data/local/tmp/frida-server-%s" % version
    if not sh("shell", "ls %s 2>/dev/null" % remote):
        abi = sh("shell", "getprop ro.product.cpu.abi") or "arm64-v8a"
        arch = {
            "arm64-v8a": "arm64",
            "armeabi-v7a": "arm",
            "armeabi": "arm",
            "x86_64": "x86_64",
            "x86": "x86",
        }.get(abi, "arm64")

        runtime_dir = BASE / ".runtime"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        cached_raw = runtime_dir / f"frida-server-{version}-android-{arch}"
        if not cached_raw.is_file() or cached_raw.stat().st_size < 5_000_000:
            url = (
                "https://github.com/frida/frida/releases/download/%s/"
                "frida-server-%s-android-%s.xz" % (version, version, arch)
            )
            note("Загрузка frida-server %s (%s)..." % (version, arch))
            packed = Path(tempfile.gettempdir()) / f"plan-a-frida-{version}-{arch}.xz"
            req = urllib.request.Request(url, headers={"User-Agent": "Crispys-Ultra-Studio/1.0"})
            with urllib.request.urlopen(req, timeout=180) as response, open(packed, "wb") as target:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)
            with lzma.open(packed, "rb") as source, open(cached_raw, "wb") as target:
                while True:
                    chunk = source.read(256 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)
            try:
                packed.unlink(missing_ok=True)
            except Exception:
                pass
        sh("push", str(cached_raw), remote, timeout=180, check=True)
        sh("shell", "chmod 755 %s" % remote, check=True)

    command = [ADB] + (["-s", SERIAL] if SERIAL else []) + [
        "shell", "%s -l 0.0.0.0:%d" % (remote, port),
    ]
    FRIDA_PROCESS = subprocess.Popen(
        command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(40):
        if ":%d" % port in sh("shell", "ss -ltnp 2>/dev/null | grep %d" % port, timeout=5):
            ok("Frida-сервер %s запущен на порту %d" % (version, port))
            return
        if FRIDA_PROCESS.poll() is not None:
            break
        time.sleep(0.25)
    stop_frida_server()
    sys.exit("Не удалось запустить frida-server. Проверьте ROOT-доступ и очистите процессы (этап 99).")


def ensure_vending():
    if sh("shell", "pidof %s" % VENDING, timeout=6):
        return
    sh("shell", "monkey -p %s -c android.intent.category.LAUNCHER 1" % VENDING, timeout=15)
    for _ in range(15):
        time.sleep(0.4)
        if sh("shell", "pidof %s" % VENDING, timeout=6):
            time.sleep(0.8)
            return
    warn("Google Play не запустился автоматически — откройте его вручную при необходимости.")


def ensure_network():
    proxy = sh("shell", "settings get global http_proxy", timeout=6)
    if proxy and proxy not in ("null", ":0"):
        sh("shell", "settings put global http_proxy :0", timeout=6)
        warn("Сброшен системный прокси устройства (был %s)" % proxy)
    pkgs = sh("shell", "pm list packages", timeout=10)
    for package in ("com.github.metacubex.clash.meta", "com.github.kr328.clash"):
        if package in pkgs:
            sh("shell", "am force-stop %s" % package, timeout=8)
            warn("Временно остановлен %s" % package)


def launch_app():
    sh("shell", "am force-stop %s" % PKG, timeout=8)
    time.sleep(0.4)
    # Try direct Activity launch first (much faster than waiting 25s on monkey)
    sh("shell", "am start -n %s/%s.LauncherActivity" % (PKG, PKG), timeout=12)
    for attempt in range(10):
        time.sleep(0.4)
        pid = sh("shell", "pidof %s" % PKG, timeout=6)
        if pid.strip().isdigit():
            time.sleep(0.8)
            return int(pid)
    sh("shell", "monkey -p %s -c android.intent.category.LAUNCHER 1" % PKG, timeout=15)
    for _ in range(15):
        time.sleep(0.5)
        pid = sh("shell", "pidof %s" % PKG, timeout=6)
        if pid.strip().isdigit():
            time.sleep(1.0)
            return int(pid)
    return 0
