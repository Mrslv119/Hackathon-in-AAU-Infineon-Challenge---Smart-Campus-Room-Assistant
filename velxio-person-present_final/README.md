# Person-presence detector for XIAO ESP32-S3 Sense (Velxio): camera + microphone

Answers one question: **is a person present?** It combines a neural network that looks
at the camera image with the board's microphone. It does not count people or draw
boxes. A browser page shows the live 640x480 frame, the verdict and the evidence.

## Run it in Velxio

1. Open the [XIAO ESP32S3 Sense camera example](https://velxio.dev/example/xiao-esp32s3-sense-camera).
2. Choose **Arduino C++**, select everything in the editor and replace it with the
   whole of [velxio-person-present.ino](./velxio-person-present.ino) (about 510 KB:
   the last 4,500 lines are the neural network, so do not cut them off).
3. Enable **OPI PSRAM** in the board options if it is not already on, enable
   **Camera**, click the **Mic** button in the canvas toolbar to stream your computer's
   microphone, then press **Run**. With Mic off, Velxio plays a steady 440 Hz test
   tone, which the detector treats as background, so only the camera counts.
4. Serial Monitor (115200) first prints `Sensor stopped. Waiting for a start command`:
   the sensor takes no readings until a local backend starts it (see the backend section
   below). Once running it prints one line per frame, for example
   `presence=PRESENT via=camera+sound camera=0.49 sound=ok activity=0.60 level=-27.1dBFS`.
5. The board's own viewer page (the simulated board's **IoT Gateway** link; the printed
   IP address is internal to the simulation) shows the live frame while the sensor runs,
   for example `PERSON PRESENT - seen by the camera, sound agrees` and
   `Camera 49% person | Sound 60% active (-27 dBFS)`. While stopped it says "Sensor stopped".

## How the two senses are combined

- **Camera:** the MLCommons Tiny "visual wake words" network (MobileNet v1 0.25, int8,
  96x96 RGB, Apache-2.0, see the notice in the sketch) scores each frame. A small
  built-in interpreter runs it, so no TensorFlow library is needed.
- **Microphone:** the Sense's PDM microphone (clock GPIO42, data GPIO41, 16 kHz) is
  measured in 100 ms windows by a background task. "Activity" is the share of the last
  2 s in which the sound was at least 9 dB above the room's background level *and*
  changing by at least 4 dB. Speech and movement are bursty; a fan, hum or constant
  tone is not, so it becomes background. The first 3 s are calibration.
- **Fusion:** sound adds up to +1.2 to the camera's log-odds, so a borderline camera
  result (say 49 %) plus talking becomes "present". Two more rules:
  - Sound alone never starts a presence, and silence never counts against someone the
    camera sees.
  - After a person has been seen, if they leave the picture but are still heard
    (activity at least 30 %), "present" is held for up to 10 s.
- The reason is shown with every verdict: `camera`, `camera+sound` or `sound-hold`.
  The camera result is smoothed over frames: PRESENT starts at 55 % and clears at 40 %.
- If the microphone cannot start, stalls, or the core lacks I2S support, the sketch
  keeps working with the camera only, and the page and serial line say so.
- If the camera or decoder fails, an error is shown instead of a presence result.
- The camera driver's "RGB888" bytes are assumed to be in B, G, R order. If your
  Velxio/Arduino version returns R, G, B, set `decoderBytesAreBgr` to `false`.

Tuning constants: `AudioActivity::marginDb` and `minRangeDb` (how clearly sound must
stand out), `PresenceFusion::soundBoostLogits` (how much sound helps) and `holdMs`.

## Room booking system with ghost reservations

The [backend/](./backend) is a room-booking system built from
[Sceanrious_and_Sofware_structure.drawio](./Sceanrious_and_Sofware_structure.drawio).
It serves the kiosk frontend (one file, [backend/public/index.html](./backend/public/index.html),
which was built from the original `index.html`, `script.js` and `style.css` and the updated
`index_1.html`, `script_1.js` and `style_1.css`; those six files were deleted because
nothing uses them) and controls the sensor.
The screens are: login (titled "Campus Room Assistant"; password or the RFID reader), main menu, Reservation, My reservations,
University Map, Lost and Found (Lost / Found report, then the location of the Lost and
Found room). After a lost or found report the user is logged out, as in the new script.
"Lost" first opens a choice page with two buttons: **Create new request** (the lost item
form) and **My requests** (the requests the user has sent: the list on the left, the map
on the right). Each request has a circle: green = found, red = not found
(grey = cancelled). A request that is not found yet can be cancelled with the cross; it
then stays in the list marked as cancelled, with a trash button that deletes it from the
list, as in My reservations. Clicking a request highlights (yellow) the room where the item
was lost on the map; clicking it again clears that.

The **colour theme** is Ocean `#0A8276` (the main background), Ribbon red `#E30034`
(important information: errors, the GHOST and CANCELLED badges, cancel buttons, the "not
found" circle, the Lost and Found room ID), Malibu `#59CFF2` (infographics and pictures:
the map rooms, the picture of the card on the login page, the selected list rows), plus
black and white (text,
buttons, lists). The theme is the `COLOUR THEME` block of the stylesheet in
[backend/public/index.html](./backend/public/index.html); its colours are the CSS variables
`--ocean`, `--ribbon`, `--malibu`, `--black` and `--white`. A black frame goes around the
whole display. All text is bold (one `font-weight: bold` rule on `*`) and the font is
**Source Sans 3**. The font files are in [backend/public/fonts/](./backend/public/fonts)
(SIL Open Font License, `OFL.txt`) and the backend serves them at `/fonts/*.woff2`, so the
kiosk needs no internet; if a file is missing the page falls back to Arial. Ribbon red is
never used for text on the Ocean background (its contrast
there is only 1.04:1); it is used on white boxes or with white text on it. The yellow of the
selected room on the maps and of the time flare in "Available rooms" was asked for
explicitly, so it stays.

The **RFID reader** is a separate device: the black "RFID" box to the right of the display,
outside the display's black frame (it scales with the display). On the display's login page
there is the picture of a card and three short arrows from it to the reader, next to the
account name and password form; there are no typing fields for the card. Clicking
the box simulates holding Alice's card to the reader: it sends her tag `NFC-ALICE` to
`POST /api/login/nfc` and logs her in. When somebody is already logged in, clicking it does
nothing.

The **University Map** page draws a floor plan of the rooms, with the name of every room
on it. A free room is light blue (Malibu). A reserved room is dark green (Ocean) and shows
the start and end of its reservation. A ghost room blinks from black to red and shows the
start and end and a countdown to when it becomes free (at the end of the reservation, or
when the ghost loop cancels it, whichever comes first; it is not cancelled if somebody
arrives, and then the room turns reserved again). The map asks the server every 3 seconds, the countdown runs every
second, and it shows no names of who booked. Where each room is drawn is in the `map`
part of [backend/seed.json](./backend/seed.json) (drawing units: `x`, `y`, `w`, `h` per
room); a room that is not listed there is placed automatically below the others. The
data comes from `GET /api/map`.

The **mini map on the Reservation page** uses the same floor plan but shows the date and
time typed in the search, and has no ghost rooms. A room that is in the "Available rooms"
list for that date and time is light blue (free); every room that is not in it is dark
green ("reserved"). The room ID and seats filters only change what is listed, they never
turn a room reserved. While
the date and time are invalid, or the rooms are still loading, the rooms are grey. The "+"
button enlarges the map (small it shows only the room names, enlarged it adds "Free" or
"Reserved" and a legend). Clicking a room on the map selects it in the list (clicking it
again clears the selection); a reserved room cannot be selected and the page says it is
reserved. The other way round, the room selected in the list turns yellow on the mini map.

The **Lost item** and **Found item** forms have a mini map too, with the same "+" button.
The rooms have no status there, the map only highlights: the room selected in the list is
yellow, and a click on a room selects it in the list (a room that the room ID filter hides
cannot be chosen). The page shown after a lost or found report says which room is the
**Lost and Found room** (`lostAndFoundRoom` in [backend/seed.json](./backend/seed.json),
now F-103; "To be announced" when it is not set) and highlights it on a map. Because that
page appears after the automatic logout, the plan for these plain maps comes from
`GET /api/floor-plan`, which needs no login and holds no reservations.

**Ghost reservation rule.** The board is switched on when a reservation of its room
starts and off when it ends (the backend only sends *start* or *stop*). Every second
the board reports present or not present, a step number and the time since the start.
Once a reservation has been running for more than 15 minutes, the backend averages the
presence of the last 15 minutes. If the average is **below 40 %**, the reservation is
marked as a **ghost reservation** (shown to the student). The backend keeps monitoring
for 5 more minutes. If the average presence during those 5 minutes is **below 10 %**,
the reservation is cancelled automatically and the room is free again.

```
kiosk frontend (browser)  <--HTTP-->  backend (Python, this computer)  <--polls, reports--  board
```

Decisions where the diagram was silent:
- Fewer than 3 samples in the window (sensor offline or silent) never marks a ghost:
  no data proves nothing.
- Rooms without a board are never marked. Only A-101 has one (the board with no
  `X-Device-Id` header is mapped to it in [backend/seed.json](./backend/seed.json)).
- If the average during the 5 minutes is 10 % or more, somebody has come: the ghost mark
  is removed and the reservation stays. Monitoring starts over, so a new mark needs a
  full new 15 minutes below 40 %.
- No samples (fewer than 3) in the 5 minutes: the reservation stays marked and is checked
  again until the sensor reports.

### Run it

1. **Start the backend** (Python 3.9 or newer; it uses only the standard library, so
   there is nothing to install; tested with Python 3.11 and 3.12). Copy the `backend`
   folder to a local drive first if it is on a network share: the server writes its data
   next to itself. Then, in that folder, run `python server.py` (`python3 server.py` on
   Linux), and open <http://localhost:8080/> (booking system)
   and <http://localhost:8080/sensor> (sensor monitor for the person running the backend).
   To see a ghost reservation in minutes instead of 20 minutes:
   `GHOST_WINDOW_MINUTES=1 GHOST_CANCEL_MINUTES=1 LOOP_SECONDS=2 python3 server.py`
   (bash). In PowerShell set the variables first, one per line:
   `$env:GHOST_WINDOW_MINUTES = "1"`, `$env:GHOST_CANCEL_MINUTES = "1"`,
   `$env:LOOP_SECONDS = "2"`, then `python server.py` (in `cmd.exe`: `set NAME=value`).
   Then make a reservation in A-101 that starts now (booking in the past is not allowed,
   and the room must be inside its opening hours, 07:00 to 00:00, that is, midnight).
   Demo accounts (log in with the name, matrikelnummer or e-mail):
   students `alice` / `bob` with password `student123`, staff `carol` / `dave` with
   `staff123`. NFC tags `NFC-ALICE`, `NFC-BOB`, `NFC-CAROL`, `NFC-DAVE` (the simulated RFID
   reader on the login page always reads `NFC-ALICE`: click the black "RFID" box beside the
   display; the other tags work through `POST /api/login/nfc`).
   These and the six rooms are in `backend/seed.json`; state is
   kept in `backend/data/state.json` (delete it to start again from the seed). A
   `state.json` written by the earlier Node.js version of the backend loads as it is.
2. **Let the simulated board reach your computer.** Velxio boards only reach the
   internet by default. Use Velxio's *local network gateway*: download `velxiogw` from
   [github.com/velxio/velxiogw](https://github.com/velxio/velxiogw), run it, and in the
   Velxio editor open the **WiFi panel** (the caret next to the WiFi icon), enter the
   pairing code it prints and click **Connect**. Pairing needs a paid Velxio plan
   (Maker or higher). The sketch reaches your computer as `host.velxio.internal`
   (`backendHost` near the top of the board section; port `backendPort`, default 8080).
   On a real board, set `backendHost` to your computer's LAN address.
3. Run the sketch. Serial Monitor shows `Sensor stopped. Waiting for a start command`.
4. Reserve A-101 in the kiosk. When the reservation starts, within about a second the
   board logs `Backend command: START (run 1)`, the camera and microphone start, and the
   sensor monitor page fills with measurements. When it ends (or is cancelled), the
   board stops. Each new start begins a new run at step 0. The monitor page also has an
   override (force on / off) to test the board without a reservation.
   In **My reservations**, the cross cancels a reservation. It then stays in the list,
   marked CANCELLED, with a trash button instead of the cross; the trash button deletes it
   from the list. A reservation cancelled automatically as a ghost works the same way.
   On the **Reservation** page, when you change "Time from" or "Time till", the proposed
   times in "Available rooms" flare up briefly in yellow-orange.

What travels between them:

| Direction | Request | Content |
|---|---|---|
| board asks | `GET /api/command` | reply `{"run":true,"epoch":2}` |
| board reports | `POST /api/measurement` | `{"epoch":2,"step":7,"t_ms":7040,"present":true}`, reply is the same command |

`epoch` is the run number, `step` counts reported measurements from 0 within a run,
and `t_ms` is milliseconds since the board received the start command. Camera images and
sound are never sent. Only present or not present leaves the board. Measurements of an
old run (wrong `epoch`) are ignored.

The frontend uses `POST /api/login`, `POST /api/login/nfc`, `POST /api/logout`,
`GET /api/me`, `GET /api/resources?date=`, `POST /api/reservations`,
`GET /api/me/reservations`, `DELETE /api/reservations/:id` (cancel),
`DELETE /api/me/reservations/:id` (delete a cancelled reservation from my list), and for lost and found
`POST /api/lost-item-requests` (the "Lost" report: room, date, time, description),
`GET /api/me/lost-item-requests` (My requests, newest first),
`DELETE /api/lost-item-requests/:id` (cancel a request that is not found yet) and
`DELETE /api/me/lost-item-requests/:id` (delete a cancelled request from my list),
`POST /api/lost-items` (the "Found" report, same fields), `POST /api/lost-items/:id/return`
(staff only), `GET /api/lost-items`, `GET /api/lost-item-requests`. The time of day
(`timeOfLoss`, `timeOfFound`, `HH:MM`) is optional for API callers. Reservations are
checked in the order of the diagram: resource exists, valid interval, not in the past,
opening hours, maximum duration (4 h), available, not already reserved, enough seats.
Rooms are open from 07:00 till midnight. A reservation is inside one day and may end at the
midnight that closes it: the API writes that end as `"till": "24:00"` (the frontend shows
and accepts it as 00:00: a "Time till" of 00:00 means midnight).

Settings (environment variables): `PORT` (8080), `BIND_HOST` (127.0.0.1), `DEVICE_TOKEN`,
`STORAGE` (`json`), `DATA_FILE`, `OPEN_TIME` / `CLOSE_TIME` (07:00 / 00:00; a closing time
of `00:00` or `24:00` means midnight, `CLOSE_TIME=22:00` gives the old hours),
`MAX_RESERVATION_MINUTES` (240),
`GHOST_WINDOW_MINUTES` (15), `OCCUPANCY_THRESHOLD` (0.4, ghost below this),
`GHOST_CANCEL_MINUTES` (5), `CANCEL_THRESHOLD` (0.1, cancel below this),
`MIN_DETECTIONS` (3), `LOOP_SECONDS` (15). Tests: `cd backend && python -m unittest`
(about a minute; every API and ghost test runs twice, see below).

### Code layout, and moving to PostgreSQL later

- [backend/server.py](./backend/server.py) starts the server. The code is in
  [backend/booking/](./backend/booking): `model.py` (the classes of the diagram, data and
  rules only), `services/` (login, reservations, the ghost loop, lost and found),
  `sensors.py` (the boards), `app.py` (routes, views, sessions), `http_server.py` (the
  web server from the standard library) and `storage/` (where the data lives).
- The services talk only to the `Storage` interface in
  [booking/storage/base.py](./backend/booking/storage/base.py). Every question a database
  would answer is a method there (the active reservations of a room, the average of the
  detections in a period, ...). After changing an entity, a service hands it back with a
  `save_*()` call, and every request and every turn of the ghost loop runs inside
  `storage.transaction()`.
- `STORAGE=json` (the default) keeps everything in one file (`DATA_FILE`). Sensor
  detections are only kept in memory: the ghost rules need the last few minutes.
- **To use PostgreSQL** (not written yet; `STORAGE=postgres` says so): write
  `booking/storage/postgres.py` with a class that implements `Storage` (a draft of the
  tables is in [postgres_schema.sql](./backend/booking/storage/postgres_schema.sql); it has
  not been run, and its exclusion constraint would stop double booking even when two
  requests arrive together), install `psycopg` (see `requirements.txt`), return the class
  from `create_storage()` in `booking/storage/__init__.py` for `STORAGE=postgres` using
  `DATABASE_URL`, and add it to `tests/test_storage.py`: the shared contract tests there
  say what a storage must do. The API and ghost tests also run against
  `DetachedJsonStorage` (in `tests/helpers.py`), which hands out copies like a database
  does, so a service that forgets a `save_*()` call fails those tests.
- Kept out of the storage on purpose: login sessions and the login throttle (in memory,
  lost on restart) and whether a board is running right now.

Not finished:
- On the University Map page the room search box is not connected to the map. The floor
  plan is a simple schematic of the six demo rooms, not a real building plan, and F-103 as
  the Lost and Found room is only the demo setting.
- Returning a lost item (staff) exists only as an API call, with no screen. A request
  is "found" (green) once staff record that call with the request's id: that is how a
  request is linked to an item, so until then every request stays red.
- Only one board (A-101) is wired. More boards need the sketch to send an `X-Device-Id`
  header and an entry in `boards` in `seed.json`.
- The campus system and the opening-hours service are local stand-ins (demo accounts,
  one fixed schedule in the server's time zone), not the real services.
- Login is a demo: sessions live in memory (restart logs everyone out) and passwords in
  the seed are for testing only.
- The PostgreSQL storage is prepared (interface, contract tests, draft tables) but not
  written. The backend was tested with Python 3.11 and 3.12 only.

Behaviour worth knowing:
- While stopped the board takes no readings: no camera frames, no microphone, no
  neural network. The board's own viewer page answers "Sensor stopped".
- The backend cannot call the board, so the board polls about once a second (stop
  therefore takes up to a second or two to arrive).
- If the backend is unreachable for about 10 s, the running sensor stops itself. When
  the backend answers again with the same run still started, the sensor resumes and
  keeps counting steps.
- The backend listens on `127.0.0.1` only. Set `BIND_HOST=0.0.0.0` to allow other
  computers, but then anyone on that network can open the pages; set
  `DEVICE_TOKEN=<secret>` (and `backendToken` in the sketch) so only your board can
  report. The sensor monitor and its API (`/api/sensors`) answer only requests from
  the backend's own computer. Use `PORT=<number>` for another port. (`BIND_HOST`, not
  `HOST`: many shells set `HOST` to the computer's name.)

## Know its limits

- Camera: on a handful of public colour photos it scored a street scene 98 %, a
  footballer 98 % and a face photo 91 %, but a close-up portrait only 57 %. Non-person
  photos scored 2-17 %, except a cat at 49 %; a photo of a hand scored 98 %.
- Sound is weak evidence: a TV, radio, pet or street noise can look like activity and
  tip a borderline camera result. A person who is still and silent is found by the
  camera alone. Switching the Mic button on or off causes one to two seconds of false
  activity.
- The sound rules were checked with synthetic audio (speech-like bursts, a steady tone,
  fan hum, a single click, a microphone switched on and off), not with real recordings.
- This is a small, general-purpose network and a simple sound rule: expect misses and
  false alarms, and do not use it for safety or security decisions.

The board's viewer page has no password and shows live camera frames and sound levels.
Use a private simulator session or a trusted network.
