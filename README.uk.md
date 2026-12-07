# darkmount-nowplaying

Показує трек, що зараз грає, — назву, виконавця, смугу прогресу й обкладинку — на екрані Media Dock
клавіатури **be quiet! Dark Mount** у **Linux**, а також (за бажанням) іконки стану на дисплейних
клавішах нампада: світло, погода, сервер, мікрофон.

Офіційний IO Center робить це тільки на Windows: вебверсія не бачить, що грає в системі. Ця невелика
служба стежить за будь-яким [MPRIS](https://specifications.freedesktop.org/mpris-spec/latest/)-плеєром
(Spotify, браузери, VLC, Rhythmbox тощо) і передає дані клавіатурі напряму через hidraw.

[English](README.md) · [Опис протоколу (англ.)](PROTOCOL.md)

> Неофіційний проєкт, не пов'язаний з be quiet!. Використовуєте на власний ризик.

## Можливості

- Назва (велика, прокручується), виконавець і смуга прогресу. Зміна треку, пауза й перемотування
  надсилаються одразу, позиція — раз на 10 с (клавіатура зберігає ці дані у flash-пам'яті).
- Обкладинка 70×70 над назвою; якщо обкладинки немає — нота.
- Вибирає плеєр, який грає; якщо все на паузі — останній активний.
- Кирилиця транслітерується латиницею, бо шрифт Dock підтримує тільки Windows-1252.
- Вмикає на Linux клавіші, яким в IO Center призначено **Media → MicMute**, і відкриває адреси з конфігу натисканням клавіші (див. нижче).
- Поступається IO Center Web: поки він підключений, служба на паузі, а після закриття надсилає все заново.

## Встановлення

```sh
sudo apt install python3-gi python3-pil pipx      # Debian/Ubuntu
git clone https://github.com/mesija/darkmount-nowplaying.git
cd darkmount-nowplaying

# 1. доступ до клавіатури без root (потім перепідключіть клавіатуру)
sudo cp contrib/70-darkmount.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger

# 2. встановити команду (system site packages потрібні для PyGObject)
pipx install --system-site-packages .

# 3. запуск зараз і після кожного входу в систему
mkdir -p ~/.config/systemd/user
cp contrib/darkmount-nowplaying.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now darkmount-nowplaying
```

У меню Dock відкрийте екран музики (Media). Журнал: `journalctl --user -u darkmount-nowplaying -f`.

## Дисплейні клавіші нампада (за бажанням)

```sh
mkdir -p ~/.config/darkmount-nowplaying
cp contrib/config.example.toml ~/.config/darkmount-nowplaying/config.toml
chmod 600 ~/.config/darkmount-nowplaying/config.toml
```

У `[keys]` для кожної клавіші (1–4 — верхній ряд, 5–8 — нижній) вибирається джерело:

| Джерело | Що показує | Як часто перемальовується |
|---|---|---|
| `power` | біла лампочка — світло є; червона клавіша з перекресленою чорною лампочкою — світла нема; внизу час наступної зміни за графіком | при зміні |
| `weather` | значок погоди й температура (Open-Meteo, `[weather] lat/lon`) | не частіше ніж раз на 30 хв |
| `server` | біла іконка — все гаразд; червона клавіша — проблема (сервіс, диск ≥ 90 %, CPU ≥ 85 °C) або нема зв'язку | не частіше ніж раз на 5 хв |
| `mic` | білий мікрофон — увімкнений; червона клавіша — вимкнений | при зміні |

`power` і `server` читають `/api/power` і `/api/server` з домашнього сервера (`[smart] url`).
Щоб клавіша мікрофона його перемикала, прив'яжіть її в IO Center до **Media → MicMute**.

Картинки клавіш зберігаються у flash-пам'яті, тому клавіша перемальовується лише при зміні стану,
не більше 30 разів на годину, а останній стан пам'ятається в `~/.cache/darkmount-nowplaying/keys.json`.

## Клавіші MicMute і відкриття адрес

Клавіша з дією **Media → MicMute** не надсилає комп'ютеру коду клавіші: клавіатура лише розсилає службове
повідомлення, а на Windows мікрофон вимикає сам IO Center. Служба слухає ці повідомлення (без відкриття сесії,
тож IO Center Web це не заважає) і перемикає мікрофон командою `pactl set-source-mute @DEFAULT_SOURCE@ toggle`.
Працює й без дисплейних клавіш; вимкнути — `--no-actions`.

Щоб клавіша відкривала адресу, призначте їй в IO Center **Media → Volume Mixer** (цю дію клавіатура лишає
програмі й лише повідомляє про натискання), а адресу впишіть у таблицю `[open]` у `config.toml` (номери 1–8,
як у `[keys]`; можна й шлях до файлу чи теки). Служба відкриває її через `xdg-open`. *Open Browser* для цього
не підходить: його клавіатура виконує сама, і служба про натискання не дізнається.

## Команди

```sh
darkmount-nowplaying run [--no-artwork] [--no-keys] [--no-actions] [--position-interval 10]   # служба (за замовчуванням)
darkmount-nowplaying keys                 # лише дисплейні клавіші
darkmount-nowplaying probe                # лише читання: що повідомляє Dock
darkmount-nowplaying show "Назва" "Виконавець" --position 30 --duration 60 --image cover.jpg
darkmount-nowplaying clear                # порожній трек, стан «зупинено»
```

## Ліцензія

MIT
