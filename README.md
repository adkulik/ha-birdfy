<p align="center"><img src="https://raw.githubusercontent.com/adkulik/ha-birdfy/main/custom_components/birdfy_connect/brand/icon.png" alt="Birdfy logo" width="128"></p>

# Birdfy for Home Assistant

[![HACS Default](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=adkulik&repository=ha-birdfy&category=integration)
[![GitHub release](https://img.shields.io/github/v/release/adkulik/ha-birdfy)](https://github.com/adkulik/ha-birdfy/releases)
[![License](https://img.shields.io/github/license/adkulik/ha-birdfy)](LICENSE)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-adkulik-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/adkulik)
[![GitHub Sponsors](https://img.shields.io/badge/GitHub%20Sponsors-adkulik-EA4AAA?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/adkulik)

A Home Assistant integration for **Birdfy** bird feeder cameras (made by Netvue).
It brings **bird visits** into Home Assistant: which species visited, when, a
photo, a daily count, and a **live view** of the camera.

> **Status: early test version (0.11), tested on a Birdfy Feeder 2 Pro.** The Birdfy cloud API is not public; this
> integration uses what the community has reverse-engineered. It has not yet been
> confirmed on every Birdfy model.

## What you get

For each camera on the account:

| Entity | What it shows |
|---|---|
| `event.<camera>_bird_visit` | Fires on every new bird visit. Attributes: `species` (main species), `species_en` (English name), `species_list`, `species_list_en`, `new_species` (species the saved history didn't have yet), `bird_count`, `confidence`, `candidates` (other possible species), `visit_time`, `event_id`, `video` / `video_url` (the visit's clip, see [Visit videos](#visit-videos)). For automations, see [Automation triggers](#automation-triggers). |
| `event.<camera>_animal_visit` | Fires when Birdfy recognises another animal, such as a squirrel or a dog. Attributes: `animal`, `animals`, `candidates` (names as Birdfy sends them, in English; just `Animal` when it can't tell which), `confidence`, `visit_time`, `event_id`, `video` / `video_url`. Not on nest boxes |
| `sensor.<camera>_last_visitor` | Species of the last visit (same attributes as the event) |
| `sensor.<camera>_last_visit` | Time of the last visit |
| `sensor.<camera>_visits_today` | Bird visits today, with a per-species breakdown in the `species` attribute (resets at midnight) |
| `sensor.<camera>_total_visits` | Persistent visit count, species counts and first/last seen times, with daily, monthly and hourly totals |
| `sensor.<camera>_motion_events_today` | All motion events today, birds or not (disabled by default) |
| `image.<camera>_last_visit_photo` | Photo of the last bird visit |
| `image.<camera>_last_visit_photo_outside` | Nest boxes: the same visit from the outside camera |
| `image.<camera>_last_visit_photo_close_up` | Dual-lens feeders: the same visit from the close-up lens |
| `camera.<camera>_live_view` | Live view (main lens). Its still image is the last visit photo |
| `camera.<camera>_live_view_second_lens` | Live view of the second lens. Created for known dual-lens models (Feeder 2 Pro); for models not yet known it is created disabled, so enable it if your camera has two lenses |
| `sensor.<camera>_battery` | Battery level (%) |
| `binary_sensor.<camera>_charging` | On while the battery is charging (e.g. from the solar panel) |
| `binary_sensor.<camera>_low_battery` | On when the camera reports low battery |
| `sensor.<camera>_battery_temperature` | Battery temperature (diagnostic) |
| `sensor.<camera>_battery_voltage` | Battery voltage (diagnostic, disabled by default) |
| `sensor.<camera>_wi_fi_signal` | Wi-Fi signal strength in dBm (diagnostic, disabled by default) |
| `binary_sensor.<camera>_cloud_connection` | Whether the camera is connected to the Birdfy cloud (diagnostic) |
| `sensor.<camera>_status_last_fetched` | When Home Assistant last read the camera status from Birdfy successfully, with the last attempt and its result as attributes (diagnostic) |
| `sensor.<camera>_camera_last_reported` | When the camera itself last sent battery or Wi-Fi data to Birdfy (diagnostic). Cameras send this only now and then, not at every visit, so an older time is normal. Not available on VicoHome-based models |
| `binary_sensor.<camera>_status_outdated` | On when the status could not be read for an hour. Battery, charging, Wi-Fi and cloud connection then still show their last known values (diagnostic) |
| `siren.<camera>_siren` | Sounds the camera's siren, with an optional `duration` in seconds. Only on cameras that have one, see [Siren and light](#siren-and-light) |
| `light.<camera>_light` | The camera's light. It goes out by itself when the camera falls asleep. Only on cameras that have one |

It also adds six dashboard cards, listed under *Birdfy* in the **Add card**
dialog: [live view](#live-view), [visits](#visits-card-photo-slideshow),
[recap](#recap-card-visit-statistics), [life list](#life-list-card-every-species-seen),
[collage](#collage-card-illustrated-species) and [gallery](#gallery-card-saved-photos-and-videos).

A **visit** is a motion event in which Birdfy's AI recognised at least one bird.
Motion events without a bird (wind, a squirrel, a cat) do not count as visits.
Animals that Birdfy recognises have their own event, `event.<camera>_animal_visit`.
A bird detection whose species could not be recognized does count, as an
unidentified visit.

## How it works

- The integration polls the Birdfy cloud (every 60 s by default, adjustable in
  the integration options). A visit shows up in Home Assistant with that much delay.
- Species names come from Birdfy's own AI recognition, which may need an active
  Birdfy subscription. Birdfy sends them in English; the integration shows
  them in your language (see [Species names](#species-names)).
- The photo of the latest visit is downloaded once and kept in memory only;
  its temporary download link is not stored or logged.
- Visits that happened before the integration started do not fire events.
- The battery and Wi-Fi status come from the camera's status record in the
  Birdfy cloud (on AWS IoT), read every 15 minutes. Reading it does not wake the
  camera, so it does not drain the battery.
- Birdfy serves its API under two domains (`nvts.co` and `netvue.co`). If one
  can't be reached, the integration tries the same request on the other.

## Long-term visit statistics

Each camera has a persistent total visits sensor. Recording starts when the
feature is first used. During setup or later in the integration options, choose whether to import
the last 7, 14 or 30 days, or all available visits. How far back depends on what Birdfy
still serves (about a month on a Feeder Metal 2 4K). Visits missed while Home Assistant was offline or
Birdfy was unreachable are caught up after a restart, after a failed poll and
every six hours, and import progress survives restarts. While the chosen
import range is being read, the total stays unknown instead of climbing step by
step. An import chosen during setup becomes the starting point of Home
Assistant's long-term statistics. An import started later would show up there
as one increase when it finishes, so a few minutes afterwards the integration
subtracts the imported visits from the recorded sum, once, the same way as
"Adjust sum" in Developer tools > Statistics. If the recorder is not in use or
the correction fails, the visit count works as before and only the statistics
keep the increase. The sensor's own daily and monthly totals are always on the
right dates.

Two attributes describe what the history covers: `recording_since` is when the
integration started counting on this Home Assistant, and `earliest_saved_visit`
is the oldest visit in the history, which is earlier if you imported visits.
While an import runs, `import_started` shows when it began and `saved_visits`
how many visits are in the history so far, so you can see it is making progress.

A visit counts once, including unidentified bird detections. Each identified
species counts once per visit, and `unidentified_visits` counts the visits
without an identified species. Original labels are stored; the statistics
merge male/female labels, omit unidentified labels, and use the configured
species language. The sensor exposes `species`, `first_seen`, `last_seen`,
`visits_by_day` (this month and last month), `visits_by_month` (all months),
`visits_by_hour` and `history_import_pending`. Every visit is kept in storage
(about 100 bytes each), so the totals can always be recalculated. The
statistics store only times and species labels; no photos or videos are
downloaded.

Existing Birdfy Local Archive users have their visit records copied for cameras
on this account. The companion's own storage and archived media remain
available; media migration is a separate step. Historical statistics imports do
not download historical images or videos or fire new-visit events.

## Visit videos

Birdfy records a short clip of every visit. Unless saving is turned on, the
integration does not download clips; it fetches a fresh, short-lived link from
Birdfy only when you play one.
To keep clips and photos after Birdfy deletes them, turn on
[saving photos and videos](#saving-photos-and-videos).

- **Media browser:** Media → **Birdfy** → camera → **Videos** or **Photos** lists
  the recent visits of each camera (up to 50); click one to play the clip or
  open the photo. Photos are fetched the same way, with a fresh link each time.
  A visit with several photos also opens as a folder with all of them (on
  dual-lens cameras both lenses' photos), so you can pick the nicest shot.
  On dual-lens cameras a visit in **Videos** opens the same way, with the clip
  of each lens (the second lens's clip is the second one).
- **Birdfy Nest:** nest boxes record Stories instead of visits.
  Media → **Birdfy** → nest → **Stories** lists each story and its recordings,
  with the clips of the inside and outside camera. The recordings of the current
  story also count as visits, so the visit sensors, the event and the photo work
  like on a feeder. Birdfy deletes the files of a story some time after it ends;
  such recordings can still be listed, but do not play.
- **`video` attribute** (`media-source://…`): play it on a media player, e.g.
  `media_player.play_media` with `media_content_id: "{{ state_attr('sensor.feeder_last_visitor', 'video') }}"`
  and `media_content_type: video/mp4`.
- **Second-lens clip:** `/api/birdfy_connect/video/<serial>/<alarm_id>/1`
  (`/0` is the main lens, same as without a number).
- **Photo links:** `/api/birdfy_connect/photo/<serial>/<alarm_id>` (main photo)
  and `/api/birdfy_connect/photo/<serial>/<alarm_id>/<n>` (photo *n*, from 0)
  redirect to a fresh link (login required).
- **`video_url` attribute** (`/api/birdfy_connect/video/…`): a Home Assistant link
  (login required) that redirects to the clip, handy for mobile notifications.

Only visits from the last poll (the latest 100 motion events) and from today can
be played.

## Saving photos and videos

Birdfy keeps photos and clips for a limited time (about 30 days on most plans).
The integration can save them in Home Assistant, so they're kept as long as you
choose, limited only by the space you give them. Saving is off until you turn it
on, separately for photos and videos.

**Turning it on:** Settings → Devices & services → Birdfy → **Configure** →
**Photos** or **Videos**:

| Option | Default | What it does |
|---|---|---|
| Save photos / Save videos | Off | Download the photos (every photo of a visit) or the clips (one per lens) of each visit |
| Save motion events | Off | Also save motion events without a bird or an animal. On the Photos page; applies to videos too |
| Save animal visits | Off | Also save visits by squirrels, cats and other animals. On the Photos page; applies to videos too |
| Save to | Home Assistant | Home Assistant's media folder, or network storage (see below). Free space is shown beside each choice |
| Keep for | 7 days | 7 days up to 2 years, or Keep forever |
| Space limit | 1 GB | 1 GB up to 500 GB, or No limit |

Photos and videos have their own location and limits. Motion events and animal
visits are saved in the same day folders, named `…_motion_…` and `…_animal_…`,
and never count as visits.

**What gets saved:** new visits are saved in the background a minute or two after
they show up, a few at a time. Earlier visits from the
[visit history](#long-term-visit-statistics) that Birdfy still has are saved too,
newest first, within the limits. Links are fetched fresh for every download and
never stored. On nest boxes, recordings are found in their story.

**Where:** in Home Assistant's media folder, under `birdfy/photos` and
`birdfy/videos`, one folder per camera and day
(`birdfy/photos/<camera>/2026-12-29/101500_House_Sparrow_<id>/…`). The camera
folder has a short ID, never the serial number. Saved files appear in Media →
**My media** → `birdfy` (on network storage, **My media** → the storage's name →
`birdfy`).

**Network storage (NAS):** add it in Settings → System → **Storage** with its
usage set to **Media**, then choose it under Save to. Files go to
`/media/<storage>/birdfy/…`. Storage set up for another usage is listed but
can't be chosen. If the storage is unavailable, saving waits and carries on
when it's back; after a day, a Repairs warning says so. With more than one Birdfy
account, each one's limits, moves and Delete saved media only touch its own cameras' files.

**Limits and free space:**

- The limits delete the oldest files first. Deleting by age waits until the
  clock has been checked against Birdfy's servers, so a wrong clock can't
  delete anything.
- Whatever the limits, saving pauses while less than 2 GB is free on the
  storage. A Repairs warning appears below 4 GB, and choosing a location with
  less than 16 GB free shows a warning first.
- Lowering a limit, choosing another location or turning saving on first tells
  you how many saved files the limits would delete as things stand, and asks.
- **Changing the location** offers to move the saved files there. They're moved
  a little at a time in the background, with a notification when it's done;
  new downloads wait until then. You can stop a move from the options menu.
- **Delete saved media** in the options menu permanently deletes the saved
  photos, videos or both. Visits already saved aren't downloaded again. Files
  in your [Collection](#gallery-card-saved-photos-and-videos) are kept unless
  you tick **Also delete the Collection**.
- Turning saving off stops new downloads and leaves the saved files alone, and
  so does removing the integration.

**Backups:** Home Assistant backups include the media folder only when **Media**
is ticked, and then all of it. Leave Media unticked to keep backups small, or
save to network storage: files there are never included in backups.

**Birdfy Local Archive users:** if the companion integration is also set to save
photos or videos, ha-birdfy asks before turning saving on, and Birdfy Local
Archive shows a Repairs warning, since both would download the same media. Its
saved files stay where they are, in its own folder; turn off saving there first.

## Visits card (photo slideshow)

The integration also brings a **Birdfy visits card**: a slideshow of today's
visit photos, newest first, with the species and the time.

Add it from the dashboard's **Add card** list (search for *Birdfy*). All
options can be set in the visual editor, no YAML needed; the YAML below is the
same thing for those who prefer it.

```yaml
type: custom:birdfy-visits-card
entity: camera.feeder_live_view
# per_species: 5   # newest photos per species (default 5)
# interval: 4      # seconds per photo (default 4)
# title: Today at the feeder
```

Each photo is loaded once through a signed Home Assistant link that redirects
to a fresh Birdfy link, so nothing is stored. The slideshow pauses while the
page is hidden and picks up new visits every minute. It covers the visits in
the latest poll (the last 100 motion events), which is plenty for a normal day.

## Recap card (visit statistics)

<img src="https://raw.githubusercontent.com/adkulik/ha-birdfy/main/docs/images/recap-card.png" alt="The recap card with visits, species, new species, time of day and a species breakdown" width="400">

The **Birdfy recap card** shows the visit history: visits, species and days
with visits for a period, the species seen for the first time, today's
visits, visits by time of day (with the busiest hour), and a species
breakdown. Pickers on the card switch the period (today,
yesterday, this week, last 7 days, this month, last 30 days, last month, this year, all history, or any
earlier month or year) and, with more than one camera, between one camera and
all cameras together. Imported earlier visits are included.

Add it from the dashboard's **Add card** list (search for *Birdfy*); every
option is in the visual editor. In YAML:

```yaml
type: custom:birdfy-recap-card
# entity: camera.feeder_live_view  # one camera; leave out for all cameras
# period: this_month               # the period it opens with: today, yesterday,
#                                  # this_week, last_7_days, this_month,
#                                  # last_30_days, last_month, this_year,
#                                  # all, a month ("2026-11") or a year ("2026")
# stats_layout: row                # row or column
# show_today: true
# show_species: true
# show_new_species: true
# show_hours: true
# title: Bird visits
```

A species counts as **new** in a period when the saved history first saw it
there. Nothing is marked new in the period the history starts in, since what
came before is unknown, so importing earlier visits makes this more useful.
The card's labels follow the language of your Home Assistant profile
(English, German and Hungarian; other languages show English) and its first
day of the week. Species names follow the integration's species language, as
in the sensors: a single camera uses its own account's setting, and all
cameras together use the first account's. Cameras removed from the Birdfy
account keep their saved history and still count towards all cameras.

## Life list card (every species seen)

<img src="https://raw.githubusercontent.com/adkulik/ha-birdfy/main/docs/images/life-list-card.png" alt="The life list card with first and last sightings and visits per species" width="400">

The **Birdfy life list card** lists every species the saved history has seen,
numbered in the order they first appeared (the numbers show when it is
sorted in the order seen), with each one's number of visits
and its first and last sighting. A picker sorts it by newest species, in the
order seen (from #1), most recently seen, most visits or name, and, with more than one camera, switches
between one camera and all cameras together. Add it from the **Add card**
list like the recap card; every option is in the visual editor. In YAML:

```yaml
type: custom:birdfy-life-list-card
# entity: camera.feeder_live_view  # one camera; leave out for all cameras
# sort: newest                     # newest, first (from #1), recent, count or name
# show_dates: true                 # first and last sighting
# title: Species life list
```

## Collage card (illustrated species)

<img src="https://raw.githubusercontent.com/adkulik/ha-birdfy/main/docs/images/collage-card.png" alt="The collage card with ten illustrated species, frequent visitors larger" width="640">

The **Birdfy collage card** draws every species of a period as an
illustration, larger the more often it came. Tap a bird for its number of
visits, its latest visit and that visit's photo and clip, for as long as
Birdfy keeps them. Pickers switch the period and, with more than one camera,
the camera. Add it from the **Add card** list like the recap card; every
option is in the visual editor. In YAML:

```yaml
type: custom:birdfy-collage-card
# entity: camera.feeder_live_view  # one camera; leave out for all cameras
# period: last_7_days              # as in the recap card
# show_names: true                 # the name under each bird
# title: Bird collage
```

There are illustrations of about 1,240 species; the others are listed by name
below the collage. Your browser loads the illustrations of the species you have
seen from the jsDelivr CDN, so jsDelivr sees which ones are requested. They come
from [AvianVisitors](https://github.com/Twarner491/AvianVisitors) and
[HABirdDashboard](https://github.com/adamoberley/HABirdDashboard) (MIT licence),
whose collage also inspired this card.

## Gallery card (saved photos and videos)

The **Birdfy gallery card** shows the photos and videos the integration
[saved](#saving-photos-and-videos), newest first, for one camera or all
cameras. Pickers filter by month, day and species (motion events and animals
are listed after the species), and tabs switch between photos and videos. Tap
one to see it full size and step through the others; a video plays from the
start, loaded completely first unless the card is set to stream.

**Your Collection:** in the viewer, **Save to Collection** keeps a photo or
video forever: the limits never delete it, and Delete saved media keeps it
unless asked. A star marks it in the gallery, and the **Collection** button
shows only those. **Remove from Collection** puts it back under the limits;
if they would then delete it straight away, the card says so and asks first
(only an administrator can confirm). Files in the Collection are in a
`collection` folder next to the others and move with them to a new location.

Add it from the **Add card** list; every option is in the visual editor. In
YAML:

```yaml
type: custom:birdfy-gallery-card
# entity: camera.feeder_live_view  # one camera; leave out for all cameras
# media_type: both                 # photo, video or both
# rows: 2                          # rows of thumbnails per page
# thumbnail_size: medium           # small, medium or large
# show_motion: true                # saved motion events
# show_animals: true               # saved animal visits
# collection_only: false           # only your Collection
# video_playback: buffered         # buffered (whole clip first) or streaming
# title: Bird gallery
```

The card shows files through Home Assistant's media browser, so anyone who can
see the dashboard can open them, as in **Media**.

## Species names

Birdfy names the species in English. The integration translates them with the
[IOC World Bird List](https://www.worldbirdnames.org/) multilingual names, which
cover every bird species of the world in 40+ languages, including German,
French, Spanish, Italian, Dutch, Polish, Czech, Swedish, Japanese and Chinese.

- By default the names follow the Home Assistant language. To pick another one,
  open the integration → **Configure** → **General** → **Language of species names**. Choose
  **English** to keep Birdfy's own names.
- When Birdfy can tell the sex (*House Sparrow (male)*), it is translated too:
  *Moineau domestique (mâle)*, *Házi veréb (hím)*; languages without a word list
  get ♂ / ♀.
- The English name is always kept in the `species_en` attribute, so automations
  can rely on it whatever the language.
- If a name can't be matched (Birdfy sometimes uses short or regional names), it
  stays in English. Spotted one? Please
  [open an issue](https://github.com/adkulik/ha-birdfy/issues) with the English name.

## Live view

The camera entities use Home Assistant's built-in WebRTC support, so any camera
card (or the more-info dialog) shows the live picture, also in the Home
Assistant app. The video goes from the Birdfy relay server straight to your
browser; Home Assistant only passes the connection setup through, so it does no
video processing. The camera wakes up only while you are watching, and a live
session is closed after 10 minutes to save the battery.

**Some cameras stream over Agora or VicoHome instead of the Birdfy relay** (for
example the original Birdfy Feeder and the Bamboo Mini). Home Assistant's own
player can't play those, so for them the camera entity shows the last visit
photo, and live view works in the **Birdfy live card** instead:

```yaml
type: custom:birdfy-live-card
entity: camera.feeder_live_view
# audio: true          # optional: also play the camera's sound
# show_preview: false  # optional: neutral placeholder instead of the last visit photo
```

The card comes with the integration (no separate install). Its options (camera,
sound, preview photo) can be set in the visual card editor too. It shows the last
visit photo (or, with `show_preview: false`, a neutral placeholder) with a play
button, a spinner while connecting, a red **LIVE** badge once the picture
actually arrives, and a restart button if the stream is interrupted. If no
picture arrives within 15 seconds it retries once by itself; on play it uses Home Assistant's stream for
relay cameras, and for Agora cameras it joins the Agora channel in your browser
with the [Agora Web SDK](https://www.npmjs.com/package/agora-rtc-sdk-ng) (MIT,
loaded from jsDelivr only when needed), like the Birdfy web app does. VicoHome
cameras (Bamboo Mini) are played over WebRTC straight from the camera, through
VicoHome's own servers; the card sends silence as its audio track and never
uses your microphone. The card works for relay cameras too, so you can use it
for any Birdfy camera.

**Tips:**
- Put the Birdfy live card **directly on the dashboard** (or in a built-in grid
  or stack card), not inside another custom card such as `custom:button-card`.
  A card nested that way only gets Home Assistant's state once and stays black.
- On some accounts a camera (or one lens, e.g. the Cam 2 Pro's main lens) is
  only offered over Agora. Home Assistant's own more-info/live dialog then shows
  "Disconnected"; use the Birdfy live card for that camera, which switches to
  Agora by itself.
- **Black picture or "couldn't connect" in Firefox (or Edge)?** Many Birdfy and
  Netvue cameras can stream in **H.265**, which Firefox and often Edge can't
  play over WebRTC (Chrome and Opera can). Set the camera to **H.264** in the
  Birdfy app or on [my.birdfy.com](https://my.birdfy.com) (camera settings →
  video encoding), or use Chrome. The card says so when it can't get a picture.

### Supported models

| Model | Product code | Visits, photos, videos, battery | Live view |
|---|---|---|---|
| Birdfy Feeder 2 Pro (dual lens) | `N11`, `O22` | ✅ | ✅ both lenses, built-in player and card |
| Birdfy Feeder (original) | `O32` | ✅ | ✅ Birdfy live card (Agora) |
| Birdfy Feeder Bamboo Mini | `O01` | ✅ (no charging state or battery temperature) | ✅ Birdfy live card (VicoHome) |
| Birdfy Feeder | `L14` | ✅ | 🧪 Birdfy live card (VicoHome, experimental) |
| Birdfy Feeder (VicoHome) | `M16` | ✅ | ? (status via the device's own region, thanks @m4tthall73) |
| Birdfy Cam 4K | `Q95` | ✅ | ? |
| Birdfy Feeder Metal | `O34`, `O20` | ✅ | ? |
| Birdfy Nest (wooden nest box) | `N01` | ✅ (its Stories, thanks @grychofr) | ✅ inside camera, ? outside camera |
| Birdfy Nest Duo | `O05` | ✅ (its Stories, thanks @XTreMe2k6) | ✅ inside and outside camera |
| Birdfy Feeder Bamboo | `N05` | ✅ | ? |
| Birdfy Feeder Metal 2 4K | `Q78` | ? | ✅ Birdfy live card (Agora, thanks @JEMcats) |
| Other models | | ✅ most likely | Try the card; please [open an issue](https://github.com/adkulik/ha-birdfy/issues) with your product code |

You'll find your product code in the integration's diagnostics (`productCode`).
Cameras with `"onAddx": true` there use the VicoHome path automatically.

## Siren and light

Cameras with a built-in siren or light get a `siren` and a `light` entity. The
integration checks the camera's own capability list, so nothing appears on models
without them. Confirmed on the Feeder 2 Pro (`N11`); cameras on the VicoHome cloud
(`L14`, `M16`, `O01`) are controlled in a different way and are not supported yet.

- The camera does not report whether its siren is sounding. The entity goes back
  to off when the siren's time is up (about 10 seconds without a `duration`).
- The camera mutes its microphone while the siren sounds.
- Both also work while the camera is asleep, so you can use them in automations.
- The light goes out by itself when the camera falls asleep, about 10 seconds
  after the command. It stays on while someone watches the live view.

```yaml
actions:
  - action: siren.turn_on
    target:
      entity_id: siren.feeder_siren
    data:
      duration: 5
```

## Security and privacy

- Use a **separate Birdfy account** that the camera is shared with, not your main
  account. Logging in from Home Assistant may log the mobile app out of the same account.
- The password itself is **not stored**: the Birdfy login only needs an MD5 hash
  of it, so only that hash is saved in the config entry. (MD5 is what the Birdfy
  service requires; treat the hash as sensitive anyway.)
- Session tokens are kept in memory only and are never logged.
- Diagnostics downloads redact email, serial numbers, IDs and URLs, and the
  names of network storage.
- Saved photos and videos are in Home Assistant's media folder (or on network
  storage in it), so **anyone who can log in to this Home Assistant can open them**
  in the media browser. Keep that in mind before saving motion events, which can
  include people passing by.

## Installation (HACS)

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=adkulik&repository=ha-birdfy&category=integration)

Birdfy is in the HACS default catalog, so you don't need to add anything by hand:

1. Open HACS and search for **Birdfy** (or click the button above). Two
   integrations share the name — pick the one by **adkulik** (`adkulik/ha-birdfy`).
2. Download it, then restart Home Assistant.
3. Settings → Devices & services → **Add integration** → **Birdfy**, and sign in, or click:

[![Open your Home Assistant instance and start setting up Birdfy.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=birdfy_connect)

**If Birdfy doesn't show up in the search** (e.g. HACS hasn't refreshed its
catalog yet), add it as a custom repository instead: HACS → ⋮ → **Custom
repositories** → add `https://github.com/adkulik/ha-birdfy`, type
**Integration**, then continue from step 2.

**Upgrading from 0.5.x or earlier:** from 0.6.0 the integration's domain is
`birdfy_connect` (it was `birdfy`, which clashed with another integration in HACS).
Home Assistant treats it as a new integration, so: delete the Birdfy entry under
Settings → Devices & services, update in HACS and restart, delete the old
`custom_components/birdfy` folder if it is still there, then add **Birdfy** again
and sign in. Entity IDs come from the camera and entity names, so they normally
stay the same.

## Automation triggers

In the automation editor, choose **Add trigger**, then a Birdfy trigger and the
feeder. No templates needed; an area or several feeders work too.

| Trigger | Runs when |
|---|---|
| **Bird seen** | A bird visits. **Species** limits it to the birds you choose, in your language or in English |
| **New species seen** | A species visits that the feeder's saved history doesn't have yet. Import earlier visits first ([Long-term visit statistics](#long-term-visit-statistics)), or every species counts as new once |
| **Animal seen** | Birdfy recognises another animal, such as a squirrel. **Animal** limits it, also to Birdfy's guesses |
| **Feeder went offline** | The feeder loses its connection to the Birdfy cloud, optionally for at least the time you set |
| **Feeder came back online** | The connection is back |

For the battery, use Home Assistant's own triggers with the feeder: *Battery
became low*, *Battery level crossed threshold*, *Battery started charging* and
*Battery stopped charging*.

Visits arrive with the polling delay (60 s by default), and the connection is
read every 15 minutes. The Birdfy triggers need a recent Home Assistant (tested
with 2026.2 and later); on older versions use the event entities as state triggers.

What an automation can use, as `trigger.…`:

- Birds: `species`, `species_en`, `species_list`, `bird_count` (with **Species**
  set, only the chosen birds are named); new species: `species`, `species_list`;
  animals: `animal`, `animals`
- All visits: `confidence`, `visit_time`, `event_id`, `video`, `video_url`
- Offline and online: `offline_since`, and `offline_for` when back online

### Examples

A new species, with the photo and the clip:

```yaml
triggers:
  - trigger: birdfy_connect.new_species_seen
    target:
      entity_id: event.feeder_bird_visit
actions:
  - action: notify.mobile_app_iphone
    data:
      message: "New at the feeder: {{ trigger.species_list | join(', ') }}"
      data:
        image: /api/image_proxy/image.feeder_last_visit_photo
        # Long-press the notification to play the clip:
        video: "{{ trigger.video_url }}"
```

Only for robins and goldfinches:

```yaml
triggers:
  - trigger: birdfy_connect.bird_seen
    target:
      entity_id: event.feeder_bird_visit
    options:
      species:
        - European Robin
        - European Goldfinch
```

Scare off squirrels, on a camera with a [siren](#siren-and-light). The squirrel
may already have left by the time the event arrives:

```yaml
triggers:
  - trigger: birdfy_connect.animal_seen
    target:
      entity_id: event.feeder_animal_visit
    options:
      animal: Squirrel
actions:
  - action: siren.turn_on
    target:
      entity_id: siren.feeder_siren
    data:
      duration: 5
```

Offline for three hours:

```yaml
triggers:
  - trigger: birdfy_connect.went_offline
    target:
      entity_id: event.feeder_bird_visit
    options:
      for:
        hours: 3
actions:
  - action: notify.mobile_app_iphone
    data:
      message: "The bird feeder has been offline since {{ trigger.offline_since | as_local }}"
```

## Troubleshooting

If a card says "Custom element doesn't exist" right after installing or updating,
restart Home Assistant, then reload the page with Ctrl+F5 (Cmd+Shift+R on a Mac).
In the app: **Settings → Companion app → Debugging → Reset frontend cache**.

If something does not work on your model, enable debug logging for
`custom_components.birdfy_connect`, and download the diagnostics from the integration page.
Open an issue with both (they contain no passwords or tokens).

## Support

This integration is free and will stay free. If you find it useful, you can support further development:

<a href="https://buymeacoffee.com/adkulik"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" height="50"></a>
<a href="https://github.com/sponsors/adkulik"><img src="https://raw.githubusercontent.com/adkulik/ha-birdfy/main/images/github-sponsors-button.png" alt="Sponsor on GitHub" height="50"></a>

## Credits

The cloud protocol details come from community reverse-engineering work, in
particular [aubreybailey/birdfy](https://github.com/aubreybailey/birdfy) and
[sebsst/birdfy-rtsp](https://github.com/sebsst/birdfy-rtsp). This integration is
an independent implementation.

Bamboo Mini (VicoHome) support is based on the research and code of
[MBB1996](https://github.com/MBB1996) (#10); the live view data channel format
follows the MIT-licensed [VicoCam](https://github.com/eddieb999-sudo/vicocam).

Species names: Gill F, D Donsker & P Rasmussen (Eds), IOC World Bird List,
multilingual version compiled by Peter Kovalik —
[worldbirdnames.org](https://www.worldbirdnames.org/), licensed under a
Creative Commons Attribution (CC BY) licence.

Not affiliated with Birdfy or Netvue.

The collage card's illustrations are by
[AvianVisitors](https://github.com/Twarner491/AvianVisitors) and
[HABirdDashboard](https://github.com/adamoberley/HABirdDashboard), under the MIT
licence; small versions of them are on this repository's `species-art` branch.
