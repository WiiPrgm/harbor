# The key server's messages

What `harbor/eicp.py` sends to the eICP / KSR-300 and why. Everything was read from the programs of LodgeNet's server
(Marina 7.10.6), which still have their debug information. **Nothing here has run on a real key server yet.**

## Connection
TCP port 51511; the key server listens. All numbers are little endian. A message is an 8-byte header and its arguments:

    u16 length of the arguments · u16 sequence number · u16 request · u16 checksum

Checksum: for each byte of the message, with the checksum as 0: `a += byte; b += a`, both 8 bits; the result is `a | b << 8`.
A reply repeats request and sequence number, and its arguments begin with `u16 error, u16 flags`.

LodgeNet's server used one connection for commands, one for keys (`RR_KEYS`) and one for updates (`RR_IP_GT_UPDATES`). Its
library checks that a reply belongs to the last request, so a stream can't share a connection with commands. After
`flags = 1` the events come as replies to that one request. An event has bit 0 set in its flags and bit 1 clear.

## Start (`RfTermMgr` in `neod`)
| | Message | |
| --- | --- | --- |
| 1 | `RC_ICP_STATUS` | byte 24 is the state: 1 waits for the polling table, 3 polling, 5 polling with slots |
| 2 | `RC_POLL_INIT` u16 120 | only in state 1 |
| 3 | `RC_START_POLL` | until the state is 3 |
| 4 | `RC_CONFIG_ICP` u16 60, `RC_DISCOVER_MODE` u8 2, u8 40 | |
| 5 | `RR_KEYS` 1, `RR_IP_GT_UPDATES` 1 | on their own connections |
| 6 | `RC_STOP_POLL` | |
| 7 | **`RC_REGISTER_GT2`** u16 number, u8[3] address (high byte first), u8 0 | the used numbers, then address 0 for the others |
| 8 | `RC_START_POLL`, `RC_BC_TIME_DATE` | |

Step 7 gives each TV its number ("terminal" in harbor, "index" in LodgeNet's programs). Without it there is nothing to poll
and no key ever comes in.

## Polling slots (`KsrSlotTable` in `libKsr`)
A terminal in interactive mode answers on a slot and subslot. The subslot also tells the speed:

| Use | Speed | Subslot |
| --- | --- | --- |
| Menus | slow | 1 to 4 |
| Browser boxes | fast | 0x10 to 0x40 |
| Games | game | **0** |

`RC_START_SLOT_POLL` gets the highest slot in use and `0x44`: 4 fast and 4 slow subslots (`Ksr::mSlottedPollingConfig`, and
"Number of interactive subslots per slot: 4" in the log of `ksrd`). harbor uses slot 1 for all menus and slot 2 to 5 for
GameCube 0 to 3.

## Menu and game
| | Menu (`AnIaSvcSession::tuneTerm`) | Game (`Ng3SvcSession::tuneTerm`) |
| --- | --- | --- |
| Keys | `RC_ENABLE_MUX_KYS` u16 terminal, slot, subslot | `RC_ROUTE_KYS` slot, 0, key port, 0xFF |
| Polling | `RC_START_SLOT_POLL` | `RC_START_SLOT_POLL` |
| TV | `RC_TV_TUNE` u16 terminal, u16 1, group, 3, u16 channel, u16 program, slot, subslot | `RW_TV_CONTROL` u16 terminal, u16 1, 0x2B, channel, slot, 0 |
| GameCube unit | | 0x12 with 0xFE, then 0x04 with `(slot - 1) << 8 \| bank` |

- TV mode 3 is "interactive": the terminal sends its keys to the server. In mode 1 (TV) it changes channels by itself.
- `group` is the terminal's own command group. harbor asks for it (`RR_TV_STATUS`, byte 9).
- After a tune, `RR_TV_STATUS` is read every 250 ms, up to 10 times, until channel and program are right. Then once more.
- `RC_ROUTE_KYS` slot, 0, 0xFF, 0xFF ends a route.

## Serial line to the GameCube unit
The key server sends the controllers' data straight to the GameCube unit. The unit's firmware (1.07, 0x16DA6 to 0x17296)
expects:

    FF · second header byte · up to 16 records of 9 bytes

- The second header byte is the one that command 0x12 sets, 0xFE.
- The first record is controller 0, the next one controller 1, and so on. There is no number in the record itself.
- 0x04 (start game) tells a GameCube which record is its own: bank in the low byte, controller in the high byte, the GameCube
  in wIndex. The unit takes 0 to 15 (0x10858) and answers 3, "bad channel", to others.
- The key server counts its polling slots from 1, so the controller is **slot - 1**. LodgeNet's server does the same
  (`Ng3ResEngine::startTheGame`). harbor 0.2.0 sent the slot itself, so a GameCube listened to the next TV's controller.
- Nine times 0x41 in a record starts the game again.

All GameCubes share this line, so they have the same key port. The database of LodgeNet's site had 0 for both of its GameCubes.

## Keys
An event: `u16 terminal, u8 source, code, code2, keystate, u16 request, u8 status, init_key, from_channel, hours, minutes,
seconds, ticks, prev_state`.

- The meaning of `code` depends on `source` (`eicp_key_code_name` in `libeicp`). On a game controller A is 0x43 and B 0x42, the
  cross is 0x0C, 0x0D, 0x31, 0x30 and the stick 0x32, 0x33. The technician's remote has other codes for left and right.
- Bit 7 of `code` means that the key is held. LodgeNet's server ignores those, and so does harbor.
- `init_key` is the key that took the terminal out of TV or game mode, with its time. It stays in all later events, so only a
  new time is a new press. harbor calls it the "entry".

**MENU during a game.** The keys go to the GameCube then, but `neod` takes MENU from `init_key`, opens the menu for it, pauses
the game and clears the route. So MENU should reach harbor too. Only a real terminal can prove it.

## Corrections to the older notes
`PROTOCOL.md`, `NETWORK_SETUP.md` and `eicp_client.py` from the analysis of the server are wrong or incomplete here:

| | They say | It is |
| --- | --- | --- |
| Second byte of `RC_START_SLOT_POLL` | unknown, try 1, then 0 | 0x44 |
| Subslot for a game | 1 | 0 |
| Tune to a game | `RC_TV_TUNE` | `RW_TV_CONTROL` with code 0x2B |
| TV mode for menus and games | 1 (`tv`) | 3 (`interactive`) |
| Group in `RC_TV_TUNE` | 0 | the terminal's own |
| Start | no registration | `RC_REGISTER_GT2` for each terminal |
| Channel in the unit's start command | the polling slot | the polling slot - 1 |

## Not known yet
- Whether a GameCube controller sends the same codes as the "game controller" in the table, whose names are those of an N64
  controller. The test page (`/keyserver`) shows the code of every button.
- What `sendutoo` is for. It broadcast two writes to the terminals' memory every minute. harbor doesn't send it.
