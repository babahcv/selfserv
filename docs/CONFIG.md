# Повна специфікація конфігурації (`config.yaml`, `dashboard.yaml`, `packages.yaml`)

Цей документ описує **усі** параметри, типи, значення за замовчуванням, обмеження валідації та пріоритети завантаження конфігураційних файлів SelfService.

---

## 1. `config.yaml` — головний файл конфігурації

### 1.1. Секція `app`

| Параметр | Тип | За замовчуванням | Валідація / Допустимі значення | Опис |
|---|---|---|---|---|
| `app.title` | `string` | `"SelfService"` | будь-який рядок | Заголовок вікна застосунку |
| `app.layout` | `string` | `"grid"` | `"grid"` \| `"list"` *(невідоме значення тихо скидається на `"grid"`)* | Режим відображення карток дій за замовчуванням: сітка або список |
| `app.status_duration_sec` | `int` | `3` | ціле число `>= 0` (не `bool`) | Скільки секунд показувати бейдж статусу виконання на картці дії. `0` — не ховати статус |
| `app.start_page` | `string` \| `null` | `null` (авто) | `"home"`, `"all"`, `"packages"`, `"history"` або `id` існуючої категорії | Початкова сторінка при відкритті вікна (див. логіку fallback нижче) |
| `app.window.width` | `int` | `960` | ціле число `> 0` | Початкова ширина вікна у пікселях |
| `app.window.height` | `int` | `640` | ціле число `> 0` | Початкова висота вікна у пікселях |
| `app.grid.min_columns` | `int` | `2` | ціле число `> 0` | Мінімальна кількість колонок у режимі сітки (`grid`) |
| `app.grid.max_columns` | `int` | `5` | ціле число `>= min_columns` | Максимальна кількість колонок у режимі сітки (`grid`) |
| `app.ui.show_history` | `bool` | `true` | `true` \| `false` | Показувати пункт «Історія запусків» у бічному меню |
| `app.ui.show_all_actions` | `bool` | `true` | `true` \| `false` | Показувати пункт «Усі дії» у бічному меню |
| `app.ui.show_packages` | `bool` | `true` | `true` \| `false` | Показувати розділ «Програми» (відображається лише якщо `packages` не порожній) |
| `app.ui.show_search` | `bool` | `true` | `true` \| `false` | Показувати рядок пошуку у верхній панелі |
| `app.ui.show_layout_toggle` | `bool` | `true` | `true` \| `false` | Показувати кнопку перемикання `grid` / `list` |
| `app.ui.show_reload_button` | `bool` | `true` | `true` \| `false` | Показувати кнопку перезавантаження конфігурації |

#### Логіка вибору `app.start_page`

1. Якщо вказано `app.start_page`, застосунок намагається відкрити саме цю сторінку:
   - `"home"` — відкривається лише якщо у `dashboard` є хоча б один елемент.
   - `"all"` — відкривається лише якщо `app.ui.show_all_actions: true`.
   - `"packages"` — відкривається лише якщо `app.ui.show_packages: true` і список `packages` не порожній.
   - `"history"` — відкривається лише якщо `app.ui.show_history: true`.
   - `<category_id>` — відкривається якщо категорія з таким `id` існує (створена в `categories` або автоматично з дій).
2. Якщо обрана сторінка недоступна (або `start_page` не задано), використовується перший доступний fallback:
   `home` → `all` → перша категорія → `history` → `all`.

### 1.2. Кореневі параметри `config.yaml`

| Параметр | Тип | За замовчуванням | Опис |
|---|---|---|---|
| `actions_dir` | `string` | `"actions"` (поруч із `config.yaml`) | Відносний (від каталогу `config.yaml`) або абсолютний шлях до теки з діями. Перевизначається прапорцем `--actions-dir`. |
| `dashboard_file` | `string` | `null` | Відносний (від `config.yaml`) або абсолютний шлях до YAML-файлу дашборду. |
| `packages_file` | `string` | `null` | Відносний (від `config.yaml`) або абсолютний шлях до YAML-файлу каталогу програм. |
| `categories` | `list[dict]` | `[]` | Список категорій для бічної панелі. Якщо дія посилається на невідому категорію, вона додається автоматично. |
| `dashboard` | `dict` \| `list` | `null` | Вбудований конфіг дашборду (використовується лише якщо немає `dashboard_file` і сусіднього `dashboard.yaml`). |
| `packages` | `dict` \| `list` | `null` | Вбудований список програм (використовується лише якщо немає `packages_file` і сусіднього `packages.yaml`). |
| `actions` | `list[dict]` | `[]` | Inline-дії у тому ж форматі, що й `action.yaml`. Додаються **після** дій із теки `actions_dir`. |

#### Елемент списку `categories`

| Параметр | Тип | За замовчуванням | Опис |
|---|---|---|---|
| `id` | `string` | **обов'язково** | Унікальний ідентифікатор категорії (на нього посилається `category` у `action.yaml`) |
| `title` | `string` | дорівнює `id` | Відображувана назва в бічному меню |
| `icon` | `string` | `"folder-symbolic"` | Системна назва іконки GNOME/Yaru |

---

### 1.3. Повний коментований приклад `config.yaml`

```yaml
# =============================================================================
# SelfService — Головний файл конфігурації (config.yaml)
# Шлях за замовчуванням: ~/.config/selfservice/config.yaml
# =============================================================================

app:
  # Заголовок головного вікна програми
  title: "IT SelfService Portal"

  # Режим відображення карток дій при старті:
  # - "grid" : плитки (сітка)
  # - "list" : компактний список
  layout: "grid"

  # Тривалість показу статусу ("Виконано" / "Помилка") на картці дії в секундах.
  # Встановіть 0, щоб статус залишався на картці до перезапуску або нового запуску.
  status_duration_sec: 5

  # Яку сторінку відкрити одразу після запуску:
  # - "home"     : дашборд (якщо він не порожній)
  # - "all"      : розділ «Усі дії»
  # - "packages" : розділ «Програми» (якщо не порожній і увімкнено show_packages)
  # - "history"  : історія запусків (якщо увімкнено show_history)
  # - "<id>"     : конкретна категорія зі списку categories нижче (напр. "system")
  start_page: "home"

  # Початкові розміри вікна (додатні цілі числа, у пікселях)
  window:
    width: 1150
    height: 800

  # Обмеження кількості колонок для карток у режимі "grid"
  # (застосовується до дашборду, дій та каталогу програм)
  grid:
    min_columns: 2    # мінімум 1
    max_columns: 5    # має бути >= min_columns

  # Керування видимістю елементів інтерфейсу (режим "кіоск" / спрощення для користувачів)
  ui:
    show_history: true          # показувати пункт «Історія запусків» у сайдбарі
    show_all_actions: true      # показувати пункт «Усі дії» у сайдбарі
    show_packages: true         # показувати розділ «Програми» (PackageKit)
    show_search: true           # показувати поле пошуку у верхній панелі
    show_layout_toggle: true    # дозволити користувачу перемикати grid/list
    show_reload_button: true    # показувати кнопку перечитування конфігурації

# Шлях до теки з діями (можна відносний від config.yaml або абсолютний, напр. "/etc/selfservice/actions").
# Якщо передано CLI-прапорець --actions-dir, він має вищий пріоритет.
actions_dir: "actions"

# Шлях до окремого файлу дашборду (відносний або абсолютний).
# Якщо не вказано, програма автоматично шукає dashboard.yaml поруч із config.yaml.
dashboard_file: "dashboard.yaml"

# Шлях до окремого файлу каталогу програм (відносний або абсолютний).
# Якщо не вказано, програма автоматично шукає packages.yaml поруч із config.yaml.
packages_file: "packages.yaml"

# Категорії в бічному меню (порядок зберігається).
# Якщо дія в action.yaml вказує category, якої тут немає, категорія створиться автоматично в кінці.
categories:
  - id: "system"
    title: "Система"
    icon: "computer-symbolic"

  - id: "network"
    title: "Мережа та VPN"
    icon: "network-wired-symbolic"

  - id: "files"
    title: "Файли та обслуговування"
    icon: "folder-symbolic"

  - id: "support"
    title: "Підтримка"
    icon: "help-browser-symbolic"

# Необов'язково: можна описувати прості дії прямо тут (без створення окремих тек).
# Поля повністю збігаються з action.yaml (крім script, який потребує теки дії).
# actions:
#   - id: "quick-hostname"
#     title: "Показати hostname"
#     description: "Вивести мережеве ім'я комп'ютера"
#     category: "system"
#     icon: "computer-symbolic"
#     command: "hostname -f"
#     output: "dialog"
```

---

## 2. `dashboard.yaml` — конфігурація сторінки «Головна»

### 2.1. Пріоритет завантаження

1. Явний шлях `dashboard_file` у `config.yaml` *(якщо вказаний файл не існує — помилка `ConfigError`)*.
2. Файл `dashboard.yaml` у тій самій теці, що й `config.yaml`.
3. Поле `dashboard:` безпосередньо всередині `config.yaml`.

### 2.2. Формати файлу

Підтримуються два формати:
- **Об'єкт (рекомендовано):** містить `auto_refresh_sec` та список `items`.
- **Список (спрощений / legacy):** просто YAML-список елементів (`auto_refresh_sec` тоді дорівнює `0`).

### 2.3. Параметри верхнього рівня `dashboard.yaml`

| Параметр | Тип | За замовчуванням | Валідація | Опис |
|---|---|---|---|---|
| `auto_refresh_sec` | `int` | `0` | ціле число `>= 0` (не `bool`) | Інтервал автоматичного оновлення показників у секундах. `0` — оновлювати лише при відкритті сторінки та вручну |
| `items` | `list[dict]` | `[]` | список об'єктів | Перелік карток/показників на дашборді |

### 2.4. Параметри кожного елемента `items[]`

| Параметр | Тип | За замовчуванням | Валідація | Опис |
|---|---|---|---|---|
| `title` | `string` | **обов'язково** | непорожній рядок | Заголовок показника |
| `id` | `string` | `metric_0`, `metric_1`… | рядок | Унікальний ідентифікатор показника |
| `command` | `string` \| `list[str]` | — | рядок або список рядків | Команда для отримання значення *(обов'язково `command` або `service`)* |
| `service` | `string` | `null` | непорожній рядок | Скорочення для перевірки `systemd`-сервісу. Автоматично формує `["systemctl", "is-active", "<service>"]` |
| `icon` | `string` | `"system-run-symbolic"` (для `service`) або `"utilities-system-monitor-symbolic"` (для `command`) | назва системної іконки | Іконка показника |
| `shell` | `bool` | `true` для `command`-рядка; `false` для `command`-списку та `service` | для `elevate: "polkit"` **заборонено** `shell: true` | Чи виконувати команду через оболонку (`sh -c`) |
| `elevate` | `bool` \| `string` | `false` | лише `false`/`null` або `"polkit"` (**`true`/`"pkexec"` заборонено!**) | Безпарольний запуск через `/usr/local/libexec/selfservice-helper` (див. [POLKIT.md](POLKIT.md)) |
| `timeout_sec` | `float` \| `int` | `5.0` | додатне число `> 0` | Таймаут виконання команди в секундах; при перевищенні показується `"Таймаут"` |
| `click_action` | `string` \| `null` | `null` | `id` існуючої дії | При кліку на картку дашборду запускає/відкриває дію з таким `id`. Якщо дію не знайдено — показується toast-помилка |
| `show_service_name` | `bool` | `true` | `true` \| `false` | Для `service`: чи показувати технічне ім'я юніта (напр. `falcon-sensor.service`) під заголовком |
| `ok_values` | `list[str]` \| `null` | `null` | список рядків | Список значень `stdout`, які вважаються статусом **OK** (зелений індикатор). Якщо не задано: для `service` OK = `returncode == 0` і `stdout == "active"`; для `command` OK = `returncode == 0` |

### 2.5. Повний коментований приклад `dashboard.yaml`

```yaml
# =============================================================================
# SelfService — Конфігурація дашборду (dashboard.yaml)
# Шлях за замовчуванням: ~/.config/selfservice/dashboard.yaml
# =============================================================================

# Автоматичне оновлення всіх показників кожні N секунд.
# 0 = вимкнено (оновлення лише при відкритті вкладки «Головна» та кнопкою оновлення).
# Рекомендовано 30–120 секунд, щоб не навантажувати систему.
auto_refresh_sec: 60

items:
  # 1. Проста shell-команда (за замовчуванням shell: true)
  - id: "hostname"
    title: "Ім'я комп'ютера"
    icon: "computer-symbolic"
    command: "hostname -f"
    timeout_sec: 3

  # 2. Команда з конвеєром (pipe) та кліком, що відкриває детальну дію "disk-usage"
  - id: "disk_free"
    title: "Вільне місце (/)"
    icon: "drive-harddisk-symbolic"
    command: "df -h / | awk 'NR==2 {print $4 \" вільно з \" $2 \" (зайнято \" $5 \")\"}'"
    timeout_sec: 5
    click_action: "disk-usage"

  # 3. Команда у вигляді списку аргументів (shell: false — швидше та безпечніше)
  - id: "os_version"
    title: "Ядро Linux"
    icon: "utilities-system-monitor-symbolic"
    command: ["uname", "-r"]
    timeout_sec: 3

  # 4. Привілейована команда БЕЗ пароля через Polkit + selfservice-helper
  #    УВАГА:
  #    - elevate: true / "pkexec" тут ЗАБОРОНЕНО (щоб не було запиту пароля при старті).
  #    - shell: true ЗАБОРОНЕНО разом із elevate: "polkit".
  #    - Ця команда обов'язково має бути додана у /etc/selfservice/allowlist.json!
  - id: "serial_number"
    title: "Серійний номер"
    icon: "computer-symbolic"
    elevate: "polkit"
    command: ["/usr/sbin/dmidecode", "-s", "system-serial-number"]
    timeout_sec: 5

  # 5. Перевірка стану фаєрвола через Polkit з перевіркою очікуваного значення (ok_values)
  - id: "ufw_status"
    title: "Фаєрвол (UFW)"
    icon: "security-high-symbolic"
    elevate: "polkit"
    command: ["/usr/sbin/ufw", "status"]
    timeout_sec: 5
    # Можна обмежити значення, які вважаються "нормальним станом":
    # ok_values: ["Status: active"]

  # 6. Перевірка systemd-сервісу (шорткат `service`)
  #    Автоматично виконує: ["systemctl", "is-active", "falcon-sensor.service"]
  #    Відображає локалізований статус: "Активний" / "Неактивний" / "Помилка (failed)"
  - id: "falcon"
    title: "Falcon Sensor"
    icon: "security-high-symbolic"
    service: "falcon-sensor.service"
    show_service_name: true           # показувати "falcon-sensor.service" під назвою
    ok_values: ["active"]             # зелений індикатор лише коли "active"
    timeout_sec: 5
    click_action: "service-control"   # при кліку відкриває дію з id: "service-control"

  # 7. Приклад, коли прийнятні кілька станів сервісу (напр. сервіс за запитом)
  - id: "ssh"
    title: "SSH сервер"
    icon: "network-server-symbolic"
    service: "ssh.service"
    show_service_name: false          # приховати технічну назву юніта
    ok_values: ["active", "inactive"] # обидва стани не позначатимуться як помилка
    click_action: "service-control"

  # 8. Приклад читання ідентифікатора з файлу (наприклад Salt Minion ID)
  - id: "minion_id"
    title: "Minion ID"
    icon: "network-workgroup-symbolic"
    command: "cat /etc/salt/minion_id"
    timeout_sec: 3
```

---

## 3. `packages.yaml` — каталог програм (PackageKit / App Center)

Розділ «Програми» дозволяє адміністратору сформувати **білий список програм** із репозиторіїв Ubuntu (`apt`), які користувач може встановлювати, оновлювати та (за дозволом) видаляти в один клік без термінала.

Усі операції виконуються послідовно (черга транзакцій) через **PackageKit D-Bus** (`org.freedesktop.PackageKit`). Якщо у системі в цей момент працює фонове оновлення `apt`/`dpkg`, застосунок автоматично показує банер очікування розблокування.

### 3.1. Пріоритет завантаження

1. Явний шлях `packages_file` у `config.yaml` *(якщо вказаний файл не існує — помилка `ConfigError`)*.
2. Файл `packages.yaml` у тій самій теці, що й `config.yaml`.
3. Поле `packages:` безпосередньо всередині `config.yaml`.

### 3.2. Формати файлу

Підтримуються два формати:
- **Об'єкт (рекомендовано):** містить ключ `items:` зі списком пакетів.
- **Список (спрощений):** просто YAML-список пакетів.

### 3.3. Параметри кожного елемента `items[]`

| Параметр | Тип | За замовчуванням | Валідація | Опис |
|---|---|---|---|---|
| `id` | `string` | **обов'язково** | Для `apt`: `^[a-z0-9][a-z0-9+.-]+$` (без `/` і `.deb`). Для `snap`: `^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$` (без `/` і `.snap`). Дублікати заборонені | Точна назва пакета в репозиторіях `apt` або Snap Store (наприклад `vlc`, `htop`, `code`) |
| `source` | `string` | `"apt"` | `"apt"` \| `"snap"` | Джерело пакета: системний `apt` (PackageKit) або `snap` (`snap` CLI) |
| `channel` | `string` \| `null` | `null` | лише для `source: "snap"`; без пробілів | Канал Snap Store (наприклад `"latest/stable"`, `"latest/edge"`) |
| `classic` | `bool` | `false` | лише для `source: "snap"`; `true` \| `false` | Передавати прапорець `--classic` під час `snap install` |
| `title` | `string` | дорівнює `id` | непорожній рядок | Зрозуміла користувачу назва програми |
| `description` | `string` | `""` | рядок | Короткий опис на картці (повний опис, розмір та ліцензія додатково підтягуються з PackageKit / `snap info`) |
| `icon` | `string` | `"package-x-generic-symbolic"` | системна назва іконки | Іконка програми в сітці/списку |
| `category` | `string` | `"general"` | рядок | Категорія для групування/фільтрації всередині розділу «Програми» |
| `allow_remove` | `bool` | `true` | `true` \| `false` | Чи дозволяти користувачу видаляти цю програму через інтерфейс SelfService |

> **Порада для адміністратора:** щоб кнопка видалення запам'ятовувала пароль на ~5 хвилин (як і встановлення), встановіть правило `scripts/55-selfservice-packagekit.rules.example` — див. розділ 5 у [POLKIT.md](POLKIT.md).

### 3.4. Повний коментований приклад `packages.yaml`

```yaml
# =============================================================================
# SelfService — Каталог дозволених програм (packages.yaml)
# Шлях за замовчуванням: ~/.config/selfservice/packages.yaml
# Працює через PackageKit (apt-репозиторії системи)
# =============================================================================

items:
  # Користувач може і встановлювати, і оновлювати, і видаляти програму
  - id: "htop"
    title: "htop"
    description: "Інтерактивний монітор процесів та ресурсів системи"
    icon: "utilities-system-monitor-symbolic"
    category: "system"
    allow_remove: true

  # Корпоративний / обов'язковий інструмент:
  # користувач може встановити або оновити, але кнопка «Видалити» прихована
  - id: "curl"
    title: "curl"
    description: "Утиліта для тестування HTTP/HTTPS-запитів із термінала"
    icon: "network-transmit-receive-symbolic"
    category: "network"
    allow_remove: false

  # Інструмент розробника
  - id: "git"
    title: "Git"
    description: "Розподілена система контролю версій"
    icon: "emblem-synchronizing-symbolic"
    category: "tools"
    allow_remove: true

  # Медіа та графіка
  - id: "vlc"
    title: "VLC Media Player"
    description: "Універсальний медіаплеєр для відео та аудіо"
    icon: "multimedia-video-player-symbolic"
    category: "media"
    allow_remove: true

  - id: "gimp"
    title: "GIMP"
    description: "Редактор растрової графіки"
    icon: "applications-graphics-symbolic"
    category: "media"
    allow_remove: true

  # Мінімальний запис (усі інші поля підставляться автоматично):
  # title = "jq", description = "", icon = "package-x-generic-symbolic",
  # category = "general", allow_remove = true
  - id: "jq"
```
