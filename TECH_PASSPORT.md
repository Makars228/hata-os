# Hata Bot + HataOS — об’єднаний техпаспорт

**Актуалізовано:** 2026-05-12 · **Версія лінії:** 1.7.0-ops (Docker: `restart`, healthchecks, ротація логів; HataOS: `/health`, PTY cleanup, UI accent v1.7.0). Детальна таблиця портів/томів: [README.md](README.md#docker-compose-docker-composeyml).

Один файл замість розділених `TECH_PASSPORT.md`, `HataOS/TECH_PASSPORT.md`, `docs/TECHNICAL_PASSPORT.md` та короткого `docs/TEHNICAL_PASSPORT.txt`. Старі шляхи лишаються як посилання сюди.

---

## Зміст

- **[Частина A — Hata Server Bot](#частина-a-hata-server-bot--техпаспорт)** — бот, зв’язки, systemd
- **[Частина B — HataOS](#частина-b-hataos--техпаспорт)** — веб FastAPI, batch, Nextcloud
- **[Частина C — Технічний паспорт / ТЗ](#частина-c-технічний-паспорт--тз-hata-bot---hataos-web)** — архітектура коду, інтеграції, міграція в веб
- **[Додаток — швидкий індекс](#додаток-швидкий-текстовий-індекс)** — компактні нотатки API/UI

---

## Частина A. Hata Server Bot — техпаспорт

Репозиторій **`hata_bot`**: Telegram-бот (aiogram), фонові сервіси, інтеграція з **HataOS** та **DESS**. Опис лише **програмної** еволюції та зв’язків між компонентами, без опису «заліза». Веб-шар HataOS (batch API, Nextcloud scan) — у **[частині B](#частина-b-hataos--техпаспорт)**.

### Операційна платформа (актуальний контур)

- Базовий хост: домашній сервер на Linux із **systemd** та **Docker**; сервіси можуть працювати і в **CasaOS**.
- Центр зберігання медіа: **Nextcloud datadirectory** (`/DATA/AppData/big-bear-nextcloud/html/data/<user>/files`) з індексацією через `occ files:scan`.
- Основний канал ingest медіа: **Telegram-бот** (aiogram) + локальний Telegram Bot API (`TELEGRAM_LOCAL=1`), що дає фізичний доступ до файлів для подальшого копіювання в Nextcloud.

### Зв’язок проєктів (Project Linkage)

- **Бот** виступає точкою керування для адміністратора: увімкнення/вимкнення тунелю до HataOS, показ **локальної адреси** веб-панелі, кнопка **«Статус»** (`adm:status`) — зведення стану хоста через `send_system_status` у `bot_app/handlers_commands.py` (навантаження, ресурси, рядок живлення/мережі через `power_wifi_monitor`, перелік сервісів — за поточною логікою модуля).
- **HataOS** — окремий процес (`uvicorn HataOS.app:app`); бот не вбудовує FastAPI, а дає посилання та керує супутнім **systemd**-сервісом тунелю де потрібно.
- **DESS / енергія:** `dess_hataos_telegram.py` оновлює JSON для HataOS; сповіщення в журнал подій — через `storage/notifications.py`.

### Admin UI Recovery

- У **адмін-меню** знову доступна кнопка **«Локальна адреса»** (`\U0001f3e0 Локальна адреса`, callback `adm:localip`): швидке повідомлення з URL виду `http://<LAN-IPv4>:<HATAOS_PORT>` для доступу до HataOS у локальній мережі.
- Реалізація: `bot_app/keyboards.py` + обробник `adm_local_hataos_url` у `bot_app/callbacks.py` (визначення IPv4, порт з `HATAOS_PORT` / `8000`).

### Infrastructure as Code (systemd)

- Основні юніти в репозиторії з **`Restart=always`** (автоперезапуск після падіння):
  - `hata-bot.service` — `main.py`, `PYTHONUNBUFFERED=1`
  - `hata-os.service` — HataOS uvicorn; додано **`ExecStartPre`** з `fuser -k 8000/tcp` перед стартом (зменшення **Errno 98**)
  - `dess-hataos-telegram.service`, `hata-tunnel.service` — за потреби в одному стеку з ботом і вебом
- Встановлення: `install.sh` (копіювання в `/etc/systemd/system`, `enable`).

### Log of changes (узгоджено з HataOS v1.4.0)

| Тема | Зміна |
|------|--------|
| Локальний доступ | Кнопка «Локальна адреса» для HataOS у адмін-панелі бота. |
| Стабільність порту 8000 | У `hata-os.service` і `start_hataos.sh` — очищення порту перед запуском uvicorn (див. [частину B](#частина-b-hataos--техпаспорт)). |
| Діагностика | `PYTHONUNBUFFERED=1` у сервісі HataOS; у вебі — middleware `INCOMING` для перевірки шляху запиту через тунелі. |
| Batch / Nextcloud | Реалізовано на боці **HataOS**; бот лише споживає загальну інфраструктуру та посилання. |

### Де дивитися код (бот)

| Функція | Файл(и) |
|---------|---------|
| Адмін HataOS / тунель / локальна IP | `bot_app/callbacks.py`, `system/hataos_site_control.py` |
| Клавіатури адміна | `bot_app/keyboards.py` |
| Статус системи | `bot_app/callbacks.py` (`adm:status`), пов’язані модулі `system/*` |
| Автозапуск | `*.service`, `install.sh` |

---

## Частина B. HataOS — техпаспорт

Версія документа: **1.4.0** · орієнтир: веб-шар FastAPI + статика, інтеграція з локальним Nextcloud.

Цей розділ описує **архітектуру та еволюцію коду** HataOS, без опису «заліза».

### Поточна архітектура (коротко)

- **Бекенд:** `app.py` — FastAPI, маршрути `/api/v1/*`, middleware авторизації (Bearer), CORS, логування доступу.
- **Фронтенд:** `static/index.html` — SPA-віджети, провідник Nextcloud і локальної ФС.
- **Nextcloud (локально):** модуль `storage/nextcloud.py` (`nc_storage`) працює з файлами **на диску** у datadirectory, не через офіційне HTTP API; узгодження з UI Nextcloud — через **`occ files:scan`** у контейнері.

### v1.4.0 — Batch Operations Engine

- Додано **масові операції** копіювання, перенесення та видалення через HTTP API:
  - `POST /api/v1/nextcloud/batch` (і варіант з завершальним `/`)
  - `POST /api/v1/files/system/batch` — аналог для системного провідника (корінь оглядача — локальна ФС).
- Тіло запиту: JSON з полями `action` (`copy` | `move` | `delete`), `paths`, для Nextcloud — `dest_dir`, для system — `dest` (крім `delete`).
- Маршрути зареєстровані **рано** в життєвому циклі додатку (усі залежності — звичайні Python-функції; catch-all маршрути у проєкті відсутні).

### v1.4.0 — Nextcloud Deep Integration (після batch)

- Після **успішного** завершення масової операції в Nextcloud-бачі викликається **`nc_occ_scan(nc_root())`**: підсумковий **`files:scan`** для дерева користувача в БД Nextcloud (`--path="/<user>/files"` при скануванні кореня datadirectory).
- У `nc_occ_scan` уточнено обробку **кореня datadirectory** (відносний шлях `.` / порожній → єдиний коректний `--path=/<user>/files`), щоб уникнути некоректних шляхів при скануванні.
- Окремі операції `nc_copy_rel` / `nc_move_rel` / `nc_delete_rel` як і раніше виконують точкові scan під час кожної операції; фінальний scan після batch додатково узгоджує все дерево після масових змін.

### v1.4.0 — Network & Stability

- У юніті **`hata-os.service`** задано **`Environment=PYTHONUNBUFFERED=1`** для передбачуваного логування в journalctl / консолі (зокрема діагностика через тунелі).
- Додано **примусове звільнення порту 8000** перед стартом:
  - `ExecStartPre` у `hata-os.service` (`fuser -k 8000/tcp`);
  - у **`start_hataos.sh`** — `fuser -k` для обраного `PORT` перед запуском uvicorn.
- Middleware **`log_incoming_url`** друкує `INCOMING: <METHOD> <path>` з **`flush=True`**, щоб рядки з’являлися одразу при перенаправленні stdout.
- Розширено CORS regex для типових тунельних хостів; зайві поля в Pydantic-моделях batch ігноруються (`extra="ignore"`); додано логування **422** валідації окремо від **404** маршруту.

### Log of changes (v1.4.0)

| Тема | Зміна |
|------|--------|
| 404 на `/batch` | Уточнено реєстрацію маршрутів FastAPI, дубль шляхів з/без trailing slash, ранній порядок оголошень; причина 404 часто була в **застарілому процесі** або **зайнятому порту**, а не у відсутності коду. |
| Errno 98 | Примусове `fuser -k` перед стартом у systemd і в `start_hataos.sh`; уникати одночасного запуску кількох uvicorn на один порт. |
| `nc_occ_scan` | Нормалізація шляху для кореня datadirectory → `/<user>/files`; підсумковий scan після Nextcloud batch. |

### Де дивитися код (HataOS)

| Компонент | Файл(и) |
|-----------|---------|
| Batch API Nextcloud / system | `HataOS/app.py` |
| Локальний Nextcloud + occ scan | `storage/nextcloud.py` |
| UI «Вставити» / batch | `HataOS/static/index.html` |
| Systemd | `hata-os.service`, `../start_hataos.sh` |

---

## Частина C. Технічний паспорт / ТЗ: Hata Bot → HataOS Web

Документ актуалізований за фактичним кодом у репозиторії станом на **2026-05-07** (**HataOS / техпаспорт версії 1.5.0-platform-update**).  
Призначення: бути базовим ТЗ для перенесення поточного Telegram-функціоналу у веб-інтерфейс HataOS без втрати бізнес-логіки.

### 1. Executive summary

- Поточна система — це монолітний `aiogram`-бот із модульною структурою: `bot_app` (UI/FSM), `system` (фон/планувальники), `storage` (персистентність), `integrations` (qB/Xbox/Nextcloud pipeline).
- Критичні інтеграції, які вже працюють у прод-сценарії: `qBittorrent`, `Nextcloud`, `моніторинг 220V+Internet`, `Open-Meteo`, `systemd/docker restart`.
- Фактичний runtime зараз створює `Bot(token=TOKEN)` без кастомного `TelegramAPIServer` у `main.py`; при цьому локальний Telegram Bot API інфраструктурно присутній (`run_server.sh`, `telegram-api.env`, `telegram_api/*`).
- AI/RAG модулі існують у коді, але інтерактивний AI-чат у головному циклі не активований.
- Секрети зберігаються лише локально: у `.env` та `data/settings.json`, які не потрапляють у git.

### 2. Порівняння "документ vs реальний код" (основні корекції)

1. **Telegram API канал**
   - Було задокументовано як постійно локальний API `127.0.0.1:8081`.
   - Факт: у `main.py` зараз `Bot(token=TOKEN)` (прямий стандартний клієнт), а локальний API використовується у helper-потоці отримання файлів і окремому docker-сервісі.

2. **`bot.py`**
   - Було описано як thin-wrapper.
   - Факт: `bot.py` дублює логіку запуску `main.py` (майже повний дубль), що створює ризик розсинхрону.

3. **Опис модулів**
   - Попередній документ покривав не всі модулі рівномірно.
   - Поточна версія додає повну карту пакетів, entrypoints, фонів, сховищ, callback-протоколів і інтеграцій.

4. **Поточні налаштування**
   - Додано окремий інвентар активних значень/файлів стану (`weather_notify.json`, `weather_settings.json`, `power_wifi_state.json`, `hata-bot.service`, `telegram-api.env`).

### 3. Архітектура і модулі

#### 3.1 Точки входу та запуск

- `main.py`:
  - реєструє всі хендлери;
  - гарантує директорії даних;
  - ініціалізує journals DB;
  - завантажує/нормалізує `alarm_chat_id`;
  - підіймає фонові цикли (`temperature`, `power_wifi`, `qB finished`);
  - запускає планувальники (`reminders`, `weather`);
  - стартує `dp.start_polling`.
- `bot.py`: дублює `main.py` і також є runnable entrypoint (для історичної сумісності; **production unit очікує `main.py`**).
- `hata-bot.service`: systemd unit, виконує `venv/bin/python <тека проєкту>/main.py`, `Restart=always`.

#### 3.2 `bot_app` (інтерфейс, сценарії, ACL)

- `dispatcher.py`: singleton `Dispatcher`.
- `auth.py`: whitelist доступу (`ADMIN_ID`, `USER2_ID`), role checks для callback/команд.
- `middleware.py`:
  - early-block unauthorized;
  - `ensure_user_dirs`;
  - очищення FSM на root-кнопках;
  - debug logging апдейтів/callback blocking.
- `keyboards.py`: reply/inline клавіатури (головне меню, адмінка, torrents).
- `callbacks.py`:
  - `adm:*` (адмін);
  - `tr:*` (торрентне меню);
  - `qm:*` (pause/start/delete torrent);
  - `qb:*` (додавання `.torrent` у категорію/шлях).
- Хендлери:
  - `handlers_commands.py`: `/start`, `/status`, `/downloads`, `/torrents`, адмін-панель;
  - `handlers_media.py`: media ingest, save pipeline, torrent ingest;
  - `handlers_convert.py`: URL/file converter FSM;
  - `handlers_notes.py`: notes CRUD/search/backup;
  - `handlers_reminders.py`: reminders FSM (daily/once/monthly/weekly + alarm);
  - `handlers_journals.py`: журнали/фінанси;
  - `handlers_weather.py`: погода + geocoding + GPS;
  - `handlers_cleaning.py`: cleaning сценарій;
  - `handlers_other.py`: `/cmd`, debug функції, Xbox URL pipeline.

#### 3.3 `system` (core-сервіси)

- `background.py`: температура CPU + вільне місце на диску з push-алертами.
- `power_wifi_monitor.py`: dual-monitor (220V через SSID + internet ping), антифлапінг, persistence, recovery alerts.
- `reminders_core.py`: APScheduler для нагадувань і режиму alarm repeat.
- `weather_core.py`: Open-Meteo fetch + daily scheduler.
- `service_restart.py`: детекція і restart Docker/systemd сервісів.
- `metrics.py`: рядок системного статусу для адмін-перегляду.
- `alarm_state.py`: спільний `alarm_chat_id` + lock/load/save.
- `ai_rag.py`, `gemini_valera.py`: наявні, але не інтегровані у runtime чат-флоу.

#### 3.4 `storage` (дані і файлові операції)

- `journals.py`: SQLite (`data/journals/journals.db`), схеми/міграції/CRUD.
- `notes_fs.py`: файлові нотатки.
- `reminders_store.py`: JSON-сховище нагадувань per user.
- `user_paths.py`: маршрути user-specific папок.
- `nextcloud.py`: copy/chown/scan інтеграційний шар.
- `files.py`: helper для `sudo cp`.
- `notifications.py`: спільний журнал подій HataOS (`add_notification`, `list_notifications` → `data/notifications.json`).

#### 3.5 `integrations` і `telegram_api`

- `integrations/qbittorrent.py`: qB API client + finished monitor loop.
- `integrations/xbox.py`: діставання media URL, download, save/scan.
- `telegram_api/get_file.py`: raw `getFile` fallback до локального Bot API.
- `telegram_api/local_files.py`: пошук фізичного файлу у локальному telegram-data.

---

### 4. Інтеграції (детально)

#### 4.1 Торренти / qBittorrent

**Реалізація**
- Модулі: `integrations/qbittorrent.py`, `bot_app/callbacks.py`, `bot_app/handlers_media.py`, `bot_app/handlers_commands.py`.
- Клієнт: `qbittorrentapi.Client(host=QB_HOST, username=QB_USER, password=QB_PASSWORD)`.

**Сценарій додавання `.torrent`**
1. Користувач надсилає `.torrent`.
2. Файл знаходиться через local Telegram file-resolve.
3. Створюється pending job.
4. Користувач обирає категорію (`qb:movies|shows|trash|apps`).
5. Бот викликає `torrents_add(..., use_auto_tmm=False, save_path=<destination>)`.
6. Нові hash примусово `resume`.

**Операції керування**
- `qm:p:*` pause, `qm:s:*` start/resume, `qm:d:*` delete.
- Список/статус — через `torrents_info`.

**Background**
- `check_finished_torrents(bot)` раз на ~30с:
  - шукає completed;
  - дедуплікує через `qb_notified_hashes.json`;
  - записує подію в `data/notifications.json` (`add_notification("torrent", …)`);
  - шле повідомлення в `alarm_chat_id` або `QB_NOTIFY_CHAT_FALLBACK`.

**Поточні обмеження для веб-міграції**
- callback token-based UX треба замінити на idempotent REST/WebSocket actions;
- зберегти логіку category->save_path і дедуплікацію completed alerts.

#### 4.2 Енергосистема (220V + Internet)

**Реалізація**
- Модуль: `system/power_wifi_monitor.py`.
- 220V: наявність заданого SSID через `nmcli`.
- Internet: `ping -c 1 -W 1 8.8.8.8` (через `POWER_INTERNET_PING_HOST`).

**Надійність**
- anti-flap:
  - SSID confirm retries;
  - miss-threshold для power/internet (`POWER_PING_MISS_THRESHOLD`).
- persistence:
  - `data/power_wifi_state.json` (`power_lost_at`, `internet_lost_at`);
  - self-heal для битого/порожнього JSON.

**Події**
- startup message;
- offline alerts;
- restored alerts з тривалістю простою.

**Веб-вимоги**
- зберегти state machine переходів;
- додати історію подій у БД;
- окремий live endpoint + historical dashboard.

#### 4.3 Nextcloud

**Реалізація**
- Основний шар: `storage/nextcloud.py`.
- Використовується з media/converter/xbox pipeline.

**HataOS Web (фактичний стан)**
- У `HataOS/app.py`: REST для провідника (`/api/v1/nextcloud/*`), читання файлів з datadir (`NEXTCLOUD_USER_FILES_ROOT`).
- **Масові операції (локальний datadir, аналог COPY/MOVE/DELETE WebDAV):**
  - **`POST /api/v1/nextcloud/batch`** — тіло JSON: `action`: `copy` | `move` | `delete`; `paths`: масив відносних шляхів; для `copy`/`move` також **`dest_dir`** — відносний шлях існуючої теки призначення (файли зʼявляються під своїми іменами).
  - **`POST /api/v1/nextcloud/copy`** — одиничне копіювання (`source`, `destination` — повні відносні шляхи).
- **Перейменування** (та сама тека, нова назва) лишається **`POST /api/v1/nextcloud/move`** з полями `source` / `destination` — **не** замінюється batch (інша семантика шляху).
- **`storage/nextcloud.py`**: `nc_copy_rel`, `_nc_dest_inside_src` — заборона копіювати теку «всередину себе» (контроль через `Path.resolve()` / `relative_to`).
- Завантаження/перегляд великих відео: **`GET /api/v1/nextcloud/get-link`** видає URL на **`/api/v1/nextcloud/file?token=...`** (тимчасовий токен без Bearer); браузер відкриває `<video src="…">` з **HTTP Range** — не використовувати `fetch().blob()` для відео (таймаути / RAM / Cloudflare quick tunnel).
- Віддача: **`FileResponse`** з **`Accept-Ranges: bytes`**, **`Cache-Control: private, no-store`**.
- У додатку увімкнено **CORS middleware** (`expose_headers`: `Content-Range`, `Accept-Ranges`, тощо).

**Провідник «Сервер» (локальна ФС, корінь оглядача `/`):**
- **`POST /api/v1/files/system/batch`** — `action`: `copy` | `move` | `delete`; `paths`: масив відносних шляхів; для `copy`/`move` поле **`dest`** — відносний шлях **існуючої** теки призначення.
- Одиничне копіювання/переміщення (`POST /api/v1/files/system/action`) залишається для сумісності; UI paste використовує batch.

**Буфер обміну у веб-UI (`HataOS/static/index.html`):**
- **`sysClip`** / **`ncClip`** — обʼєкти з **`paths: string[]`** (не один файл) та **`mode`**: `'copy'` | `'move'`; кнопка «Вставити» викликає відповідний batch-ендпоінт у поточну теку.

**Операції (shell pipeline)**
1. `mkdir -p` цільової папки.
2. `cp` файлу.
3. `chown` файлу/папки.
4. `docker exec ... php occ files:scan --path=...`.

**User-aware routing**
- Адмін і другий користувач мають різні save-dir і scan-path.
- Налаштування через `config.py` (`NEXTCLOUD_TG_SAVE_DIR_*`, `NEXTCLOUD_TG_SCAN_PATH_*`).

**Обробка помилок**
- Команди обгорнуті; повертаються `False`/error-контекст.
- Є окрема діагностика scan 401/403.

**Веб-вимоги (подальший розвиток)**
- відв'язати shell-команди від UI;
- винести в окремий backend service (job queue + retry + audit trail).

---

### 5. Поточні налаштування (фактичний стан)

#### 5.1 Ключові runtime-константи (`config.py`)

- `QB_HOST`: `http://127.0.0.1:8181`
- `TORRENT_DESTINATIONS`:
  - movies -> `/DATA/Torrents/Movies`
  - shows -> `/DATA/Torrents/Shows`
  - trash -> `/DATA/Torrents/Trash`
  - apps -> `/DATA/Torrents/Apps`
- `LOCAL_API_FILES_DIR`: `/var/lib/telegram-bot-api`
- `DISK_CHECK_PATH`: `/DATA`
- `NOTES_ROOT_DIR`: `/DATA/notes`
- `REMINDERS_ROOT_DIR`: `/DATA/reminders`
- `POWER_WIFI_MONITOR_ENABLED`: `True`
- `POWER_WIFI_CHECK_INTERVAL_SEC`: `30`
- `POWER_PING_MISS_THRESHOLD`: `3`
- `POWER_WIFI_STATE_FILE`: `<тека проєкту>/data/power_wifi_state.json`
- `WEATHER_CITY_LABEL` fallback: `Київ`
- `WEATHER_LAT/LON` fallback: `50.4501 / 30.5234`

#### 5.2 JSON/стан-файли

- `weather_notify.json`:
  - `enabled: true`
  - `hour: 8`
  - `minute: 30`
- `data/weather_settings.json`:
  - `name`, `latitude`, `longitude` — місце, вибране користувачем
- `data/power_wifi_state.json`:
  - `power_lost_at: null`
  - `internet_lost_at: null`
- `data/notifications.json` — журнал подій для віджета HataOS (append через `storage.notifications`).
- `data/notification_watch_state.json` — прапорці спостережень CPU/диску для антиспаму в журналі.

#### 5.3 Сервіси/infra

- `hata-bot.service`:
  - `WorkingDirectory=<тека проєкту>`
  - `ExecStart=<тека проєкту>/venv/bin/python <тека проєкту>/main.py`
  - `Restart=always`
- `dess-hataos-telegram.service`:
  - `ExecStart=<тека проєкту>/venv/bin/python <тека проєкту>/dess_hataos_telegram.py`
- `hata-os.service`:
  - `ExecStart=<тека проєкту>/venv/bin/python -m uvicorn HataOS.app:app --host 0.0.0.0 --port 8000`
- `hata-tunnel.service`:
  - `ExecStart=cloudflared tunnel --url http://127.0.0.1:8000` (або локальний binary fallback)
- Автозапуск реалізовано через `systemd` (замість ручних `nohup`-сценаріїв).
- Локальний Telegram API (docker helper):
  - `run_server.sh` запускає `aiogram/telegram-bot-api` на `8081`;
  - data-dir: `/var/lib/telegram-bot-api`;
  - env-файл: `telegram-api.env`.

---

### 6. Дані та сховища

Центральний каталог синхронізації стану між ботом і HataOS: `<тека проєкту>/data/`.

- `data/journals/journals.db` — транзакційні журнали (SQLite).
- `data/dess_energy.json` — актуальні дані DESS для віджета HataOS.
- `data/dess_alert_state.json` — anti-spam стан DESS-алертів.
- `data/power_wifi_state.json` — аварійний стан power/internet.
- `data/weather_settings.json` — обране місто/координати.
- `weather_notify.json` — scheduler-конфіг daily weather.
- `qb_notified_hashes.json` — історія нотифікацій завершених торрентів.
- `notifications.json` — уніфікований журнал (система / енергія / торренти / UI); API `GET /api/v1/notifications`, alias `GET /api/notifications`.
- `notification_watch_state.json` — стан порогів «перегрів CPU / мало місця на /» для записів типу `system`.
- `alarm_chat_id.txt` — чат для системних push.
- `/DATA/notes` — notes FS.
- `/DATA/reminders` — reminders JSON.
- Nextcloud datadir (`.../data/<user>/files/...`) — цільове сховище медіа.

---

### 7. Поведінка функцій (для переносу 1:1)

#### 7.0 DESS "тихий режим" (актуальний стан)

- `dess_hataos_telegram.py` більше не відправляє регулярні JSON-звіти.
- Telegram-повідомлення надсилаються лише з `process_dess_alerts`:
  - Grid down: `< 50V`.
  - Grid restore: `> 180V`.
  - АКБ-пороги (напруга, антиспам по кожному порогу окремо):
    - `< 25.5V` -> ~50%
    - `< 25.0V` -> ~25%
    - `< 24.5V` -> ~10% (критичне сповіщення; **авто-shutdown ноутбука не виконується**).
- Паралельно ті самі тексти (та події мережі) дублюються в **`data/notifications.json`** (`type: energy`) для веб-журналу.
- Стан антиспаму порогів/подій зберігається в `data/dess_alert_state.json`.
- Режим `--once` оновлює тільки `data/dess_energy.json` без Telegram-відправок.

#### 7.0.1 HataOS Web: журнал, годинник, адмін

- Віджет **«Журнал подій»** на дашборді: polling `GET /api/v1/notifications`, опційно **Notification API** браузера для нових подій.
- Моніторинг з **`/api/v1/status`**: при CPU **> 80°C** і вільному місці на **`/` < 10 ГБ** — записи `system` у журнал (стан у `notification_watch_state.json`).
- Вкладка **«ГОДИННИК»**: час **Europe/Kyiv**, оновлення раз на секунду.
- У Telegram **Адмін**: кнопка **«Статус інвертора»** → `dess_hataos_telegram.fetch_inverter_status_for_admin`.

#### 7.1 Нагадування

- Типи: `once`, `daily`, `monthly`, `weekly`.
- `weekly`:
  - вибір дня тижня кнопками `Пн..Нд`;
  - мапування в `CronTrigger(day_of_week=mon..sun)`;
  - не auto-delete після fire (циклічний режим).
- Підтримується alarm-режим з повтором і inline `Виконано`.

#### 7.2 Погода

- Режими: зараз/сьогодні/завтра.
- Геокодування міста + вибір зі списку.
- GPS локація + reverse geocoding.
- Daily push у заданий час із `weather_notify.json`.

#### 7.3 Медіа/конвертер

- Вхід: document/photo/video/audio/voice/url.
- Операції: `yt-dlp`, `ffmpeg`, `Pillow`, `LibreOffice`.
- **HataOS `POST /api/v1/convert/url` / `system.convert_ops.yt_dlp_download`:**
  - під час завантаження моніториться «прогрес» теки сесії (сума розмірів файлів + час зміни); якщо **30 секунд** немає жодної зміни — процес зупиняється з **`RuntimeError("TikTok Timeout")`** (HTTP **504**, текст помилки для клієнта);
  - загальний ліміт очікування процесу залишається **1800 с**;
  - після старту FastAPI у фоні виконується **`pip install -U yt-dlp`** (до **600 с**); у логах `hataos`: рядок про успіх pip та окремий фінальний рядок **«HataOS startup: фонове оновлення yt-dlp завершено успішно …»** при успішному оновленні.
- Результат:
  - повернення в Telegram;
  - best-effort збереження в Nextcloud.

#### 7.3.1 Логіка Telegram-бота для фото та альбомів (MediaGroup)

- Джерело файлів: `bot_app/handlers_media.py` + `telegram_api/local_files.py` + `telegram_api/get_file.py`.
- Для `photo` бот бере найбільшу доступну версію (`message.photo[-1].file_id`), для інших типів — відповідний `file_id` з повідомлення.
- Отримання фізичного шляху відбувається через локальний Bot API (`getFile`) з каскадом fallback:
  1) прямий `file_path` від API;  
  2) трансляція у `LOCAL_API_FILES_DIR`;  
  3) пошук кандидата в token-піддереві.
- Після знаходження джерела бот робить тимчасову копію (`temp/tg_nc_*`), передає її в `save_media_to_nextcloud`, далі виконується `mkdir -> copy -> chown -> occ files:scan`.
- Поточна семантика `MediaGroup`: у коді **немає окремого агрегатора за `media_group_id`**; елементи альбому обробляються як послідовність незалежних повідомлень у спільному ingest-пайплайні. Це виключає втрату окремих файлів, але не дає транзакційної "пакетної" обробки одного альбому.

#### 7.3.2 Автоматизація Xbox Media (OneDrive -> Nextcloud)

- Реалізована частина в репозиторії: `integrations/xbox.py` + тригер у `bot_app/handlers_other.py` приймають Xbox URL, знаходять пряме медіа-посилання, завантажують файл і запускають `occ files:scan`.
- Цільова схема експлуатації: Xbox captures синхронізуються в **OneDrive**, після чого проходять у каталог Nextcloud як єдине медіа-сховище.
- Причинно-наслідковий ефект: OneDrive виступає upstream-джерелом кліпів/скріншотів, Nextcloud — downstream-репозиторієм для уніфікованого доступу з HataOS та Telegram.
- Статус: кодова база вже містить ingest/scan-пайплайн Xbox->Nextcloud; синхронізація OneDrive->Nextcloud фіксується як операційний інтеграційний контур платформи.

#### 7.4 Адмін/сервіси

- Статус системи (CPU/RAM/Temp/Disk + power line).
- Динамічне меню сервісів.
- Restart Docker/systemd із перевіркою результату.

---

### 8. Інтеграційна матриця (для веб-архітектури)

| Інтеграція | Поточний механізм | Обов'язково перенести у веб |
|---|---|---|
| qBittorrent | `qbittorrentapi`, callback-команди, finished monitor | add/list/pause/resume/delete + completion alerts + category routing |
| 220V/Internet | `nmcli` + `ping`, anti-flap, state persistence | event state machine, alerts, persistence, live status UI |
| Nextcloud | shell copy/chown/occ scan | upload pipeline, права/власник, scan/reindex, помилки й retry |
| Weather | Open-Meteo + scheduler | city/GPS settings, daily schedule, notify routing |
| Reminders | APScheduler + JSON store | CRUD + scheduler + weekly + alarm repeat |
| Service restart | `systemctl` / `docker` через sudo | безпечні рестарти з ACL/audit |
| Xbox media | HTML parse + direct download + Nextcloud save | URL ingestion + media extraction + upload pipeline |

---

### 9. ТЗ для міграції в HataOS Web (функціональні вимоги)

1. **Розділ "Система"**
   - live статус CPU/RAM/Temp/Disk;
   - live статус 220V/Internet;
   - журнал подій: частково реалізовано через `data/notifications.json` + віджет на дашборді (події CPU/диск, DESS, торренти, UI); історія 220V/Internet у повному обсязі — окремий крок.

2. **Розділ "Торренти"**
   - список активних/завершених;
   - додавання `.torrent` у категорію;
   - pause/resume/delete;
   - нотифікації завершення.

3. **Розділ "Файли / Nextcloud"**
   - у вебі: провідник, upload, прев’ю, відео через get-link + Range;
   - pipeline з Telegram: завантаження медіа, copy/chown/scan;
   - історія операцій і помилок — розширити audit (зараз частково через журнал подій).

4. **Розділ "Нагадування"**
   - full CRUD;
   - once/daily/monthly/weekly;
   - alarm mode з підтвердженням виконання.

5. **Розділ "Погода"**
   - пошук міста + GPS;
   - конфіг daily push;
   - вивід поточної/добової погоди.

6. **Розділ "Адмін"**
   - управління сервісами;
   - ACL ролі (Admin, restricted);
   - audit log адмін-дій.

---

### 10. Нефункціональні вимоги для веб-версії

- Уніфікація entrypoint: залишити один стартовий модуль (без дубля `main.py`/`bot.py`).
- Черги/воркери: зовнішні інтеграції (Nextcloud scan, media convert, Xbox fetch) виконувати асинхронно через job queue.
- Спостережуваність: структуровані логи, healthchecks, метрики, алерти.
- Ідемпотентність: всі дії API мають бути безпечні до повтору (особливо торренти/рестарти/аплоади).
- RBAC: формалізувати права окремо від Telegram user-id.

---

### 11. Ризики та технічний борг (поточний стан)

- Дублювання bootstrap логіки в `main.py` і `bot.py`.
- Shell-heavy інтеграції (copy/chown/occ/systemctl/docker) без єдиного централізованого оркестратора задач.
- Частина модулів AI/RAG не використовується у production flow, але ускладнює контур підтримки.

---

### 12. Швидка операційна перевірка

1. `systemctl is-active hata-bot.service`
2. `journalctl -u hata-bot.service -n 100 --no-pager`
3. `ss -ltnp | sed -n '/:8081 /p;/:8181 /p'`
4. `docker ps --format '{{.Names}}' | sed -n '/qbittorrent/p;/nextcloud/p;/telegram-bot-api/p'`

---

*Останнє оновлення частини C: 2026-05-07 (1.5.0-platform-update).*

---

## Додаток. Швидкий текстовий індекс

Скорочений операційний довідник (колишній `docs/TEHNICAL_PASSPORT.txt`). Повний контекст — у [частині C](#частина-c-технічний-паспорт--тз-hata-bot---hataos-web).

```
HataOS / Hata Bot — технічний паспорт (скорочений індекс)
Версія документації: 1.5.0-platform-update
Дата: 2026-05-07

--------------------------------------------------------------------
Нові та ключові HTTP API (HataOS app.py)
--------------------------------------------------------------------
POST /api/v1/nextcloud/batch
  JSON: action = copy | move | delete
        paths = [ відносні шляхи до файлів/тек у datadir Nextcloud ]
        Для copy/move: dest_dir = відносний шлях існуючої теки призначення.

POST /api/v1/files/system/batch
  JSON: action = copy | move | delete
        paths = [ відносні шляхи від кореня оглядача ФС ]
        Для copy/move: dest = відносний шлях існуючої теки призначення.

POST /api/v1/nextcloud/move  — збережено для перейменування (source/destination у тій самій гілці).

--------------------------------------------------------------------
Веб-UI: буфер провідника (HataOS/static/index.html)
--------------------------------------------------------------------
sysClip та ncClip: { paths: string[], mode: 'copy' | 'move' } — не один шлях.
Виклики «Вставити» використовують batch-ендпоінти.

Усі запити до /api/v1/nextcloud/* у вкладці Хмара йдуть через apiPath() (Bearer).

--------------------------------------------------------------------
Конвертер (system/convert_ops.py + app.py)
--------------------------------------------------------------------
Якщо під час yt-dlp немає змін у теці завантаження протягом 30 с — зупинка з помилкою «TikTok Timeout» (HTTP 504).
Після старту сервера у фоні: pip install -U yt-dlp; у логах ok — фінальний рядок про успішне фонове оновлення yt-dlp.

--------------------------------------------------------------------
Інтерфейс (ChromeOS / mobile)
--------------------------------------------------------------------
У підключеному CSS сторінки HataOS: .nc-list-body з overflow-x: auto;
сітка рядка провідника: auto minmax(0,1fr) auto;
#cloudBatchBar: z-index 61; модальні вікна підняті вище (z-index 80+), щоб перекривали панель за потреби.

--------------------------------------------------------------------
Платформні зміни (операційний контур)
--------------------------------------------------------------------
Базова експлуатація: Linux + Docker (можна CasaOS), Nextcloud як єдине медіа-сховище.
```
