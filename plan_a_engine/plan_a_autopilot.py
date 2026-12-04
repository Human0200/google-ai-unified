#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Multilingual ADB UIAutomator autopilot for Google Play checkout.

Language-agnostic strategy:
  1. Primary match by stable Android resource-id (works on ANY system language).
  2. Fallback match by multilingual button labels (RU, UK, EN, JA, ZH, DE, FR, ES, PT, TR, ID, KO, PL).
  3. Built-in device locale & public IP detection helpers.

Reads optional card details strictly from environment variables:
  PLAN_A_CARD_NUMBER, PLAN_A_CARD_EXP, PLAN_A_CARD_CVC, PLAN_A_CARD_ZIP
Never prints full card numbers or CVC to stdout/stderr.
"""

import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET

import plan_a_device as device

UI_XML_REMOTE = "/data/local/tmp/plan_a_ui.xml"
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

# Stable Android resource-id fragments (work regardless of UI language)
SUBSCRIBE_RES_IDS = (
    "buy_button",
    "purchase_button",
    "continue_button",
    "confirm_button",
    "primary_button",
    "button_positive",
)

ADD_CARD_RES_IDS = (
    "add_credit_card",
    "add_instrument",
)

DISMISS_RES_IDS = (
    "close_button",
    "dismiss_button",
    "negative_button",
    "button_negative",
)

# Multilingual labels: RU, UK, EN, JA, ZH, DE, FR, ES, PT, TR, ID, KO, PL
ADD_CARD_LABELS = (
    "добавить кредитную или дебетовую карту",
    "добавить карту",
    "додати кредитну або дебетову картку",
    "додати картку",
    "add credit or debit card",
    "add card",
    "クレジット カードまたはデビット カードを追加",
    "カードを追加",
    "添加信用卡或借记卡",
    "新增信用卡或金融卡",
    "kredit- oder debitkarte hinzufügen",
    "ajouter une carte",
    "añadir tarjeta",
    "agregar tarjeta",
    "adicionar cartão",
    "kredi veya banka kartı ekle",
    "tambahkan kartu kredit atau debit",
    "신용카드 또는 체크카드 추가",
    "dodaj kartę kredytową lub debetową",
)

SUBSCRIBE_LABELS = (
    "подписаться",
    "підписатися",
    "subscribe",
    "定期購入",
    "订阅",
    "訂閱",
    "abonnieren",
    "s'abonner",
    "suscribirse",
    "assinar",
    "abone ol",
    "berlangganan",
    "구독",
    "subskrybuj",
    "купить",
    "купити",
    "buy",
    "購入",
    "购买",
    "kaufen",
    "acheter",
    "comprar",
    "satın al",
    "beli",
    "구매",
    "kup",
    "оплатить",
    "оплатити",
    "pay",
    "подтвердить",
    "підтвердити",
    "confirm",
    "verify",
    "確認",
    "确认",
    "bestätigen",
    "confirmer",
    "confirmar",
    "onayla",
    "konfirmasi",
    "확인",
    "potwierdź",
)

CONTINUE_LABELS = (
    "продолжить",
    "продовжити",
    "continue",
    "続行",
    "继续",
    "繼續",
    "weiter",
    "continuer",
    "continuar",
    "devam",
    "lanjutkan",
    "계속",
    "dalej",
    "сохранить",
    "зберегти",
    "save",
    "保存",
    "儲存",
    "speichern",
    "enregistrer",
    "guardar",
    "salvar",
    "kaydet",
    "simpan",
    "저장",
    "zapisz",
    "далее",
    "далі",
    "next",
    "次へ",
    "下一步",
    "suivant",
    "siguiente",
    "próximo",
    "ileri",
    "berikutnya",
    "다음",
)

DISMISS_LABELS = (
    "нет, спасибо",
    "ні, дякую",
    "no thanks",
    "no, thanks",
    "いいえ",
    "不用了",
    "nein, danke",
    "non merci",
    "no, gracias",
    "não, obrigado",
    "hayır, teşekkürler",
    "lain kali",
    "아니요",
    "nie, dziękuję",
    "не сейчас",
    "не зараз",
    "not now",
    "後で",
    "以后再说",
    "jetzt nicht",
    "pas maintenant",
    "ahora no",
    "agora não",
    "şimdi değil",
    "nanti saja",
    "나중에",
    "nie teraz",
    "понятно",
    "зрозуміло",
    "got it",
    "ok",
    "ок",
    "готово",
    "done",
    "完了",
    "完成",
    "закрыть",
    "закрити",
    "close",
    "閉じる",
    "关闭",
    "schließen",
    "fermer",
    "cerrar",
    "fechar",
    "kapat",
    "tutup",
    "닫기",
    "zamknij",
)

REMEMBER_DEVICE_LABELS = (
    "запомнить меня",
    "запам'ятати мене",
    "remember me",
    "このデバイスで記憶",
    "在这台设备上记住我",
    "auf diesem gerät merken",
    "se souvenir de moi",
    "recordarme en este dispositivo",
    "lembrar de mim",
    "bu cihazda beni hatırla",
    "ingat saya di perangkat ini",
    "이 기기에서 기억하기",
    "zapamiętaj mnie na tym urządzeniu",
)

ALREADY_CHANGED_HINTS = (
    "не можем изменить вашу подписку",
    "не можемо змінити вашу підписку",
    "couldn't update your subscription",
    "cannot change your subscription",
    "unable to change your subscription",
    "定期購入を変更できません",
    "无法更改您的订阅",
    "ihr abo kann nicht geändert werden",
    "impossible de modifier votre abonnement",
    "no podemos cambiar tu suscripción",
    "não foi possível alterar sua assinatura",
)


def detect_device_locale():
    """Read current Android locale and language via ADB."""
    try:
        if not device.ADB:
            device.ADB = device.find_adb()
        if not device.SERIAL:
            out = device.sh("devices")
            lines = [l for l in out.splitlines()[1:] if "\tdevice" in l]
            if lines:
                device.SERIAL = lines[0].split("\t")[0]
        if not device.SERIAL:
            return {"connected": False, "serial": "", "locale": "", "language": ""}
        loc = (
            device.sh("shell", "getprop persist.sys.locale", timeout=6).strip()
            or device.sh("shell", "getprop ro.product.locale", timeout=6).strip()
            or "en-US"
        )
        lang = loc.split("-")[0].split("_")[0].lower()
        return {"connected": True, "serial": device.SERIAL, "locale": loc, "language": lang}
    except Exception:
        return {"connected": False, "serial": "", "locale": "", "language": ""}


def detect_public_ip(timeout=4):
    """Detect current public IP, country code, and recommended UI language."""
    try:
        req = urllib.request.Request(
            "https://ipwho.is/",
            headers={"User-Agent": "PlanA-Ultra-Studio/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        if data.get("success", True) and data.get("ip"):
            return {
                "ip": str(data.get("ip") or ""),
                "country": str(data.get("country") or ""),
                "countryCode": str(data.get("country_code") or ""),
                "city": str(data.get("city") or ""),
                "isp": str((data.get("connection") or {}).get("isp") or ""),
            }
    except Exception:
        pass
    return {"ip": "", "country": "", "countryCode": "", "city": "", "isp": ""}


def _dump_nodes():
    """Fast single-ADB UI hierarchy dump via uiautomator."""
    xml_text = device.sh(
        "shell",
        f"uiautomator dump {UI_XML_REMOTE} >/dev/null 2>&1 && cat {UI_XML_REMOTE}",
        timeout=15,
    )
    if not xml_text or "<hierarchy" not in xml_text:
        return []
    start = xml_text.find("<hierarchy")
    xml_text = xml_text[start:]
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    nodes = []
    for elem in root.iter("node"):
        bounds_str = elem.attrib.get("bounds", "")
        m = BOUNDS_RE.search(bounds_str)
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        nodes.append({
            "text": (elem.attrib.get("text") or "").strip(),
            "desc": (elem.attrib.get("content-desc") or "").strip(),
            "cls": (elem.attrib.get("class") or "").strip(),
            "res": (elem.attrib.get("resource-id") or "").strip(),
            "pkg": (elem.attrib.get("package") or "").strip(),
            "clickable": elem.attrib.get("clickable") == "true",
            "enabled": elem.attrib.get("enabled", "true") == "true",
            "cx": cx,
            "cy": cy,
            "bounds": (x1, y1, x2, y2),
        })
    return nodes


def _is_text_input(node):
    cls = node.get("cls", "")
    return ("EditText" in cls or "AutoCompleteTextView" in cls) and node.get("enabled", True)


def _find_by_res_id(nodes, res_fragments):
    """Language-independent lookup by Android resource-id."""
    frags = tuple(f.lower() for f in res_fragments)
    for n in nodes:
        if not n["enabled"] or _is_text_input(n):
            continue
        rid = n["res"].lower()
        if not rid:
            continue
        for frag in frags:
            if frag in rid:
                return n
    return None


def _find_by_labels(nodes, labels, exact_first=True, max_len=44, res_ids=()):
    """Match by resource-id first (any language), then exact label, then substring."""
    if res_ids:
        by_res = _find_by_res_id(nodes, res_ids)
        if by_res:
            return by_res

    lowered = tuple(l.lower() for l in labels)
    if exact_first:
        for n in nodes:
            if not n["enabled"] or _is_text_input(n):
                continue
            t = n["text"].lower()
            d = n["desc"].lower()
            if t in lowered or d in lowered:
                return n
    for n in nodes:
        if not n["enabled"] or _is_text_input(n):
            continue
        t = n["text"].lower()
        d = n["desc"].lower()
        if len(t) > max_len and len(d) > max_len:
            continue
        for lbl in lowered:
            if not lbl or len(lbl) <= 3:
                # Short words like "ok"/"ок"/"no"/"нет" must match exact only (never substring inside "покупках")
                continue
            if (t and len(t) <= max_len and lbl in t) or (d and len(d) <= max_len and lbl in d):
                return n
    return None


def _tap(x, y, label=""):
    if x <= 0 and y <= 0:
        print(f"   [autopilot] кнопка «{label}» ниже экрана — прокручиваю вниз...", flush=True)
        device.sh("shell", "input swipe 960 820 960 260 300", timeout=10)
        return
    if label:
        print(f"   [autopilot] tap ({x}, {y}) -> {label}", flush=True)
    device.sh("shell", f"input tap {x} {y}", timeout=10)


def _input_text(value):
    clean = re.sub(r"[^0-9A-Za-z._@-]", "", str(value or ""))
    if not clean:
        return
    device.sh("shell", f"input text {clean}", timeout=15)


DEFAULT_POSTAL_BY_COUNTRY = {
    "US": "10001",
    "JP": "1000001",
    "UA": "01001",
    "DE": "10115",
    "GB": "SW1A1AA",
    "PL": "00001",
    "TR": "34000",
    "ID": "10110",
    "FR": "75001",
    "ES": "28001",
    "IT": "00100",
    "BR": "01001000",
    "CA": "M5V2T6",
    "AU": "2000",
    "NL": "1012",
    "KR": "03001",
}


def _auto_postal_code():
    info = detect_public_ip(timeout=3)
    cc = (info.get("countryCode") or "").upper()
    return DEFAULT_POSTAL_BY_COUNTRY.get(cc, "10001")


def _try_fill_card(card):
    """Fill Google Play Add Card form reliably using visual (y, x) field sorting + hints."""
    number = re.sub(r"\D+", "", card.get("number") or "")
    exp = re.sub(r"\D+", "", card.get("exp") or "")
    cvc = re.sub(r"\D+", "", card.get("cvc") or "")
    zip_code = re.sub(r"[^0-9A-Za-z-]", "", card.get("zip") or "") or _auto_postal_code()
    if not number:
        return False

    masked = f"****{number[-4:]}" if len(number) >= 4 else "****"
    print(f"   [autopilot] Ввод карты {masked} в форму Google Play...", flush=True)

    # Wait for Add Card form animation to finish cleanly
    time.sleep(1.2)
    nodes = _dump_nodes()
    edits = sorted(
        [n for n in nodes if _is_text_input(n) and (n["cx"] > 0 or n["cy"] > 0)],
        key=lambda n: (n["cy"], n["cx"]),
    )
    if not edits:
        return False

    # 1. Card number: match by hint first, otherwise strictly the TOP-most input (smallest cy)
    num_field = None
    for e in edits:
        hint = (e["text"] + " " + e["desc"] + " " + e["res"]).lower()
        if any(k in hint for k in ("номер карт", "card number", "cc_number", "credit_card", "номер")):
            num_field = e
            break
    if not num_field:
        num_field = edits[0]

    _tap(num_field["cx"], num_field["cy"], "поле номера карты")
    time.sleep(0.45)
    _input_text(number)
    time.sleep(0.9)

    # 2. MM/YY: re-dump and sort by (cy, cx)
    nodes = _dump_nodes()
    edits = sorted(
        [n for n in nodes if _is_text_input(n) and (n["cx"] > 0 or n["cy"] > 0)],
        key=lambda n: (n["cy"], n["cx"]),
    )
    exp_field = None
    if exp:
        for e in edits:
            hint = (e["text"] + " " + e["desc"] + " " + e["res"]).lower()
            if any(k in hint for k in ("мм/гг", "mm/yy", "mm", "мм", "exp", "срок", "термін", "月", "年", "ablauf", "venci", "valid")):
                exp_field = e
                break
        if not exp_field:
            others = [e for e in edits if abs(e["cy"] - num_field["cy"]) > 30 or abs(e["cx"] - num_field["cx"]) > 40]
            if others:
                exp_field = others[0]
            elif edits:
                exp_field = edits[0]
        if exp_field:
            _tap(exp_field["cx"], exp_field["cy"], "поле MM/YY")
            time.sleep(0.4)
            _input_text(exp)
            time.sleep(0.65)

    # 3. CVC/CVV: match by hint first, otherwise pick field to the RIGHT of MM/YY
    if cvc:
        nodes = _dump_nodes()
        edits = sorted(
            [n for n in nodes if _is_text_input(n) and (n["cx"] > 0 or n["cy"] > 0)],
            key=lambda n: (n["cy"], n["cx"]),
        )
        cvc_field = None
        for e in edits:
            hint = (e["text"] + " " + e["desc"] + " " + e["res"]).lower()
            if any(k in hint for k in ("cvc", "cvv", "код", "security", "безопасн", "セキュリティ", "安全码")):
                cvc_field = e
                break
        if not cvc_field and exp_field:
            # Right-hand field on same row as MM/YY
            for e in edits:
                if abs(e["cy"] - exp_field["cy"]) < 45 and e["cx"] > exp_field["cx"] + 40:
                    cvc_field = e
                    break
        if not cvc_field:
            for e in edits:
                if exp_field and abs(e["cx"] - exp_field["cx"]) < 25 and abs(e["cy"] - exp_field["cy"]) < 25:
                    continue
                if abs(e["cx"] - num_field["cx"]) < 25 and abs(e["cy"] - num_field["cy"]) < 25:
                    continue
                cvc_field = e
                break
        if cvc_field:
            _tap(cvc_field["cx"], cvc_field["cy"], "поле CVC/CVV")
            time.sleep(0.45)
            _input_text(cvc)
            time.sleep(0.65)
        else:
            print("   [autopilot] Ввод CVC в активное поле фокуса...", flush=True)
            _input_text(cvc)
            time.sleep(0.65)

    # 4. Postal / ZIP
    if zip_code:
        nodes = _dump_nodes()
        edits = [n for n in nodes if "EditText" in n["cls"] and n["enabled"]]
        for e in edits:
            hint = (e["text"] + " " + e["desc"] + " " + e["res"]).lower()
            if any(k in hint for k in ("zip", "postal", "индекс", "індекс", "郵便", "邮编", "plz", "cep")):
                _tap(e["cx"], e["cy"], "поле индекса")
                time.sleep(0.3)
                _input_text(zip_code)
                time.sleep(0.5)
                break

    # 5. Click Save / Continue (never press BACK on MuMu)
    time.sleep(0.5)
    nodes = _dump_nodes()
    save_btn = _find_by_labels(nodes, CONTINUE_LABELS, res_ids=("save_button", "continue_button", "button_positive"))
    if not save_btn:
        device.sh("shell", "input swipe 960 750 960 350 250", timeout=8)
        time.sleep(0.6)
        nodes = _dump_nodes()
        save_btn = _find_by_labels(nodes, CONTINUE_LABELS, res_ids=("save_button", "continue_button", "button_positive"))
    if save_btn:
        _tap(save_btn["cx"], save_btn["cy"], save_btn["text"] or "Сохранить карту")
        time.sleep(3.5)
        return True
    return False


def describe_visible_buttons(nodes, limit=6):
    """Return short list of visible button texts for clear diagnostics if an unknown screen appears."""
    seen = []
    for n in nodes:
        if not n["enabled"] or "EditText" in n["cls"]:
            continue
        label = (n["text"] or n["desc"]).strip()
        if not label or len(label) > 40:
            continue
        if label not in seen:
            seen.append(label)
        if len(seen) >= limit:
            break
    return seen


def guard_checkout_foreground(nodes):
    """Filter nodes to Google Play / Google One / GMS only; dismiss any foreign ad overlay."""
    allowed = (
        "com.android.vending",
        "com.google.android.apps.subscriptions.red",
        "com.google.android.gms",
        "com.google.android.gsf",
    )
    visible_pkgs = {n.get("pkg", "") for n in nodes if n.get("pkg") and n.get("pkg") != "com.android.systemui"}
    if visible_pkgs and not any(p in allowed for p in visible_pkgs):
        foreign = next(iter(visible_pkgs))
        if "launcher" not in foreign.lower() and foreign not in ("com.mumu.store", "com.netease.mumu.launcher"):
            print(f"   [anti-ad] Закрываю стороннее окно ({foreign}) поверх кассы...", flush=True)
            device.sh("shell", "input keyevent 4", timeout=8)
            if "android" not in foreign.lower():
                device.sh("shell", f"am force-stop {foreign}", timeout=10)
            time.sleep(0.8)
        return []
    return [n for n in nodes if not n.get("pkg") or n.get("pkg") in allowed]


def auto_confirm_checkout(message, timeout_sec=65):
    """Automatically click through Google Play Billing checkout on any UI language."""
    stage = message.get("stage", "")
    loc = detect_device_locale()
    card = {
        "number": os.environ.get("PLAN_A_CARD_NUMBER", "").strip(),
        "exp": os.environ.get("PLAN_A_CARD_EXP", "").strip(),
        "cvc": os.environ.get("PLAN_A_CARD_CVC", "").strip(),
        "zip": os.environ.get("PLAN_A_CARD_ZIP", "").strip(),
    }
    print(
        f"\n[autopilot] Этап «{stage}» (язык устройства: {loc.get('locale') or 'auto'}): "
        f"жду кассу Google Play (до {timeout_sec}с)...",
        flush=True,
    )

    deadline = time.time() + timeout_sec
    card_filled = False
    subscribed_clicked = False
    sub_clicks = 0
    idle_cycles = 0
    stuck_scrolled = False
    stuck_reported = False

    while time.time() < deadline:
        time.sleep(0.7)
        raw_nodes = _dump_nodes()
        if not raw_nodes:
            continue
        nodes = guard_checkout_foreground(raw_nodes)
        if not nodes:
            continue

        # 0. On strip-base: if Play says subscription already cannot be changed -> click OK & verify
        if stage == "strip-base":
            all_text = " ".join((n["text"] + " " + n["desc"]).lower() for n in nodes)
            if any(k in all_text for k in ALREADY_CHANGED_HINTS):
                ok_btn = _find_by_labels(nodes, ("ок", "ok"), res_ids=("button_positive",))
                if ok_btn:
                    _tap(ok_btn["cx"], ok_btn["cy"], "OK (подписка уже изменена)")
                    time.sleep(1.5)
                print("[autopilot] Google Play сообщил, что подписка уже изменена — проверяю library.db...", flush=True)
                return True

        # 1. Post-click handling: "Require authentication for purchases?", password, post-purchase sheets
        if subscribed_clicked:
            all_text = " ".join((n["text"] + " " + n["desc"]).lower() for n in nodes)

            # Handle "Платеж выполнен / Запрашивать аутентификацию при покупках?" -> select "Нет" -> click "OK"
            if any(k in all_text for k in (
                "запрашивать аутентификацию",
                "запитувати автентифікацію",
                "require authentication for purchases",
                "purchase authentication",
                "платеж выполнен",
                "платіж виконано",
                "payment successful",
            )):
                no_radio = _find_by_labels(
                    nodes,
                    ("нет", "ні", "no", "no, thanks", "нет, спасибо", "не сейчас", "いいえ", "不用了", "nein", "non"),
                    exact_first=True,
                )
                if no_radio:
                    _tap(no_radio["cx"], no_radio["cy"], no_radio["text"] or "Нет")
                    time.sleep(0.5)
                    nodes = _dump_nodes()
                ok_btn = _find_by_labels(nodes, ("ok", "ок", "готово", "done"), res_ids=("button_positive",))
                if ok_btn:
                    _tap(ok_btn["cx"], ok_btn["cy"], ok_btn["text"] or "OK")
                    time.sleep(1.5)
                print("[autopilot] Покупка выполнена, окно аутентификации закрыто — проверяю library.db...", flush=True)
                return True

            dismiss = _find_by_labels(nodes, DISMISS_LABELS, res_ids=DISMISS_RES_IDS)
            if dismiss:
                _tap(dismiss["cx"], dismiss["cy"], dismiss["text"] or dismiss["desc"] or "Закрыть")
                time.sleep(1.5)
                continue

            edits = [n for n in nodes if "EditText" in n["cls"] and n["enabled"]]
            pw = os.environ.get("PLAN_A_GOOGLE_PASSWORD", "").strip()
            if pw and edits and any(
                k in all_text for k in ("парол", "password", "подтверд", "verify", "パスワード", "密码", "passwort", "mot de passe", "contraseña", "senha")
            ):
                _tap(edits[0]["cx"], edits[0]["cy"], "поле пароля подтверждения")
                time.sleep(0.35)
                safe_pw = pw.replace("\\", "\\\\").replace('"', '\\"').replace(" ", "%s")
                device.sh("shell", f'input text "{safe_pw}"', timeout=15)
                time.sleep(0.5)
                remember_btn = _find_by_labels(nodes, REMEMBER_DEVICE_LABELS, exact_first=False, max_len=65)
                if remember_btn:
                    _tap(remember_btn["cx"], remember_btn["cy"], "Запомнить на устройстве")
                    time.sleep(0.4)
                nodes = _dump_nodes()
                conf = _find_by_labels(nodes, SUBSCRIBE_LABELS + CONTINUE_LABELS, res_ids=SUBSCRIBE_RES_IDS)
                if conf:
                    _tap(conf["cx"], conf["cy"], conf["text"] or "Подтвердить")
                else:
                    device.sh("shell", "input keyevent 66", timeout=8)
                time.sleep(4.0)
                continue

            still_sub = _find_by_labels(nodes, SUBSCRIBE_LABELS, res_ids=SUBSCRIBE_RES_IDS)
            if not still_sub:
                for _ in range(2):
                    time.sleep(1.2)
                    post_nodes = _dump_nodes()
                    post_dismiss = _find_by_labels(post_nodes, DISMISS_LABELS, res_ids=DISMISS_RES_IDS)
                    if post_dismiss:
                        _tap(post_dismiss["cx"], post_dismiss["cy"], post_dismiss["text"] or post_dismiss["desc"] or "Закрыть")
                        time.sleep(1.2)
                    else:
                        break
                print("[autopilot] Покупка подтверждена, перехожу к проверке library.db...", flush=True)
                return True
            if sub_clicks < 2:
                sub_clicks += 1
                _tap(still_sub["cx"], still_sub["cy"], f"{still_sub['text'] or still_sub['desc']} (повтор {sub_clicks})")
                time.sleep(6.0)
            continue

        # 2. Add card button if card details were provided
        add_card_btn = _find_by_labels(nodes, ADD_CARD_LABELS, res_ids=ADD_CARD_RES_IDS)
        if add_card_btn and card["number"] and not card_filled:
            _tap(add_card_btn["cx"], add_card_btn["cy"], add_card_btn["text"] or "Добавить карту")
            time.sleep(2.0)
            card_filled = _try_fill_card(card)
            continue

        # 3. Already inside Add Card form
        sub_btn = _find_by_labels(nodes, SUBSCRIBE_LABELS, res_ids=SUBSCRIBE_RES_IDS)
        if not sub_btn and card["number"] and not card_filled:
            edits = [n for n in nodes if _is_text_input(n)]
            if edits:
                card_filled = _try_fill_card(card)
                continue

        # 4. Click Subscribe / Buy / Confirm
        if sub_btn:
            sub_clicks += 1
            _tap(sub_btn["cx"], sub_btn["cy"], sub_btn["text"] or sub_btn["desc"] or "Подписаться")
            subscribed_clicked = True
            time.sleep(6.0)
            continue

        # 5. Click Continue if intermediate dialog appeared
        cont_btn = _find_by_labels(nodes, CONTINUE_LABELS)
        if cont_btn:
            idle_cycles = 0
            stuck_scrolled = False
            stuck_reported = False
            _tap(cont_btn["cx"], cont_btn["cy"], cont_btn["text"] or cont_btn["desc"])
            time.sleep(1.5)
            continue

        # 6. Anti-stuck detector: scroll once, then report visible buttons clearly in log
        idle_cycles += 1
        if idle_cycles == 8 and not stuck_scrolled:
            stuck_scrolled = True
            device.sh("shell", "input swipe 960 800 960 320 260", timeout=8)
            continue
        if idle_cycles >= 14 and not stuck_reported:
            stuck_reported = True
            btns = describe_visible_buttons(nodes)
            if btns:
                print(
                    f"   [!] Нестандартный экран на этапе «{stage}». Видимые кнопки: {', '.join(btns)} "
                    "— нажмите нужную в MuMu, автопилот ждёт...",
                    flush=True,
                )

    print("[autopilot] Таймаут ожидания кассы Google Play — останавливаю этап.", flush=True)
    return False
