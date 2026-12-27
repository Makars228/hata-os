# Hata Bot + HataOS

[🇺🇦 Українська](README.md) · 🇬🇧 English

Run your home server from your phone and browser. A Telegram bot and the HataOS web panel show server status,
watch mains power and your inverter, manage torrents, and keep notes, reminders and expenses at hand.
("Hata" is Ukrainian for "home".)

> **Early version.** It runs daily on the author's server, but `install.sh` has not yet been fully tested
> on a clean system. If installation fails, please open an [issue](https://github.com/Makars228/hata-os/issues).
>
> **The bot and panel interface is in Ukrainian only for now.**

## Features

- **Server:** load, temperature, disk, terminal and files, with overheating and low disk space alerts.
- **Power and inverter:** tells you when mains power goes out or returns, and shows battery charge in % and estimated runtime.
- **qBittorrent:** send the bot a `.torrent`, pick a category, and the download starts.
- **Everyday life:** notes, reminders, expense journals, weather, file and video converter.
- **Car:** mileage, oil changes, refuelling.
- **Second user:** limited bot access for a family member.

## Screenshots

![HataOS dashboard](docs/screenshots/dashboard.png)

| Telegram bot | HataOS on a phone |
|:---:|:---:|
| <img src="docs/screenshots/bot.jpg" alt="Telegram bot" width="420"> | <img src="docs/screenshots/mobile.png" alt="HataOS on a phone" width="220"> |

| Inverter and batteries | Car |
|:---:|:---:|
| <img src="docs/screenshots/battery.png" alt="Inverter and batteries" width="400"> | <img src="docs/screenshots/car.png" alt="Car" width="420"> |

The data in the HataOS screenshots is made up.

## How it works

| Part | What it does |
|---|---|
| **Bot** (`main.py`) | Answers in Telegram, sends alerts and reminders |
| **HataOS** (`HataOS/`) | Web panel on your home network, port 8000 |
| **Inverter monitor** (`dess_hataos_telegram.py`) | Reads DESS Monitor every minute and calculates battery charge |

All three run on your server as systemd services and start with it. Settings and databases stay on the server in `data/`.
Outgoing requests go only to the services you use: Telegram, DESS Monitor, weather.

## Installation

You need Debian or Ubuntu with systemd and Python 3.10+.

```bash
sudo apt install -y git
git clone https://github.com/Makars228/hata-os.git
cd hata-os
sudo ./install.sh
```

The script installs packages and libraries, creates `.env`, enables autostart, and prints the panel address and password.

> The services run as root: the panel includes a terminal and access to all files on the server.
> Do not expose the HataOS port to the internet. For remote access use a VPN such as Tailscale.

## Setup

Everything is done in the browser: **HataOS → Налаштування (Settings) → Відкрити налаштування системи (Open system settings)**.

| Section | What to enter |
|---|---|
| Сервер (Server) | Nothing required, the hardware model is detected automatically |
| Telegram-бот (Telegram bot) | Token from [@BotFather](https://t.me/BotFather) and your ID from [@userinfobot](https://t.me/userinfobot) |
| qBittorrent | Address, login, password. There are auto-detect and connection test buttons |
| Інвертор (Inverter) | DESS Monitor login and password |
| Інвертор і батареї (Inverter and batteries) | Inverter power, system voltage, battery type and capacity |
| Хмара (Cloud) | Nextcloud folder, if you have one |

Then press **«Зберегти і перезапустити»** (Save and restart). Battery settings apply without a restart.
Leave sections you don't need empty.

### Supported inverters

Those that report to [DESS Monitor](https://www.dessmonitor.com/). Direct cable connection (RS232/USB/Modbus) is not supported.

Inverters often report LiFePO4 charge inaccurately, so the project calculates it from energy used and
charged relative to battery capacity, and refines itself after the first full charge. Voltage curves for lead-acid batteries
and 12/48 V systems are derived from typical values and have not been tested on real hardware.

### Good to know

- The time zone is fixed to Europe/Kyiv.
- Power outage detection assumes a 220–230 V grid.

## Data and backup

`.env` and `data/` hold your passwords, settings and databases. They are never committed to git. To back them up:

```bash
sudo tar czf ~/hata_private.tgz .env data HataOS/static/uploads
```

## Updating

```bash
cd hata-os
git pull
sudo ./install.sh
```

## Troubleshooting

```bash
systemctl status hata-bot hata-os dess-hataos-telegram
journalctl -u hata-bot -n 50 --no-pager
```

Forgot the panel password? It is in `.env` (`HATA_PASSWORD`), or in `data/settings.json` if you changed it in the panel.

For files over 20 MB, running in Docker and other details, see the [Ukrainian README](README.md#додатково).

## License

[MIT](LICENSE)
