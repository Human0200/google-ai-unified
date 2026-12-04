#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Crispys AI · Ultra Studio — Full end-to-end autopilot pipeline (Emulator -> Google Login -> 01..06).

Stages:
  --mode provision  : Create a fresh MuMu Android 12 emulator, enable ROOT, launch & connect ADB.
  --mode full-auto  : Optional emulator creation -> optional Google login (email/pass/TOTP)
                      -> envcheck (01) -> inspect (02) -> auto 3 steps (04 -> 05 -> 06) with --auto-click.

All credentials (password, TOTP, card) are read strictly from environment variables and never logged.
"""

import argparse
import atexit
import base64
import hashlib
import hmac
import json
import os
import re
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

import plan_a_autopilot as autopilot
import plan_a_device as device

BASE = Path(__file__).resolve().parent
MAIN = BASE / "multiline_ultra.py"
ENVCHECK = BASE / "plan_a_envcheck.py"
STOP_FLAG_FILE = BASE / ".runtime" / ".stop_requested"
_ACTIVE_CHILD = None


def _is_stop_requested() -> bool:
    return STOP_FLAG_FILE.is_file()


def _terminate_active_child() -> None:
    global _ACTIVE_CHILD
    child = _ACTIVE_CHILD
    _ACTIVE_CHILD = None
    if child is None or child.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(child.pid), "/T", "/F"],
                capture_output=True,
                timeout=6,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception:
            pass
    try:
        child.kill()
    except Exception:
        pass


def _handle_stop_signal(signum, frame):
    _terminate_active_child()
    sys.exit(130)


atexit.register(_terminate_active_child)
for _sig in (signal.SIGINT, signal.SIGTERM):
    try:
        signal.signal(_sig, _handle_stop_signal)
    except Exception:
        pass

MUMU_CANDIDATES = [
    os.environ.get("MUMU_MANAGER_PATH", ""),
    r"C:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMu\nx_main\MuMuManager.exe",
]


def find_mumu_manager():
    for c in MUMU_CANDIDATES:
        if c and Path(c).exists():
            return c
    return ""


def run_mumu(mumu_exe, *args, timeout=60):
    proc = subprocess.run([mumu_exe, *args], capture_output=True, timeout=timeout)
    out = proc.stdout.decode("utf-8", "ignore").strip()
    err = proc.stderr.decode("utf-8", "ignore").strip()
    return proc.returncode, out, err


def list_mumu_indices(mumu_exe):
    code, out, _ = run_mumu(mumu_exe, "info", "-v", "all")
    if code != 0 or not out:
        return {}
    try:
        data = json.loads(out)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def provision_mumu_emulator(alias="acc1"):
    """Create a fresh MuMu Android 12 VM, enable ROOT, start it, and return ADB serial."""
    if sys.platform == "darwin":
        import subprocess as _sp
        from plan_a_device import find_adb
        adb = find_adb()
        out = _sp.run([adb, "devices"], capture_output=True, text=True, timeout=8).stdout
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                print(f"   [OK] macOS: использую подключённый эмулятор {parts[0]}", flush=True)
                return parts[0]
        raise RuntimeError("На macOS не найден подключённый эмулятор. Подключите MuMuPlayer по ADB и повторите.")

    mumu = find_mumu_manager()
    if not mumu:
        raise RuntimeError("MuMuManager.exe не найден. Установите MuMu Player 12.")

    print("=== [0/6] Создание нового эмулятора MuMu (Android 12 + ROOT) ===", flush=True)
    before = set(list_mumu_indices(mumu).keys())

    code, out, err = run_mumu(mumu, "create", "--version", "12", timeout=120)
    if code != 0:
        raise RuntimeError(f"Ошибка создания эмулятора MuMu: {err or out}")

    after_map = list_mumu_indices(mumu)
    new_keys = [k for k in after_map.keys() if k not in before]
    if not new_keys:
        # Fallback: pick highest numeric index
        numeric = sorted((int(k) for k in after_map.keys() if str(k).isdigit()))
        if not numeric:
            raise RuntimeError("Не удалось определить индекс созданного эмулятора MuMu")
        vm_idx = str(numeric[-1])
    else:
        vm_idx = str(sorted(new_keys, key=lambda x: int(x) if str(x).isdigit() else 0)[-1])

    print(f"   [OK] Создан эмулятор MuMu index={vm_idx}", flush=True)

    # Rename & enable ROOT + middle performance
    safe_name = f"Ultra-{re.sub(r'[^A-Za-z0-9_-]', '', alias) or 'acc1'}"
    run_mumu(mumu, "rename", "-v", vm_idx, "-n", safe_name)
    code_r, _, err_r = run_mumu(
        mumu, "setting", "-v", vm_idx,
        "--key", "root_permission", "--value", "true",
    )
    if code_r == 0:
        print("   [OK] Включён ROOT (root_permission=true)", flush=True)
    else:
        print(f"   [!] Предупреждение при включении ROOT: {err_r}", flush=True)

    print(f"   ... Запускаю эмулятор {safe_name} (index={vm_idx})...", flush=True)
    code_l, out_l, err_l = run_mumu(mumu, "control", "-v", vm_idx, "launch", timeout=60)
    if code_l != 0:
        raise RuntimeError(f"Не удалось запустить эмулятор: {err_l or out_l}")

    # Wait for Android boot & ADB port
    deadline = time.time() + 180
    adb_serial = ""
    while time.time() < deadline:
        time.sleep(3)
        info_map = list_mumu_indices(mumu)
        vm = info_map.get(vm_idx) or {}
        if vm.get("is_android_started") and vm.get("adb_port"):
            host = vm.get("adb_host_ip") or "127.0.0.1"
            port = vm.get("adb_port")
            adb_serial = f"{host}:{port}"
            print(f"   [OK] Android загружен, ADB порт: {adb_serial}", flush=True)
            break
    if not adb_serial:
        raise RuntimeError("Таймаут ожидания загрузки нового эмулятора MuMu (180с)")

    # Connect ADB and verify boot_completed + root
    device.ADB = device.find_adb()
    device.sh("connect", adb_serial, timeout=15)
    device.SERIAL = adb_serial
    for _ in range(30):
        boot = device.sh("shell", "getprop sys.boot_completed", timeout=10)
        if boot.strip() == "1":
            break
        time.sleep(2)
    device.ensure_root()
    # Prevent MuMu store from drawing pop-up ad overlays on top of Google screens
    device.sh("shell", "appops set com.mumu.store SYSTEM_ALERT_WINDOW deny 2>/dev/null || true", timeout=10)
    print(f"   [OK] Эмулятор {safe_name} ({adb_serial}) готов, ROOT активен!", flush=True)
    return adb_serial


def generate_totp(secret: str) -> str:
    """RFC 6238 6-digit TOTP generator (pure stdlib)."""
    clean = re.sub(r"[^A-Z2-7]", "", str(secret or "").upper())
    if not clean:
        return ""
    pad = "=" * ((8 - len(clean) % 8) % 8)
    key = base64.b32decode(clean + pad, casefold=True)
    counter = int(time.time() // 30)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def _is_google_account_signed_in(email: str = "") -> bool:
    """Authoritative check via Android AccountManager (dumpsys account)."""
    out = device.sh("shell", "dumpsys account", timeout=15)
    target = email.strip().lower()
    for line in out.splitlines():
        low = line.lower()
        if "account {" in low and "type=com.google" in low:
            if not target or target in low:
                return True
    return False


def auto_login_google_account(email: str, password: str, totp_secret: str = "") -> bool:
    """Automated Google account sign-in verified via Android AccountManager."""
    email = email.strip()
    if not email or not password:
        return True

    device.ADB = device.find_adb()
    if not device.SERIAL:
        device.pick_device()

    if _is_google_account_signed_in(email):
        print(f"   [OK] Аккаунт {email} уже выполнен на эмуляторе.", flush=True)
        return True

    print(f"=== [Вход в Google] Авторизация {email} на эмуляторе ===", flush=True)

    # Open Android Add Google Account screen
    device.sh(
        "shell",
        "am start -a android.settings.ADD_ACCOUNT_SETTINGS --esa account_types com.google",
        timeout=20,
    )
    time.sleep(3.5)

    next_labels = ("далее", "далі", "next")
    try_another_labels = (
        "другой способ",
        "попробовать другой способ",
        "інший спосіб",
        "спробувати інший спосіб",
        "try another way",
    )
    authenticator_labels = (
        "google authenticator",
        "приложении google authenticator",
        "додатку google authenticator",
        "authenticator app",
        "authenticator",
    )
    skip_recovery_labels = (
        "отмена",
        "скасувати",
        "cancel",
        "не включать",
        "не вмикати",
        "don't turn on",
        "do not turn on",
        "пропустить",
        "пропустити",
        "skip",
        "не сейчас",
        "не зараз",
        "not now",
        "нет, спасибо",
        "ні, дякую",
        "no thanks",
    )
    agree_labels = (
        "принимаю",
        "приймаю",
        "я согласен",
        "согласен",
        "принять",
        "прийняти",
        "i agree",
        "accept",
        "ещё",
        "ще",
        "more",
        "подтвердить",
        "підтвердити",
        "confirm",
    )
    captcha_keywords = (
        "captcha",
        "введите текст",
        "type the text",
        "я не робот",
        "i'm not a robot",
        "подтвердите, что вы не робот",
        "verify you're human",
        "введіть текст",
    )

    entered_email = False
    entered_password = False
    entered_totp = False
    clicked_another_way = False
    captcha_notified = False
    verified_idle = 0
    empty_dumps = 0

    allowed_login_pkgs = (
        "com.google.android.gms",
        "com.google.android.gsf",
        "com.android.settings",
        "com.android.vending",
        "com.google.android.setupwizard",
        "com.android.chrome",
        "com.google.android.webview",
    )

    deadline = time.time() + 260
    while time.time() < deadline:
        time.sleep(0.7)
        nodes = autopilot._dump_nodes()
        if not nodes:
            empty_dumps += 1
            if entered_email and not entered_password and empty_dumps >= 2:
                print("   [autopilot] ввод пароля (защищённый экран)...", flush=True)
                safe_pw = password.replace("\\", "\\\\").replace('"', '\\"').replace(" ", "%s")
                device.sh("shell", f'input text "{safe_pw}"', timeout=15)
                time.sleep(0.35)
                device.sh("shell", "input keyevent 66", timeout=8)
                entered_password = True
                empty_dumps = 0
                time.sleep(2.0)
            elif entered_password and empty_dumps >= 4 and _is_google_account_signed_in(email):
                print(f"   [OK] Вход в Google-аккаунт {email} завершён и подтверждён!", flush=True)
                return True
            continue
        empty_dumps = 0

        visible_pkgs = {n.get("pkg", "") for n in nodes if n.get("pkg") and n.get("pkg") != "com.android.systemui"}

        # If we already finished password and returned to Launcher/Home while AccountManager confirms sign-in -> DONE immediately!
        if visible_pkgs and not any(p in allowed_login_pkgs for p in visible_pkgs):
            if entered_password and _is_google_account_signed_in(email):
                print(f"   [OK] Вход в Google-аккаунт {email} завершён и подтверждён!", flush=True)
                return True
            foreign = next(iter(visible_pkgs))
            if "launcher" in foreign.lower() or foreign in ("com.mumu.store", "com.netease.mumu.launcher"):
                # Back on launcher before login completed — reopen Add Google Account screen
                device.sh("shell", "am start -a android.settings.ADD_ACCOUNT_SETTINGS --esa account_types com.google", timeout=15)
                time.sleep(1.5)
                continue
            print(f"   [anti-ad] Закрываю стороннее окно ({foreign})...", flush=True)
            device.sh("shell", "input keyevent 4", timeout=8)
            if "android" not in foreign.lower():
                device.sh("shell", f"am force-stop {foreign}", timeout=10)
            time.sleep(1.0)
            continue

        # Only consider nodes belonging to allowed Google/Android packages
        nodes = [n for n in nodes if not n.get("pkg") or n.get("pkg") in allowed_login_pkgs]
        if not nodes:
            continue

        all_text = " ".join((n["text"] + " " + n["desc"]).lower() for n in nodes)
        edits = [n for n in nodes if "EditText" in n["cls"] and n["enabled"]]

        # 0. CAPTCHA detection (pause and wait for user to solve in MuMu)
        if any(k in all_text for k in captcha_keywords):
            if not captcha_notified:
                print(
                    "\n[CAPTCHA] Обнаружена капча Google на экране эмулятора! "
                    "Пройдите капчу вручную в MuMu — автопилот ждёт и продолжит автоматически...\n",
                    flush=True,
                )
                captcha_notified = True
            time.sleep(1.5)
            continue
        elif captcha_notified:
            print("   [OK] Капча пройдена, продолжаю авто-вход...", flush=True)
            captcha_notified = False

        # Choose Google in account type list if shown
        if not entered_email:
            google_opt = autopilot._find_by_labels(nodes, ("google",), exact_first=True)
            if google_opt and not edits:
                autopilot._tap(google_opt["cx"], google_opt["cy"], "Google")
                time.sleep(1.2)
                continue

        # 1. Email input
        if not entered_email and edits and any(
            k in all_text for k in ("email", "почт", "телефон", "phone", "вход", "sign in")
        ):
            autopilot._tap(edits[0]["cx"], edits[0]["cy"], "поле Email")
            time.sleep(0.25)
            autopilot._input_text(email)
            time.sleep(0.35)
            nxt = autopilot._find_by_labels(nodes, next_labels)
            if nxt:
                autopilot._tap(nxt["cx"], nxt["cy"], nxt["text"] or "Далее")
            else:
                device.sh("shell", "input keyevent 66", timeout=8)
            entered_email = True
            time.sleep(1.2)
            continue

        # 2. Password input
        if entered_email and not entered_password and edits and any(
            k in all_text for k in ("парол", "password")
        ):
            autopilot._tap(edits[0]["cx"], edits[0]["cy"], "поле Пароль")
            time.sleep(0.25)
            safe_pw = password.replace("\\", "\\\\").replace('"', '\\"').replace(" ", "%s")
            device.sh("shell", f'input text "{safe_pw}"', timeout=15)
            time.sleep(0.35)
            nxt = autopilot._find_by_labels(nodes, next_labels)
            if nxt:
                autopilot._tap(nxt["cx"], nxt["cy"], nxt["text"] or "Далее")
            else:
                device.sh("shell", "input keyevent 66", timeout=8)
            entered_password = True
            time.sleep(1.5)
            continue

        # 3. After password: 2FA Google Authenticator selection + TOTP entry
        if entered_password and not entered_totp:
            auth_btn = autopilot._find_by_labels(nodes, authenticator_labels, exact_first=False, max_len=80)
            if auth_btn and not edits:
                autopilot._tap(auth_btn["cx"], auth_btn["cy"], "Google Authenticator")
                time.sleep(1.2)
                continue

            if not edits and not clicked_another_way:
                another_btn = autopilot._find_by_labels(nodes, try_another_labels, exact_first=False, max_len=60)
                if another_btn:
                    autopilot._tap(another_btn["cx"], another_btn["cy"], another_btn["text"] or "Другой способ")
                    clicked_another_way = True
                    time.sleep(1.2)
                    continue

            if totp_secret and edits and any(
                k in all_text for k in ("код", "code", "authenticator", "подтверж", "verif", "2-step", "двухэтап")
            ):
                code = generate_totp(totp_secret)
                if code:
                    print("   [autopilot] Ввожу 6-значный 2FA TOTP-код...", flush=True)
                    autopilot._tap(edits[0]["cx"], edits[0]["cy"], "поле 2FA кода")
                    time.sleep(0.25)
                    autopilot._input_text(code)
                    time.sleep(0.35)
                    nxt = autopilot._find_by_labels(nodes, next_labels)
                    if nxt:
                        autopilot._tap(nxt["cx"], nxt["cy"], nxt["text"] or "Далее")
                    else:
                        device.sh("shell", "input keyevent 66", timeout=8)
                    entered_totp = True
                    time.sleep(1.5)
                    continue

        # 4. Post-login onboarding screens (Recovery / Contacts Backup / Google Services ACCEPT)
        if entered_password:
            if any(k in all_text for k in (
                "резервное копирование контактов",
                "убедитесь, что вы всегда сможете войти",
                "резервный номер телефона",
                "добавить резервный адрес",
                "back up your contacts",
                "make sure you can always sign in",
            )):
                skip_btn = autopilot._find_by_labels(nodes, skip_recovery_labels)
                if skip_btn:
                    autopilot._tap(skip_btn["cx"], skip_btn["cy"], skip_btn["text"] or skip_btn["desc"])
                    time.sleep(1.0)
                    continue

            agree_btn = autopilot._find_by_labels(nodes, agree_labels)
            if agree_btn:
                autopilot._tap(agree_btn["cx"], agree_btn["cy"], agree_btn["text"] or agree_btn["desc"])
                time.sleep(1.0)
                continue

            skip_btn = autopilot._find_by_labels(nodes, skip_recovery_labels)
            if skip_btn:
                autopilot._tap(skip_btn["cx"], skip_btn["cy"], skip_btn["text"] or skip_btn["desc"])
                time.sleep(1.0)
                continue

            if _is_google_account_signed_in(email):
                verified_idle += 1
                if verified_idle >= 1:
                    print(f"   [OK] Вход в Google-аккаунт {email} подтверждён в системе Android.", flush=True)
                    return True
            else:
                verified_idle = 0

    if _is_google_account_signed_in(email):
        print(f"   [OK] Вход в Google-аккаунт {email} подтверждён.", flush=True)
        return True
    print("   [X] Не удалось завершить вход в Google-аккаунт (аккаунт не появился в Android).", flush=True)
    return False


def _dismiss_google_one_welcome():
    """Open Google One once and click 'Продолжить как ...' / 'Continue as ...' if shown."""
    device.sh("shell", f"monkey -p {device.PKG} -c android.intent.category.LAUNCHER 1", timeout=20)
    welcome_btns = (
        "продолжить как",
        "продовжити як",
        "continue as",
        "продолжить",
        "continue",
        "начать",
        "get started",
        "не сейчас",
        "not now",
        "пропустить",
        "skip",
        "нет, спасибо",
        "no thanks",
        "понятно",
        "got it",
    )
    for _ in range(4):
        time.sleep(2.5)
        nodes = autopilot._dump_nodes()
        if not nodes:
            empty_dumps += 1
            if entered_email and not entered_password and empty_dumps >= 2:
                print("   [autopilot] ввод пароля (защищённый экран)...", flush=True)
                safe_pw = password.replace("\\", "\\\\").replace('"', '\\"').replace(" ", "%s")
                device.sh("shell", f'input text "{safe_pw}"', timeout=15)
                time.sleep(0.35)
                device.sh("shell", "input keyevent 66", timeout=8)
                entered_password = True
                empty_dumps = 0
                time.sleep(2.0)
            elif entered_password and empty_dumps >= 4 and _is_google_account_signed_in(email):
                print(f"   [OK] Вход в Google-аккаунт {email} завершён и подтверждён!", flush=True)
                return True
            continue
        empty_dumps = 0
        btn = autopilot._find_by_labels(nodes, welcome_btns, exact_first=False)
        if btn:
            autopilot._tap(btn["cx"], btn["cy"], btn["text"] or btn["desc"])
        else:
            break


def ensure_google_one_installed(timeout_sec=150):
    """Ensure Google One is installed; if missing, open Play Store and click Install."""
    device.ADB = device.find_adb()
    if not device.SERIAL:
        device.pick_device()

    pkg = device.PKG
    if device.sh("shell", f"pm path {pkg}", timeout=10).strip():
        print("   [OK] Google One уже установлен на эмуляторе.", flush=True)
        _dismiss_google_one_welcome()
        return True

    print("=== [Google Play] Устанавливаю Google One из Google Play ===", flush=True)
    device.sh(
        "shell",
        f'am start -a android.intent.action.VIEW -d "market://details?id={pkg}"',
        timeout=20,
    )
    time.sleep(4.0)

    install_labels = ("установить", "встановити", "install")
    dismiss_labels = (
        "отмена", "скасувати", "cancel",
        "не включать", "не вмикати", "don't turn on",
        "нет, спасибо", "ні, дякую", "no thanks",
        "пропустить", "пропустити", "skip",
        "не сейчас", "не зараз", "not now",
        "принимаю", "принять", "accept",
    )
    clicked_install = False
    deadline = time.time() + timeout_sec

    while time.time() < deadline:
        if device.sh("shell", f"pm path {pkg}", timeout=10).strip():
            print("   [OK] Google One успешно установлен!", flush=True)
            time.sleep(0.8)
            _dismiss_google_one_welcome()
            return True

        time.sleep(0.8)
        nodes = autopilot._dump_nodes()
        if not nodes:
            empty_dumps += 1
            if entered_email and not entered_password and empty_dumps >= 2:
                print("   [autopilot] ввод пароля (защищённый экран)...", flush=True)
                safe_pw = password.replace("\\", "\\\\").replace('"', '\\"').replace(" ", "%s")
                device.sh("shell", f'input text "{safe_pw}"', timeout=15)
                time.sleep(0.35)
                device.sh("shell", "input keyevent 66", timeout=8)
                entered_password = True
                empty_dumps = 0
                time.sleep(2.0)
            elif entered_password and empty_dumps >= 4 and _is_google_account_signed_in(email):
                print(f"   [OK] Вход в Google-аккаунт {email} завершён и подтверждён!", flush=True)
                return True
            continue
        empty_dumps = 0

        if not clicked_install:
            all_t = " ".join((n["text"] + " " + n["desc"]).lower() for n in nodes)
            # Only click Install when Google One page is actually open inside Play Store (never an ad game!)
            play_nodes = [n for n in nodes if n.get("pkg") in ("", "com.android.vending")]
            if "google one" in all_t and play_nodes:
                inst_btn = autopilot._find_by_labels(play_nodes, install_labels)
                if inst_btn:
                    autopilot._tap(inst_btn["cx"], inst_btn["cy"], inst_btn["text"] or "Установить")
                    clicked_install = True
                    print("   ... Нажата кнопка «Установить» (Google One), жду завершения загрузки...", flush=True)
                    time.sleep(4.0)
                    continue
            elif play_nodes and "google one" not in all_t:
                # Re-open Google One store page if Play Store opened an ad/game instead
                device.sh("shell", f'am start -a android.intent.action.VIEW -d "market://details?id={pkg}"', timeout=20)
                time.sleep(2.0)

        dism = autopilot._find_by_labels(nodes, dismiss_labels)
        if dism:
            autopilot._tap(dism["cx"], dism["cy"], dism["text"] or dism["desc"])
            time.sleep(2.5)
            # Re-open Play Store page in case an onboarding screen blocked the first intent
            if not clicked_install:
                device.sh("shell", f'am start -a android.intent.action.VIEW -d "market://details?id={pkg}"', timeout=20)
                time.sleep(2.0)

    print("   [!] Не удалось дождаться установки Google One за отведённое время.", flush=True)
    return False


def refresh_google_one_ui():
    """Close stale Play checkout dialogs, reopen Google One, and pull-to-refresh so AI Ultra shows immediately."""
    try:
        device.ADB = device.find_adb()
        if not device.SERIAL:
            device.pick_device()
        print("   ... Обновляю экран Google One (чтобы сразу отобразился Google AI Ultra)...", flush=True)
        device.sh("shell", f"am force-stop {device.VENDING}", timeout=8)
        device.sh("shell", f"am force-stop {device.PKG}", timeout=8)
        time.sleep(0.5)
        device.sh("shell", f"monkey -p {device.PKG} -c android.intent.category.LAUNCHER 1", timeout=15)
        time.sleep(2.5)
        # Pull-to-refresh swipe down on Google One home screen
        device.sh("shell", "input swipe 960 280 960 920 350", timeout=8)
        time.sleep(1.5)
        print("   [OK] Google One обновлён — проверьте статус Google AI Ultra на экране.", flush=True)
    except Exception:
        pass


def run_subprocess(cmd, env):
    global _ACTIVE_CHILD
    if _is_stop_requested():
        return 130
    proc = subprocess.Popen(cmd, cwd=str(BASE), env=env)
    _ACTIVE_CHILD = proc
    try:
        return proc.wait()
    finally:
        if _ACTIVE_CHILD is proc:
            _ACTIVE_CHILD = None


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Crispys AI Ultra Studio Autopilot Pipeline (01 -> 06)")
    parser.add_argument("--mode", required=True, choices=["provision", "full-auto", "resume"])
    parser.add_argument("--state", required=True, help="Path to account state JSON")
    parser.add_argument("--alias", default="acc1", help="Account alias")
    parser.add_argument("--create-emulator", action="store_true", help="Create fresh MuMu Android 12 + ROOT")
    parser.add_argument("--auto-click", action="store_true", help="Auto-click Google Play checkout")
    args = parser.parse_args()

    env = dict(os.environ)

    if args.mode == "provision":
        serial = provision_mumu_emulator(args.alias)
        print(f"=== ГОТОВО: эмулятор создан и запущен ({serial}) ===", flush=True)
        return 0

    if args.mode == "resume":
        print(f"=== [ПРОДОЛЖЕНИЕ] Алиас «{args.alias}» — без создания нового эмулятора ===", flush=True)
        email = os.environ.get("PLAN_A_GOOGLE_EMAIL", "").strip()
        password = os.environ.get("PLAN_A_GOOGLE_PASSWORD", "").strip()
        totp = os.environ.get("PLAN_A_GOOGLE_TOTP", "").strip()
        if email and password:
            if not auto_login_google_account(email, password, totp):
                return 1
        if not ensure_google_one_installed():
            print("   [X] Google One не установлен — останавливаю, проверьте вход в Google Play.", flush=True)
            return 1

        last_stage = ""
        state_path = Path(args.state)
        if state_path.is_file():
            try:
                state_data = json.loads(state_path.read_text(encoding="utf-8"))
                last_stage = str(state_data.get("last_stage") or "").strip()
            except Exception:
                last_stage = ""

        if last_stage == "strip-base":
            print("   [OK] Все этапы (04 → 05 → 06) для этого алиаса уже завершены!", flush=True)
            inspect_state = str(BASE / "multiline-ultra-report" / "_inspect.json")
            return run_subprocess([sys.executable, "-u", str(MAIN), "--stage", "inspect", "--state", inspect_state], env)

        if last_stage == "add-ultra":
            stages_to_run = ["strip-base"]
            print("   [OK] Шаги 04 и 05 уже выполнены. Продолжаю с 06 (strip-base)...", flush=True)
        elif last_stage == "initial":
            stages_to_run = ["add-ultra", "strip-base"]
            print("   [OK] Шаг 04 уже выполнен. Продолжаю с 05 (add-ultra) → 06 (strip-base)...", flush=True)
        else:
            stages_to_run = ["auto"]
            print("   ... Сохранённых шагов ещё нет. Продолжаю с 04 → 05 → 06...", flush=True)

        for st in stages_to_run:
            cmd = [sys.executable, "-u", str(MAIN), "--stage", st, "--state", args.state]
            if args.auto_click:
                cmd.append("--auto-click")
            rc = run_subprocess(cmd, env)
            if rc != 0:
                return rc

        refresh_google_one_ui()
        print("\n=== [ГОТОВО 06/06] Подписка Google AI Ultra успешно оформлена! ===", flush=True)
        return 0

    # full-auto mode: smartly distinguish "resume unfinished same account" vs "start fresh new account"
    email = os.environ.get("PLAN_A_GOOGLE_EMAIL", "").strip()
    password = os.environ.get("PLAN_A_GOOGLE_PASSWORD", "").strip()
    totp = os.environ.get("PLAN_A_GOOGLE_TOTP", "").strip()

    existing_last_stage = ""
    existing_email = ""
    state_path = Path(args.state)
    if state_path.is_file():
        try:
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
            existing_last_stage = str(state_data.get("last_stage") or "").strip()
            existing_email = str(state_data.get("google_email") or "").strip().lower()
        except Exception:
            existing_last_stage = ""

    # Only auto-resume inside full-auto if previous run was UNFINISHED (initial / add-ultra)
    # AND it's the same account (not a brand-new email) AND an emulator is actually connected.
    same_account = (not email) or (not existing_email) or (email.lower() == existing_email)
    can_auto_resume = existing_last_stage in ("initial", "add-ultra") and same_account

    if can_auto_resume:
        # Verify an emulator is actually running before skipping emulator creation
        device.ADB = device.find_adb()
        dev_out = device.sh("devices", timeout=10)
        has_live_dev = any("\tdevice" in l for l in dev_out.splitlines()[1:])
        if has_live_dev:
            print(
                f"=== [АВТО-ПРОДОЛЖЕНИЕ] Алиас «{args.alias}» не завершён (последний шаг: {existing_last_stage}) ===",
                flush=True,
            )
            print("   [OK] Новый эмулятор не создаю — продолжаю на текущем с места остановки.", flush=True)
            if not ensure_google_one_installed():
                print("   [X] Google One не установлен — останавливаю.", flush=True)
                return 1
            stages_to_run = ["strip-base"] if existing_last_stage == "add-ultra" else ["add-ultra", "strip-base"]
            for st in stages_to_run:
                cmd = [sys.executable, "-u", str(MAIN), "--stage", st, "--state", args.state]
                if args.auto_click:
                    cmd.append("--auto-click")
                rc = run_subprocess(cmd, env)
                if rc != 0:
                    return rc
            print("\n=== [ГОТОВО 06/06] Все этапы успешно завершены! ===", flush=True)
            return 0

    # Starting a fresh account: clear previous completed/different state so we don't mix tokens
    if state_path.is_file() and (existing_last_stage == "strip-base" or not same_account):
        try:
            state_path.unlink()
            print(f"   [OK] Прошлый завершённый state «{args.alias}» очищен — начинаю чистый запуск.", flush=True)
        except Exception:
            pass

    # Fresh run: 0 -> Login -> Google One -> 01 -> 02 -> 04 -> 05 -> 06
    if args.create_emulator:
        serial = provision_mumu_emulator(args.alias)
        env["PLAN_A_SERIAL"] = serial
        os.environ["PLAN_A_SERIAL"] = serial

    if email and password:
        if not auto_login_google_account(email, password, totp):
            return 1

    if not ensure_google_one_installed():
        print("   [X] Google One не установлен — останавливаю, проверьте вход в Google Play.", flush=True)
        return 1

    print("\n=== [01/06] Проверка среды и frida-server ===", flush=True)
    rc1 = run_subprocess([sys.executable, "-u", str(ENVCHECK), "--fix", "--prefetch-frida-server"], env)
    if rc1 != 0:
        print(f"   [!] envcheck вернул код {rc1}, пробую продолжить...", flush=True)

    print("\n=== [02/06] Осмотр Offer и текущих подписок ===", flush=True)
    inspect_state = str(BASE / "multiline-ultra-report" / "_inspect.json")
    rc2 = run_subprocess([sys.executable, "-u", str(MAIN), "--stage", "inspect", "--state", inspect_state], env)
    if rc2 != 0:
        print(f"   [X] Осмотр Offer не удался (код {rc2}). Проверьте вход в Google One и Play Store.", flush=True)
        return rc2

    print("\n=== [04 → 05 → 06] Запуск всех 3 шагов до 06 включительно (initial → add-ultra → strip-base) ===", flush=True)
    cmd = [sys.executable, "-u", str(MAIN), "--stage", "auto", "--state", args.state]
    if args.auto_click:
        cmd.append("--auto-click")
    rc3 = run_subprocess(cmd, env)
    if email and state_path.is_file():
        try:
            sd = json.loads(state_path.read_text(encoding="utf-8"))
            sd["google_email"] = email
            state_path.write_text(json.dumps(sd, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    if rc3 == 0:
        refresh_google_one_ui()
        print("\n=== [ГОТОВО 06/06] Подписка Google AI Ultra успешно оформлена! ===", flush=True)
    return rc3


if __name__ == "__main__":
    sys.exit(main())
