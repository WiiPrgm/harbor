# harbor

The LodgeNet GameCube menu on two TVs, from one PC or Raspberry Pi. Each TV is controlled on its own by the key server. When
a guest starts a game, harbor launches it on the GameCube unit (MSA-500), sends the guest's controller to that GameCube and
changes the TV to the GameCube's channel. MENU brings the menu back.

    pip install -r requirements.txt
    python run.py

Needs Python 3.11 or newer and Chromium, Chrome or Edge. The control page is at <http://127.0.0.1:8080/>: both screens, a
controller for each, the settings, the games on the drive, the play history and the log.

harbor takes the place of LodgeNet's server (Marina):

    controller -- RJ11 on the TV -- coax -- key server -- serial -- GameCube unit
                                                |                        |
                                          Ethernet hub                  USB
                                                +-------- harbor --------+

| Option | |
| --- | --- |
| `--demo` | Only log the commands. Works without any hardware |
| `--no-kiosk` | Don't open the menus on the monitors. They are at `/1` and `/2` |

## State of things
| Part | |
| --- | --- |
| Menu, two independent screens | Works, tested on a simulated two-monitor desktop |
| GameCube unit over USB | Written, tested against a simulated unit only |
| Key server | Written, tested against a simulated one only. Off until you turn it on on the settings page |
| Settings page | Works, also tested with LodgeNet's own firmware 1.07 for the GameCube unit in n0vacube's emulator |
| Channels | 0 = not set. Set them on the settings page |

## Settings
Open **Settings** on the control page (`/settings`): which monitor, TV, channels and GameCube belong to each screen, play time, price, the
menu, and the connections to the GameCube unit and the key server. Nothing has to be restarted:

- Play time, price and everything about the menu are used at once. A running game keeps its own play time.
- TVs, channels, monitors and connections are used as soon as nobody plays and no key server test is running. The page says what it
  waits for.

The page stores everything in `harbor.toml`, which the first start copies from `harbor.example.toml`. It only changes the values, your comments
stay. You can also edit the file: harbor notices it within two seconds, and goes on with the old settings if there is a mistake in it. Only
in the file: `listen`, `port` and the number of `[[screen]]` blocks, which need a restart, the browser, and the GameCube unit's unlock key.

- **Play time:** counted only while the TV shows the game. Then the game is paused and the guest can play on for as
  long again, or quit. After five minutes without an answer the game is stopped. 0 = no limit. Nothing is charged: the price is
  only text.

- **Games:** `games.json`, in the order of the menu. `bank` is the bank number on the unit. The descriptions were written for harbor, and the ratings are
  from memory: check them before guests see them.
- **Box art:** put pictures in `covers/`, named after the bank: `12.jpg`.
- Changes to `games.json` and `covers/` show up on the TVs within seconds. Nobody's game is interrupted.
- **Games that aren't on the drive:** harbor reads the titles of the banks when it connects to the GameCube unit. A game whose bank is empty
  is hidden, unless you turn "Hide missing games" off. A bank that seems to hold another game is only listed on the control page. If it is right after all,
  copy the drive's title into the game's entry as `"drive_title"`. After you have changed the drive, press "Check the drive
  again".
- **Attract mode:** when nobody has pressed a key for five minutes, the TV shows one game after the other, with its box art. A opens
  the game on screen, any other key the menu. Nothing stays in the same place, so nothing burns into the TV. A paused game is left alone.
- **Quit?:** a guest who presses MENU and walks away doesn't keep the GameCube: after ten minutes without an answer the paused game is stopped.
- **Play history:** every game that reached the TV, with its start, screen, play time, how often play time was ordered and how it ended.
  The control page has totals and saves it all as a spreadsheet. It is kept in `history.db`; delete that file to start over.
- **USB on Linux:** `sudo cp 99-harbor.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger`, then
  replug the unit.
- **USB on Windows:** nothing to install. When harbor finds the GameCube unit without a driver, it gives it WinUSB, which is part
  of Windows. Windows asks for permission; that comes once for each USB port. If it doesn't work, plug the unit in, open the
  Device Manager and give it the driver "Universal Serial Bus devices" > "WinUsb Device", then restart harbor.
- **Start with the desktop on a Pi:** make `~/.config/autostart/harbor.desktop` with

      [Desktop Entry]
      Type=Application
      Name=harbor
      Exec=python3 /home/pi/harbor/run.py

## Pause
The GameCube unit pauses a game by pressing START for the guest and then ignoring the controller. To resume, it presses START again. So a
game that the guest has already paused goes on behind the question, and pauses again afterwards. LodgeNet's server had the same limit.

## Key server
The eICP / KSR-300 is at 10.20.1.128, and harbor's machine has to be **10.20.1.1, mask 255.255.248.0**, on a network of its own.

**Marina has to be off or unplugged from the hub and from the GameCube unit.** It has the same address, 10.20.1.1, and would send
its own commands to the key server. The key server doesn't need Marina's DHCP: by its firmware it then takes 10.20.1.128 itself.

1. Connect harbor's machine to the hub and to the GameCube unit's USB port. `ping 10.20.1.128` should get an answer. Turn the
   key server on under Connections on the settings page. It should say "connected, firmware ...".
2. Open the **key server test** from the control page (`/keyserver`) and go through it from top to bottom. It shows the TVs that the key
   server finds and lets you give each screen its TV, try channels by hand, and press every button once to see what harbor makes of it.
   Meanwhile the screens don't react to keys.
3. At the end it lists the settings that worked. **Save these settings** stores them, and harbor uses them when the test has ended.
4. Press MENU on a controller: its TV should change to the menu. Start a game, try the controller, then press MENU.
5. If something doesn't work, save the report at the bottom of the test page. It has every message to and from the key server.

If the connection is lost, harbor makes it again by itself and restores channels and controllers. Until then the menus go on,
but no game can be started. The GameCube's channel has to be an analog one, as on LodgeNet's system; the menu's can also be
digital ("Menu program").

[KEYSERVER.md](KEYSERVER.md) has the messages, where they come from, and what is not known yet.

## Keys over HTTP
Any program can press keys too:

    curl -H "Content-Type: application/json" -d '{"terminal": 1, "key": "down"}' http://127.0.0.1:8080/api/key

Keys: `up down left right a b menu`. `"screen": 1` works instead of `"terminal"`. To allow it from other computers, set
`listen = "0.0.0.0"`; there is no password, so only do that on a closed network. The settings can then be changed from
there too.

## What happens when
| Moment | GameCube unit | Key server |
| --- | --- | --- |
| harbor starts | stop the slot | clear the route, tune to the menu |
| Order | launch the bank on the slot | route the controller to the GameCube |
| Countdown ends | | tune to the GameCube. From here on the keys go there |
| MENU while playing, or time is up | pause | clear the route, tune to the menu, which asks |
| Keep playing | resume, once the TV shows the game | route the keys, tune to the GameCube |
| Quit, cancel, or an error | stop the slot | clear the route, tune to the menu |
| The GameCube unit was restarted | the game is gone. Noticed within about 10 seconds | clear the route, tune to the menu, which says so |
| MENU in the menu, or while watching TV | | tune to the menu |
| New settings for a TV, a GameCube or a connection, once nobody plays | stop the slot | connect again, clear the route, tune to the menu |

## Files
`screen.py` what each key does · `catalog.py` the games in the menu and on the drive · `titles.py` whether two titles mean the same game · `history.py` what was played · `server.py` web server · `kiosk.py` monitors and browsers · `msa500.py` GameCube unit ·
`winusb.py` its driver on Windows · `eicp.py` key server · `kstest.py` its test page · `hardware.py` driver interface · `config.py` reads the settings · `settings.py` changes them while harbor runs · `web/` the pages. Tests: `python -m pytest tests`

Fonts: Antonio, Source Sans 3 and Source Code Pro, SIL Open Font License (`harbor/web/fonts/`).
