# harbor

The LodgeNet GameCube menu on two TVs, from one PC or Raspberry Pi. Each TV is controlled on its own by the key server. When
a guest starts a game, harbor launches it on the GameCube unit (MSA-500), sends the guest's controller to that GameCube and
changes the TV to the GameCube's channel. MENU brings the menu back.

    pip install -r requirements.txt
    python run.py

Needs Python 3.11 or newer and Chromium, Chrome or Edge. The control page is at <http://127.0.0.1:8080/>: both screens, a
controller for each, and the log.

| Option | |
| --- | --- |
| `--demo` | Only log the commands. Works without any hardware |
| `--no-kiosk` | Don't open the menus on the monitors. They are at `/1` and `/2` |

## State of things
| Part | |
| --- | --- |
| Menu, two independent screens | Works, tested on a simulated two-monitor desktop |
| GameCube unit over USB | Written, tested against a simulated unit only |
| **Key server** | **Not written yet.** harbor logs what it would send, and takes keys over HTTP instead (below) |
| Channels | 0 = not set. Fill them in in `harbor.toml` |

## Settings
The first start copies `harbor.example.toml` to `harbor.toml`. Change that one: which terminal, GameCube, channels and monitor
belong to each screen, the price line, and `stretch` for 4:3 TVs. Restart harbor afterwards.

- **Games:** `games.json`. `bank` is the bank number on the unit. The descriptions were written for harbor, and the ratings are
  from memory: check them before guests see them.
- **Box art:** put pictures in `covers/`, named after the bank: `12.jpg`.
- **USB on Linux:** `sudo cp 99-harbor.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger`, then
  replug the unit. On Windows, give the device (1398:0001) the WinUSB driver with Zadig.
- **Start with the desktop on a Pi:** make `~/.config/autostart/harbor.desktop` with

      [Desktop Entry]
      Type=Application
      Name=harbor
      Exec=python3 /home/pi/harbor/run.py

## Keys over the network
Until the key server driver exists, any program can press keys:

    curl -H "Content-Type: application/json" -d '{"terminal": 1, "key": "down"}' http://127.0.0.1:8080/api/key

Keys: `up down left right a b menu`. `"screen": 1` works instead of `"terminal"`. To allow it from other computers, set
`listen = "0.0.0.0"`; there is no password, so only do that on a closed network.

## What happens when
| Moment | GameCube unit | Key server |
| --- | --- | --- |
| harbor starts | stop the slot | clear the route, tune to the menu |
| Order | launch the bank on the slot | route the keys to the GameCube |
| Countdown ends | | tune to the GameCube |
| MENU while playing | | clear the route, tune to the menu, which asks "Quit?" |
| Keep playing | | route the keys, tune to the GameCube |
| Quit, cancel, or an error | stop the slot | clear the route, tune to the menu |

## Writing the key server driver
A class with the methods of `LogKeyServer` in `harbor/hardware.py`, made in `make_keyserver()` in `harbor/app.py`:
`start(on_key)`, `route_keys(terminal, slot)`, `clear_route(terminal)`, `tune(terminal, channel)` and the text `status`. It
calls `on_key(terminal, key)` for each key press, from any thread, and raises `HardwareError` when a command fails.

Open question for it: whether MENU still reaches the server while the keys are routed to a GameCube. harbor needs that.

## Files
`screen.py` what each key does · `server.py` web server · `kiosk.py` monitors and browsers · `msa500.py` GameCube unit ·
`hardware.py` driver interface · `config.py` settings · `web/` the pages. Tests: `python -m pytest tests`

Fonts: Antonio, Source Sans 3 and Source Code Pro, SIL Open Font License (`harbor/web/fonts/`).
