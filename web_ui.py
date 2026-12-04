"""Local HTML Web UI server for Google AI Unified Toolkit (pure Python stdlib)."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
import xml.etree.ElementTree as ET

from unified_core import (
    is_paid_eplus_step,
    normalize_card_fields,
    parse_adb_devices,
    parse_eplus_output,
)

ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"
WORK_DIR = ROOT_DIR / "work"
CATALOG_BRIDGE = ROOT_DIR / "catalog_engine" / "catalog_bridge.py"
EPLUS_RUNNER = ROOT_DIR / "eplus_engine" / "macos_runner.py"
PLAN_A_DIR = ROOT_DIR / "plan_a_engine"
PLAN_A_SCRIPT = PLAN_A_DIR / "multiline_ultra.py"
PLAN_A_ENVCHECK = PLAN_A_DIR / "plan_a_envcheck.py"
ACCOUNT_SWITCH = PLAN_A_DIR / "account_switch.py"

HOST = os.environ.get("UNIFIED_WEB_HOST", "127.0.0.1")
PORT = int(os.environ.get("UNIFIED_WEB_PORT", "8790"))

PLAN_A_PAID_STAGES = {"initial", "add-ultra", "strip-base", "auto"}
PLAN_A_ALL_STAGES = {"envcheck", "inspect"} | PLAN_A_PAID_STAGES


def find_adb_executable() -> str:
    for candidate in (shutil.which("adb"), "/opt/homebrew/bin/adb", "/usr/local/bin/adb"):
        if candidate and Path(candidate).exists():
            return candidate
    return "adb"


def find_frida17_python() -> str:
    candidates = [
        ROOT_DIR / ".venv-catalog" / "bin" / "python",
        Path.home() / "Library" / "Application Support" / "G1AcqPlus" / "venv" / "bin" / "python",
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return sys.executable


def find_frida16_python() -> str:
    candidates = [
        ROOT_DIR / ".venv-plan-a" / "bin" / "python",
        ROOT_DIR.parent / "google-ai" / ".venv" / "bin" / "python",
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return sys.executable


ADB_EXE = find_adb_executable()
FRIDA17_PYTHON = find_frida17_python()
FRIDA16_PYTHON = find_frida16_python()

LOCK = threading.Lock()
STATE: dict = {
    "busy": False,
    "task_label": "Готово",
    "exit_code": None,
    "proc": None,
    "logs": [],
    "proc_lines": [],
    "live_eplus": False,
    "adb_devices": [],
    "current_serial": None,
    "catalog": [],
    "eplus_result": parse_eplus_output(""),
    "card_auth_status": {"text": "", "level": "info"},
}


def append_log(text: str) -> None:
    with LOCK:
        STATE["logs"].append(text)
        if len(STATE["logs"]) > 2000:
            STATE["logs"] = STATE["logs"][-1500:]
        if STATE["live_eplus"]:
            STATE["proc_lines"].append(text)
            STATE["eplus_result"] = parse_eplus_output("".join(STATE["proc_lines"]))


def refresh_adb() -> dict:
    try:
        proc = subprocess.run([ADB_EXE, "devices"], capture_output=True, text=True, timeout=5)
        devices = parse_adb_devices(proc.stdout)
    except Exception:
        devices = []
    online = [s for s, st in devices if st == "device"]
    with LOCK:
        STATE["adb_devices"] = devices
        STATE["current_serial"] = online[0] if online else None
    return {"adb_devices": devices, "current_serial": online[0] if online else None}


def run_background(cmd: list[str], cwd: Path, label: str, *, live_eplus: bool = False, on_done=None, env_extra: dict[str, str] | None = None) -> tuple[bool, str]:
    with LOCK:
        if STATE["busy"]:
            return False, "Уже выполняется другая задача."
        STATE["busy"] = True
        STATE["task_label"] = label
        STATE["exit_code"] = None
        STATE["proc_lines"] = []
        STATE["live_eplus"] = live_eplus

    append_log(f"\n=== {label} ===\n")

    def worker() -> None:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8:backslashreplace"
        env["PYTHONUTF8"] = "1"
        if env_extra:
            env.update(env_extra)
        rc = 1
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            with LOCK:
                STATE["proc"] = proc
            assert proc.stdout is not None
            for line in proc.stdout:
                append_log(line)
            rc = proc.wait()
        except Exception as exc:
            append_log(f"Ошибка запуска: {exc}\n")
        finally:
            with LOCK:
                STATE["proc"] = None
                STATE["busy"] = False
                STATE["live_eplus"] = False
                STATE["exit_code"] = rc
                STATE["task_label"] = f"Завершено (код {rc})"
            refresh_adb()
            if on_done:
                try:
                    on_done(rc)
                except Exception as exc:
                    append_log(f"Ошибка обработки результата: {exc}\n")

    threading.Thread(target=worker, daemon=True).start()
    return True, "started"


def open_url_in_emulator(url: str, label: str) -> tuple[bool, str]:
    info = refresh_adb()
    serial = info["current_serial"]
    if not serial:
        return False, "Сначала подключите эмулятор по ADB."
    cmd = [ADB_EXE, "-s", serial, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url]
    if url.startswith("https://play.google.com/"):
        cmd.extend(["-p", "com.android.vending"])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
    out = (proc.stdout + proc.stderr).strip() or "OK"
    append_log(f"[Эмулятор] {label} ({serial}): {out}\n")
    return True, out


def start_card_fill(card_raw: str, exp_raw: str, cvv_raw: str, open_payment_first: bool) -> tuple[bool, str]:
    info = refresh_adb()
    serial = info["current_serial"]
    if not serial:
        return False, "Сначала подключите эмулятор по ADB."
    try:
        card, exp, cvv = normalize_card_fields(card_raw, exp_raw, cvv_raw)
    except ValueError as exc:
        return False, str(exc)

    with LOCK:
        if open_payment_first:
            STATE["card_auth_status"] = {"text": "Открытие способов оплаты и заполнение…", "level": "info"}
    append_log("[Оплата] Заполнение формы карты в эмуляторе…\n")

    def set_status(text: str, level: str) -> None:
        if open_payment_first:
            with LOCK:
                STATE["card_auth_status"] = {"text": text, "level": level}

    def worker() -> None:
        def dump_nodes() -> list[ET.Element]:
            dump_proc = subprocess.run(
                [ADB_EXE, "-s", serial, "exec-out", "uiautomator", "dump", "/dev/tty"],
                capture_output=True,
                text=True,
                timeout=8,
            )
            xml_match = re.search(r"<\?xml.*?</hierarchy>", dump_proc.stdout or "", re.S)
            if not xml_match:
                return []
            return list(ET.fromstring(xml_match.group(0)).iter("node"))

        def tap_bounds(bounds: str) -> bool:
            m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
            if not m:
                return False
            x = (int(m.group(1)) + int(m.group(3))) // 2
            y = (int(m.group(2)) + int(m.group(4))) // 2
            subprocess.run([ADB_EXE, "-s", serial, "shell", "input", "tap", str(x), str(y)], check=True, timeout=5)
            return True

        try:
            if open_payment_first:
                subprocess.run(
                    [
                        ADB_EXE, "-s", serial, "shell", "am", "start",
                        "-a", "android.intent.action.VIEW",
                        "-d", "https://play.google.com/store/account/paymentmethods",
                        "-p", "com.android.vending",
                    ],
                    check=True,
                    timeout=8,
                )
                append_log("[Оплата] Открыты способы оплаты в Play Store, жду загрузку экрана…\n")
                nodes = []
                for _ in range(10):
                    time.sleep(1.0)
                    nodes = dump_nodes()
                    if any(
                        "add credit or debit card" in (n.attrib.get("text") or "").lower()
                        or "добавить банковскую карту" in (n.attrib.get("text") or "").lower()
                        for n in nodes
                    ) or len([
                        n for n in nodes
                        if any(cls in (n.attrib.get("class") or "") for cls in ("EditText", "AutoCompleteTextView"))
                        and n.attrib.get("enabled") == "true"
                    ]) >= 3:
                        break
            else:
                nodes = dump_nodes()

            for node in nodes:
                txt = (node.attrib.get("text") or "").lower()
                if "add credit or debit card" in txt or "добавить банковскую карту" in txt:
                    if tap_bounds(node.attrib.get("bounds", "")):
                        for _ in range(6):
                            time.sleep(0.8)
                            nodes = dump_nodes()
                            if len([
                                n for n in nodes
                                if any(cls in (n.attrib.get("class") or "") for cls in ("EditText", "AutoCompleteTextView"))
                                and n.attrib.get("enabled") == "true"
                            ]) >= 3:
                                break
                    break

            edit_fields = [
                n for n in nodes
                if any(cls in (n.attrib.get("class") or "") for cls in ("EditText", "AutoCompleteTextView"))
                and n.attrib.get("enabled") == "true"
            ]
            if len(edit_fields) < 3:
                append_log("[Оплата] Поля формы карты не найдены на экране эмулятора. Откройте «Add credit or debit card» вручную.\n")
                set_status("Форма карты не найдена — откройте вручную", "err")
                return

            for field_node, value in zip(edit_fields[:3], (card, exp, cvv)):
                if not tap_bounds(field_node.attrib.get("bounds", "")):
                    raise RuntimeError("Не удалось нажать на поле ввода карты.")
                time.sleep(0.2)
                subprocess.run([ADB_EXE, "-s", serial, "shell", "input", "text", value], check=True, timeout=6)
                time.sleep(0.25)

            append_log("[Оплата] Поля заполнены. Проверьте данные, нажмите Save card и пройдите 3D-Secure вручную.\n")
            set_status("Пройдите 3D-Secure", "ok")
        except Exception as exc:
            append_log(f"[Оплата] Ошибка автозаполнения: {exc}\n")
            set_status(f"Ошибка: {exc}", "err")

    threading.Thread(target=worker, daemon=True).start()
    return True, "started"


class UnifiedHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _send_json(self, data: dict, status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._serve_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
        if path == "/style.css":
            return self._serve_file(WEB_DIR / "style.css", "text/css; charset=utf-8")
        if path == "/app.js":
            return self._serve_file(WEB_DIR / "app.js", "application/javascript; charset=utf-8")
        if path == "/api/state":
            with LOCK:
                plan_a_state_file = WORK_DIR / "plan-a-acc1.json"
                plan_a_state = {}
                if plan_a_state_file.exists():
                    try:
                        plan_a_state = json.loads(plan_a_state_file.read_text(encoding="utf-8"))
                    except Exception:
                        plan_a_state = {}
                payload = {
                    "busy": STATE["busy"],
                    "task_label": STATE["task_label"],
                    "exit_code": STATE["exit_code"],
                    "adb_devices": STATE["adb_devices"],
                    "current_serial": STATE["current_serial"],
                    "logs": "".join(STATE["logs"]),
                    "catalog": STATE["catalog"],
                    "eplus_result": STATE["eplus_result"],
                    "card_auth_status": STATE["card_auth_status"],
                    "plan_a_state": {
                        "last_stage": plan_a_state.get("last_stage", ""),
                        "has_token": bool(plan_a_state.get("latest_token")),
                        "products": plan_a_state.get("products", []),
                    },
                }
            return self._send_json(payload)
        self.send_error(HTTPStatus.NOT_FOUND)

    def _serve_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        raw = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        body = self._read_json()

        if path == "/api/adb/refresh":
            return self._send_json(refresh_adb())

        if path == "/api/adb/connect":
            port = str(body.get("port", "")).strip()
            if not port.isdigit():
                return self._send_json({"ok": False, "error": "Укажите числовой порт ADB."}, 400)
            target = f"127.0.0.1:{port}"
            proc = subprocess.run([ADB_EXE, "connect", target], capture_output=True, text=True, timeout=6)
            out = (proc.stdout + proc.stderr).strip()
            append_log(f"[ADB] connect {target}: {out}\n")
            res = refresh_adb()
            return self._send_json({"ok": True, "output": out, **res})

        if path == "/api/open-url":
            ok, msg = open_url_in_emulator(str(body.get("url", "")), str(body.get("label", "URL")))
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 400)

        if path == "/api/open-referral":
            info = refresh_adb()
            serial = info["current_serial"]
            if not serial:
                return self._send_json({"ok": False, "error": "Сначала подключите эмулятор по ADB."}, 400)
            proc = subprocess.run(
                [
                    ADB_EXE, "-s", serial, "shell", "am", "start",
                    "-a", "android.intent.action.VIEW",
                    "-d", "https://one.google.com/referral/send",
                    "-p", "com.google.android.apps.subscriptions.red",
                ],
                capture_output=True, text=True, timeout=8,
            )
            out = (proc.stdout + proc.stderr).strip() or "OK"
            append_log(f"[Эмулятор] Рефералка 4 мес. (one.google.com/referral/send) ({serial}): {out}\n")
            return self._send_json({"ok": True, "message": out})

        if path == "/api/open-android-accounts":
            info = refresh_adb()
            serial = info["current_serial"]
            if not serial:
                return self._send_json({"ok": False, "error": "Сначала подключите эмулятор по ADB."}, 400)
            proc = subprocess.run(
                [ADB_EXE, "-s", serial, "shell", "am", "start", "-a", "android.settings.SYNC_SETTINGS"],
                capture_output=True, text=True, timeout=8,
            )
            out = (proc.stdout + proc.stderr).strip() or "OK"
            append_log(f"[Оплата] Настройки аккаунтов Android ({serial}): {out}\n")
            return self._send_json({"ok": True, "message": out})

        if path == "/api/catalog/scan":
            WORK_DIR.mkdir(parents=True, exist_ok=True)
            out_file = WORK_DIR / "catalog-scan.json"
            cmd = [FRIDA17_PYTHON, str(CATALOG_BRIDGE), "--action", "scan", "--work", str(WORK_DIR), "--out", str(out_file)]
            if STATE["current_serial"]:
                cmd.extend(["--serial", STATE["current_serial"], "--adb", ADB_EXE])

            def on_done(rc: int) -> None:
                if rc == 0 and out_file.exists():
                    data = json.loads(out_file.read_text(encoding="utf-8"))
                    with LOCK:
                        STATE["catalog"] = data.get("offers") or []

            ok, msg = run_background(cmd, ROOT_DIR, "Сканирование каталога Google Play (136 SKU)", on_done=on_done)
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)

        if path == "/api/catalog/ultra-check":
            WORK_DIR.mkdir(parents=True, exist_ok=True)
            out_file = WORK_DIR / "ultra-check.json"
            cmd = [FRIDA17_PYTHON, str(CATALOG_BRIDGE), "--action", "ultra-check", "--work", str(WORK_DIR), "--out", str(out_file)]
            if STATE["current_serial"]:
                cmd.extend(["--serial", STATE["current_serial"], "--adb", ADB_EXE])

            def on_done(rc: int) -> None:
                if rc == 0 and out_file.exists():
                    extra = json.loads(out_file.read_text(encoding="utf-8")).get("offers") or []
                    with LOCK:
                        known = {r.get("key") for r in STATE["catalog"]}
                        STATE["catalog"].extend([r for r in extra if r.get("key") not in known])

            ok, msg = run_background(cmd, ROOT_DIR, "Проверка Ultra-SKU (/ultra-check)", on_done=on_done)
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)

        if path == "/api/catalog/open-offer":
            offer = body.get("offer")
            if not isinstance(offer, dict):
                return self._send_json({"ok": False, "error": "Не выбран тариф."}, 400)
            WORK_DIR.mkdir(parents=True, exist_ok=True)
            offer_file = WORK_DIR / "selected-offer.json"
            out_file = WORK_DIR / "open-offer-result.json"
            offer_file.write_text(json.dumps(offer, ensure_ascii=False, indent=2), encoding="utf-8")
            cmd = [FRIDA17_PYTHON, str(CATALOG_BRIDGE), "--action", "open-offer", "--work", str(WORK_DIR), "--out", str(out_file), "--offer-json", str(offer_file)]
            if STATE["current_serial"]:
                cmd.extend(["--serial", STATE["current_serial"], "--adb", ADB_EXE])
            ok, msg = run_background(cmd, ROOT_DIR, f"Открытие оплаты: {offer.get('plan')}", on_done=None)
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)

        if path == "/api/eplus/run":
            step = int(body.get("step", 1))
            confirmed = bool(body.get("confirmed", False))
            if is_paid_eplus_step(step) and not confirmed:
                return self._send_json({"ok": False, "error": "Для шагов 2–5 требуется подтверждение."}, 400)
            cmd = [FRIDA17_PYTHON, str(EPLUS_RUNNER), "--step", str(step)]
            if is_paid_eplus_step(step):
                cmd.append("--confirmed")
                if step in (3, 4, 5):
                    cmd.append("--active-confirmed")
            if STATE["current_serial"]:
                cmd.extend(["--expected-device", STATE["current_serial"]])
            ok, msg = run_background(cmd, ROOT_DIR / "eplus_engine", f"ePlus Шаг {step}", live_eplus=True)
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)

        if path == "/api/plan-a/run":
            stage = str(body.get("stage", "")).strip()
            confirmed = bool(body.get("confirmed", False))
            if stage not in PLAN_A_ALL_STAGES:
                return self._send_json({"ok": False, "error": "Неизвестный этап Plan A."}, 400)
            if stage in PLAN_A_PAID_STAGES and not confirmed:
                return self._send_json({"ok": False, "error": "Платный этап Plan A требует подтверждения."}, 400)
            WORK_DIR.mkdir(parents=True, exist_ok=True)
            state_file = WORK_DIR / "plan-a-acc1.json"
            env_extra = {"PLAN_A_SERIAL": STATE["current_serial"]} if STATE["current_serial"] else {}
            if stage == "envcheck":
                cmd = [FRIDA16_PYTHON, "-u", str(PLAN_A_ENVCHECK)]
            else:
                cmd = [FRIDA16_PYTHON, "-u", str(PLAN_A_SCRIPT), "--stage", stage, "--state", str(state_file)]
                if stage in PLAN_A_PAID_STAGES:
                    cmd.append("--yes")
            ok, msg = run_background(cmd, PLAN_A_DIR, f"Способ 3 (Plan A): {stage}", env_extra=env_extra)
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)

        if path == "/api/payment/card-fill":
            ok, msg = start_card_fill(
                str(body.get("card", "")),
                str(body.get("exp", "")),
                str(body.get("cvv", "")),
                bool(body.get("open_payment_first", False)),
            )
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 400)

        if path == "/api/accounts/device":
            info = refresh_adb()
            serial = info["current_serial"]
            if not serial:
                return self._send_json({"ok": True, "accounts": []})
            proc = subprocess.run([ADB_EXE, "-s", serial, "shell", "dumpsys", "account"], capture_output=True, text=True, timeout=8)
            accs, seen = [], set()
            for line in (proc.stdout or "").splitlines():
                if "type=com.google" in line.lower():
                    m = re.search(r"name=([^,}\s]+)", line)
                    if m:
                        em = m.group(1).strip().lower()
                        if "@" in em and em not in seen:
                            seen.add(em)
                            accs.append(em)
            return self._send_json({"ok": True, "accounts": accs})

        if path == "/api/accounts/login":
            email = str(body.get("email", "")).strip()
            password = str(body.get("password", ""))
            totp = str(body.get("totp", "")).strip()
            if not email or not password:
                return self._send_json({"ok": False, "error": "Укажите email и пароль."}, 400)
            info = refresh_adb()
            serial = info["current_serial"]
            if not serial:
                return self._send_json({"ok": False, "error": "Сначала подключите эмулятор по ADB."}, 400)
            env_extra = {
                "PLAN_A_SERIAL": serial,
                "ACCOUNT_EMAIL": email,
                "ACCOUNT_PASSWORD": password,
                "ACCOUNT_TOTP": totp,
            }
            ok, msg = run_background(
                [FRIDA16_PYTHON, "-u", str(ACCOUNT_SWITCH), "login"],
                PLAN_A_DIR,
                f"Авторизация аккаунта: {email}",
                env_extra=env_extra,
            )
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)

        if path == "/api/accounts/logout":
            email = str(body.get("email", "")).strip()
            info = refresh_adb()
            serial = info["current_serial"]
            if not serial:
                return self._send_json({"ok": False, "error": "Сначала подключите эмулятор по ADB."}, 400)
            env_extra = {"PLAN_A_SERIAL": serial, "ACCOUNT_EMAIL": email}
            ok, msg = run_background(
                [FRIDA16_PYTHON, "-u", str(ACCOUNT_SWITCH), "logout"],
                PLAN_A_DIR,
                f"Выход из аккаунта{': ' + email if email else ''}",
                env_extra=env_extra,
            )
            return self._send_json({"ok": ok, "message": msg}, 200 if ok else 409)

        if path == "/api/stop":
            with LOCK:
                proc = STATE["proc"]
            if proc and proc.poll() is None:
                proc.terminate()
                append_log("\n[Остановлено пользователем]\n")
            return self._send_json({"ok": True})

        if path == "/api/logs/clear":
            with LOCK:
                STATE["logs"] = []
            return self._send_json({"ok": True})

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> int:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    refresh_adb()
    server = ThreadingHTTPServer((HOST, PORT), UnifiedHandler)
    url = f"http://{HOST}:{PORT}/"
    print(f"Google AI Unified Web UI running at {url}", flush=True)
    if os.environ.get("UNIFIED_NO_BROWSER") != "1":
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
