#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Запуск этапов Plan A (проверка среды, самотест, очистка, 3 шага)."""

import argparse
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
REPORT = BASE / "multiline-ultra-report"
MAIN = BASE / "multiline_ultra.py"
MENU = BASE / "plan_a_menu.py"
ENVCHECK = BASE / "plan_a_envcheck.py"
MODULE_APK = BASE / "modules" / "module_910.apk"
GUIDE = BASE / "README.md"

ALIAS_RULE = r"[A-Za-z0-9_-]+"
DEFAULT_ALIAS = "acc1"


def console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def run_py(args):
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except (AttributeError, ValueError):
        pass
    rc = subprocess.call([sys.executable] + [str(item) for item in args], cwd=str(BASE))
    try:
        sys.stdout.flush()
    except (AttributeError, ValueError):
        pass
    return rc


def existing_states():
    if not REPORT.is_dir():
        return []
    return sorted(p.name for p in REPORT.glob("*.json") if p.name != "_inspect.json")


def ask_alias(require_existing=False):
    names = existing_states()
    if names:
        print("Сохранённые состояния: %s" % ", ".join(names))
    for _ in range(3):
        try:
            answer = input("Введите алиас аккаунта [Enter = %s]: " % DEFAULT_ALIAS).strip()
        except EOFError:
            answer = ""
        if not answer:
            answer = DEFAULT_ALIAS
        if re.fullmatch(ALIAS_RULE, answer):
            state = REPORT / (answer + ".json")
            if require_existing and not state.is_file():
                print("[X] Файл состояния %s не найден. Сначала выполните предыдущий шаг." % state.name)
                return ""
            return answer
        print("[!] Разрешены только латинские буквы, цифры, _ и -")
    return ""


def stage_envcheck():
    print("01 · Проверка и автонастройка среды")
    rc = run_py([ENVCHECK, "--fix", "--prefetch-frida-server"])
    if rc == 0:
        print("[OK] Среда полностью готова. Можно запускать осмотр Offer (02) или автопилот.")
    else:
        print("[!] Обнаружены невыполненные требования. Нажмите «Установить зависимости» или исправьте пункты [X].")
    return rc


def stage_selftest():
    print("07 · Офлайн-самотест (без подключения устройства)")
    print("[1/3] Юнит-тесты")
    rc = run_py(["-m", "unittest", "discover", "-s", "tests", "-v"])
    if rc != 0:
        print("[X] Юнит-тесты не пройдены.")
        return rc

    print("[2/3] Проверка синтаксиса Python-модулей")
    py_files = [
        "multiline_ultra.py",
        "plan_a_device.py",
        "plan_a_menu.py",
        "plan_a_envcheck.py",
        "plan_a_launcher.py",
        "plan_a_autopilot.py",
        "plan_a_full_pipeline.py",
        "plan_a_deps.py",
        "plan_a_web.py",
    ]
    existing_py = [f for f in py_files if (BASE / f).is_file()]
    rc = run_py(["-m", "py_compile"] + existing_py)
    if rc != 0:
        print("[X] Ошибка синтаксиса в одном из Python-файлов.")
        return rc
    print("[OK] Все %d Python-модулей скомпилированы без ошибок." % len(existing_py))

    print("[3/3] Проверка целостности Billing-модуля (module_910.apk)")
    if not MODULE_APK.is_file():
        print("[X] Не найден файл %s" % MODULE_APK)
        return 1
    try:
        with zipfile.ZipFile(MODULE_APK) as archive:
            broken = archive.testzip()
    except Exception as exc:
        print("[X] Ошибка чтения APK: %s" % exc)
        return 1
    if broken:
        print("[X] Повреждён элемент внутри APK: %s" % broken)
        return 1
    print("[OK] modules/module_910.apk цел (%d байт)." % MODULE_APK.stat().st_size)
    print("[OK] Офлайн-самотест полностью пройден.")
    return 0


def stage_cleanup():
    print("99 · Очистка процессов Frida и временных файлов")
    import plan_a_envcheck as env

    adb = env.find_adb()
    if adb:
        code, out, _ = env.run([adb, "devices"], timeout=30)
        serials = []
        if code == 0:
            for line in out.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "device":
                    serials.append(parts[0])
        if not serials:
            print("[!] Подключённых устройств не найдено — очищаю только локальный кэш.")
        for serial in serials:
            print("Устройство %s: остановка frida и удаление временного library.db" % serial)
            env.run([adb, "-s", serial, "shell", "ps -A | grep frida | awk '{print $2}' | xargs -r kill -9"], timeout=30)
            env.run([adb, "-s", serial, "shell", "rm -f /data/local/tmp/plan_a_library_live.db"], timeout=30)
            print("[OK] Устройство %s очищено." % serial)
    else:
        print("[!] ADB не найден — очищаю только локальный кэш.")

    for path in (BASE / "__pycache__", BASE / "tests" / "__pycache__"):
        shutil.rmtree(path, ignore_errors=True)
    for name in ("library-live.db",):
        target = REPORT / name
        if target.exists():
            target.unlink()
    print("[OK] Локальный кэш очищен. Файлы состояний аккаунтов сохранены.")
    return 0


def stage_docs():
    if not GUIDE.is_file():
        print("[X] Файл README.md не найден.")
        return 1
    try:
        os.startfile(str(GUIDE))  # type: ignore[attr-defined]
    except Exception as exc:
        print("[!] Не удалось открыть README.md: %s" % exc)
        return 1
    print("Открыт файл README.md")
    return 0


def stage_menu():
    return run_py([MENU])


def stage_inspect():
    print("02 · Осмотр доступных Offer и текущих подписок (только чтение)")
    REPORT.mkdir(parents=True, exist_ok=True)
    rc = run_py([MAIN, "--stage", "inspect", "--state", REPORT / "_inspect.json"])
    if rc == 0:
        print("[OK] Осмотр завершён успешно.")
    else:
        print("[!] Осмотр не удался. Проверьте вход в Google One, Play Store и права ROOT (этап 01).")
    return rc


def run_stage(stage):
    need_exist = stage in ("add-ultra", "strip-base")
    alias = ask_alias(require_existing=need_exist)
    if not alias:
        return 1
    REPORT.mkdir(parents=True, exist_ok=True)
    state = REPORT / (alias + ".json")
    rc = run_py([MAIN, "--stage", stage, "--state", state])
    if rc == 0:
        print("[OK] Этап %s успешно завершён и сохранён (%s)." % (stage, state.name))
    elif rc == 2:
        print("[!] Выполнение остановлено пользователем.")
    else:
        print("[!] Этап %s завершился с кодом %d." % (stage, rc))
    return rc


STAGES = {
    "menu": stage_menu,
    "envcheck": stage_envcheck,
    "inspect": stage_inspect,
    "auto": lambda: run_stage("auto"),
    "initial": lambda: run_stage("initial"),
    "add-ultra": lambda: run_stage("add-ultra"),
    "strip-base": lambda: run_stage("strip-base"),
    "selftest": stage_selftest,
    "cleanup": stage_cleanup,
    "docs": stage_docs,
}


def main(argv=None):
    console()
    parser = argparse.ArgumentParser(description="Plan A — запуск этапов")
    parser.add_argument("--stage", required=True, choices=sorted(STAGES))
    args = parser.parse_args(argv)
    try:
        return STAGES[args.stage]()
    except KeyboardInterrupt:
        print("Прервано пользователем.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
