# Google AI Unified Toolkit (Desktop GUI)

Графическое настольное приложение (не в терминале) для macOS (Apple Silicon) для проверки и инспекции предложений Google One / Google AI Pro / Ultra на Android через ADB и Frida.

> [!IMPORTANT]
> **Происхождение проекта (объединение трёх форков / способов):**
> Этот репозиторий объединяет три подхода в едином HTML веб-интерфейсе (`web_ui.py`, `http://127.0.0.1:8790/`):
> 1. **Android-форк каталога [Dgkncn/g1-acq-plus](https://github.com/Dgkncn/g1-acq-plus)** (на базе `crhywun/g1-acq`) — сканирование расширенного каталога из 136 SKU в Google Play, фильтры и `/ultra-check`.
> 2. **[hoangsvit/google-ai](https://github.com/hoangsvit/google-ai)** (ePlus AI Toolkit, на базе [gylive/google-ultra](https://github.com/gylive/google-ultra)) — пошаговая диагностика (Шаги 0–5), проверка аккаунта и пошаговое оформление Pro-офферов.
> 3. **Plan A (`Crispys_Ultra_Studio`, Billing 9.1.0)** — 3-шаговая смена подписки (`initial` → `add-ultra` → `strip-base`).
>
> Сторонние рекламные/спонсорские вставки удалены.

> [!CAUTION]
> **Неофициальный проект. Возможны реальные списания.**
> Оформление подписок (Шаги 2–5 в режиме ePlus или открытие оплаты в каталоге) может инициировать реальные платежи в Google Play. Всегда проверяйте активный Google-аккаунт, итоговую сумму списания «сегодня», цену автопродления и дату следующего платежа непосредственно в окне Google Play перед подтверждением.

## Возможности

- **Визуальный интерфейс (`gui.py`, Tkinter):**
  - Панель статуса **ADB / MuMuPlayer** (автоматическое подключение к порту, проверка root `uid=0`, отображение активных пакетов Google Play / Google One).
  - **Вкладка 1 — Полный каталог (124+ SKU):** сканирование всех доступных предложений Google Play, поиск, фильтры (`Все`, `Пробные (Free)`, `Акции`, `Базовые`, `Ultra`), проверка Ultra-SKU, открытие окна оплаты выбранного тарифа после явного подтверждения.
  - **Вкладка 2 — ePlus Пошагово (Шаги 0–5):** диагностика окружения (Шаг 0), проверка устройства и офферов (Шаг 1), а также управляемые Шаги 2–5 с раздельным подтверждением каждого этапа.
  - **Живой журнал (Live Log):** вывод работы движков в реальном времени.

## Требования

- **macOS (Apple Silicon)**, **Python 3.10+** (с поддержкой `tkinter`; лаунчер `run-gui.sh` автоматически использует управляемый Python 3.13 / `.venv`).
- **Android SDK Platform-Tools (`adb`)**: `brew install android-platform-tools`.
- **MuMuPlayer Pro** (или другой совместимый Android-эмулятор с включённым **Root** и **ADB**), в котором установлены и авторизованы **Google Play Store** и **Google One**.

## Запуск

Рекомендуемый HTML веб-интерфейс (`http://127.0.0.1:8790/`):

```sh
sh run-web.sh
```

Либо двойным кликом в Finder по `Start-Web.command`. (Классический Tkinter GUI по-прежнему доступен через `sh run-gui.sh`.)

## Благодарности и авторство

- Оригинальный Android/Frida движок: [gylive/google-ultra](https://github.com/gylive/google-ultra) и [@hoangsvit](https://github.com/hoangsvit) (`hoangsvit/google-ai`).
- Каталог SKU и расширенный сканер: `Dgkncn/g1-acq-plus` и `crhywun/g1-acq`.
