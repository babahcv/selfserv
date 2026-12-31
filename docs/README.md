# SelfService — Довідник адміністратора

Нативний self-service інструмент для **Ubuntu** на базі **Python 3.10+**, **GTK 4** та **libadwaita** (без вебсервера, контейнерів і браузера). Призначений для надання користувачам зручного графічного доступу до:

- **Дашборду стану системи** (показники, стан `systemd`-сервісів, привілейовані перевірки через Polkit).
- **Каталогу дій (Actions)** — миттєвих команд, скриптів, посилань та форм з валідацією параметрів.
- **Каталогу програм (Packages / App Center)** — контрольованого встановлення, оновлення та видалення `apt`-пакетів із репозиторіїв через **PackageKit** (`org.freedesktop.PackageKit`).
- **Історії запусків** — локального журналу всіх виконаних дій у форматі JSONL.

---

## Зміст документації

1. **[docs/README.md](README.md)** — огляд, системні вимоги, встановлення, CLI, структура файлів, розгортання та діагностика.
2. **[docs/CONFIG.md](CONFIG.md)** — детальний довідник параметрів `config.yaml`, `dashboard.yaml` та `packages.yaml` із повними коментованими прикладами.
3. **[docs/ACTIONS.md](ACTIONS.md)** — детальний довідник `action.yaml` (`arguments`, `buttons`, `script`, `command`, `url`, `output`, `elevate`, іконки) та готові сценарії.
4. **[docs/POLKIT.md](POLKIT.md)** — налаштування безпеки, безпарольного запуску через `selfservice-helper` + `allowlist.json` та правил PackageKit.

---

## 1. Системні вимоги (Ubuntu)

- **ОС:** Ubuntu 22.04 LTS / 24.04 LTS або новіша з графічною сесією GNOME/Wayland/X11.
- **Python:** `>= 3.10`
- **Системні бібліотеки (apt):**
  - `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1` (GTK 4 та libadwaita)
  - `python3-yaml` (або `PyYAML>=6.0` через `pip`)
  - `gir1.2-packagekitglib-1.0` та `packagekit` (необов'язково; потрібні для розділу «Програми»)
  - `polkitd` / `pkexec` (потрібні для `elevate: true` / `elevate: "pkexec"` / `elevate: "polkit"`)

```bash
sudo apt update
sudo apt install -y \
  python3 python3-gi python3-yaml \
  gir1.2-gtk-4.0 gir1.2-adw-1 \
  gir1.2-packagekitglib-1.0 packagekit
```

---

## 2. Встановлення застосунку

### Варіант A: Встановлення як системний пакет Python

```bash
# З кореневої теки репозиторію
sudo pip3 install --break-system-packages .

# Або для поточного користувача без прав root
pip3 install --user --break-system-packages .
```

Після встановлення буде доступна команда `selfservice`.

### Варіант B: Запуск напряму з теки репозиторію

```bash
python3 -m selfservice --config examples/config.yaml
```

### Встановлення ярлика в меню програм (`.desktop`)

У репозиторії є готовий файл [data/selfservice.desktop](../data/selfservice.desktop):

```bash
# Для всіх користувачів системи
sudo install -o root -g root -m 0644 data/selfservice.desktop /usr/share/applications/selfservice.desktop

# Або лише для поточного користувача
install -D -m 0644 data/selfservice.desktop ~/.local/share/applications/selfservice.desktop
```

> **Примітка:** якщо `selfservice` не встановлено у `$PATH`, змініть рядок `Exec=selfservice` у `.desktop`-файлі на повний шлях (наприклад, `Exec=/usr/bin/python3 -m selfservice --config /etc/selfservice/config.yaml`).

---

## 3. CLI-аргументи та запуск

```text
selfservice [--config PATH] [--actions-dir PATH]
```

| Параметр | Опис | Поведінка за замовчуванням |
|---|---|---|
| `--config PATH` | Шлях до головного файлу `config.yaml` | Якщо не вказано — `$XDG_CONFIG_HOME/selfservice/config.yaml` (зазвичай `~/.config/selfservice/config.yaml`). Якщо файлу ще немає, створюється автоматично з прикладів. |
| `--actions-dir PATH` | Шлях до теки з діями (має найвищий пріоритет над `actions_dir` у `config.yaml`) | Якщо не вказано — береться `actions_dir` з `config.yaml` або підтека `actions/` поруч із `config.yaml`. |

Інші прапорці GTK/GLib автоматично передаються в `Adw.Application.run()`.

### Приклади запуску

```bash
# Стандартний запуск (автоматично створює ~/.config/selfservice/ при першому старті)
selfservice

# Запуск із централізованим конфігом адміністратора
selfservice --config /opt/selfservice/config.yaml

# Запуск із базовим конфігом, але з іншою текою дій
selfservice --config /opt/selfservice/config.yaml --actions-dir /opt/selfservice/actions-it
```

---

## 4. Розташування файлів та XDG-шляхи

| Призначення | Шлях за замовчуванням | Змінна середовища |
|---|---|---|
| Тека конфігурації | `~/.config/selfservice/` | `$XDG_CONFIG_HOME/selfservice/` |
| Головний конфіг | `~/.config/selfservice/config.yaml` | — |
| Конфіг дашборду | `~/.config/selfservice/dashboard.yaml` | — |
| Каталог програм (apt) | `~/.config/selfservice/packages.yaml` | — |
| Теки дій | `~/.config/selfservice/actions/<action-id>/` | — |
| Історія запусків | `~/.local/share/selfservice/history.jsonl` | `$XDG_DATA_HOME/selfservice/history.jsonl` |

### Типова структура конфігурації

```text
~/.config/selfservice/
├── config.yaml                  # Інтерфейс, вікно, сітка, категорії, шляхи до файлів
├── dashboard.yaml               # Елементи «Головної» (статус системи та сервісів)
├── packages.yaml                # Список дозволених apt-пакетів (розділ «Програми»)
└── actions/                     # Каталог дій (кожна підтека = одна дія)
    ├── disk-usage/
    │   └── action.yaml
    ├── service-control/
    │   └── action.yaml
    └── ping-host/
        ├── action.yaml          # (або action.yml)
        ├── icon.svg             # Локальна іконка (підхоплюється автоматично)
        └── ping.sh              # Локальний скрипт у теці дії
```

> **Перший запуск:** якщо прапорець `--config` **не** передано, функція `ensure_default_config()` автоматично створює `~/.config/selfservice/` та копіює туди відсутні файли (`config.yaml`, `dashboard.yaml`, `packages.yaml`, `actions/`) із вбудованого каталогу `examples/`. Існуючі файли користувача при цьому **не перезаписуються**.

---

## 5. Чекліст розгортання для адміністратора

1. **Встановіть системні залежності** (`python3-gi`, `python3-yaml`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, за потреби `gir1.2-packagekitglib-1.0` та `packagekit`).
2. **Встановіть `selfservice`** та (за потреби) `data/selfservice.desktop`.
3. **Налаштуйте `config.yaml`, `dashboard.yaml`, `packages.yaml`** за прикладами з [docs/CONFIG.md](CONFIG.md).
4. **Створіть потрібні дії** у теці `actions/` за інструкцією в [docs/ACTIONS.md](ACTIONS.md).
5. **Якщо потрібні безпарольні команди (`elevate: "polkit"`)**:
   - Встановіть `/usr/local/libexec/selfservice-helper` (`root:root`, `0755`).
   - Створіть строгий білий список `/etc/selfservice/allowlist.json` (`root:root`, `0644`).
   - Встановіть правило `/etc/polkit-1/rules.d/50-selfservice.rules` (`root:root`, `0644`).
   - За потреби встановіть `/etc/polkit-1/rules.d/55-selfservice-packagekit.rules` для запам'ятовування пароля в розділі «Програми».
   - Деталі: [docs/POLKIT.md](POLKIT.md).
6. **Перевірте запуск та тести** (див. нижче).
7. **Протестуйте від імені звичайного користувача**:
   - Відкрийте дашборд і переконайтеся, що жодна перевірка не повертає `Таймаут` або `Помилка`.
   - Перевірте клік по плитці з `click_action`.
   - Перевірте, що недозволена команда через `selfservice-helper` повертає код `126`.

---

## 6. Формат історії запусків (`history.jsonl`)

Кожен запуск дії дописується одним JSON-рядком у `~/.local/share/selfservice/history.jsonl`. UI показує до **50** останніх записів (від найновіших).

```json
{
  "action_id": "service-control:restart",
  "action_title": "Керування сервісом — Перезапустити",
  "command_display": "systemctl restart NetworkManager",
  "exit_code": 0,
  "output": "",
  "duration_sec": 0.42,
  "timestamp": "2026-12-24T12:00:00+02:00",
  "cancelled": false
}
```

> **Примітка з безпеки:** для дій із `elevate: "polkit"` внутрішні шляхи `/usr/local/libexec/selfservice-helper` та `/etc/selfservice` приховуються як у `command_display`, так і в тексті помилок виводу (замінюються на `"Помилка"`).

---

## 7. Перевірка та тестування

Запуск усіх модульних тестів:

```bash
python3 -m unittest discover -s tests -v
```

### Типові проблеми та їх вирішення

| Симптом | Причина | Як виправити |
|---|---|---|
| `ConfigError: Config file not found` | Передано неправильний шлях у `--config` | Перевірте шлях та права на читання файлу |
| `ConfigError: ... cannot use 'elevate: true/pkexec'` | У `dashboard.yaml` задано `elevate: true` або `"pkexec"` | На дашборді дозволено лише `elevate: "polkit"` (щоб не було запиту пароля при старті) |
| `ConfigError: ... cannot use 'shell: true' together with 'elevate: polkit'` | Разом із `elevate: "polkit"` увімкнено `shell: true` | Передайте команду списком: `command: ["/usr/bin/...", "arg"]` або вкажіть `shell: false` |
| На дашборді картка показує `Помилка` | Не налаштовано `allowlist.json`, немає прав на helper або команда повернула помилку | Див. перевірку в терміналі у [docs/POLKIT.md](POLKIT.md) |
| Розділ «Програми» відсутній у бічному меню | `app.ui.show_packages: false` або порожній `packages.yaml` | Увімкніть `show_packages: true` і додайте хоча б один пакет у `packages.yaml` |
| `PackageKitGlib недоступний` | Не встановлено пакет `gir1.2-packagekitglib-1.0` | Виконайте `sudo apt install gir1.2-packagekitglib-1.0 packagekit` |
| `invalid apt package name` | У `packages.yaml` передано шлях до `.deb` або недопустимі символи | Використовуйте лише імена пакетів із репозиторіїв (`^[a-z0-9][a-z0-9+.-]+$`) |
| `Action ... cannot define 'buttons'` | Задано `type: "instant"` разом із `buttons` | Видаліть `type: "instant"` або змініть на `type: "page"` |
