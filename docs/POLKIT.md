# Безпарольне виконання команд через Polkit та налаштування безпеки

Для безпечного запуску привілейованих команд у **дашборді** (`dashboard.yaml`) та окремих **діях** (`actions` / `buttons`) без запиту пароля SelfService використовує двоетапну схему:

1. **Одне правило Polkit** (`/etc/polkit-1/rules.d/50-selfservice.rules`), яке дозволяє безпарольний `pkexec` **лише** для єдиного системного скрипту `/usr/local/libexec/selfservice-helper`.
2. **Root-валідатор `selfservice-helper`** (належить `root:root`, права `0755`), який перевіряє кожну передану команду та кожен її аргумент по строгому білому списку `/etc/selfservice/allowlist.json` (належить `root:root`, права `0644`).

> **Чому це безпечно?**
> - Конфігурація `~/.config/selfservice/` належить звичайному користувачу — довіряти їй напряму не можна.
> - `selfservice-helper` відмовляється запускатися, якщо:
>   - запущено не від імені `root` (`euid != 0`);
>   - `/etc/selfservice/allowlist.json` відсутній, пошкоджений або не належить `root`;
>   - `/etc/selfservice/allowlist.json` має права запису для групи або інших користувачів (`g+w` / `o+w`);
>   - команда або аргумент містить нуль-байт (`\x00`);
>   - команда відсутня в `allowlist.json`.
> - Усі команди виконуються **без shell** (`shell=False`) із очищеним середовищем (`PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`, `LC_ALL`, `LANG`).
> - При відмові повертається код **`126`**, а UI приховує службові шляхи `/usr/local/libexec/selfservice-helper` та `/etc/selfservice` (показується лише `"Помилка"`).

---

## 1. Встановлення на Ubuntu

Виконайте команди з кореневої теки репозиторію `selfservice`:

```bash
# 1. Встановити root-скрипт валідатора
sudo install -d -o root -g root -m 0755 /usr/local/libexec
sudo install -o root -g root -m 0755 scripts/selfservice-helper /usr/local/libexec/selfservice-helper

# 2. Створити каталог та файл allowlist команд
sudo install -d -o root -g root -m 0755 /etc/selfservice
sudo install -o root -g root -m 0644 scripts/allowlist.json.example /etc/selfservice/allowlist.json

# 3. Встановити правило Polkit для selfservice-helper
sudo install -o root -g root -m 0644 scripts/50-selfservice.rules.example /etc/polkit-1/rules.d/50-selfservice.rules
```

---

## 2. Налаштування правила Polkit (`/etc/polkit-1/rules.d/50-selfservice.rules`)

Стандартний вміст із [scripts/50-selfservice.rules.example](../scripts/50-selfservice.rules.example):

```javascript
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.policykit.exec" &&
        action.lookup("program") == "/usr/local/libexec/selfservice-helper" &&
        subject.isInGroup("sudo")) {
        return polkit.Result.YES;
    }
});
```

### Варіанти обмеження доступу

| Політика | Умова в `if (...)` |
|---|---|
| Члени групи `sudo` (за замовчуванням) | `subject.isInGroup("sudo")` |
| Конкретний користувач | `subject.user == "ivan"` |
| Лише активна локальна сесія + окрема група | `subject.active && subject.local && subject.isInGroup("selfservice-users")` |

> **Порада:** після редагування `.rules` у більшості випадків `polkitd` перечитує правила автоматично. Якщо зміни не застосувалися, перевірте синтаксис у журналі: `journalctl -u polkit -n 20`.

---

## 3. Налаштування `/etc/selfservice/allowlist.json`

Файл підтримує дві секції:

- **`exact`** — точні масиви аргументів (`argv[0]` має бути абсолютним шляхом до бінарника; порівняння виконується на повну рівність списку).
- **`patterns`** — масиви регулярних виразів. Кожен шаблон перевіряється через `re.fullmatch()` окремо для відповідного аргументу, а кількість аргументів має **точно** збігатися з довжиною шаблону.

> **Важливо:** якщо в `action.yaml` або `dashboard.yaml` передано коротке ім'я команди (наприклад `"systemctl"`), `selfservice-helper` спочатку знаходить його повний шлях через фіксований системний `PATH` (наприклад `"/usr/bin/systemctl"`), а потім звіряє з `allowlist.json`. Тому в `allowlist.json` **завжди** вказуйте абсолютні шляхи!

### Розширений приклад `/etc/selfservice/allowlist.json`

```json
{
  "exact": [
    ["/usr/sbin/dmidecode", "-s", "system-serial-number"],
    ["/usr/sbin/ufw", "status"],
    ["/usr/bin/systemctl", "is-active", "falcon-sensor.service"],
    ["/usr/bin/systemctl", "is-active", "salt-minion.service"]
  ],
  "patterns": [
    ["^/usr/bin/systemctl$", "^(restart|status|is-active)$", "^(NetworkManager|cups|bluetooth|ssh)$"],
    ["^/usr/bin/systemctl$", "^is-active$", "^(falcon-sensor|salt-minion)\\.service$"]
  ]
}
```

*(У JSON символи `\` екрануються як `\\`.)*

### Правила безпеки для `allowlist.json`

- Завжди вказуйте **повний шлях** до бінарника (`/usr/bin/...`, `/usr/sbin/...`).
- **Ніколи** не додавайте `/bin/sh`, `/bin/bash`, `/usr/bin/python3`, `/usr/bin/env`, `awk`, `find` або інші інтерпретатори чи утиліти з виконанням довільного коду.
- У `patterns` використовуйте **точні переліки** (`^(a|b|c)$`), уникайте `.*` та `.+`.
- Регулярно перевіряйте права файлу:
  ```bash
  ls -la /usr/local/libexec/selfservice-helper /etc/selfservice/allowlist.json /etc/polkit-1/rules.d/50-selfservice.rules
  ```
  Усі три файли повинні належати `root:root` і не мати прав запису для групи чи інших користувачів.

---

## 4. Використання `elevate: "polkit"` у SelfService

### У `dashboard.yaml`

```yaml
items:
  - id: "ufw"
    title: "Фаєрвол (UFW)"
    icon: "security-high-symbolic"
    elevate: "polkit"
    command: ["/usr/sbin/ufw", "status"]
    timeout_sec: 5
```

### У `action.yaml` (дія або окрема кнопка в `buttons`)

```yaml
title: "Перезапустити сервіс"
category: "system"
elevate: "polkit"
confirm: true
command: ["/usr/bin/systemctl", "restart", "{{ service }}"]
arguments:
  - name: "service"
    title: "Сервіс"
    type: "choice"
    choices: ["NetworkManager", "cups", "bluetooth", "ssh"]
```

> **Обмеження:** для `elevate: "polkit"` режим `shell: true` **заборонений**. Завжди передавайте команду списком аргументів (`command: ["/повний/шлях", "arg1", ...]`).

---

## 5. Перевірка та діагностика з термінала

```bash
# 1. Дозволена команда (має виконатися БЕЗ запиту пароля і повернути код 0):
pkexec /usr/local/libexec/selfservice-helper /usr/sbin/ufw status
echo "Exit code: $?"

# 2. Недозволена команда (має одразу повернути "Помилка" з кодом 126):
pkexec /usr/local/libexec/selfservice-helper /usr/bin/id
echo "Exit code: $?"

# 3. Перевірка прав на allowlist (не має бути запису для group/other):
stat -c "%U:%G %a %n" /usr/local/libexec/selfservice-helper /etc/selfservice/allowlist.json
```

Очікуваний результат для пункту 3:

```text
root:root 755 /usr/local/libexec/selfservice-helper
root:root 644 /etc/selfservice/allowlist.json
```

---

## 6. Розділ «Програми» (PackageKit)

Розділ встановлення, оновлення та видалення пакетів (`packages.yaml`) працює **напряму через `PackageKit` (`org.freedesktop.PackageKit`)**, без `selfservice-helper` і `allowlist.json`:

- `org.freedesktop.packagekit.package-install` — на Ubuntu зазвичай уже має `auth_admin_keep` (пароль запам'ятовується ~5 хв).
- `org.freedesktop.packagekit.system-sources-refresh` — має `yes` (оновлення кешу без пароля).
- `org.freedesktop.packagekit.package-remove` — за замовчуванням має `auth_admin` (питає пароль щоразу).

Щоб видалення та перевстановлення також запам'ятовували пароль (~5 хв), як у стандартному App Center, встановіть приклад правила [scripts/55-selfservice-packagekit.rules.example](../scripts/55-selfservice-packagekit.rules.example):

```bash
sudo install -o root -g root -m 0644 \
  scripts/55-selfservice-packagekit.rules.example \
  /etc/polkit-1/rules.d/55-selfservice-packagekit.rules
```

*(За потреби в правилі замініть `subject.isInGroup("sudo")` на `subject.user == "ваш_логін"` або на вашу окрему групу користувачів.)*

### Дозволені дії у правилі `55-selfservice-packagekit.rules`

- `org.freedesktop.packagekit.package-install`
- `org.freedesktop.packagekit.package-remove`
- `org.freedesktop.packagekit.package-reinstall`
- `org.freedesktop.packagekit.system-update`

> **Зверніть увагу:** обмеження **списку пакетів** (`packages.yaml`) виконується на рівні інтерфейсу SelfService. Для жорсткішого обмеження користувачів без прав `sudo` просто не надавайте їм `AUTH_ADMIN_KEEP` або керуйте списком `packages.yaml` у доступному лише для читання каталозі.
