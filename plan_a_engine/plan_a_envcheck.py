#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проверка и автонастройка окружения Plan A (Python, Frida, ADB, ROOT, Google One, Billing)."""

import argparse
import lzma
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
REPORT_DIR = BASE / "multiline-ultra-report"
RUNTIME_DIR = BASE / ".runtime"
MODULE_APK = BASE / "modules" / "module_910.apk"

PKG_ONE = "com.google.android.apps.subscriptions.red"
PKG_PLAY = "com.android.vending"
FRIDA_SPEC = "frida>=16,<17"
FRIDA_MAJOR = 16
EMULATOR_PORTS = ("16384", "16416", "16544", "7555", "62001", "21503", "5555")

ADB = None
SERIAL = None
FAILS = []
WARNS = []


def _adb_candidates():
    local_app = os.environ.get("LOCALAPPDATA", "")
    items = [
        os.environ.get("ADB_PATH", ""),
        str(BASE / "tools" / "platform-tools" / "adb.exe"),
        str(Path(local_app) / "Android" / "Sdk" / "platform-tools" / "adb.exe") if local_app else "",
    ]
    for drive in ("C:", "D:", "E:"):
        items.extend([
            rf"{drive}\Program Files\Netease\MuMuPlayer\nx_main\adb.exe",
            rf"{drive}\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
            rf"{drive}\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
            rf"{drive}\Program Files\Netease\MuMu\nx_main\adb.exe",
            rf"{drive}\Program Files (x86)\Netease\MuMuPlayer-12.0\shell\adb.exe",
            rf"{drive}\MuMu\MuMuPlayer\nx_main\adb.exe",
            rf"{drive}\LDPlayer\LDPlayer9\adb.exe",
            rf"{drive}\platform-tools\adb.exe",
        ])
    return items


def ok(msg):
    print("   [OK] %s" % msg, flush=True)


def warn(msg):
    print("   [!]  %s" % msg, flush=True)
    WARNS.append(msg)


def bad(msg):
    print("   [X]  %s" % msg, flush=True)
    FAILS.append(msg)


def note(msg):
    print("   ... %s" % msg, flush=True)


def head(msg):
    print("\n[%s]" % msg, flush=True)


def run(cmd, timeout=120):
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return (
            proc.returncode,
            proc.stdout.decode("utf-8", "ignore").strip(),
            proc.stderr.decode("utf-8", "ignore").strip(),
        )
    except FileNotFoundError:
        return 127, "", "Команда не найдена: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "Превышено время ожидания: %s" % " ".join(cmd)
    except Exception as exc:
        return 1, "", str(exc)


def sh(*args, timeout=60):
    if not ADB:
        return ""
    cmd = [ADB] + (["-s", SERIAL] if SERIAL else []) + list(args)
    code, out, _ = run(cmd, timeout=timeout)
    return out if code == 0 else ""


def check_python():
    head("Python")
    version = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info < (3, 9):
        bad("Версия Python %s слишком старая (требуется 3.9+)" % version)
        return False
    ok("Python %s готов" % version)
    return True


def frida_version():
    code, out, _ = run([sys.executable, "-c", "import frida;print(frida.__version__)"], timeout=60)
    if code != 0 or not out:
        return ""
    return out.splitlines()[-1].strip()


def install_frida():
    variants = [
        ([], "PyPI"),
        (["-i", "https://pypi.org/simple"], "PyPI mirror"),
    ]
    for extra, label in variants:
        note("Установка %s (%s)..." % (FRIDA_SPEC, label))
        code, out, err = run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"] + extra + [FRIDA_SPEC],
            timeout=900,
        )
        if code == 0:
            ok("Frida установлена (%s)" % label)
            return True
        tail = (err or out).splitlines()[-2:]
        warn("Не удалось установить через %s: %s" % (label, " / ".join(tail)))
    return False


def check_frida(fix):
    head("Frida (ПК)")
    version = frida_version()
    if version and version.split(".")[0] == str(FRIDA_MAJOR):
        ok("Frida %s установлена (совместима с 16.x)" % version)
        return version
    if version:
        bad("Найдена Frida %s, но требуется ветка 16.x" % version)
    else:
        bad("Библиотека Frida не установлена")
    if fix and install_frida():
        version = frida_version()
        if version and version.split(".")[0] == str(FRIDA_MAJOR):
            ok("Установлена Frida %s" % version)
            return version
    return ""


def find_adb():
    global ADB
    head("ADB")
    found = ""
    for candidate in _adb_candidates():
        if not candidate:
            continue
        p = Path(candidate)
        if p.is_file():
            code, _, _ = run([str(p), "version"], timeout=15)
            if code == 0:
                found = str(p)
                break
    if not found:
        which = shutil.which("adb")
        if which and Path(which).is_file():
            code, _, _ = run([which, "version"], timeout=15)
            if code == 0:
                found = which
    if not found:
        bad("ADB не найден. Нажмите «Установить зависимости» для автоматической загрузки platform-tools.")
        return ""
    ADB = found
    ok("ADB найден и работает")
    run([ADB, "start-server"], timeout=40)
    return found


def pick_device(fix):
    global SERIAL
    head("Устройство Android")
    out = sh("devices", timeout=25)
    lines = [line for line in out.splitlines()[1:] if "\tdevice" in line]
    if not lines and fix:
        for port in EMULATOR_PORTS:
            run([ADB, "connect", "127.0.0.1:%s" % port], timeout=10)
        out = sh("devices", timeout=25)
        lines = [line for line in out.splitlines()[1:] if "\tdevice" in line]
    if not lines:
        bad("Эмулятор не найден. Запустите MuMu Player 12 с включённым ADB и ROOT.")
        return False
    serials = [line.split("\t")[0] for line in lines]
    SERIAL = serials[0]
    ok("Подключено устройство: %s" % SERIAL)
    return True


def check_root():
    head("ROOT-права")
    uid = sh("shell", "id", timeout=15)
    if "uid=0" not in uid:
        sh("root", timeout=20)
        time.sleep(2)
        uid = sh("shell", "id", timeout=15)
    if "uid=0" not in uid:
        uid = sh("shell", "su -c id", timeout=15)
    if "uid=0" in uid:
        ok("ROOT активен (%s)" % uid.split(" ")[0])
        return True
    bad("Нет ROOT-доступа: включите ROOT в настройках MuMu и перезапустите эмулятор.")
    return False


def check_packages():
    head("Google Play и Google One")
    have = sh("shell", "pm list packages", timeout=40)
    if PKG_PLAY in have:
        ok("Google Play установлен")
    else:
        bad("Google Play не найден (требуется образ с Google Services).")
    if PKG_ONE in have:
        ok("Google One установлен")
        return True
    warn("Google One ещё не установлен — автопилот установит его автоматически при запуске.")
    return True


def check_module():
    head("Модуль Billing 9.1.0")
    if not MODULE_APK.is_file():
        bad("Отсутствует файл modules/module_910.apk")
        return False
    try:
        with zipfile.ZipFile(MODULE_APK) as archive:
            if archive.testzip():
                bad("Файл modules/module_910.apk повреждён")
                return False
    except Exception as exc:
        bad("Ошибка проверки module_910.apk: %s" % exc)
        return False
    ok("Модуль Billing 9.1.0 цел (%d байт)" % MODULE_APK.stat().st_size)
    return True


def prefetch_frida_server(version):
    head("Frida-сервер на устройстве")
    if not version or not ADB or not SERIAL:
        warn("Пропущено: требуется Frida 16.x и подключённый эмулятор.")
        return False
    remote = "/data/local/tmp/frida-server-%s" % version
    if sh("shell", "ls %s 2>/dev/null" % remote, timeout=15):
        ok("На устройстве уже установлен frida-server %s" % version)
        return True
    abi = sh("shell", "getprop ro.product.cpu.abi", timeout=15).strip() or "arm64-v8a"
    arch = {"arm64-v8a": "arm64", "armeabi-v7a": "arm", "armeabi": "arm", "x86_64": "x86_64", "x86": "x86"}.get(abi, "arm64")
    url = f"https://github.com/frida/frida/releases/download/{version}/frida-server-{version}-android-{arch}.xz"
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    packed = RUNTIME_DIR / f"frida-server-{version}-{arch}.xz"
    raw = RUNTIME_DIR / f"frida-server-{version}-android-{arch}"
    if not raw.is_file() or raw.stat().st_size < 5_000_000:
        note("Скачиваю frida-server %s (%s)..." % (version, arch))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Crispys-PlanA-Studio/1.0"})
            with urllib.request.urlopen(req, timeout=180) as resp, open(packed, "wb") as out_f:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out_f.write(chunk)
            with lzma.open(packed, "rb") as src, open(raw, "wb") as dst:
                while True:
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
            packed.unlink(missing_ok=True)
            if raw.stat().st_size < 5_000_000:
                raw.unlink(missing_ok=True)
                raise RuntimeError("Скачанный файл слишком мал (обрыв загрузки)")
            ok("frida-server скачан и распакован")
        except Exception as exc:
            bad("Ошибка загрузки frida-server: %s" % exc)
            return False
    code, out, err = run([ADB, "-s", SERIAL, "push", str(raw), remote], timeout=180)
    if code != 0:
        bad("Не удалось отправить frida-server на устройство: %s" % (err or out))
        return False
    sh("shell", "chmod 755 %s" % remote, timeout=20)
    ok("frida-server %s (%s) установлен на устройство" % (version, arch))
    return True


def check_dirs():
    head("Рабочая папка")
    try:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        probe = REPORT_DIR / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        ok("Папка состояний доступна для записи")
        return True
    except Exception as exc:
        bad("Нет прав на запись в рабочую папку: %s" % exc)
        return False


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Проверка и автонастройка окружения Plan A")
    parser.add_argument("--fix", action="store_true", help="Автоматически доустановить недостающее")
    parser.add_argument("--prefetch-frida-server", action="store_true", help="Загрузить frida-server на устройство")
    parser.add_argument("--skip-device", action="store_true", help="Проверить только ПК без устройства")
    args = parser.parse_args(argv)

    print("Проверка окружения Ultra Studio%s" % (" (автоисправление)" if args.fix else ""))
    check_python()
    version = check_frida(args.fix)
    adb_path = find_adb()
    check_dirs()
    check_module()

    if not args.skip_device and adb_path and pick_device(args.fix):
        check_root()
        check_packages()
        if args.prefetch_frida_server:
            prefetch_frida_server(version)

    if FAILS:
        print("\nНе пройдено проверок: %d" % len(FAILS))
        for item in FAILS:
            print(" - %s" % item)
        return 1
    print("\n[OK] Среда полностью готова к работе.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
