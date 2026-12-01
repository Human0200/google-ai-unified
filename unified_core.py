"""Pure logic and formatting helpers for Google AI Unified Toolkit."""

from __future__ import annotations

import re
from typing import Any

ULTRA_FAMILIES = ("AI Ultra 30 ТБ", "AI Ultra 20 ТБ")

EPLUS_STAGES: list[tuple[int, str, str, bool]] = [
    (0, "Шаг 0: Окружение", "Проверка ADB, root и Frida на устройстве", False),
    (1, "Шаг 1: Проверка офферов", "Безопасный опрос доступных офферов (без оплаты)", False),
    (2, "Шаг 2: Pro 12 месяцев", "Оформление стартового предложения Pro 12 мес. (может списать средства)", True),
    (3, "Шаг 3: Pro +6 месяцев", "Продление подписки +6 мес. (может списать средства)", True),
    (4, "Шаг 4: Второй Pro +6 месяцев", "Второе продление +6 мес. (может списать средства)", True),
    (5, "Шаг 5: Опционально +6 месяцев", "Дополнительное продление +6 мес. (требует точного оффера)", True),
]


def is_paid_eplus_step(step: int) -> bool:
    """Return True if the ePlus step can initiate a real Google Play checkout."""
    return step in (2, 3, 4, 5)


def parse_adb_devices(output: str) -> list[tuple[str, str]]:
    """Parse `adb devices` stdout into a list of (serial, state) tuples."""
    devices: list[tuple[str, str]] = []
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices


def filter_catalog_rows(
    rows: list[dict[str, Any]],
    search: str = "",
    kind_filter: str = "all",
    ultra_only: bool = False,
) -> list[dict[str, Any]]:
    """Filter catalog offer rows by kind, Ultra family, and search query."""
    query = search.strip().lower()
    result: list[dict[str, Any]] = []
    for row in rows:
        if ultra_only and row.get("plan") not in ULTRA_FAMILIES:
            continue
        if kind_filter != "all" and row.get("kind") != kind_filter:
            continue
        if query:
            haystack = " ".join(
                str(row.get(k) or "")
                for k in ("plan", "product", "offer", "base_plan", "kind", "title")
            ).lower()
            if query not in haystack:
                continue
        result.append(row)
    return result


def format_period_ru(text: str) -> str:
    """Convert ISO-8601 duration like P1Y or P6M into readable Russian text."""
    if not re.fullmatch(r"P(?:\d+[YMWD])+", str(text or "")):
        return str(text or "")
    units = {"Y": "г.", "M": "мес.", "W": "нед.", "D": "дн."}
    return " ".join(
        number + " " + units[unit]
        for number, unit in re.findall(r"(\d+)([YMWD])", text)
    )


def format_offer_summary(row: dict[str, Any]) -> tuple[str, str, str]:
    """Return (intro_price, intro_duration, renewal_price) for a catalog row."""
    phases = row.get("phases") or []
    if not phases:
        return ("—", "—", "—")

    intro = phases[0]
    intro_price = str(intro.get("price") or "—")
    cycles = intro.get("cycles") or 0
    per = str(intro.get("period") or "")

    # Calculate readable duration
    m_match = re.fullmatch(r"P(\d+)M", per)
    y_match = re.fullmatch(r"P(\d+)Y", per)
    if cycles and m_match:
        months = int(m_match.group(1)) * int(cycles)
        years, rem = divmod(months, 12)
        if years and rem:
            intro_time = f"{years} г. {rem} мес."
        elif years:
            intro_time = f"{months} мес."
        else:
            intro_time = f"{months} мес."
    elif cycles and y_match:
        intro_time = f"{int(y_match.group(1)) * int(cycles)} г."
    else:
        intro_time = format_period_ru(per)

    # Suffix for price
    unit_suffix = {"P1M": "/мес.", "P1Y": "/год", "P1W": "/нед.", "P1D": "/дн."}.get(per, "")
    if intro_price != "Free" and unit_suffix:
        intro_price = f"{intro_price}{unit_suffix}"

    renew = phases[-1]
    renew_price = str(renew.get("price") or "—")
    renew_per = str(renew.get("period") or "")
    renew_suffix = {"P1M": "/мес.", "P1Y": "/год", "P1W": "/нед.", "P1D": "/дн."}.get(renew_per, "")
    if renew_price != "Free" and renew_suffix:
        renew_price = f"{renew_price}{renew_suffix}"

    return (intro_price, intro_time, renew_price)


def parse_eplus_output(log_text: str) -> dict[str, Any]:
    """Parse structured summary and offers from ePlus step stdout."""
    info: dict[str, Any] = {
        "device": "—",
        "account": "—",
        "selected_offer": "—",
        "warning": "",
        "next_step": "",
        "offers": [],
    }
    seen_offers: set[tuple[str, str, str]] = set()
    for raw_line in (log_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("Android ") and "SDK" in line:
            info["device"] = line
        elif line.startswith("Processing account:"):
            info["account"] = line.split(":", 1)[1].strip()
        elif line.startswith("Selected Google Play offer ID:"):
            info["selected_offer"] = line.split(":", 1)[1].strip()
        elif "Play account is not visible" in line or "account is unknown" in line:
            info["warning"] = line.lstrip("⚠️✅ ").strip()
        else:
            m = re.match(r"^offer\s+(\S+)\s+→\s+(\d+)\s*\(([^)]*)\)", line)
            if m:
                offer_id, micros, period_code = m.group(1), m.group(2), m.group(3)
                key = (offer_id, micros, period_code)
                if key not in seen_offers:
                    seen_offers.add(key)
                    is_free = micros == "0" and offer_id.lower() != "null"
                    info["offers"].append(
                        {
                            "offer_id": offer_id,
                            "micros": micros,
                            "period": format_period_ru(period_code) or period_code,
                            "status": "Пробный (0)" if is_free else "Платный / базовый",
                        }
                    )
    free_offers = [o for o in info["offers"] if o["status"] == "Пробный (0)"]
    if free_offers:
        has_6m = any(o["offer_id"].startswith("6months-eft") for o in free_offers)
        acc_note = (
            "Убедитесь, что в Play Store выбран нужный аккаунт. "
            if info["account"] in ("—", "current@device") or info["warning"]
            else f"Аккаунт: {info['account']}. "
        )
        if has_6m:
            info["next_step"] = (
                f"Что делать дальше: {acc_note}"
                "Если 12 мес. ещё не оформлены — запускайте Шаг 2. "
                "Если 12-месячная подписка уже активна в Google Play — проверьте дату продления и переходите к Шагу 3 (+6 мес.)."
            )
        else:
            sel = info["selected_offer"] if info["selected_offer"] != "—" else free_offers[0]["offer_id"]
            info["next_step"] = (
                f"Что делать дальше: {acc_note}найден пробный оффер {sel} (0). "
                "Проверьте условия в Google Play и переходите к следующему шагу."
            )
    elif info["offers"]:
        info["next_step"] = (
            "Что делать дальше: пробных офферов с ценой 0 не найдено (только платный тариф). "
            "Смените аккаунт/регион в Play Store и повторите Шаг 1."
        )
    return info


def normalize_card_fields(card: str, expiry: str, cvv: str) -> tuple[str, str, str]:
    """Strip formatting and validate card fields for in-memory ADB input."""
    c = re.sub(r"[\s-]+", "", card or "")
    e = re.sub(r"[\s/\\-]+", "", expiry or "")
    v = re.sub(r"\s+", "", cvv or "")
    if not c.isdigit() or not (12 <= len(c) <= 19):
        raise ValueError("Номер карты должен содержать 12–19 цифр.")
    if not e.isdigit() or len(e) != 4:
        raise ValueError("Срок действия должен быть в формате MMYY (4 цифры, например 1228).")
    if not v.isdigit() or not (3 <= len(v) <= 4):
        raise ValueError("CVV должен содержать 3–4 цифры.")
    return c, e, v
