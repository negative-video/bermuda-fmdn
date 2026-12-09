<p align="center"><img src="img/logo@2x.png" alt="Bermuda" width="320"></p>

# Bermuda BLE

**Room presence, named places and a live map for Bluetooth devices in [Home Assistant](https://www.home-assistant.io/),
using the Bluetooth proxies you already have.**

[![Open this repository in the Home Assistant Marketplace (HACS)](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=negative-video&repository=bermuda-fmdn&category=Integration)

[![Minimum Home Assistant version][ha-badge]][ha-min] [![License][license-badge]](LICENSE) [![Custom repository][hacs-badge]](#install)

Bermuda listens to the Bluetooth adverts your [ESPHome proxies](https://esphome.io/components/bluetooth_proxy.html),
Shelly devices and USB adaptors already pass to Home Assistant, and works out where each phone, watch, tag or
beacon is. Everything is calculated locally: no cloud, no extra hardware, no network requests.

> [!WARNING]
> This is an unofficial fork of [Bermuda](https://github.com/agittins/bermuda), and most of what it adds was written
> with AI assistants. It has a large test suite but few users. It comes as is, with no support and no guarantees.
> Take a backup before you install it. It uses the same `bermuda` domain as the original, so it **replaces** any
> other Bermuda rather than running beside it.

## What you get

| | |
|---|---|
| **Rooms** | Each tracked device gets an Area sensor that says which room it is in, plus distance, floor and a home/away `device_tracker` you can attach to a Person. |
| **[The map](#the-map)** | Bermuda works out where your proxies are relative to each other and draws every tracked device on that plan, on top of your own floor plan image or the walls from a room-scanning app if you give it one, with a circle showing how far off it may be. A home with several floors gets a map for each floor, and the **Bermuda Map** page in the sidebar lets you drag proxies and devices to where they really are. |
| **[Places](#places)** | Name a spot ("Key hook", "Sofa") once with any device; every tracked device is then recognized there. Ask Assist "where are my keys?". |
| **[Room learning](#room-learning)** | Teach a room that keeps getting confused with its neighbor, once, with any phone. Works for rooms that have no proxy at all. |
| **[Find Hub tags](#google-find-hub-tags)** | Google Find Hub tags and phones, which change their address every few minutes, are followed as one device. |
| **[Calibration without a tape measure](#known-places)** | Drop a TV, a relay or a phone on the map where it really is, and Bermuda works out the distance settings from what the proxies hear of it. Or the [guided way](#calibrating-distances): hold a phone at 1 m and 3 m. |
| **[A device picker that scales](#choosing-what-to-track)** | Tick boxes, devices labeled with what they are and how far away, and whole kinds hidden at once. |

<p align="center"><img src="img/map-example.svg" alt="Example of the Bermuda map on a floor plan: four proxies and four tracked devices, each with an error circle" width="640"></p>

## Contents

- [What you need](#what-you-need) · [Install](#install) · [First steps](#first-steps)
- Features: [Rooms](#rooms) · [The map](#the-map) · [Places](#places) · [Room learning](#room-learning) ·
  [Google Find Hub tags](#google-find-hub-tags) · [Choosing what to track](#choosing-what-to-track) ·
  [Calibrating distances](#calibrating-distances)
- Reference: [Entities](#entities) · [Actions](#actions) · [Settings](#settings) · [Example automations](#example-automations)
- [Limits](#limits) · [Troubleshooting](#troubleshooting) · [Where this fork comes from](#where-this-fork-comes-from) ·
  [Contributing](#contributing)

## What you need

- **Home Assistant** ![Minimum Home Assistant version][ha-badge] or newer.
- **Bluetooth receivers** that feed Home Assistant's Bluetooth integration. Any mix of:
  - ESPHome devices with `bluetooth_proxy` enabled (the best option);
  - Shelly Plus / Gen2 or later devices with Bluetooth proxying switched on;
  - a USB Bluetooth adaptor on the Home Assistant machine (works, but it does not timestamp adverts, so distances
    are coarser).
- **Each proxy assigned to an Area** in Home Assistant. Assigning Areas to floors helps too.
- **Something to track**: phones, watches, tags, beacons, thermometers. See [what can be tracked](#what-can-be-tracked).

One proxy per room you care about gives good room presence. The map needs three or more proxies around a spot
before it means much.

## Install

This fork is not in the Marketplace's default list (searching for "Bermuda" finds the original). Add it as a
custom repository:

1. Remove any other Bermuda (agittins, foXaCe or slm020) from the Marketplace first. Your settings, places and
   learned rooms are kept: Home Assistant stores them, not the Marketplace.
2. Click the button at the top of this page, or open the Marketplace (HACS), choose **Custom repositories** from
   the three-dot menu, and add `https://github.com/negative-video/bermuda-fmdn` as an **Integration**.
3. Download **Bermuda BLE** and restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration**, search for **Bermuda** and confirm. There is
   nothing to fill in.

<details>
<summary>Manual install</summary>

Copy the `custom_components/bermuda` folder from this repository into the `custom_components` folder of your Home
Assistant configuration (create it if it does not exist), restart, then add the integration as in step 4.

</details>

**To remove it:** delete the integration under Settings → Devices & services, then remove it from the
Marketplace and restart.

## First steps

Everything is under **Settings → Devices & services → Bermuda → Configure**.

1. **Add devices.** Nearby devices are listed strongest first, so yours are near the top. Tick the ones to track.
   Each gets its own device page with sensors.
2. **Track a phone.** iPhones, Apple Watches and most Android phones change their Bluetooth address every few
   minutes. To follow one, either enter its key (**Settings → Enroll a phone by key**, which sets up Home
   Assistant's [Private BLE Device](https://www.home-assistant.io/integrations/private_ble_device/)), or on
   Android turn on the Companion app's **BLE Transmitter** and add the iBeacon it sends.
3. **Calibrate distances** (two minutes with a phone, see [below](#calibrating-distances)). Rooms work without it,
   but distances and the map are only as good as the calibration.
4. **Put the map on a dashboard**: add a *Picture entity* card for `image.bermuda_global_map`.
5. **If you have a scan of your home**, [load it](#a-scanned-floor-plan), open **Bermuda Map** in the sidebar and
   drag each proxy to where it is on the plan. Then drop a few devices at [known places](#known-places): that
   calibrates distances too, so step 3 can be skipped.

## Rooms

A device is placed in the Area of the proxy that hears it best, with smoothing so it does not flicker:

- Signal strength is smoothed, turned into a distance, and the nearest proxy's Area wins. A change of room has
  to hold for a moment before it is shown, and each device has a **Mobility type** (moving or stationary) that
  sets how patient that is.
- On top of that, a **room estimate** looks at every proxy at once and builds up evidence over a few seconds, so
  one noisy reading cannot move a device. It is what keeps quiet tags (which reach every proxy weakly) from
  flipping between rooms, and it uses whatever you have taught it in [Room learning](#room-learning).

Things you can tell it, all optional, under **Configure → Settings**:

- **Doors between rooms.** Tick the pairs of rooms you can walk straight between. Devices then move through doors
  rather than jumping through walls, and a room without a proxy (a hallway, a garden) can be recognized once
  trained. On the next screen you can give such a room a door sensor: a device is then only moved into that room
  while the door is open or was open in the last two minutes.
- **Presence sensors.** Pick motion, occupancy or contact entities whose Area should win while they are on,
  each at a "virtual distance" that competes with the Bluetooth readings.
- **Empty rooms.** Without any setup, a room whose occupancy or presence sensors all report nobody there counts
  against that room. Sensors that mislead (a motion sensor that clears when the dog lies still) can be ignored on
  the door sensors screen.

## The map

The promise in Bermuda's name is a map: signal strengths turned into positions in your home. Upstream never got
there. This fork ships it. It is an addition: rooms are still decided as described above, and the map never
changes a device's Area.

**What you get**

- **`image.bermuda_global_map`**, a picture like the one at the top of this page. Proxies are squares (filled =
  pinned by you, hollow = placed by Bermuda) and each tracked device is a dot inside a circle. The circle is the
  error radius: the device is most likely somewhere inside it. Without a floor plan, dashed lines join the proxies
  whose distance has been measured. The numbers along the top and left edges are meters. The entity's `proxies`
  and `devices` attributes carry the same positions, for cards and templates that want to draw their own.
- **One more map for each floor** (`image.bermuda_global_map_<floor>`) in a home with
  [more than one floor](#more-than-one-floor), showing only the devices on that floor.
- **`bermuda.map`**, the same data as an action response, plus the measured distance and sample count for every
  pair of proxies.
- **The [Bermuda Map page](#the-map-page)** in the sidebar: each floor's plan, live and to scale, with the proxies
  and your devices on it to drag to where they really are. Devices at known places
  [calibrate the distances](#known-places).
- **Configure → Map**, where you add a floor plan, pin proxies by typing and see what has been measured so far.
  Everything on that screen is also an action.

**How the plan is made, without a tape measure**

Whenever any Bluetooth device is within about 1.5 m of proxy A, the distance proxy B measures to that device is,
near enough, the distance from B to A. A phone left on the counter under a proxy, a thermometer on the shelf beside
one, a proxy that itself transmits: each adds samples. Once a pair has 8 samples Bermuda trusts the middle value,
and from the pairs it has it draws the only arrangement that fits. The samples are saved across restarts, and a
device that never moves is sampled less and less often so it cannot drown out the others. Leaving a phone beside
each proxy in turn for a couple of minutes fills the plan in quickly.

These are *radio* distances: a wall or a floor between two proxies makes them look further apart than a tape
measure says. Devices are measured through the same walls, so positions are consistent with the plan, but it is a
sketch of the house as radio sees it, not a survey. Proxies on different floors share the one plan, with the
height between floors taken out of their distances (see [more than one floor](#more-than-one-floor)).

**Your floor plan behind it**

1. Save a picture of your floor plan as a PNG or JPEG of up to 1.5 MB (about 1600 pixels wide is plenty) in the
   `www` folder of your Home Assistant configuration.
2. Open **Configure → Map → Floor plan image**, give it as `/local/your-file.png`, and say how wide the whole
   picture is in real life, in meters. Measure one wall you can see on it and work the width out from there.
3. Pin your proxies where they are on the picture (next section). The meter marks along the edges are there to
   read the places off.

The picture's top-left corner is the plan's (0, 0) unless you move it. With a floor plan the map is always drawn in
light colors, since floor plans are drawn on white. The same thing as an action:

```yaml
action: bermuda.set_map_background
data:
  path: /local/floorplan.png
  width: 12.5              # meters, the whole image
```

<a id="a-scanned-floor-plan"></a>**A scanned floor plan: walls and rooms from a scanning app**

A room-scanning app on a phone with LiDAR measures your rooms as you walk through them. Bermuda reads such an
app's export and draws the walls, doors, windows and room names on each floor's map. It brings its own scale, so
there is no width to work out, and it is drawn in the map's own colors, light or dark.

1. Scan your rooms. Give each room the name its Area has in Home Assistant ("Guest Bedroom"): that is how Bermuda
   tells which floor of the scan is which floor of your home.
2. Export the whole property as **FML** (in RoomScan LiDAR: *FML (standard)*; magicplan and Floorplanner export
   it too).
3. Open **Configure → Map → Scanned floor plan**, upload the file, and check on the next screen that each scanned
   floor is paired with the right floor of your home. Bermuda keeps its own copy of the file; after scanning
   more rooms, export and upload again.

A file that is already on Home Assistant can be named instead of uploaded: one in the `www` folder of your
configuration is `/local/your-home.fml`. (Anything in `www` can be fetched from your Home Assistant without
logging in, which an uploaded file cannot.) The action takes such a path, or the file's text as `content`:

```yaml
action: bermuda.set_map_walls
data:
  path: /local/home.fml    # or  content: "<the FML file's text>"  with  name: home.fml
  floors:                  # only when the pairing by room names is not right
    1st Floor: Main Floor
  offsets:                 # only when the app put a floor apart from the others
    2nd Floor: [1.5, 0]
  rooms:                   # only for rooms whose name in the scan is not your area's name
    2nd Floor:
      Master Bedroom: Bedroom
```

Rooms are matched to your areas by name ("Master-Bath" and "master bath" are the same name). A room the scan calls
something else can be said to be an area with `rooms`: scanned floor, then the room's name and the area's. The room
keeps its scanned name on the drawing; the area is what [a spot in it teaches](#known-places). Leave the area empty
to go by the room's own name again. There is no screen for this yet: it is set with the action.

One file holds every floor. The top-left corner of everything scanned is the plan's (0, 0) when the file is first
imported, and every floor is moved by the same amount, so floors that line up in the scan line up on the maps. Each
scanned floor gets its own map at once, even before a proxy is known there: drag your proxies onto it on the [map
page](#the-map-page). A half-finished scan is fine. Scan more rooms later, export under the same file name, and upload
it again: the pairing, the rooms' areas and any moves you made are kept, and every wall stays where it was drawn, with
your pins and fixed devices still in place. Rooms scanned above or to the left of everything there was are drawn above
or left of (0, 0). A file under another name starts again.

The scan is drawn on the floors' own maps, not on the whole-house map, where the floors lie on top of each other.
A floor can have a picture as well; the walls are then drawn over it.

The walls are more than a drawing. A wall between a device and a proxy weakens the signal as a few more meters of
open room would, and with the scan Bermuda knows which walls are in the way. A device on a scanned floor is placed
by weighing every spot on that floor (squares 0.75 m across, out to 2 m around the scan) against what each proxy
hears, with the walls on the straight line to each proxy counted in. Doors and windows do not count; for a proxy on
another floor, the floor between counts too. Two spots that fit equally well are both shown, as before. How much
one wall and one story cost in your home is worked out from the devices you put at [known places](#known-places),
and what the proxies hear at those places also corrects the map around them: a few spots spread through the
rooms, some of them behind a wall from the nearest proxy, are what it learns from. Until there are enough of
them, the walls are left out and only the shape of the home counts. Known places also tell the map how far
to trust a proxy's level in your home: without them it allows a cautious 8 dB, which on a scanned floor draws
devices near an outside wall toward the middle of the home, so a handful of known places spread through the
rooms is worth doing for the map alone. All of this
is for the map alone. Distances, the distance sensors and the rooms are worked out as they always were, and a
floor without a scan is placed as before. Bermuda takes a device on a scanned floor to be within 2 m of the scan:
one that is really down the garden is drawn at the edge.

<a id="more-than-one-floor"></a>**More than one floor**

Bermuda works positions out on one plan for the whole house: every floor shares the same x and y, so a spot
directly above another has the same coordinates, and a proxy upstairs still helps to place a device downstairs.
What you get per floor is the picture:

- Each floor with a proxy on it gets its own map, named **Map: _floor_**. It shows the devices whose room is on
  that floor. The proxies on other floors are drawn faintly, with their floor after their name, because they
  helped to place what you see.
- Each floor's map can have its own floor plan image: **Configure → Map → Floor plan image for one floor's map**,
  or the `floor` field of the action. If the pictures of two floors do not start at the same corner of the house,
  say where this one's left and top edges are (`x`, `y`) so that they line up; the faint proxies from the other
  floor show whether they do.
- The whole-house **Map** is still there and still draws every floor on top of each other.

```yaml
action: bermuda.set_map_background
data:
  floor: Upstairs          # leave out for the whole-house map
  path: /local/upstairs.png
  width: 12.5
```

Two things Bermuda needs from you:

- **A level on every floor** (Settings → Areas, labels & zones → edit the floor). The level is how Bermuda
  knows that two floors are one or two stories apart. Without it, distances measured between floors are used as
  if they were on the same floor.
- **The height between floors**, if yours is not about 2.8 m: **Configure → Map → Height between floors**, or
  `bermuda.set_map_floor_height`. Measure from one floor's surface to the next floor's surface.

Which floor a device is on comes from its room, not from the map: Bluetooth signal strength cannot tell heights
apart reliably, so the room logic decides the floor and the map places the device on it. A device whose room has
no floor appears on the whole-house map only. A home with a single floor has no per-floor map unless you give
that floor a plan image of its own.

<a id="the-map-page"></a>**The map page: drag the proxies into place**

**Bermuda Map** in Home Assistant's sidebar shows one floor at a time (the tabs at the top), with its scanned
plan, the located devices and a list of the floor's proxies and your tracked devices beside it. The grid is true to
the scan's scale: a line every meter with half meters between (or every five feet with single feet between; the
**Meters / Feet** button switches, and starts out as Home Assistant's own unit system), rulers along the top and the
left edge, and a scale bar in the corner.

- **Place a proxy** by dragging it from the list onto the plan, to the spot where it really is. Drag it again to
  adjust: guide lines and its x and y in meters follow the pointer. For the last few centimeters, type the
  numbers in the list. **Unpin** hands the proxy back to Bermuda's own estimate.
- **Line up floors** (when more than one floor is scanned) draws the floor below in dashed outline. Drag this
  floor's plan until the stairwell or the outer walls sit on top of each other. The proxies pinned on the floor
  move with it.
- Scroll to zoom, drag the background to move around, **Fit** to see the whole floor again.

Every drop is saved at once, as the same [pins](#pins) and scanned-floor offsets the actions set, and the map
entities follow without Bermuda restarting. Anyone can open the page; only an administrator can move things. A
proxy that is not pinned is drawn on a scanned plan only once two others are, because until then Bermuda's own
layout is not tied to the plan. Even then its place is a guess from what the proxies hear of each other: it is
drawn dashed with a **?**, the list says so at the top, and every position leans on it until you pin it. Pin every
proxy, on every floor.

<a id="known-places"></a>**Known places: calibrating without a tape measure**

Once proxies are pinned, anything whose place you know has a known distance to each of them, and what the proxies
hear of it can be checked against that. Drag a tracked device from the list (or its dot on the plan) to where it
really is, and say which it is:

- **It stays here**, for something that never moves: a TV, a relay in a wall box, a base station. It is drawn as
  a diamond at its place, on every map, and the proxies' readings of it are collected from then on. A dashed line
  to where Bermuda works it out to be shows how far off the map is at that spot. Drag it or type to adjust;
  **Take off** makes it an ordinary device again.
- **It is here now**, for something you have just set down on that spot, such as a phone. Bermuda listens to it
  there for 40 seconds and keeps the result as a *spot*. If the spot is inside a scanned room that is a Home
  Assistant area (by its name, or because [you said which area it is](#a-scanned-floor-plan)), the same visit
  also teaches that area by [room learning](#room-learning), and the listening then lasts as long as the teaching:
  up to five minutes. Uncheck the box if you only want the spot. Either way there is one countdown, and the phone
  can be picked up when it ends. **Stop** after the first 40 seconds keeps the spot and gives up only the room.
  Do this in a few places, near a proxy and far from it, and in each room that gets confused with its neighbor.

A spot keeps which proxies were listening when it was made. A proxy you add or pin later, or one that was offline
that day, has said nothing about the spot, which is not the same as having listened there and heard nothing. The
list then reads *heard by 4 of 7* for that spot, with the missing proxies named when you point at it, and the
spot's ring on the plan is dashed.

Set the device down on one of its own spots again (within a meter of it, on the same floor) and **It is here now**
refreshes that spot, where it would otherwise add one. The proxies that hear the device now replace what they
heard then, a proxy that is new adds its figure, and a proxy that does not hear it this time keeps its old one.
If the visit teaches the room, it teaches the same room spot again, so the room does not end up with two. The
page says beforehand that the spot will be refreshed, and *spot refreshed* when it is done.

The **×** beside a spot forgets it, and with it the room spot it taught, so a spot made in the wrong place leaves
nothing behind. **Forget spots…** above the list does the same for this floor's spots, for all of them, or for
only the ones a pinned proxy is missing from, after saying how many those are. (A spot made before Bermuda kept
which room spot it taught is only taken off the map: forget what it taught with `bermuda.reset_learning`.)

**Distances from known places** at the bottom of the list then shows what all of that says: the fade rate of your
home, a correction for each proxy that hears louder or quieter than the others, and each placed device's own
strength at 1 m, beside what they are now, with how far off Bermuda's distances to those places are before and
after. Only the difference between proxies can be measured, so the proxy in the middle is taken as hearing
normally (between two, the one that leaves your devices at an ordinary strength): a proxy shut in a closet gets
the whole correction, not half of it. A proxy added after the others were calibrated this way is fitted around
them: they keep their corrections and the new one takes all of its own. As soon as those settings would make the distances clearly better, the top of
the list says so. A proxy whose
correction changes by 10 dB or more is pointed out: it hears much better or worse than the others, or something is
not where the map has it. **Use these settings** saves them, exactly as [the guided calibration](#calibrating-distances) would;
Bermuda reloads to take them up, which takes a few seconds. Nothing changes until you press it. As long as a pinned
proxy has no correction yet, a line there names it: a proxy you added later needs known places that it hears
(put the phone down on a few spots again), and then **Use these settings**.

Rooms gain from it too. The [room estimate](#room-learning) compares how loudly each room's proxy hears a device,
in raw signal, because corrections measured by hand proved too rough for that. Corrections worked out from known
places are measured against real distances, so for those proxies the corrected signal is used: without that, a
room whose proxy sits in a closet could never win.

What it can and cannot tell: one device heard by one proxy settles that device's strength and nothing else. A
proxy heard at fewer than three known places keeps the correction it has, and the list names it under **Needs more
known places**: one reading through a wall would otherwise become its correction. The
fade rate only moves once the known distances differ enough to show it and there are several more readings than
settings to work out, which is what a phone set down in several places is for: three fixed devices heard by two
proxies are not enough. Even then it moves only when the readings agree well enough to pin it down, to a rate
clearly different from the one in use: noise alone would otherwise suggest a slightly different rate every time. A wall between a device and a proxy makes it look further away than it is, and no setting takes
that out; a few such readings are weighed down rather than believed. So is a known place right beside a proxy:
there, a pin a hand's width off changes the reading as much as a wall would, so places a few meters away say more. (On [a scanned floor](#a-scanned-floor-plan)
the map does take walls into account, with a wall figure of its own that these settings do not show.) Only pinned proxies count, and only devices
Bermuda tracks can be put down. Spots are kept across restarts; the readings of devices that stay in place are
collected again after one, which takes a minute or two.

<a id="pins"></a>**Pins: making it match your home**

Left to itself the plan does not know which way is north or whether it is mirrored. Pick a corner as (0, 0) (with a
floor plan: its top-left corner), with x to the right and y *down* the page, and tell Bermuda where each proxy
really is. Dragging it there on the [map page](#the-map-page) is the easy way. In **Configure → Map → Pin
proxies** it is one box per proxy, typed as `3.5, 1.2`. As an action:

```yaml
action: bermuda.pin_proxy
data:
  proxy: Kitchen proxy   # name or Bluetooth address
  x: 3.5                 # meters
  y: 1.2
```

| Pins | What they do |
|---|---|
| 1 | Moves the plan so that proxy is where you said. |
| 2 | Also turns and scales it. |
| 3 or more | Also un-mirrors it. |
| every proxy | Nothing is estimated: the plan is exactly what you measured, and the map works right away. |

`bermuda.unpin_proxy` removes a pin (or all of them); so does emptying its box on the screen. `bermuda.flip_map`
(the *Mirror the plan* switch) mirrors the plan when you have fewer than three pins and left and right are swapped.
`bermuda.reset_map` (*Measure again*) forgets the collected distances, for one proxy after you moved it or for all
of them.

**When a proxy is moved.** What a proxy heard belongs to where it was. Drag its pin more than a meter on the
[map page](#the-map-page), or unpin it there, and Bermuda forgets what that proxy measured from its old place: its
figure in every [spot](#known-places) (a spot nothing else heard goes altogether), its readings of the devices
that stay in place, its distances to the other proxies, and what the [trained rooms](#room-learning) heard
through it. A smaller nudge only puts the pin right and forgets nothing; neither does pinning a proxy for the
first time, or moving a whole floor with **Line up floors**. `bermuda.reset_map` with the proxy named forgets the
same: use it after moving a pin with `bermuda.pin_proxy` or on the *Pin proxies* screen, which forget nothing by
themselves.

**How a device is placed**

Each proxy's distance to the device is a ring around that proxy, and the device is where the rings agree best.
A few dB of signal error is a *factor* in distance (a reading of 4 m usually means somewhere from 2.5 to 6.5 m), so
the fit compares ratios rather than meters: near proxies pin the position down and far ones only nudge it. A wall
or a body only ever makes a proxy read too far, so readings that are too far are forgiven more than ones that are
too near. A device that transmits weakly or loudly shifts every proxy by the same factor, which is estimated and
removed when three or more proxies hear it. Each fix leans on the previous one, which removes most of the jitter.

**What to expect**

| Proxies that hear the device | Result |
|---|---|
| Three or more, around it, same floor | Typically within 1 to 3 m. That is the limit of Bluetooth signal strength; comparable projects report the same from ranging alone. |
| Three or more, all in a row | As good along the row; across it Bermuda cannot tell one side from the other. |
| Two | Somewhere along the line between them, with a wide circle. Bermuda cannot tell one side of the line from the other. |
| One | Drawn at the proxy, with a circle as wide as the reading. |

**Kept in its room.** Which room a device is in is decided from more than its distances: what the rooms were
[taught](#room-learning) and which proxy is nearest. Distances alone can land the other side of a wall from that,
or outside the house. On a [scanned floor plan](#a-scanned-floor-plan) a device is therefore drawn inside the room
Bermuda has it in: a position outside that room is moved to the nearest place inside it, so the map and the area
sensor never name different rooms. The map page says when it did that and by how far. A device you placed
(**It stays here**) keeps its worked-out position beside it untouched, since that is there to show how far off the
distances are. A room that is not one of your areas, or a floor without a scan, changes nothing.

When two places fit the readings equally well (the mirror image across a row of proxies), Bermuda draws the device
between them with a circle that reaches both, rather than picking one and being confidently wrong half the time.
Such positions are marked `either_side` in the `bermuda.map` response. Once a proxy off the row has heard the
device and settled which side it is on, it is kept there while it moves.

**A proxy that hears nothing says something too.** A proxy that is listening and does not hear a device is
probably not near it. With two proxies in a row that hear a tag and a third off to one side that does not, the tag
is on the other side, and Bermuda now places it there. It is weak evidence and treated as such: it counts for less
than any real reading, for nothing when the readings disagree among themselves, and only as far as the proxy can be
expected to have heard the device by now, going by how often the proxies that do hear it hear it (see
`bermuda.reception` below). A proxy on another floor, one whose area has
no floor set in Home Assistant, one that heard the device only a moment ago by its own measure, or one that
has gone quiet altogether, is left out. It mostly helps quiet tags; a phone is loud enough to be heard from
anywhere in most homes, so a proxy not hearing it says little about where it is. The `silent` number for a device
in the `bermuda.map` response is how many such proxies were taken into account.

**How often does a proxy really hear a device?** Never every time. A Bluetooth proxy on Wi-Fi has one radio for
both, and listens for adverts only while Wi-Fi is not using it. A phone advertises many times a second, so that hardly
matters. A Google Find Hub tag advertises every two seconds, and a proxy that catches one advert in five hears it
about once in ten seconds, too rarely to place it well. The `bermuda.reception` action shows, for each tracked
device and each proxy, how many times the proxy heard it over the last quarter of an hour (`heard`) and the average
time between hearings (`gap`, in seconds). The gap is the number to go by: set it against how often the device is
known to advertise.

The action also sets each proxy `against_best`: for the devices that are loud at it, how often it hears them
compared with whichever proxy hears each of them most often. 1 is as often, 0.3 a third as often, and `devices` is
how many devices the figure rests on. A proxy well below the others is the one to look at; proxies that all sit
near 1 are doing as well as each other, whatever the gap.

It does not say what share of a device's adverts a proxy hears, or whether a proxy "listens all the time". 0.6.8
did, and the figures did not hold up: Bermuda cannot see how often a device really advertises (the shortest time
between two hearings is not it), and proxies on the same Wi-Fi access point tend to hear the same adverts and miss
the same ones, so several proxies agreeing on a long gap does not show that each of them is at fault.

What can be done about a long gap is limited. ESPHome 2026.8 and later already scan for the whole of each scan
interval on a Wi-Fi proxy (`window` defaults to `interval`), so there is no window left to widen; a proxy still on
ESPHome 2026.7 listened for 30 ms in every 320 ms and is worth updating. A shorter scan interval made no
difference when tried (60 ms against 320 ms on one proxy, a quarter of an hour each). A proxy on Ethernet does not
share its radio with Wi-Fi at all.

If the picture says *"The proxies measure as one straight line"*, the distances between your proxies do not form a
triangle (common with three proxies and a floor in the way). Pin them to give the map its shape. More proxies help
far more than tuning: one in each room you care about, and not all in a row.

## Places

A place is a named spot, finer than a room: *Key hook*, *Kitchen table*, *Sofa*. Mark it once and every tracked
device is matched against it, loud or quiet. Each device's **Micro-location** sensor then says which place it is
at, or just its room when it is not at a marked place (the `at_marked_place` attribute tells the two apart).

- **Mark a place**: Configure → Calibrate → Places, or the `bermuda.calibrate_location` action. Put any device
  on the spot (a phone is fine) and give it a name.
- **Ask where something is**: the `bermuda.where_is` action, or Assist: *"where are my keys?"*, *"remember the
  keys are on the key hook"*. The Assist replies are in English.
- **Manage**: `bermuda.list_locations`, `rename_location`, `remove_location`.

Places are matched on the pattern of signal strength across all your proxies, with the device's own loudness taken
out, so they do not depend on the distance calibration. They work best with several proxies in range from
different sides. *Key hook* versus *kitchen counter* is very doable; *drawer* versus *the shelf right above it* is
beyond what Bluetooth can resolve. Moving furniture or a proxy means marking the place again.

## Room learning

Most devices are placed well by distance alone. Some keep flipping between two rooms either side of a wall.
Instead of making you train everything, Bermuda watches for those and offers help:

- It scores how well each device's room is being recognized. If a device stays poorly recognized for about five
  minutes, a **Repairs** notice asks *"Train a room for Keys?"*. Pick the room it is in, leave it there for five
  minutes, and Bermuda learns what that room looks like from every proxy.
- What it learns belongs to the **house**, not to the device that taught it. Matching ignores how loud a device
  is and compares only the differences between proxies, so one training works for phones, watches and tags alike.
- You can train on demand: **Configure → Calibrate → Learn a room** (with a live countdown), or the
  `bermuda.learn_room` action. Give each spot a name and teach as many spots per room as you need, up to 12.
  Train every room that gets confused with a neighbor, not just one of the pair.
- A room without a proxy can only be recognized this way. Train it, and tick its doors under
  [Rooms](#rooms).
- To forget: tick *Forget* on the same screen, or use `bermuda.reset_learning`.

Learned rooms are stored as raw signal readings, so recalibrating distances later does not affect them. The
sensitivity, the five minutes and the whole feature are under Configure → Settings → Advanced numbers.

## Google Find Hub tags

Google Find Hub trackers (Pixel and Android phones, Pixel Buds, Chipolo, Pebblebee, Moto Tag and other "Works with
Find Hub" tags) change their Bluetooth address every 15 minutes or so, which normally makes them untrackable.
Bermuda follows them as one device.

It does **not** log in to Google itself. It relies on
[GoogleFindMy-HA](https://github.com/BSkando/GoogleFindMy-HA) (v1.7.0-3 or later), which holds your Google account
and the keys that identify a tag. No rooting is needed.

1. Install **Google Find My Device** (BSkando/GoogleFindMy-HA) from the Marketplace.
2. On a computer with Chrome **on your home network**, run its login helper and sign in with the Google account
   that owns the tags (see "Authentication Part 1" in its README). This creates a `secrets.json` file.
3. Add that integration in Home Assistant, paste the contents of `secrets.json`, and restart.
4. In Bermuda, **Configure → Google tags** shows whether it is connected and lists your tags once heard.

Each tag becomes one stable Bermuda device, on the same device page as GoogleFindMy-HA's entities, and places
marked with it keep working after its address changes. A tag shared between two Google accounts gets one device
per account. Without GoogleFindMy-HA everything else works as normal.

## Choosing what to track

In a flat or a busy street a Bluetooth scan shows dozens of devices that are not yours. The Configure menu has a
screen for each job:

| Screen | What it is for |
|---|---|
| **Add devices** | Tick from the nearby devices, strongest signal first. |
| **Hide devices** | Hide whole kinds at once ("Apple device (30)"), or individual devices. Hidden devices vanish from every list. |
| **Identify a device** | Everything Bermuda knows about one device: maker, service ids, raw data, and which proxies hear it how loudly. |
| **Calibrate** | Distances, Learn a room, Places. |
| **Google tags** | Connection status and the tags Bermuda knows. |
| **Manage** | Uncheck tracked or hidden devices; track whole categories (every iBeacon, every Apple device...). |
| **Settings** | Advanced numbers, presence sensors, doors between rooms, enroll a phone by key. |

Each device is labeled with what it is, its name if it sends one, and roughly how far it is from the nearest
proxy: *"~70 cm from Study"* is probably your phone, *"far from everywhere"* is more than 10 m and probably a
neighbor's. Bluetooth adverts rarely carry a model name, so the label says only what the device really tells
us; unidentified devices show raw clues you can search for, like `company 0x04F2`.

### What can be tracked

- **Plain Bluetooth LE devices** with a fixed address: tags, thermometers, headphones, toothbrushes.
- **iBeacons**, including Android phones running the Companion app's BLE Transmitter.
- **iPhones, iPads, Apple Watches and Android phones** by their key, through Private BLE Device.
- **Google Find Hub tags**, as above.
- **Item trackers** recognized by their advert: AirTag, AirPods, Samsung SmartTag, Tile. Without a key they can
  only be followed until their address changes.
- **InPlay IN100 beacons**: their voltage and temperature readings become sensors.

## Calibrating distances

Bermuda turns signal strength into meters using two numbers (the signal at 1 m, and how quickly it fades) plus a
small correction for each proxy. With a scanned plan and pinned proxies, the easy way is to put devices down at
[known places on the map page](#known-places). Without one, **Configure → Calibrate → Distances** measures them
with a phone:

1. Pick the phone you will hold, screen on and awake.
2. **Distance**: pick a proxy, hold the phone 1 m from it and press Submit; then 3 m away in a straight line and
   Submit again.
3. **Even out a proxy** (optional, once per proxy): hold the phone 1 m from it. This corrects proxies that hear a
   little louder or quieter than the rest.
4. **Save and finish.** Nothing changes until you do; Discard throws it all away.

The screen counts down and shows readings as they arrive, stops as soon as it has enough, and tells you when a
measurement is bad and why (too few readings, too jumpy, or the far reading was not weaker than the near one). If
a proxy cannot hear the phone at 3 m, pick 2 m or skip that step.

Tip: if you track the phone with the Companion app's BLE Transmitter, set its power to high and its advertise
mode to low latency. Calibration is much quicker and the readings steadier.

## Entities

**For each tracked device**

| Entity | What it shows |
|---|---|
| Area | The room. Attributes include the place, if any. |
| Floor | The room's floor (when your Areas have floors). |
| Micro-location | The marked [place](#places) the device is at, or its room. |
| Distance | Meters to the closest proxy. |
| `device_tracker` | Home / not home, for attaching to a Person. |
| Reference power (number), Mobility type (select) | Per-device tuning. |
| Nearest scanner, Nearest RSSI, Area last seen, Area switch diagnostic | Detail for troubleshooting. Disabled until you enable them. |
| Distance to *proxy*, Unfiltered distance to *proxy* | One of each per proxy. Disabled until you enable them. |

**For the whole house** (the *Bermuda Global* device): the **Map** image, a **Map: _floor_** image for each floor
in a home with several, and counts of proxies, active proxies, devices and visible devices.

Sensor updates are rate-limited (10 s by default) to keep the recorder quiet, but a device getting closer always
updates at once.

## Actions

Every setting that matters can be driven without the menus, so automations, Assist and MCP clients can use them.

| Action | What it does |
|---|---|
| `bermuda.map` | The map as data: proxies, device positions with error radius, measured distances. |
| `bermuda.reception` | How often each proxy hears each tracked device, and how the proxies compare with each other. |
| `bermuda.pin_proxy` · `unpin_proxy` · `flip_map` · `reset_map` | Fit [the map](#the-map) to your home, or measure it again. |
| `bermuda.set_map_background` | Draw the map on your floor plan image, or remove it. With `floor`, the image is for that floor's own map. |
| `bermuda.set_map_walls` | Draw each floor's map on a [scanned floor plan](#a-scanned-floor-plan) (an FML export), or remove it. |
| `bermuda.set_map_floor_height` | Say how far one floor is above the next. |
| `bermuda.calibrate_location` · `where_is` · `list_locations` · `rename_location` · `remove_location` | Mark and query [places](#places). `where_is` also gives the device's position on the map. |
| `bermuda.learn_room` · `reset_learning` | Teach or forget a room ([room learning](#room-learning)). |
| `bermuda.track_device` · `untrack_device` | Start or stop tracking a device. |
| `bermuda.enroll_private_device` | Hand a phone's key to Private BLE Device so Bermuda can track it. |
| `bermuda.set_global_calibration` · `set_scanner_offset` · `get_config` | Read and set the distance calibration. |
| `bermuda.dump_devices` | Everything Bermuda knows, as JSON. Use `redact: true` before sharing it. The format is internal and may change between releases. |

Assist intents: `BermudaWhereIs`, `BermudaCalibrateLocation`, `BermudaListLocations`.

## Settings

Under **Configure → Settings → Advanced numbers**. The defaults suit most homes; calibrate before changing them.

| Setting | Default | What it does |
|---|---|---|
| Reference power | −55 dBm | Expected signal at 1 m. Set by calibration. |
| Attenuation | 3 | How quickly the signal fades with distance. Set by calibration. |
| Maximum radius | 20 m | Beyond this a proxy cannot claim a device for its Area. |
| Maximum velocity | 3 m/s | Readings that imply the device moved away faster are treated as noise. |
| Smoothing samples | 20 | How many readings the distance is averaged over. |
| Update interval | 10 s | How often sensors are written (the calculation itself runs about once a second). |
| Away timeout | 30 s | How long unseen before the `device_tracker` says not home. |
| Room learning | on, 0.5, 300 s | Whether to watch for poorly recognized devices, how poor, and for how long before asking. |

Per-proxy corrections and per-device settings (name, reference power, away timeout) are listed on the
integration's page as sub-entries.

## Example automations

Lights follow a watch into the office:

```yaml
automation:
  - alias: "Office lights follow my watch"
    triggers:
      - trigger: state
        entity_id: sensor.my_watch_area
        to: "Office"
    actions:
      - action: light.turn_on
        target:
          area_id: office
```

Warn when the front door opens and the keys are still inside:

```yaml
automation:
  - alias: "Forgot the keys"
    triggers:
      - trigger: state
        entity_id: binary_sensor.front_door
        to: "on"
    conditions:
      - condition: state
        entity_id: device_tracker.keys_tag
        state: "home"
    actions:
      - action: notify.mobile_app_phone
        data:
          message: "The keys are still at {{ states('sensor.keys_tag_micro_location') }}."
```

Read a position off the map in a template (meters, with the error radius):

```jinja
{% set keys = state_attr('image.bermuda_global_map', 'devices') | selectattr('name', 'eq', 'Keys') | first %}
{{ keys.x }}, {{ keys.y }} (within {{ keys.error }} m)
```

## Limits

- **Bluetooth distance is an estimate.** Walls, bodies and the way a device is facing all change the signal.
  Expect the right room most of the time and meter-scale positions at best.
- **Room changes are damped on purpose.** A few seconds of delay buys stability; a device sitting between two
  rooms may fairly read as either.
- **Proxies need an Area.** A Repairs notice walks you through fixing any that do not have one.
- **Devices that change address cannot be followed without a key or an iBeacon identity.** That includes iPhones,
  most Android phones, AirTags and SmartTags.
- **The map is a sketch.** See [what to expect](#the-map). A device's floor comes from its room: the map does not
  work out heights.
- **USB adaptors are second-class**: no advert timestamps, so everything is coarser.

## Troubleshooting

| Symptom | What to check |
|---|---|
| The Configure menu says there are no proxies | No Bluetooth proxy is feeding Home Assistant. The menu's table shows when each proxy was last heard. |
| Repairs: "Some Bluetooth proxies don't have an Area" | Give each proxy's device an Area, then press Submit on the notice. |
| Distances look wrong | Put devices at [known places](#known-places) on the map page, or run [Calibrate distances](#calibrating-distances). |
| Nothing can be dragged on the Bermuda Map page | Only an administrator can move things, and only [tracked devices](#choosing-what-to-track) are listed. |
| "Distances from known places" stays empty | It needs a pinned proxy that hears a device put down at a place: pin the proxies first, then give it a minute. |
| A spot on the map page teaches no room | The scanned room's name is not one of your areas' names. Say which area it is with `rooms` in [`bermuda.set_map_walls`](#a-scanned-floor-plan). |
| Pins sit beside their walls after a new scan was loaded | The file had another name, so it was drawn from its own corner. Keep one file name from then on; this once, drag each pin and fixed device back to its place. |
| A device flips between rooms | Set its Mobility type to *Stationary*, [teach the rooms](#room-learning), tick the [doors](#rooms), or move a proxy. |
| A device is not in the Add devices list | It may be hidden (Manage → Hidden devices), out of range, or changing its address (see [First steps](#first-steps)). |
| The map says "No plan yet" | It is still measuring. Leave a phone beside each proxy for a couple of minutes, or [pin](#the-map) the proxies. |
| The map is a straight line or mirrored | Pin three proxies (Configure → Map), or switch *Mirror the plan*. |
| The floor plan does not show | Configure → Map says why: the file must be a PNG or JPEG of up to 1.5 MB that Home Assistant may read, which the `www` folder always is. |

When asking for help, attach the integration's **Download diagnostics** file and the output of
`bermuda.dump_devices` with `redact: true`.

## Where this fork comes from

| Project | What it contributed |
|---|---|
| [agittins/bermuda](https://github.com/agittins/bermuda) | The original Bermuda by [@agittins](https://github.com/agittins): room presence from Bluetooth proxies, and the idea of the map. |
| [foXaCe/bermuda](https://github.com/foXaCe/bermuda) | The maintained upstream by [@foXaCe](https://github.com/foXaCe) ([sponsor](https://github.com/sponsors/foXaCe)): modern Home Assistant support, presence sensors, tests. |
| [belikh/bermuda2](https://github.com/belikh/bermuda2) | Micro-locations and the action/Assist API. |
| [slm020/bermuda-fmdn](https://github.com/slm020/bermuda-fmdn) | By [@slm020](https://github.com/slm020): Find Hub tags, room learning and the room estimate, places for the whole house, guided calibration, the device picker. |
| **This repository** | The map: automatic proxy layout, device positions with an error radius, the map picture on your floor plan or a scanned one, a map per floor, the Bermuda Map page, calibration from known places, the map's settings screen and actions. |

The [upstream wiki](https://github.com/foXaCe/bermuda/wiki/) and the
[Home Assistant community thread](https://community.home-assistant.io/t/bermuda-bluetooth-ble-room-presence-and-tracking-custom-integration/625780)
are good background, but they describe upstream: everything in the table above from belikh onward is documented
only here. Please report problems with this fork [here](https://github.com/negative-video/bermuda-fmdn/issues), not
upstream.

## Contributing

Pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). [ARCHITECTURE.md](ARCHITECTURE.md) explains how
the pieces fit together, and [CHANGELOG.md](CHANGELOG.md) lists what changed in each release.

Licensed under the [MIT License](LICENSE). Bermuda grew from
[@oncleben31](https://github.com/oncleben31)'s cookiecutter template and
[@ludeeus](https://github.com/ludeeus)'s integration blueprint.

[ha-badge]: https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fgithub.com%2Fnegative-video%2Fbermuda-fmdn%2Fraw%2FHEAD%2Fhacs.json&query=%24.homeassistant&logo=homeassistant&logoColor=%2311BDF2&label=Home%20Assistant%20%E2%89%A5
[ha-min]: https://github.com/negative-video/bermuda-fmdn/blob/HEAD/hacs.json
[license-badge]: https://img.shields.io/github/license/negative-video/bermuda-fmdn.svg
[hacs-badge]: https://img.shields.io/badge/Marketplace%20%2F%20HACS-custom%20repository-orange.svg
