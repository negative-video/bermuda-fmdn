# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

This fork ([negative-video/bermuda-fmdn](https://github.com/negative-video/bermuda-fmdn)) numbers its own releases
from 0.1. The sections from 0.14.3 downward are the history of [foXaCe/bermuda](https://github.com/foXaCe/bermuda),
which the fork was taken from.

## [0.7.6] (2026-12-09)

A review of the map's fundamentals after one flaw was found by chance: a proxy's pin could be moved and
everything it had heard from its old place was silently read against the new one. The review found more of
that kind. On the house this is tested on, the eleven known places come out as before (replayed for five
minutes each: typically 1.0 m off with the place known to the map, 1.3 m with it left out; 1.0 m and 1.4 m
before). What changes is what the replay cannot show: proxies that move or are added, proxies that say
nothing, restarts, and floors that are moved.

### Changed

- **American spelling throughout**: meters, stories, enroll, color. The action `bermuda.enrol_private_device`
  is now `bermuda.enroll_private_device`.
- **A proxy that is not pinned is no longer used to place devices once three proxies are pinned.** Its place
  is a guess that wanders by meters. With fewer than three pins every proxy is used, as before.

### Added

- **The map reaches what is pinned or put down outside the scanned floor.** A proxy pinned in a workshop that
  was never scanned, or a device given a place out there, stretches the floor's squares to it (up to 40 m
  out). Before, nothing could be placed more than 2 m outside the scan. The page keeps such pins in view, and
  draws a device whose room is on no floor on every floor.
- **Spots keep up with the proxies.** A spot remembers which proxies were listening when it was made; the page
  shows "heard by 4 of 7" and marks the spots a newer proxy has said nothing about. Putting the phone down
  again within a meter of a spot refreshes that spot (and the room it taught) instead of adding a second.
  "Forget spots" forgets a floor's spots, all of them, or only those missing a proxy; forgetting a spot also
  forgets what it taught its room.
- **The page says which pinned proxies have no correction yet**, and which were heard at too few known places
  to get one.

### Fixed

Proxies that move or are added:

- A pin moved by more than a meter, or taken off, forgets what that proxy heard from its old place: its share
  of every spot, its readings of the fixed devices, its distances to the other proxies and its part in the
  taught rooms. The other proxies' readings are kept. The same from `pin_proxy`, `unpin_proxy`, `reset_map`
  and the settings screen.
- A proxy heard at fewer than three known places keeps the correction it has; one reading used to set it.
- A new proxy no longer drags the corrections of those already calibrated.
- A new fade rate is taken only when the readings pin it down (its standard error at most 0.25, and the change
  at least twice that).
- A known place right beside a proxy counts for less: at 0.3 m a hand's width of error in the pin is 10 dB.
- Proxy-to-proxy distances measured under the old settings are measured again after "Use these settings".

Proxies that say nothing:

- Silent proxies together can no longer outvote the proxies that hear the device.
- A proxy's silence counts only while it is really listening: not from a proxy with no history yet, not for
  the time it was offline or restarting, and not when it has reported nothing for 10 seconds.

Things that went stale:

- What the proxies heard of the fixed devices is kept over a restart. Every restart, and every setting saved,
  used to leave the map with the phone spots alone for up to ten minutes.
- The wall model is worked out again as soon as a known place is added, moved or forgotten.
- A scanned floor moved from the settings screen or `set_map_walls` takes its pins, fixed devices and spots
  along, as a drag on the page does. What is on no floor goes with the lowest floor, and a proxy that is
  unplugged is not left behind.
- A device in a room on no floor (a patio, a workshop) keeps no level from the floor it came from.
- Moving an area to another floor, or giving a floor a level, reaches proxies and devices at once.

Placing:

- A partition drawn twice (each room is outlined on its own, so the wall between two rooms is two lines 10 cm
  apart) counts as one wall.
- A fix that jumps once no longer counts as the device having moved, which cancelled the allowance a still
  device gets (0.7.3 to 0.7.5).
- A phone that has just changed its address gives each proxy one reading, not two.
- A fixed device is weighed on the floor it was put on, not the one the room estimate guesses.
- The circle around a fix is never smaller than the readings alone justify.
- A pinned proxy stands on the grid exactly where it was pinned (it was rounded to 25 cm, which could put it
  on the wrong side of the wall it hangs on).

### Known

- Two fixes from the review made the house's known places slightly worse and were left out: limiting what the
  per-proxy correction map believes of one outlying place, and steadying how far a level is trusted when there
  are few known places.
- Left as they are, because the replay cannot test them: a proxy a device has just walked away from still
  reads "near" for about 14 seconds; the distance sensors and the map read the same settings from two
  different measures of a proxy's level (about 3 dB apart).

## [0.7.5] (2026-12-08)

### Fixed

- **A device that lies still and is heard only now and then is placed by all its proxies.** 0.7.4 went half
  way: on the house it was tried on, the thermometer came out 0.6 m off when its proxies had heard the same
  advert and still 3 m off when they had heard different ones a few seconds apart, which is most of the time.
  What matters is not when the others heard it but whether a newer reading could have been had. A reading's age
  now counts only past three of the gaps its proxy usually leaves between two hearings of the device, for a
  device that has kept to one place (within 2 m) for a minute and that the proxy hears less often than the map
  places it (every 2 seconds). Everything else is as it was in 0.7.3: a phone, a device that is carried about,
  and any device heard every second or two are placed exactly as before, and 0.7.4's rule is gone.

  In the simulator this scores level with 0.7.3 (typically 2.6 m / 2.9 m off with three proxies, 1.9 m / 2.7 m
  with six, still and walking), where 0.7.4 and two other ways of doing it scored up to 0.2 m worse.

### Known

- A proxy that has not heard a device for 15 seconds is still left out of its position altogether, however
  seldom it hears it. For the thermometer above that is the nearest proxy about one fix in eight.

## [0.7.4] (2026-12-08)

### Fixed

- **A device its proxies hear only now and then is placed by all of them again.** A reading counted for less
  the longer ago it was taken, as if the device had been walking away ever since, and most of all at the proxy
  nearest to it. A thermometer that every proxy hears about every ten seconds had all its readings taken for
  stale nearly all the time; the proxy half a meter from it counted for next to nothing, and the far ones drew
  it 3 m off. A reading's age is now counted from the moment the device was last heard by any proxy: readings
  taken together agree with each other however long ago that was. A proxy that missed the last advert the
  others heard still counts for less, as before. The position's error grows a little with the time since the
  device was last heard, since it may have moved.

  The same thermometer's readings, placed again offline: 1.3 m off (was 2.9 to 3.1 m with readings 2 to 10
  seconds old). The simulator's devices are heard every second or two and gain nothing from this; it has them
  slightly worse (typically up to 0.2 m, and the device is inside the error circle 2 to 6 points less often).

## [0.7.3] (2026-12-08)

### Fixed

- **A device lying still no longer drifts away from where it is.** Since 0.7.0 the map keeps what a fix says of
  a device's own loudness for the next fix. A device that lies still gives the same readings every two
  seconds, and each fix took its own last answer as something already known, so the device came out a little
  quieter, and so a little further away, every time. On the same real house a relay 1 m from a proxy was drawn
  3 m from it within a minute. Readings now count as new evidence of a device's loudness only once it has
  moved (2 m or more); at one place they count once, however often they come round. What was learned, there
  too, is still what is used when fewer than three proxies hear the device.

  Replayed on the house's 11 known places, each fixed again and again for five minutes from the readings taken
  there, with that place left out of the wall model: typically 1.4 m off (was 1.9 m), 3.2 m at worst (was
  3.1 m), right room for 7 of 11 as before. With every place in the model, as the running map has them: 1.0 m
  typically either way, 1.9 m at worst (was 3.3 m). The simulator again likes this a little less than the
  real house does: its last arm is typically 2.6 m / 2.9 m off with three proxies (was 2.5 m / 2.8 m) and
  1.9 m / 2.7 m with six (was 1.7 m / 2.6 m).

## [0.7.2] (2026-12-08)

Two more things the same house showed once 0.7.1 was running on it, both about
[proxies that hear nothing](README.md#the-map). Neither is new in 0.7: they date from 0.6.8 and show more now
that every place on a floor is weighed.

### Fixed

- **A proxy between two hearings is no longer taken to be silent.** A thermometer that every proxy hears about
  every ten seconds goes unheard for a quarter of a minute all the time. After 15 seconds its proxies stopped
  counting as hearing it and began to count as *not* hearing it, the one half a meter away included, and the
  thermometer was drawn up to 4.6 m from where it stands. A proxy's silence now counts only once it has heard
  nothing of the device for three times as long as it usually goes between two hearings of it.
- **A proxy whose floor Bermuda does not know no longer says where a device is not.** Its silence was used as
  if it were on the device's floor. A proxy in a workshop, in an area with no floor set, pushed a relay in the
  kitchen about 2 m aside. Such a proxy is now left out, as one on another floor already was: give its area a
  floor in Home Assistant and it counts again. Its readings are used as before.

## [0.7.1] (2026-12-08)

0.7.0 was tried on a real house the day it came out: two stories, five pinned proxies, and eleven known places
(four fixed devices and a phone put down at seven spots). Each place was left out in turn, the map was taught
from the other ten, and the device was then placed from what the proxies had heard of it there.

### Fixed

- **On a scanned floor, a device near the edge of the home was drawn meters toward the middle.** 0.7.0 took a
  proxy's level to be off by about 8 dB however long it listened, a cautious guess for any home. With so loose a
  figure no place on the floor is ruled out firmly, and the middle of everything left over is the middle of the
  home: a speaker in a corner of the kitchen was drawn 4 m inward, and the typical miss over the eleven places
  was 2.1 m, where 0.6.10 had 1.4 m. A home with known places has that figure measured: how far the map's wall
  model is off at a place it was not taught from (5.4 dB in this house). The map now uses it wherever it has a
  wall model, never less than 3 dB and never more than the guess. Over the same eleven places: typical miss
  1.7 m, worst 3.1 m (0.6.10: 4.0 m), right room 8 of 11 (0.6.10: 7), device inside its circle 10 of 11
  (0.6.10: 7). The diagnostics download shows the figure in use (`scatter_db`, under the map's wall model).

### What the real house says about 0.7.0's figures

- The gains listed under 0.7.0 are from a simulated house and did not show up at that size. On the real one,
  with this fix, the new map is about as accurate as 0.6.10 in the typical case, better in the worst cases and
  at saying which room, and its circles are honest far more often. Before the fix it was worse.
- Walls cost much less there than the usual figure: 0.8 dB a wall and about 4.5 dB a story, against the 4 dB
  and 8 dB Bermuda starts from. Eleven places are few, and other homes will differ.
- In the simulated house the measured figure does slightly worse than the guess (typical miss 2.5 m against
  2.4 m with three proxies, 1.7 m against 1.6 m with six). The real house was taken over the made-up one.

## [0.7.0] (2026-12-08)

All of this is about where the map puts a device. Rooms, the distance sensors and the settings you have are
untouched, there are no new entities, and nothing new is written to the recorder. The figures are from a
simulated two-story house (a made-up radio, not a measured home), so read them as "which way and roughly how
much", not as a promise.

### Changed

- **On a scanned floor plan, the walls now count.** Until now the walls from a room-scanning app were only drawn.
  A wall between a device and a proxy weakens the signal as a few more meters of open room would, so a device
  behind two walls was placed too far away. A device on a scanned floor is now placed by weighing every spot on
  that floor against what each proxy hears, with the walls on the straight line to each proxy counted in (doors
  and windows do not count; a floor between counts too). It no longer depends on a lucky starting point, and two
  spots that fit equally well are both shown, wherever they are, not only as a mirror image. In the simulated
  house the typical error of a device standing still went from 4.6 m to 2.4 m with three proxies and from 2.2 m
  to 1.6 m with six; the worst tenth of positions were off by more than 5 m instead of more than 10 m (three
  proxies) and more than 3 m instead of nearly 7 m (six), and the right room was hit 46 % of the time instead of
  24 % (three) and 73 % instead of 47 % (six). Most of that comes from knowing the shape of the home; the walls
  themselves add the last part, mostly where there are many proxies. A floor without a scan is placed as before.
  - Bermuda takes a device on a scanned floor to be on that floor or within 2 m of it. One that is really down
    the garden is drawn at the edge of the scan, with a circle that does not reach it.
- **Known places teach the map what your walls cost.** How many dB one wall and one story take is worked out
  from the devices you put at [known places](README.md#known-places) on a scanned floor, and kept near usual
  figures (about 4 dB a wall, 8 dB a story) so a handful of spots cannot run off with it. What the proxies hear
  at each known place beyond that (a fridge in the way, a proxy behind a closet) also corrects the map around
  that place, less and less with distance. Spots spread through the rooms, some of them behind a wall from the
  nearest proxy, help most. Until there are enough, the walls are left out and only the shape of the home is
  used. These figures are the map's own: **Distances from known places** shows and changes what it always did.
- **Positions go by how loud each proxy hears a device, not by its smoothed distance.** The distance a proxy's
  sensor shows is smoothed to stay steady and tends to read short; the map made up for that a second time. Each
  proxy now gives the map the level of its last 20 seconds of readings, taken near the strong end, where a
  signal is least disturbed by people and furniture. Typical error with six proxies: 2.8 m to 2.3 m standing
  still, 4.1 m to 3.0 m walking about. With three proxies it makes little difference.
  - Known places are listened to in the same way, so the settings they suggest fit the numbers the map uses.
    If you take up a new suggestion from **Distances from known places**, expect the distance sensors to read
    somewhat farther than before (roughly a sixth). Spots you made earlier are kept and adjusted.
- **Each proxy counts for as much as its reading is worth.** A proxy that heard a device ten times in the last
  few seconds says more than one that heard it once a quarter of a minute ago, and a few dB mean more meters far
  away than close by. Every reading now comes with how far off it may be, and the position leans on the good
  ones. Positions barely move; the circle around a device is what improves: with six proxies the device was
  really inside its circle 73 % of the time instead of 53 % (standing still), and 55 % instead of 38 % (walking).
- **A quiet or loud device is remembered as one.** A tag in a bag or a phone at low power reads too far at every
  proxy at once. The map already allowed for that when three proxies heard the device; it now carries what it
  learned from one position to the next (forgetting it over about five minutes), so it also holds while only one
  or two proxies hear the device. A small gain with six proxies (walking: 3.1 m to 2.9 m), none with three.

### Added

- **Diagnostics say what the map learned.** The diagnostics download now has, under the map, how many squares
  each scanned floor was cut into and the wall figures in use (fade rate in the open, dB per wall, dB per
  story, how well they fit). They are in the download only: no entity and no attribute carries them.
## [0.6.10] (2026-12-08)

### Changed

- **`bermuda.reception` now reports only what it measures.** Gone are `every` (how often a device advertises),
  each proxy's `share` of a device's adverts, and the `listening` verdict (`all the time` / `part of the time`),
  along with the count of such proxies in the diagnostics download. They rested on taking the shortest time
  between two hearings as the device's advert interval, which it is not: for one thermometer it read 1.7 s and
  then 1.1 s, and every share moved with it. What stays is what was measured for each device and proxy: `heard`,
  `gap`, `level`, `quiet`. New is `against_best` for each proxy: how often it hears the devices that are loud at
  it, compared with whichever proxy hears each of them most often (1 is as often, 0.3 a third as often). That
  needs no guess at the device's own rate, and it is what shows a proxy that really does hear less than the rest.
  If you read `share`, `every` or `listening` from the action's response, use `gap` and `against_best` instead.

### Fixed

- **How much a silent proxy counts no longer jumps about.** It was weighed by those same shares, so it changed
  several-fold whenever the guess at a device's advert interval moved. It now goes by how often the proxy that
  hears the device most often hears it, and by how the silent proxy does against the best.

## [0.6.9] (2026-12-08)

### Fixed

- **What `bermuda.reception` can and cannot tell you is now described as it is.** The 0.6.8 notes and the README
  said ESPHome proxies listen for 30 ms in every 320 ms by default and suggested a longer scan window. That is
  out of date: ESPHome 2026.8 and later already scan for the whole interval on a Wi-Fi proxy, and a shorter scan
  interval changed nothing when tried. The README now says to go by `gap` (the time between hearings), and that
  `share` and the `all the time` / `part of the time` verdict are a hint: they rest on a rough estimate of how
  often the device advertises, and proxies on the same Wi-Fi access point miss the same adverts, which the
  verdict cannot tell from a proxy at fault. The action's own description says the same. Nothing in how
  positions are worked out has changed. (0.6.10 then removed those figures.)

## [0.6.8] (2026-12-08)

### Added

- **`bermuda.reception`: see how often each proxy really hears each device.** A proxy does not listen all the
  time (on Wi-Fi it shares its radio; see 0.6.9 for a correction to what stood here). A phone advertises
  often enough for that not to matter; a Find Hub tag advertises every two seconds, so a proxy listening a tenth
  of the time hears it once in twenty seconds. The action lists, for each tracked device, how often it advertises
  and what share of those adverts each proxy heard over the last quarter of an hour, and says of each proxy
  whether it seems to listen all the time or only part of the time. Nothing is added to the recorder: it is an
  action with a response, and one number in the diagnostics download.
- **A proxy that hears nothing now helps place a device.** A listening proxy that does not hear a device is
  probably not near it. Where two places fitted the readings equally well (either side of a row of proxies), a
  silent proxy on one side now settles it, instead of the device being drawn between the two. It is weak evidence
  and is weighed as such: less than any real reading, nothing at all when the readings disagree among themselves,
  and only as far as that proxy could be expected to have heard the device by now, which is what the reception
  figures above are for. How loud the device is does not come into it: the silent proxy is compared with the
  proxies that do hear the device. Proxies on another floor and proxies that have gone quiet altogether are left
  out. Mostly a help for quiet tags; `silent` in the `bermuda.map` response says how many proxies it rested on.

## [0.6.7] (2026-12-08)

### Added

- **A device is drawn in the room Bermuda has it in.** On a scanned floor plan, a position that the distances put
  the other side of a wall from the device's room (or outside the house) is moved to the nearest place inside
  that room, on the maps, the map page and in `bermuda.where_is`. The map page says when it did so and by how far.
  A fixed device's worked-out position is left alone: it shows how far off the distances are there.

### Changed

- **One countdown for *It is here now*.** When the spot also taught its room, the page counted down 40 seconds,
  said the spot was kept, and only then showed that the phone had to stay for up to five minutes more. Now the
  listening lasts as long as the teaching, the countdown says so from the start ("up to 4:45 min left"), and the
  question before it gives both times: 40 seconds, or up to 5 minutes with the room. The spot is made from
  everything heard during the stay. **Stop** after the first 40 seconds keeps the spot and gives up only the room.

### Fixed

- **Known places no longer ask for a fade rate that makes distances worse.** With enough places the fade rate is
  worked out too, and a lower rate can follow the readings slightly better in dB while putting the distances
  further off (in one home: 2.1 for 3.0, and the middle error up from 1.0 m to 1.4 m). Such a rate is not taken,
  and the map page no longer points out settings that would leave the distances worse than they are.

## [0.6.6] (2026-12-08)

### Fixed

- **A phone enrolled by its key shows up at once.** Bermuda only looked for phones set up with Private BLE Device
  when it started, so a phone enrolled while it was running (from **Enroll a phone by key**, the action, or Home
  Assistant's own screen) did not appear until Bermuda was reloaded. Renaming such a phone's device is noticed the
  same way.

## [0.6.5] (2026-12-08)

### Added

- **A scanned room can be said to be one of your areas when the scan calls it something else.** A scan's "Master
  Bedroom" is not the area "Bedroom" by name, so a phone set down there with *It is here now* taught no room.
  `bermuda.set_map_walls` now takes `rooms` (scanned floor, then room and area), the answer lists such rooms under
  `rooms_as`, and the map page says which area a spot will teach, or that it will teach none and why.

### Fixed

- **Scanning more rooms no longer moves the whole drawing under your pins.** The top-left corner of everything
  scanned is the plan's (0, 0), so a room scanned above or to the left of the rest moved every wall, while pinned
  proxies and fixed devices stayed where they were: in one home, 35 cm off their walls. The corner a scan had when
  it was imported is now kept for as long as the file keeps its name; new rooms beyond it are drawn above or left
  of (0, 0). A scan imported before this version keeps its corner from the next time it is imported.

## [0.6.4] (2026-12-08)

### Fixed

- **The map page no longer asks for a calibration again right after one was saved.** Saving starts Bermuda again,
  it listens to the fixed devices again, and the first few readings wander by several dB, enough to look like
  different settings were wanted. The page now waits until every known place has 30 readings and a setting
  differs by 4 dB or more before it says anything.
- Saving settings no longer logs three "Intent ... is being overwritten" warnings each time Bermuda starts again.

## [0.6.3] (2026-12-08)

### Fixed

- **Calibration from known places no longer works out a fade rate from too few readings.** With barely more
  readings than settings to find (three fixed devices heard by two proxies), a fade rate could be found that fitted
  them all and meant nothing: 1.7 one hour, off the scale the next. The fade rate is now left alone until there
  are at least four more readings than unknowns, and a rate under 2 (open air) is not believed.

## [0.6.2] (2026-12-08)

### Fixed

- **A room whose proxy hears poorly could never win.** The room estimate compares rooms by raw signal, on
  purpose, so a proxy shut in a closet (20 dB down on everything) lost its room to the next one even with the
  device right beside it, and calibrating did not help. Proxies whose correction was worked out from devices at
  known places on the map now count with that correction when rooms are compared. Corrections from the guided
  calibration by hand are still left out, as before.
- **Calibration from known places no longer splits a correction evenly between proxies.** Only the difference
  between proxies can be measured; the rest was shared out so that the corrections averaged zero, which called a
  good proxy 10 dB too keen when its neighbor was 20 dB hard of hearing, and made every device without its own
  strength read too far away from it. Now the proxy in the middle is taken as hearing normally, and between two
  proxies the one that leaves the placed devices at an ordinary strength. Settings saved the old way are put
  right by pressing **Use these settings** once more; the top of the map page's list says when there is such a
  difference.

## [0.6.1] (2026-12-08)

### Changed

- **The map page says what stands between it and a good map, at the top of the list.** A proxy that is not
  pinned while others are is named there (Bermuda guesses its place, and every position leans on the guess) and is
  drawn dashed with a **?** on the plan. When the known places ask for distance settings that would clearly
  help, that is said there too, with how far off the distances are now and would be; before, it waited behind a
  button at the bottom of the list.
- A device that is fixed in place shows where Bermuda works it out to be as a small dot on a dashed line, no longer
  as a circle over the plan, and its row says which scanned room it was put in, or that it is outside them all.
- The calibration card points out a proxy whose correction would change by 10 dB or more.

## [0.6.0] (2026-12-08)

### Added

* **A map page to drag the proxies into place.** **Bermuda Map** in the sidebar shows each floor's scanned plan to
  scale, with the located devices on it, live. Drag a proxy from the list onto the plan to pin it where it really
  is, drag it again or type its meters to adjust, unpin it to hand it back to Bermuda. **Line up floors** draws
  the floor below in outline so that a scanned floor can be dragged over it; the proxies pinned on that floor move
  along. Drops are saved at once and the map entities follow without Bermuda restarting. Anyone can look; only an
  administrator can move things. The page is one plain JavaScript file, with no build step and no libraries.
* **A grid true to the scan's scale** on that page: a line every meter with half meters between, rulers along the
  top and left edges and a scale bar, in meters or feet (it starts out as Home Assistant's unit system).
* **Devices at known places calibrate the distances.** Drag a tracked device onto the plan where it really is. *It
  stays here* (a TV, a relay, a base station) draws it there on every map and collects what the pinned proxies hear
  of it; *It is here now* (a phone you have just set down) listens for 40 seconds, keeps the spot, and teaches the
  room it is in from the same visit. From all the known distances Bermuda works out the home's fade rate, each
  proxy's correction and each device's strength at 1 m, shows them beside the present settings with the error
  before and after, and saves them when you say so: the guided 1 m / 3 m calibration is no longer the only way.
* **A scanned floor plan can be uploaded.** Configure → Map → Scanned floor plan has a file picker, so the FML
  export no longer has to be copied into a folder on the Home Assistant machine first; `bermuda.set_map_walls`
  takes the file's text as `content` (with a `name`) for the same reason. Bermuda keeps its own copy, out of
  reach of the `www` folder's public address, and removes it with the scanned plan. Naming a file by its path
  works as before.

## [0.5.0] (2026-12-08)

### Added

* **A map for each floor.** A home with proxies on more than one floor gets a **Map: _floor_** image entity per
  floor beside the whole-house map. Each shows only the devices whose room is on that floor; the proxies on other
  floors are drawn faintly, with their floor after their name.
* **A floor plan image for each floor** (Configure → Map → Floor plan image for one floor's map, or the new
  `floor` field of `bermuda.set_map_background`). All floors share one set of coordinates; a picture's `x` and
  `y` line it up with the others.
* **Scanned floor plans.** Bermuda reads the FML export of a room-scanning app (RoomScan LiDAR, magicplan,
  Floorplanner) and draws the walls, doors, windows and room names on each floor's map, to scale, in light or
  dark (Configure → Map → Scanned floor plan, or `bermuda.set_map_walls`). One file holds every floor; each
  scanned floor is paired with a Home Assistant floor by its room names, or by hand, and can be moved to line up
  with the others. A scanned floor gets its map before any proxy is known on it.
* **The height between floors is a setting** (Configure → Map → Height between floors, or
  `bermuda.set_map_floor_height`). It was fixed at 2.8 m, which stays the default.
* Configure → Map lists each floor with its level and floor plan, and says so when a floor has no level set, since
  without one the height between floors cannot be taken out of distances.
* `bermuda.map` also returns `floors` (each with its level, where its plan image sits, and the scanned floor and
  rooms drawn on it), `floor_height`, and a `floor_id` for every proxy and device.

### Changed

* The floor plan menu entry is now "Floor plan image for the whole-house map". Its setting and the whole-house
  map are unchanged.

### Fixed

* **A proxy moved to another room in Home Assistant is in that room at once.** Bermuda only read a proxy's room
  when the proxy first appeared, so a changed room (or name) took a restart to show, and devices near the proxy
  stayed in its old room until then.

## [0.4.3] (2026-12-07)

### Fixed

* A device whose side of a row of proxies is unknown no longer jumps to a proxy when that proxy is the only one
  to hear it for a moment (a side effect of 0.4.2). Both of its possible places are now followed from fix to fix,
  and it is put on one side only when the readings make that side clearly the better fit.

## [0.4.2] (2026-12-07)

### Fixed

* A device heard only by proxies in a row no longer settles on one side of the row by chance after a few
  updates. Its position stays on the row, with a radius reaching both sides, until a proxy off the row hears
  it and settles the question. `bermuda.map` marks such positions with `either_side`.

## [0.4.1] (2026-12-07)

### Fixed

* The link from a Google Find Hub tag to its Google device is built the way Home Assistant 2026.12 expects
  (device info is no longer a plain dictionary there). 0.4.0 still worked, through a path Home Assistant keeps
  for older integrations.

## [0.4.0] (2026-12-07)

### Added

* **Your floor plan behind the map.** Give a PNG or JPEG and its real-life width (Configure → Map → Floor plan
  image, or `bermuda.set_map_background`) and the map is drawn on it.
* **Configure → Map**: see what has been measured, pin proxies by typing `x, y` for each, mirror the plan, add a
  floor plan, and forget distances after moving a proxy, all without writing YAML.
* Meter marks along the top and left edges of the map picture, to read places off when pinning.
* Proxies are labeled with their floor when the plan spans more than one.
* `bermuda.where_is` includes the device's position on the map (`position`: x, y and error, in meters).

### Changed

* **Positions admit when two places fit equally well.** With proxies in a row (or only two, or one), the mirror
  image of a position fits the readings just as well. Bermuda now reports the point between the two with a radius
  that reaches both, instead of picking a side. The fit also starts from several points, so it no longer settles
  in a poor answer when the geometry is thin.
* Locating is spread over update cycles (each device every two seconds, within a small time budget), so many
  tracked devices cannot slow the update loop down.
* Names on the map picture have a halo so they stay readable over lines.

### Fixed

* Google Find Hub tags are linked to their Google device in the way current Home Assistant asks for
  (`via_device_id`), which the old way stops working for in 2027.8.
* The integration manifest passes Home Assistant's own validation (hassfest).

## [0.3.0] (2026-12-07)

### Added

* **The map.** Bermuda measures how far apart the proxies are (from any Bluetooth device sitting beside one),
  lays them out on a plan, and places every tracked device on it with an error radius.
* `image.bermuda_global_map`: the plan as a picture, with positions as attributes.
* Actions `bermuda.map`, `pin_proxy`, `unpin_proxy`, `flip_map` and `reset_map`.

### Changed

* The project is now maintained at negative-video/bermuda-fmdn; documentation and issue links point there.
* Releases are cut by tagging (`scripts/release`); the unused release-please setup is gone.

### Fixed

* Device pickers and prompts show the name you gave a device in Home Assistant rather than Bermuda's own.

## 0.1 to 0.2.7 (2026-10 to 2026-12, by slm020)

* Google Find Hub tags followed as one device across address changes (needs GoogleFindMy-HA).
* The room estimate: every proxy at once, evidence built up over time, doors between rooms, rooms without a
  proxy, door sensors, empty-room evidence from presence sensors, each device's usual loudness per room.
* Room learning for the whole house, with named spots and a Repairs prompt for poorly recognized devices.
* Places (micro-locations) matched for every tracked device.
* Guided distance calibration, and the reworked device picker (add, hide by kind, identify).

## [0.14.3](https://github.com/foXaCe/bermuda/compare/v0.14.2...v0.14.3) (2026-08-31)


### Fixed

* use device registry async_get_devices instead of deprecated devices mapping ([e604b72](https://github.com/foXaCe/bermuda/commit/e604b72de085e0734177c3e2c48910af13dcde12))

## [0.14.2](https://github.com/foXaCe/bermuda/compare/v0.14.1...v0.14.2) (2026-08-14)


### Changed

* bound cycle time by skipping dormant-device processing ([#117](https://github.com/foXaCe/bermuda/issues/117)) ([e78a033](https://github.com/foXaCe/bermuda/commit/e78a033cd9aef1512408d4597babd95e626a8d18))

## [0.14.1](https://github.com/foXaCe/bermuda/compare/v0.14.0...v0.14.1) (2026-08-09)


### Changed

* speed up startup via lazy imports and fix configured-device pruning ([5a9869d](https://github.com/foXaCe/bermuda/commit/5a9869d995b0777981f45396da87ddf2d2a41115))

## [0.14.0](https://github.com/foXaCe/bermuda/compare/v0.13.0...v0.14.0) (2026-07-09)


### Features

* adopt BaseScannerEntity for device trackers (HA 2026.6) ([331a82d](https://github.com/foXaCe/bermuda/commit/331a82d155d22566496e5beac70cf24ef19d4f84))


### Bug Fixes

* complete translations across all 6 languages, hassfest-valid fix flow ([017e363](https://github.com/foXaCe/bermuda/commit/017e36394ce7c328310897f1839c63d0bf0a09e2))
* harden external couplings in the bluetooth client path ([948b3ef](https://github.com/foXaCe/bermuda/commit/948b3ef31f0f99eb709b860b80f720bbeddbae25))

## [0.13.0](https://github.com/foXaCe/bermuda/compare/v0.12.0...v0.13.0) (2026-07-05)


### Features

* recognize BLE item-trackers by signature + scan refresh button ([#88](https://github.com/foXaCe/bermuda/issues/88)) ([de5d5d4](https://github.com/foXaCe/bermuda/commit/de5d5d4f13de1673d024ea3e0be4197f56bfa28b))

## [0.12.0](https://github.com/foXaCe/bermuda/compare/v0.11.1...v0.12.0) (2026-07-05)


### Features

* nearby-devices discovery — scanner sensor + one-click scan button ([#86](https://github.com/foXaCe/bermuda/issues/86)) ([518cc3f](https://github.com/foXaCe/bermuda/commit/518cc3f8852ff7fa2be0909fc92e77d1f5204d71))

## [0.11.1](https://github.com/foXaCe/bermuda/compare/v0.11.0...v0.11.1) (2026-07-05)


### Bug Fixes

* **ci:** build and attach the HACS zip asset from the release-please run ([c6d6828](https://github.com/foXaCe/bermuda/commit/c6d6828fa110cdef12ae169eb85ccee24b8fa445))
* debounce weak-signal 'Unknown' area and localize it ([#82](https://github.com/foXaCe/bermuda/issues/82)) ([d96107a](https://github.com/foXaCe/bermuda/commit/d96107a1421c65a22e523706c6de2a2e67908aae))

## [0.11.0](https://github.com/foXaCe/bermuda/compare/v0.10.0...v0.11.0) (2026-07-02)


### Features

* integration overhaul — HA 2026.8 readiness, 99.5% coverage, strict typing ([#74](https://github.com/foXaCe/bermuda/issues/74)) ([a909565](https://github.com/foXaCe/bermuda/commit/a9095656c4865952a47d425f91c9702e3f4ccc86))

## [Unreleased]

### Changed
- The coordinator now passes `config_entry` explicitly to `DataUpdateCoordinator` (required from HA 2026.8) and entry setup uses `async_config_entry_first_refresh()` instead of a manual refresh-and-check
- The bluetooth discovery step no longer requests a reload on unique-id updates (`reload_on_update=False`) — reloading is owned by the entry's update listener, combining both is deprecated since HA 2026.6
- Entity base classes are now generically typed (`CoordinatorEntity[BermudaDataUpdateCoordinator]`) and return typed `DeviceInfo`
- All function signatures are now fully type-annotated (194 additions); the `ANN` ruff rules are re-enabled so typing regressions fail lint
- **Perf (fork deviation, documented in `const.py`):** the update cycle no longer runs the distance smoothing (`calculate_data`) over every discovered device each ~1 s. Only devices that are actually relevant are processed: anything seen on the air that cycle, plus tracked devices, scanners, metadevices, metadevice sources and configured-but-unseen devices. Dormant untracked noise (the MACs the proxies see once and never again) is skipped entirely. Benchmarked on a 617-device population (13 tracked + 600 dormant): Phase 3 dropped from 2.33 ms to 0.12 ms per cycle (~19x)
- **Perf (fork deviation, documented in `const.py`):** `PRUNE_TIME_DEFAULT` lowered from 86400 s (24 h) to 7200 s (2 h) — an untracked static MAC that is never a metadevice source is pure noise, so retaining it for a day only grows the per-cycle passes and memory. Configured devices, scanners, metadevices and metadevice sources are still protected by dedicated pruning keepers; IRK/Private-BLE timeouts are unchanged. `PRUNE_MAX_COUNT` lowered from 1000 to 500 for the same domestic-scale reasoning (no effect on trilateration — pruned entries are non-tracked noise only)
- The update cycle now records a per-phase timing breakdown (`coordinator.cycle_stats`), logs it on every cycle at DEBUG and alongside the existing WARNING/ERROR when a cycle is slow, and exposes it in diagnostics — so where cycle time actually goes is measurable on a live instance

### Fixed
- The coverage gate declared in `pyproject.toml` never applied because a stray `pytest.ini` silently overrode it — `pytest.ini` is removed, pytest config is consolidated in `pyproject.toml` and the gate (≥ 95 %) is now enforced locally and in CI

### Removed
- Dead code: 7 unused option-flow UI strings (en+fr) from the removed per-device calibration table, orphaned commented-out coordinator code, and config-flow blueprint leftovers

### Tests
- 124 new tests (584 total); coverage raised from 93 % to 99.5 % — the `test-coverage` quality-scale rule (> 95 %) is now met

## [0.10.0] - 2026-06-18

### Security
- Personal device names (user-set names and BLE `local_name`s such as "Jan's iPhone") are now redacted in the `dump_devices` output and diagnostics — the address-only redactor never washed them
- A bare 32-hex run (an IRK key or iBeacon UUID with no separators) is now masked by a generic fallback, so an IRK can no longer slip through even when it is not a top-level device entry
- IRK key material is truncated in the remaining DEBUG/ERROR logs (resolver error paths and private-BLE callback registration), so pasting logs into an issue no longer discloses the full key
- A centralized logging filter now masks any standalone 32-hex secret (e.g. a full IRK) in *every* log record — a safety net behind the targeted truncations above (ported from philbert/ble-trilateration)

### Added
- **Enroll a private device by IRK.** A guided front-end to Home Assistant's `private_ble_device` integration so an iPhone, Apple Watch or other privacy device can be tracked by its Identity Resolving Key — exposed both as an options-menu step (**Configure → Enroll a private device (IRK)**, with an in-form guide on extracting the IRK from the iOS Keychain "Remote IRK" field or Android `bt_config.conf`) and a `bermuda.enroll_private_device` service (`irk` + optional `name`). The pasted key (hex or iOS base64) is validated and handed to `private_ble_device`, which stays the single source of truth for the 16-byte / in-range checks; Bermuda then tracks the resulting metadevice automatically. This is the architecturally honest analogue of ESPresense's pairing-based enrollment: Bermuda's Bluetooth proxies are passive scanners and cannot bond to harvest an IRK the way ESPresense firmware does, so the HA-native path (resolve a known IRK) is used instead. New `private_enroll.py`.
- **ESPresense-style device tracking.** Every device now carries a `category` fingerprint (iBeacon / IRK / vendor — Apple, Garmin, Samsung, Google, Amazfit, Microsoft / named / random / public), so you can **track whole categories at once** ("track all iBeacons", "track all named devices") via a multi-select in the device step, plus an **exclusion denylist** — instead of ticking each address (a device is tracked if explicitly selected *or* its category is selected, *and* it is not excluded). Per-device **enrollment** is a new config subentry: pick a discovered device and give it its own name, reference power (rssi@1m) and away timeout — the subentry is authoritative at startup (the per-device `ref_power` number entity stays for live, in-session tweaks), the name slots into `make_name` below an explicit Home Assistant rename, and the timeout overrides the global one per device. New `BermudaDevice.category` + curated `VENDOR_CATEGORIES`; `CONF_TRACK_CATEGORIES` / `CONF_EXCLUDE_DEVICES`; a `device` config subentry flow. Inspired by ESPresense.
- **Mobility-aware area resolution** (ported/adapted from philbert/ble-trilateration): each tracked device gets a `Mobility Type` select (moving/stationary) that tunes the RSSI conditioning and area-switch hysteresis. RSSI is now robustly conditioned (MAD outlier clamp + mobility-aware EMA) before distance is computed, area arbitration is score-based with an adaptive fast/slow-lane hysteresis (a clear winner switches at once; a marginal one must persist via dwell or a recent majority), and when the evidence is weak or sustained-ambiguous the area is reported as the explicit **`Unknown`** (distinct from `not_home`). New `select.py` platform; the area-selection internals moved to a stateful, fully-tested rewrite of `trilateration.py` (`distance_filter.median_abs_deviation` extracted as a pure helper). Thanks @philbert.
- **Micro-locations (sub-area RF fingerprinting) + an MCP-friendly service/intent API** (ported and adapted from belikh/bermuda2): name and calibrate spots by example ("my keys are on the key hook") and Bermuda reports `Key hook` vs `Sidetable drawer` as a `Micro-location` sensor and an attribute on the Area sensor — finer than the nearest-scanner Area, and purely additive (the Area logic is unchanged). Reachable without the options menu via services (`bermuda.calibrate_location`, `where_is`, `list_locations`, `remove_location`, `rename_location`, `track_device`, `untrack_device`, `set_global_calibration`, `set_scanner_offset`, `get_config`) and voice/Assist intents (`BermudaCalibrateLocation`, `BermudaWhereIs`, `BermudaListLocations`), so MCP clients, automations and the conversation agent can configure and query it. New `location_fingerprints.py` (pure engine + `Store`-backed persistence), `coordinator_microlocation.py` (coordinator mixin), `intents.py`; full FR translations. Thanks @belikh and @agittins.
- **Area presence-entity overrides** (ported/adapted from knoop7/bermuda-intent): configure Home Assistant entities (motion, occupancy, contact, ...) whose area, while the entity is *on*, competes with BLE at a per-entity "virtual distance" — a triggered presence sensor can reinforce or override the BLE-derived area (smaller distance = stronger override), and can also resolve an otherwise `Unknown`/`not_home` device. Configured via a new two-step **Area Presence Entities** options wizard (entities + global default, then per-entity distances grouped by area); applied as a post-pass over the score-based area result, so it composes with the mobility-aware arbitration. New `area_entity.py` manager + `device.apply_area_override()`. Thanks @knoop7. (knoop7's AI intents — including an arbitrary-code-execution `BermudaExecute` — were deliberately **not** ported, on security grounds.)
- **InPlay IN100 / DFRobot Fermion telemetry** (ported/adapted from kamilzierke/bermuda): when a tracked device broadcasts the InPlay manufacturer payload (company id `0x0505`), Bermuda decodes its 5-byte telemetry block and exposes **supply voltage (VCC)**, **temperature** and an **ADC voltage** as sensors. Unlike the source fork, the three sensors are **created only for devices actually detected as IN100** (gated by a dedicated `SIGNAL_DEVICE_IN100_NEW` dispatch + a `create_in100_done` flag), so ordinary BLE devices are never cluttered with empty telemetry entities. New `BermudaDevice._parse_in100_telemetry` + `BermudaSensorIn100{Vcc,Temperature,AdcVoltage}` with EN/FR names. Thanks @kamilzierke.
- `system_health.py`: surfaces proxy/device counts on the System Health page
- Per-scanner distance sensors now expose `available` and go unavailable when their proxy leaves the roster
- The nearest-scanner sensor exposes the scanner's Home Assistant `entity_id` as a `scanner_entity_id` attribute, so automations can reach the scanner device's labels/attributes (ported from upstream #374, thanks @ashabala)
- `quality_scale.yaml`: a self-assessment / roadmap toward the Home Assistant Quality Scale (manifest tier declaration deferred pending `hassfest` validation)

### Fixed
- Area selection no longer raises `ValueError` (`min([])`) and aborts the whole cycle when the incumbent scanner has a populated distance but an empty interval history (reachable via metadevice `set_ref_power` propagation)
- Demoting a scanner that is not in the roster can no longer raise `KeyError` and abort the scanner rebuild (`set.discard` instead of `set.remove`)
- Stale-device pruning subtracts metadevice "keepers" *before* computing the quota shortfall, so the over-quota backstop prunes enough instead of silently under-pruning exactly when it matters (busy area / BLE-MAC churn)
- BLE address-type classification uses the correct top-two-bits test (`>> 2 == 0b01`), shared between the IRK manager and the device model; static-random addresses (first nibble C–F) are no longer misclassified as resolvable-format
- Global options are bounds-checked (`vol.Range`): attenuation can no longer be 0 (division by zero in the distance model), and update interval / smoothing samples / velocity / radius can no longer be zero or negative and destabilize the loops
- The options device selector tolerates a malformed (hand-edited) config carrying a non-string entry instead of crashing the flow
- A single not-yet-ready Bluetooth proxy no longer blocks per-scanner distance entities for every other proxy — only that proxy is skipped until it reports its wifi MAC (unique_ids unchanged)
- Corrected a copy-pasted log message in `device_tracker_created` and several `%2f` → `%.2f` format strings
- The area/floor/scanner text sensors no longer carry an inert custom `device_class`, so their state changes now appear in the Home Assistant logbook/history (ported from upstream #753, thanks @mdrobnak)

### Changed
- **Config/options flow overhaul.** The options menu is now fully translated (it was a dict of hardcoded English labels); the global options form is grouped into collapsible **sections** (distance model / device tracking / RSSI smoothing); device selection is a single searchable selector instead of ~200 lines of hand-rolled pagination + text filter; and **per-scanner RSSI calibration moved to a config subentry flow** (add/edit/remove one offset per scanner) with a `v1 → v2` entry migration (`options[rssi_offsets]` → subentries, mirrored back at runtime so the advert read-path is unchanged). Removed the `_ugly_token_hack` and the hand-built calibration result tables. `options_flow.py` 772 → 357 lines. FR + EN fully translated; el/nb/nl/pt fall back to English for the reworked strings
- Area arbitration is now RSSI-score-based with adaptive, mobility-aware hysteresis (replacing the "closest scanner wins + percentage-difference" race), and can report the explicit `Unknown` area — see the mobility-aware entry under Added. This changes which area a device reports in marginal/ambiguous cases; the `unique_id`s of existing entities are unchanged
- Point integration metadata (manifest `codeowners`/`documentation`/`issue_tracker`, the startup banner and the config-flow help URLs) at the `foXaCe/bermuda` fork
- The Area Switch Reason sensor now shows the concise switch reason as its state, with the full `AreaTests` dump moved to a `diagnostic` attribute (ported from upstream #753, thanks @mdrobnak)

### Removed
- Dead commented-out code (a `button_created` plumbing stub and its unused `create_button_done` flag, an obsolete `async_call_update_entry`, and stale entity-property blocks in `number.py`/`entity.py`/`sensor.py`) and a stale `pylint: disable`
- Fixed the `ADRESS_NOT_EVALUATED` typo (now `ADDRESS_NOT_EVALUATED`)

### Tests
- 116 new tests (325 → 441) covering: human-name and 32-hex IRK redaction, the `min([])` guard, the pruning quota/keeper ordering, the address-type bit logic, `scanner_list_del` idempotency, global-option bounds validation, `system_health`, per-scanner `available`, the `scanner_entity_id` attribute, the area-sensor logbook fix, the concise area-switch reason, the full micro-location engine/services/intents/sensors, the area presence-entity manager + override logic + two-step options wizard, and the IN100 telemetry decode (incl. signed temperature, short/stale payloads) + gated sensor creation (unit + end-to-end). Coverage rises to 94% (`location_fingerprints.py` 100%; `area_entity.py` 98%; `options_flow.py` 99%; `sensor.py`/`sensor_entities.py` 98%; `pruning.py` 72% → 82%). Also pinned the trilateration characterization tests' clock so a slow suite can't age their adverts out (a pre-existing flake).

## [0.9.4] - 2026-06-03

### Fixed
- Per-call rate-limit interval no longer mutates the entity's configured default (a one-off interval used to persist for every later read)
- Remove a dead OUI→manufacturer lookup that could never match (the Bluetooth SIG tables are keyed by 16-bit company IDs, not 24-bit OUI prefixes)
- **Security:** IRK cryptographic key material no longer leaks into diagnostics — keys are shown as stable labels (`IRK_0`…) instead of their raw hex value (the MAC-only redactor never washed them)
- Update bookkeeping stamps now advance even if an update cycle raises, so a failed cycle no longer makes every incoming advert spawn a redundant background update or defeat the skip-already-processed optimization; the advert-triggered path now records `last_update_success` too
- Options-flow scanner calibration no longer crashes the flow when the free-form scanner-info editor has a missing key or a non-numeric value (defaults safely)
- Stale-device pruning no longer drops a user-tracked device or a scanner just because it is a stale, non-most-recent metadevice source, nor a source that another metadevice still keeps as its most-recent
- Parse the large (~192KB) manufacturer YAML off the event loop (`async_add_executor_job`) instead of blocking it
- Restored `area_last_seen` no longer turns a `None` into the literal string `"None"`
- `peak_retreat_velocity` guards against `None` entries in the distance/stamp history (consistent with the rest of the smoothing module)
- `get_scanner` picks the most-recent matching advert deterministically even when a matched advert has a zero/None stamp
- Options flow: a configured device that is no longer being discovered is now still offered (labeled "(saved)") in the device selector, instead of silently disappearing — saving the form previously dropped it from the tracked devices
- IRK: a non-resolvable-format address is now classified `NOT_RESOLVABLE_ADDRESS` instead of being masked as `NO_KNOWN_IRK_MATCH` by the post-loop fallback (avoids needlessly re-testing it)
- Remove an unused `_timestamp_cutoff` variable in the advert-gather path

### Changed
- Type the coordinator as `DataUpdateCoordinator[None]`
- Isolate the private bluetooth-manager API behind a single guarded method and switch scanner enumeration to the public `bluetooth.async_current_scanners()` API, so a future Home Assistant change degrades diagnostics gracefully instead of breaking integration load
- Extract the distance-smoothing math into a pure, unit-tested `distance_filter` module
- Extract the area-selection (trilateration) race into a dedicated `trilateration` module
- Extract Bluetooth manufacturer-id loading/lookup into a `manufacturers` module
- Extract MAC redaction into a `redaction` module and stale-device pruning into a `pruning` module
- Move the options/calibration flow into `options_flow.py` (config_flow.py 792 → 83 lines)
- Split `sensor.py` (580 → 171 lines) into `sensor_entities.py` (per-device) and `sensor_global.py` (hub-wide), keeping `sensor.py` as the platform entry point
- Decompose the coordinator god-object from ~1684 to ~1230 lines across the above modules
- Centralize experience-tuned constants (area hysteresis thresholds, distance-smoothing timing) in `const.py`
- Fix the diagnostics module docstring (was "WLED")
- French translations: typographic polish (non-breaking spaces before units and double punctuation, em dashes), reference the submit button as « Valider » (its actual HA French label), `AREA`→`ZONE` wording consistency, and a faux-ami fix (`retourner`→`renvoyer`)
- Log the startup banner once per Home Assistant process instead of on every entry setup/reload

### Removed
- Dead code: unused `DOMAIN_DATA` and `DOCS` constants, stale `binary_sensor`/`switch` bytecode, never-enabled verbose area logging, and the legacy flake8/isort config superseded by ruff

### Tests
- Add a `unique_id` regression snapshot pinning every entity `unique_id`, device-registry identity, translation-key mapping and the device-removal suffix handling
- Add characterization tests for distance smoothing and area selection (behavior frozen before refactor)
- Add a comprehensive test suite across coordinator, config flow, devices, IRK, entities, redaction, manufacturers and helpers — raising coverage from 48% to 93% (29 → 325 tests)

### Docs
- Add `ARCHITECTURE.md`

### Dependencies
- Bump the Home Assistant requirement to >= 2026.5.4
- Bump ruff to 0.15.15, black to 26.5.1, pip to >= 26.1.2
- Bump release-drafter to 7.3.1 and softprops/action-gh-release to 3.0.0

## [0.9.3] - 2026-05-31

### Fixed
- Prevent `KeyError` aborting the update cycle when the device pruner queued the same address twice (a stale IRK source matching the per-device pruning criteria)

### Changed
- Release workflow now triggers on `v*` tag pushes and publishes the GitHub release itself, so tagging is enough to ship

## [0.9.2] - 2026-05-17

### Fixed
- Propagate naming, manufacturer and beacon fields from source devices to metadevices (the previous dict-iteration path never ran)
- Reference-power calibration changes now refresh sensors immediately (the cache-busting window was never triggered)
- Per-scanner range sensors now expose their `area_id` / `area_name` attributes
- `redact_data` fully redacts strings containing multiple addresses, and keeps the original casing when nothing is redacted
- Guard against a missing RSSI value in the advert raw-distance calculation
- Add the missing `not_loaded` translation raised by the `dump_devices` service when no entry is loaded
- Advert-triggered updates now run as a config-entry-bound background task, canceled cleanly on unload
- Align the `services.yaml` `configured_devices` default with the code

### Changed
- Migrate the options flow off the deprecated `OptionsFlowWithConfigEntry`
- Update bundled GitHub Actions and Python dependencies (Dependabot)
- Align CI with Home Assistant 2026.5 (Python 3.14, `serialx`, `aioesphomeapi`, stricter test teardown)
- Remove unused stub platforms and dead code

## [0.9.1] - 2026-02-13

### Fixed
- Prevent event loop blocking in update cycle by making `_async_update_data_internal()` truly async with yield points (`asyncio.sleep(0)`) between heavy processing phases and every 20 devices in the calculate loop
- `async_handle_advert` callback now schedules update via `async_create_task` instead of blocking the event loop
- Add cycle duration monitoring (warning >500ms, error >2s) to detect slow update cycles

## [0.9.0] - 2026-02-13

### Added
- Complete translation system with French (fr) support for all config/options flow strings
- `strings.json` as translation source of truth
- `icons.json` for entity and service icon translations (Gold Quality Scale rule)
- Dynamic UI text translations (EN/FR) for options flow tables and descriptions

### Changed
- Replace hardcoded English text in options flow with translation system
- Move dynamic description texts to inline dict (hassfest schema compliance)
- Use `{github_url}` placeholder instead of hardcoded URL in config step
- Add `PARALLEL_UPDATES = 0` to sensor, device_tracker, and number platforms (Silver rule)
- Use `@dataclass(slots=True)` on BermudaData for memory optimization
- Add French words to codespell ignore list
- Clean up excessive debug logging across codebase

### Fixed
- `sensor.py`: Use `_attr_translation_key` instead of `self.name` for i18n-safe comparisons
- `config_flow.py`: Use proper error dict pattern for scanner record errors
- `test_bermuda_advert.py`: Fix fixture options using wrong key names for constants
- CI: Remove invalid `options.description_text` section from translation files (hassfest)

### Dependencies
- Bump actions/checkout from 4 to 6
- Bump actions/setup-python from 5.6.0 to 6.2.0
- Bump softprops/action-gh-release from 2.3.2 to 2.5.0
- Bump release-drafter/release-drafter from 6.1.0 to 6.2.0
- Bump sigstore/gh-action-sigstore-python from 3.0.1 to 3.2.0
- Bump ruff from 0.12.7 to 0.15.0
- Bump colorlog from 6.9.0 to 6.10.1
- Bump pre-commit from 4.2.0 to 4.5.1
- Bump black from 25.1.0 to 26.1.0
- Bump pip from 25.2 to 26.0.1
- Bump reorder-python-imports in workflows
