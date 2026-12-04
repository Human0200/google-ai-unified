"""In-memory Google account switch helper (logout -> add account -> open Google One)."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import plan_a_device as device  # noqa: E402
from plan_a_full_pipeline import _is_google_account_signed_in, auto_login_google_account  # noqa: E402

GOOGLE_ONE_PKG = "com.google.android.apps.subscriptions.red"


def _dump_nodes(adb_exe: str, serial: str) -> list[ET.Element]:
    proc = subprocess.run(
        [adb_exe, "-s", serial, "exec-out", "uiautomator", "dump", "/dev/tty"],
        capture_output=True,
        text=True,
        timeout=8,
    )
    m = re.search(r"<\?xml.*?</hierarchy>", proc.stdout or "", re.S)
    if not m:
        return []
    return list(ET.fromstring(m.group(0)).iter("node"))


def _tap_bounds(adb_exe: str, serial: str, bounds: str) -> bool:
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
    if not m:
        return False
    x = (int(m.group(1)) + int(m.group(3))) // 2
    y = (int(m.group(2)) + int(m.group(4))) // 2
    subprocess.run([adb_exe, "-s", serial, "shell", "input", "tap", str(x), str(y)], check=True, timeout=5)
    return True


def list_google_accounts(adb_exe: str, serial: str) -> list[str]:
    proc = subprocess.run([adb_exe, "-s", serial, "shell", "dumpsys", "account"], capture_output=True, text=True, timeout=10)
    accounts: list[str] = []
    seen: set[str] = set()
    for line in (proc.stdout or "").splitlines():
        if "type=com.google" in line.lower():
            m = re.search(r"name=([^,}\s]+)", line)
            if m:
                email = m.group(1).strip().lower()
                if "@" in email and email not in seen:
                    seen.add(email)
                    accounts.append(email)
    return accounts


def logout_google_accounts(adb_exe: str, serial: str, target_email: str = "") -> bool:
    """Open Android Accounts settings and remove Google account(s)."""
    accounts = list_google_accounts(adb_exe, serial)
    if target_email:
        accounts = [a for a in accounts if a == target_email.strip().lower()]
    if not accounts:
        print("[Аккаунты] На эмуляторе нет активных Google-аккаунтов для выхода.", flush=True)
        return True

    for acc in accounts:
        print(f"[Аккаунты] Выход из аккаунта {acc}…", flush=True)
        subprocess.run(
            [adb_exe, "-s", serial, "shell", "am", "start", "-a", "android.settings.SYNC_SETTINGS"],
            check=False, timeout=8,
        )
        time.sleep(1.5)
        nodes = _dump_nodes(adb_exe, serial)
        tapped_acc = False
        for node in nodes:
            txt = (node.attrib.get("text") or "").strip().lower()
            desc = (node.attrib.get("content-desc") or "").strip().lower()
            if acc in txt or acc in desc:
                if _tap_bounds(adb_exe, serial, node.attrib.get("bounds", "")):
                    tapped_acc = True
                    time.sleep(1.2)
                    break
        if not tapped_acc:
            print(f"[Аккаунты] Не найден пункт {acc} в настройках; завершите выход вручную.", flush=True)
            return False

        # Tap Remove account (first button, then dialog android:id/button1)
        for step_idx in range(2):
            nodes = _dump_nodes(adb_exe, serial)
            target_node = None
            if step_idx == 1:
                for node in nodes:
                    if node.attrib.get("resource-id") == "android:id/button1" and node.attrib.get("clickable") == "true":
                        txt = (node.attrib.get("text") or "").strip().lower()
                        if any(lbl in txt for lbl in ("remove account", "удалить аккаунт", "видалити обліковий запис", "ok", "да")):
                            target_node = node
                            break
            if target_node is None:
                for node in nodes:
                    txt = (node.attrib.get("text") or "").strip().lower()
                    if any(lbl in txt for lbl in ("remove account", "удалить аккаунт", "видалити обліковий запис")):
                        target_node = node
                        break
            if target_node is None or not _tap_bounds(adb_exe, serial, target_node.attrib.get("bounds", "")):
                break
            time.sleep(1.2)

        for _ in range(5):
            if not _is_google_account_signed_in(acc):
                break
            time.sleep(0.8)
        if _is_google_account_signed_in(acc):
            print(f"[Аккаунты] Не удалось автоматически подтвердить выход из {acc}; завершите в эмуляторе.", flush=True)
            return False
        print(f"[Аккаунты] Выход из {acc} выполнен.", flush=True)
    return True


def open_google_one(adb_exe: str, serial: str) -> None:
    print("[Аккаунты] Открываю Google One…", flush=True)
    subprocess.run(
        [adb_exe, "-s", serial, "shell", "monkey", "-p", GOOGLE_ONE_PKG, "-c", "android.intent.category.LAUNCHER", "1"],
        capture_output=True, text=True, timeout=10,
    )


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    serial = os.environ.get("PLAN_A_SERIAL", "").strip()
    adb_exe = device.find_adb()
    device.ADB = adb_exe
    if serial:
        device.SERIAL = serial
    else:
        device.pick_device()
        serial = device.SERIAL

    if action == "logout":
        target = os.environ.get("ACCOUNT_EMAIL", "").strip()
        return 0 if logout_google_accounts(adb_exe, serial, target) else 1

    if action == "login":
        email = os.environ.get("ACCOUNT_EMAIL", "").strip()
        password = os.environ.get("ACCOUNT_PASSWORD", "")
        totp = os.environ.get("ACCOUNT_TOTP", "").strip()
        if not email or not password:
            print("[Аккаунты] Укажите email и пароль.", file=sys.stderr, flush=True)
            return 1

        existing = list_google_accounts(adb_exe, serial)
        others = [a for a in existing if a != email.lower()]
        if others:
            if not logout_google_accounts(adb_exe, serial):
                return 1

        ok = auto_login_google_account(email, password, totp)
        if not ok:
            print("[Аккаунты] Авторизация не завершена (возможно, требуется ручное подтверждение или CAPTCHA в эмуляторе).", flush=True)
            return 1
        open_google_one(adb_exe, serial)
        return 0

    print("Usage: account_switch.py [login|logout]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
