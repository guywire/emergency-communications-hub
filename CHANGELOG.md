# Changelog

All notable changes to SignalMatrix (ECH) are documented here, newest first.
Format loosely follows [Keep a Changelog](https://keepachangelog.com/).

Full engineering detail (root causes, file locations, live-verification
notes) lives in `ECH_REQUIREMENTS_AND_PROGRESS.md`; `git log` has the
complete commit history. This file is the user-facing summary, starting
from v1.0.0-rc198 — earlier history predates this file.

## v1.1.165 (2026-11-28)

- Messages page on tablets: the page now fits the visible screen height
  (dvh) instead of running under the browser's bottom bar, the message list
  shrinks to make room, and the compose box is slimmer on short screens, so
  the Send button is no longer cut off at the bottom.

## v1.1.164 (2026-11-28)

- Messages page on tablets: the message column can now shrink, the right
  panel is capped at 40% of the screen, and the compose row wraps, so
  To / Priority / Send stay on screen.
- The right-panel resize grip is mouse-only (hidden on touch screens), ends
  cleanly if the browser cancels the drag, and a saved width that would
  squash the message column is discarded on load.
- "Broadcast all" now asks for confirmation and restores your previous
  adapter selection afterwards, so the next Send doesn't go everywhere.

## v1.1.163 (2026-11-27)

- Every connected desk phone gets an Intercom key to each other connected local phone (*80<ext>,
  auto-answer), on a free key and the ECH line (pbx_phones.intercom_exclude skips e.g. a guest extension).
- Wallpaper / screensaver / ringtone uploads work on classic Yealinks (T46S) too, and
  pbx_phones.wallpaper sets the same wallpaper on every phone.

## v1.1.162 (2026-11-27)

- Intercom: dial *80 + a local extension (101-110) and that phone auto-answers on speaker (PBX dialplan
  ech_intercom.conf; Asterisk drops the caller's own auto-answer header, so a plain Intercom key only rang).
- Desk-phone Push points Intercom keys aimed at a local extension at *80<ext>, on the ECH line when the
  key's own line isn't enabled (pbx_phones.intercom_code, "" turns this off).

## v1.1.161 (2026-11-27)

- Classic Yealinks: Push reads every line key from the phone's DSS Keys page (the cfg export leaves out
  keys at their defaults, such as Line key 1), so ECH's keys never land on a phone line. A blank Line
  key for an account that isn't enabled counts as free.

## v1.1.160 (2026-11-27)

- Classic Yealinks: Check/Push read the remote phonebooks from the phone's Remote Phonebook page
  (its cfg export leaves them out, so every push re-sent them and restarted the phone).

## v1.1.159 (2026-11-27)

- Desk-phone Push now works with classic Yealinks (T4x such as a T46S), not only the Android ones:
  ECH logs into their web UI the way it does, backs up the config, and imports only its own keys.
  Detected per phone; their local directory is left alone (they use the remote phonebooks).
- A phone on the mesh gets ECH's mesh address in its menu keys and phonebooks.
- The generic .cfg download refuses a server that isn't an address (an extension number such as
  102 produced menu keys pointing at http://102:8766, which no phone can reach).

## v1.1.158 (2026-11-25)

- MeshPhone check-in reports every mesh trunk to a directory PBX, not only those the directory already lists
  (a new PBX's list starts empty, so it never got any).
- Example numbers in the About page and config.yaml changed (one matched a common default password).

## v1.1.157 (2026-11-25)

- MeshPhone: optional hourly check-in to the MeshPhone directory (`radio_directory.meshphone.checkin`), the same
  form the directory's generator script sends, from ECH itself (no PHP, no dialplan changes): PBX name, host name,
  mesh address, type, and latency of each trunk the directory lists for this PBX.

## v1.1.156 (2026-11-25)

- MeshPhone map: a published trunk page that names its office code finds that directory office when its listed
  address is stale (e.g. a moved PBX), and its trunks match offices by office code first (one PBX can host
  several offices).

## v1.1.155 (2026-11-25)

- MeshPhone: `/meshphone/trunks.json` publishes this PBX's mesh trunks and their live Asterisk status (mesh and
  LAN only, internet trunks left out) for other copies of the map; advertise it on the node as "PBX Trunk Status".

## v1.1.154 (2026-11-25)

- MeshPhone: the directory copy now follows the map's `map_refresh_hours` (fetched an hour before each map),
  so a map rebuilt more often isn't built from an old directory. This station: twice a day.

## v1.1.153 (2026-11-25)

- MeshPhone map: trunks PBXs publish themselves (an advertised "PBX Trunk Status/Report" page: JSON, Asterisk's
  `iax2 show peers` text, or a trunk table) are read once a day and shown live from that PBX, replacing the
  directory's report for that trunk and adding trunks the directory lacks.
- About page: how to publish your PBX's trunks from Asterisk/FreePBX (qualify, a cron'd `iax2 show peers` file,
  the AREDN service name), without opening AMI.

## v1.1.152 (2026-11-25)

- AREDN Services Map: the hourly look for other copies reuses the mesh's service list from the last region
  check (every 6 h) instead of fetching the whole list from the node each hour (about 24 to 4 fetches a day).

## v1.1.151 (2026-11-25)

- AREDN Services Map: DAPNET / POCSAG paging has its own kind (was Mail). Listings that are only an address
  (e-mail, Winlink, packet BBS) with no service behind them are under Contact addresses, off until ticked.

## v1.1.150 (2026-11-25)

- AREDN Services Map: names like "EmmePBX" or "Shack phone" are under Other phones & PBXs; a host name with
  "pbx" counts only when the name says nothing else; copies of this map are under Maps.

## v1.1.149 (2026-11-25)

- AREDN Services Map: a service named "mesh phone(s)", or at a host named like "...-pbx", is now under
  Other phones & PBXs instead of Other.

## v1.1.148 (2026-11-25)

- AREDN Services Map About page: links to the GitHub repos (this map on its own, and SignalMatrix), and each
  part of the mesh in Status shows how many requests and MB its last check made from here.

## v1.1.147 (2026-11-24)

- AREDN sharing: a part of the mesh taken from another copy comes due again
  1-3 h (random) after that copy's own check, so the original checks first and
  the others take its fresh result, instead of all checking at the same moment.
- Other copies are looked for every hour (one request to the node for the
  service list, a small info request to each copy); the About page's Status
  shows them as soon as they answer. Full checks stay once a day per part.

## v1.1.146 (2026-11-24)

- Mesh map About page: a Status section. When each part of the mesh was last
  checked and by which station, when the next check is due, and the other
  copies of this map found on the mesh (whether each answered, and when),
  plus whose results were used. services.json carries it as "sharing".

## v1.1.145 (2026-11-24)

Fixes from a review of v1.1.142-144:
- mDNS (ech.local) offers only this box's main addresses again; the mesh VLAN
  and other interface addresses go only into the certificate.
- The newer service kinds look at a service's name and link path, not its host
  name (mesh host names like "-hap" or "-fire-" no longer decide the kind);
  "ics" alone (calendar files) is no longer CAD.
- A checklist saved before the new kinds now shows them where their services
  were shown before (in Other) and on /aredn/.
- A restart no longer stamps old saved results with the current time.
- Certificate extra names: a wildcard no longer adds a bare "*"; the log shows
  the cleaned names.

## v1.1.144 (2026-11-24)

- Mesh map: the Services checklist is grouped: Phones (MeshPhone offices &
  trunks, then other phones & PBXs), Emergency & coordination, Messaging,
  Radio, Cameras & sensors, Network. Clicking a group's heading ticks or
  clears the whole group; the Services tab's kind filter uses the same groups.

## v1.1.143 (2026-11-24)

- Mesh map: the Services checklist and the map key scroll when they're taller
  than the map, so every service kind can be reached on a small screen.

## v1.1.142 (2026-11-24)

- Mesh map: more service kinds broken out of "Other": CAD / dispatch, EOC /
  agencies, file sharing, phones / PBXs, collaboration, ham tools / logging,
  mesh status / monitoring, network tests, and network gear (switches, routers,
  sector links; off by default like Other). Owners' tags ([cad], [files],
  [pbx], [eoc], [status] ...) pick the kind exactly.
  Services saved as Other move to the new kinds at once, without a new check.
- HTTPS certificate: every interface's address is in it (the mesh VLAN was
  missing), and tls.extra_names adds names such as the box's AREDN name
  (a .local.mesh name gets its short form too).
- Tests: the full run exits by itself again (two tests left a database open);
  plain `pytest` only looks in tests/.

## v1.1.141 (2026-11-24)

- Cameras: a camera host whose RTSP port is open gets up to three RTSP DESCRIBEs
  (no login) on its brand's usual stream paths (Reolink, Hikvision, Dahua /
  Amcrest, Axis, then generic). A stream that plays without a password shows
  "stream open" and links: Open in VLC (an .m3u playlist), the rtsp:// link, copy.
  rtsp:// cameras get the same links. Streams are shared between copies, checked
  against the known paths.

## v1.1.140 (2026-11-24)

- Mesh map (/meshphone/, /aredn/, /cameras/): the map key shows only the parts
  for layers that are on (MeshPhone PBXs and trunks, cameras), and the MeshPhone
  figures above the map show only with the MeshPhone layer, in four short items.
- Less text about how often things are checked: popups say "Checked 3 h ago"
  (and by which station if shared); the per-region list on Services is gone.
- About page rewritten short; it no longer singles out the directory's maintainer.
- Cameras: Reolink, Hikvision, Dahua, Amcrest, UniFi Protect and Foscam web pages
  are "password needed", not "open" (their login form is drawn by script, so the
  page had no password field to find); so is any page titled Login / Sign in.

## v1.1.139 (2026-11-24)

- **AREDN services checked by region and shared between stations.** The mesh is
  split into four regions by the second octet of the advertising node's address;
  one region is checked every 6 h, so each is checked once a day and the load is
  spread out. ECH now speaks the same exchange as the standalone AREDN Services
  Map: a region another copy checked within 4 h is used instead of re-checking,
  but only if its Ed25519 signature verifies (key pinned per station), it lists
  only services our own node lists, it covers 90% of them, and a random 5% (8-30)
  re-checked from here mostly agrees (else that signer is distrusted for 7 days).
  Peer endpoints `/peer/v1/...` answer mesh / LAN addresses only.
- **Map tiles for the mesh page without internet.** `/meshphone/` now gets its
  tiles from ECH: an optional offline MBTiles file, ECH's cache (200 MB), the
  internet, or other copies on the mesh. Other copies are served from the file
  and cache only, never fetched from the internet on their behalf.
- **AMPRNet addresses count as the mesh** for the no-login mesh pages: 44.0.0.0/9
  and 44.128.0.0/10 only (44.192.0.0/10 was sold in 2019).

## v1.1.138 (2026-11-23)

- **MeshPhone polls once a day.** The mesh measurement (host list, PBX IAX2 pokes,
  phone SIP pings, trunk reports) now runs every 24 h instead of every 6 h, and the
  MeshPhone offices and white pages are fetched over the mesh once a day instead of
  hourly. Cameras and services were already daily. `map_refresh_hours` still overrides.

## v1.1.137 (2026-11-23)

- Map: icons instead of text labels, with the label on hover (click still opens the details). POTA a pine, SOTA a mountain, On the Air a flag, DX Cluster an antenna, PSK Reporter signal bars, each in its layer colour; military / rescue aircraft just the plane or helicopter; Gloucester Hill (NGR&S) reports a dashed diamond fading with age, and its site an antenna; MeshPhone offices just the phone. The Map key shows the icons, including what the military / rescue colours mean.

## v1.1.136 (2026-11-23)

- Map: aircraft are an SVG plane turned to their track (helicopters, ADS-B category A7, get a helicopter), on the map and in the military / rescue layer; the Map key shows the plane. The common APRS symbols are drawn the same way in the APRS colour: digipeaters as a star with their overlay letter, house, house with yagi, weather station, car. Other APRS symbols keep the standard symbol image.

## v1.1.135 (2026-11-23)

- Map: Meshtastic, MeshCore, Winlink RMS and AIS markers are SVG icons in their network colour, outlined and transparent around the shape, like the MeshPhone phones: Meshtastic's "/Λ" mark, MeshCore as three linked nodes, Winlink as an envelope, AIS as a hull turned to its course (an anchor when stopped). Repeaters are drawn a little bigger; offline nodes still fade. The Map key shows the same icons and follows your colour settings; Winlink has its own key entry.

## v1.1.134 (2026-11-23)

- MeshPhone PBXs are drawn as a small rotary-phone icon in their status colour (transparent around the shape, outlined; blue outline = found only on the mesh, faded = not answering) instead of dots, on the MeshPhone page, its legend and the map's MeshPhone layer.

## v1.1.133 (2026-11-23)

- AREDN checklists (map panel and shared mesh page) are one flat "Services" list: MeshPhone offices and cameras are kinds like the rest, and All / None covers them too.

## v1.1.132 (2026-11-23)

- Map: one "🛰 AREDN mesh…" checklist for MeshPhone offices, cameras and every service kind, in its own panel that stays open while you tick boxes (the kind chips in the Layers menu closed it on every click). Saved layer profiles still switch these layers.
- Shared mesh page: one "Map layers" checklist (MeshPhone, cameras, service kinds with all / none) instead of two controls.

## v1.1.131 (2026-11-23)

- AREDN services: time servers get a real NTP query (UDP) and show their stratum; the first pass tested them over TCP, so most showed "not answering".

## v1.1.130 (2026-11-23)

- AREDN services: everything advertised on the mesh, sorted by kind (ADS-B and AIS receivers, satellite receivers, cameras, packet / BBS, Winlink, APRS, TAK, Meshtastic / MeshCore, radio / SDR / AllStar, chat, weather, time servers, mail, internet gateways, power / solar, maps, wikis), checked once a day and placed at the node that advertises it. ADS-B and AIS receivers are also checked for a public data feed (aircraft.json / ships.json). Phones stay on the MeshPhone map.
- Map: "AREDN services" layer with a chip per kind. Shared mesh page (/meshphone/): an "Other AREDN services" layer with a kind checklist, a Services tab, and /aredn/ to open it on the services.
- Messages: double-click a channel to mute or unmute it (single click still focuses it).

## v1.1.129 (2026-11-23)

- Messages: mute individual channels on any adapter from a "🔇 Mute…" menu at the end of the adapter's channel bar (works on phones; right-click a channel still works too). Muted channels show struck through, stay out of "All ch", "All traffic" and the unread count, and can still be opened by clicking them. Display only: they're still received, logged and bridged.
- Adapter and channel mutes are saved to your ECH account instead of the browser, so they follow you between devices. Mutes already set in a browser are carried over the first time it loads.

## v1.1.128 (2026-11-23)

- MeshPhone map page (/meshphone/, shared with the mesh): the AREDN cameras are on it too, as a map layer you can switch on and off next to the MeshPhone offices and trunks, and a Cameras tab with a searchable table (status, what it is, software, which app views it, link). /cameras/ opens the same page as an "AREDN Camera Map", cameras on and the phone layers off. Same access as the MeshPhone page: no login on the mesh and LAN, ECH login from anywhere else.

## v1.1.127 (2026-11-23)

- Map: search areas 1.75x wider. PSK Reporter 525 km, DX Cluster 875 km, river gauges 140 km, tides 105 km (10 stations), water temperature 265 km. On this station's config: adsb.lol 250 nm (its maximum), OpenSky, AISHub and Winlink boxes 1.75x each way (OpenSky polled every 7.5 min so the bigger box stays inside the anonymous credit limit), APRS-IS 105 km, AirNow stations / fires / smoke and water bodies 1.75x.

## v1.1.126 (2026-11-23)

- AREDN cameras: web cameras are checked by IP with their mesh name as the Host header (this server doesn't resolve .local.mesh names, so the first check marked nearly every web camera "not answering"). A redirect to a login page counts as "password needed".

## v1.1.125 (2026-11-23)

- Map: new "AREDN mesh" layers. **MeshPhone offices** places each MeshPhone PBX at its AREDN node, coloured by whether it answered the last check, with the trunks between them (same data as /meshphone/). **AREDN cameras** shows the cameras and video streams advertised on the mesh, at the node that advertises them, checked once a day: open / password needed / not answering, what it is (still image, live MJPEG, RTSP stream, web page), the software where it can tell (motionEye, Frigate, Hikvision, Dahua, Reolink ...), which app views it, and the other camera-app ports the camera answers on. Passwords in advertised links are masked in the text.
- Map: the military / rescue aircraft key is now a short section of the regular Map key instead of its own box (the markers are labelled).

## v1.1.124 (2026-11-23)

- MeshPhone map (/meshphone/): viewable from the internet too when logged in to ECH. On the mesh and the LAN it still needs no login; from anywhere else it sends you to the login page first.

## v1.1.123 (2026-11-23)

- MeshPhone People: status for far more people, not just this PBX's phones and the ~33 advertised as AREDN services. Phones on the mesh named for their owner (e.g. "N0CALL-phone", "N0CALL-SIP-T26P") and advertised phones that link to a host get a SIP OPTIONS ping each refresh: "phone answers" when one replies. Everyone else shows whether their office's PBX answers ("PBX up" / "PBX down"), with the office found by name or, for white-pages entries listed under an old PBX name, by the office code / dialplan that covers their number (which also fills in their location). People on a PBX that's no longer on the mesh or in the directory still show no status.

## v1.1.122 (2026-11-22)

- MeshPhone map: every office links to its AREDN node (by name on the mesh, and by IP). PBXs not in the directory show the numbers they list and the IP to dial, marked "not dialable by MeshPhone number", without the long explanation.
- The mesh host list fetch retries, and a failed refresh is retried after 10 minutes instead of 6 hours.

## v1.1.121 (2026-11-22)

- MeshPhone People: the only white pages on the mesh is a copy frozen in October 2025, so each directory office's admin is added where it's missing (operators who joined since were absent). People on this PBX show online / offline from Asterisk's registrations; people whose phone is advertised as an AREDN service show "on the mesh". Online people sort first.

## v1.1.120 (2026-11-22)

- MeshPhone map: PBXs found on the mesh but not in the directory get their own marker (dashed blue ring) and legend entry, and an Offices filter. Every office shows its white-pages people with their numbers and the number block they share (e.g. 937-10xx), and mesh-only PBXs say how they can be reached: they aren't in the routing guide, so their numbers work only from PBXs that trunk to them.

## v1.1.119 (2026-11-22)

- MeshPhone map: a PBX reached only through one of our qualified trunks is located by its AREDN node too (its node's location wasn't fetched).

## v1.1.118 (2026-11-22)

- MeshPhone map: when the host list can't place a PBX under a node it verifies (or the PBX isn't in any node's device list), a traceroute finds the node: the hop before the PBX. Directory offices that don't answer and have no host left on the mesh aren't shown (listed in the summary as dropped), nor are trunks to them. Offices past the date line (Australia, New Zealand) are drawn west of the Americas on the same map instead of on the next copy of the world.

## v1.1.117 (2026-11-22)

- MeshPhone map: a PBX's AREDN node is matched on its LAN (/27, AREDN's largest) and checked against the node's own LAN address before its location is used, so a PBX is no longer placed at an unrelated node whose mesh address happens to share a /24. Generic directory hostnames ("freepbx", "raspbx") no longer match other people's hosts. AllStar-only nodes aren't added as MeshPhone PBXs. Offices served by one PBX are shown as hosted (PBX location vs the area the office serves) instead of as wrong locations.

## v1.1.116 (2026-11-22)

- MeshPhone map rebuilt around the mesh: the WT0F directory is only the guide (offices, codes, trunk lists); the facts are polled from the PBXs and the AREDN nodes they sit behind. Locations come from each PBX's parent node (its published coordinates and grid square, turned into a place name once and cached), so offices whose directory location is wrong are placed correctly and flagged with the distance. PBXs found on the mesh by host name or advertised service but missing from the directory are added, named from their admin's white-pages listing, with numbers from their node's services. White pages are fetched from the PBXs themselves (newest copy wins), and each person shows their office's location.
- Trunk status and latency: per direction from what PBXs report about their own trunks (with the report date), our own trunks from Asterisk, lines coloured by latency; trunks no one reports are drawn faintly with what can be checked from here. The Offices list shows each trunk's status.
- `radio_directory.meshphone.hosts_url` names the local AREDN node's sysinfo (no built-in default).

## v1.1.115 (2026-11-22)

- MeshPhone map: an office this PBX has a working trunk to now shows as up at the trunk's address, even when its directory address and mesh host names don't answer (one showed "no answer" beside a verified trunk).

## v1.1.114 (2026-11-22)

- MeshPhone network map, shared with the whole AREDN mesh at `/meshphone/` (no login; mesh and LAN addresses only, read-only). Unlike the directory's own map, it is measured: every 6 hours (`radio_directory.meshphone.map_refresh_hours`) this PBX sends each office an IAX2 POKE, which any Asterisk answers before login, so each PBX shows as answering (with round-trip time), not answering, or no address. Offices whose listed IP is dead are also tried at PBX-named mesh hosts of the admin's callsign, and shown as "moved" when one answers. Our own trunks are verified from Asterisk with its latency; other links are "both ends up", "one end down" or "unknown", thin when only one office lists them. Includes a searchable office directory (codes, number patterns, admin name, callsign, phone and email) and the MeshPhone white pages. Set `radio_directory.meshphone.own_office` to this PBX's office name.

## v1.1.113 (2026-11-22)

- Meshtastic MQTT: bot replies go back on the exact channel the question came in on. Channel names are case-sensitive in Meshtastic ("Bot" and "bot" are different channels), and a question on "Bot" was being answered on "bot", where the sender never saw it and the reply was filed under a different channel pill. A channel ECH has no key for by that name but opens with a fallback key now remembers that key, so replies to it are encrypted the same way.

## v1.1.112 (2026-11-22)

- Military / rescue layer redrawn: every marker is labeled (callsign or registration, MIL / RESCUE / HELO / EMERG, type, altitude), in colors no other layer uses (white military, magenta rescue, cyan helicopter, red emergency). Past Gloucester Hill reports are dashed, fading "◇ C130 · 2h ago" tags at the last place we tracked that aircraft, one per aircraft, hidden while it's in the air on the map; a legend explains them and picks 2 / 6 / 24 h of past reports (6 h default).
- Aircraft popups link to FlightAware, adsb.lol, ADS-B Exchange, the FAA registry (US N-numbers) and Planespotters photos; the regular ADS-B popup also shows adsb.lol's type, registration and military flag.

## v1.1.111 (2026-11-22)

- New aircraft source: adsb.lol, the free community ADS-B network (`type: adsb_lol`, no key). Polls a radius around the base (default 150 nm, every 60 s) and adds aircraft the local receiver and OpenSky miss, with their ICAO type, registration and adsb.lol's military flag. Shown as map aircraft like the other feeds; nothing is added to the message feed.
- Military / rescue layer uses that military flag and aircraft type (helicopter types such as H60, AS65, R44 count as helicopters), names the feed each aircraft came from, and prefers our receiver, then adsb.lol, then OpenSky when several report the same aircraft.

## v1.1.110 (2026-11-22)

- Map, Live overlays: "Military / rescue aircraft". Our ADS-B receiver's and OpenSky's aircraft classed as emergency (squawk 7500/7600/7700), military (US military ICAO block AE0000-AFFFFF, military callsigns such as RCH/SAM/PAT), rescue/medical (LifeFlight/medevac callsigns, US Coast Guard C####) or helicopter (ADS-B category A7), drawn in their own colors with a toast when a new one appears; refreshes every minute.
- The same layer compares with NGR&S, the New Gloucester gateway's Meshtastic MQTT channel that posts only military, helicopter and LifeFlight traffic (no positions): each spot from the last 24 h is matched by ICAO hex to our own track history and drawn where we saw that aircraft; the ones only Gloucester Hill heard are listed on its label, with the 7-day overlap. NGR&S's tags also teach our classifier (a LifeFlight tail it tagged shows as rescue when we see it). `GET /api/aircraft/watch`.

## v1.1.109 (2026-11-22)

- Mesh bot `id` reply shows only the 4-character grid square (it showed 6, which puts the station within a few km), the same privacy line as the `grid` command.
- Live config: the bot listens on a Meshtastic channel named `bot` on both Meshtastic adapters (default key on MQTT, slot 2 on the radio), answering every message there.

## v1.1.108 (2026-11-22)

- Mesh bot on Meshtastic. Meshtastic labels channels differently from MeshCore (MQTT by name, "MaineNet"; a Meshtastic radio by number only, "ch1"), so bot channel entries can now name the adapter: `meshtastic-mqtt-me/MaineNet`, `Meshtastic/ch1`. Plain number entries (`ch2`, `2`, `#bot`) apply to MeshCore only, so they no longer also catch a Meshtastic radio's channel 2. Works in `channels`, `mention_required_channels`, `respond_all_channels` and `banter_channels`.
- Bot replies on Meshtastic MQTT go back on the channel the message came in on (they went out the adapter's default channel, LongFast), and a Meshtastic direct message (`!xxxxxxxx` sender) gets a direct reply instead of a channel broadcast.

## v1.1.107 (2026-11-22)

- Hunting finds its Wildlife Management District and expanded-archery status from the base location, using MDIFW's own GIS layers (looked up once, cached in `hunt_area.json`). Seasons limited to specific WMDs (the extended muzzleloader) show only where they apply; expanded archery shows only inside an expanded archery area, with a note when one is within 10 km. `outlook.hunting.wmd` / `expanded_archery` still override.

## v1.1.106 (2026-11-22)

- Outlook, News and Markets cards can be hidden (✕ on each card; "Show N hidden" at the bottom of the tab brings them back), remembered per browser alongside the card order.
- Desk phone XML browser: new "Outlook" menu (second item on the ECH menu) with Hunting, Maple sap, Garden / tomatoes, Skiing, Trains, Doom-o-meter and the full Market board, plus "Fishing" among the bot screens.
- Settings > Desk phones: "Download .cfg" for Yealinks ECH can't log into (T4x such as the T45, T5x: Push uses the Android phones' web API). Same keys as Push (ECH line keys from key 2, remote phonebooks, voicemail key, `cid_source = 6`), to import on the phone under Settings > Configuration > Import CFG.

## v1.1.105 (2026-11-22)

- Messages page right panel: wider by default (380 px), resizable by dragging its left edge (double-click resets, remembered per browser), tabs wrap instead of squeezing, and the node filter bar only shows on Nodes. News and Markets have their own tabs now; Outlook keeps the local cards.
- Outlook gains a Conditions card (the bot's fishing, tide, marine, air-quality, sun, moon and space-weather lines) and a Hunting card plus bot `hunt` (or `deer`): which Maine 2026 deer seasons are open (MDIFW dates, including expanded archery to Dec 12 and the extended muzzleloader Dec 7-12 in WMDs 12-18 and 20-29), Sundays closed, today's legal hours (30 min before sunrise to 30 min after sunset, computed locally), and a 7-day deer-movement estimate (cold snaps, wind, rain, tracking snow, the rut, the moon). `outlook.hunting.wmd` limits the list to your WMD; `expanded_archery: false` hides that season.
- Maple sap now needs a real winter first: the season counts only from mid January to April and after a cold spell in the last 45 days (10+ days that stayed below freezing, or 150+ freezing degree-days, from Open-Meteo's recent history). November freeze-thaw days are reported as thin fall flow, not a run.
- Mesh bot help page 1 now lists doom, garden, hunt, sap, ski and trains; the rarer commands moved to page 2.
- Map, Environmental layers: Storm tracking (radar storm cells with their 1-hour projected path and hail/tornado signatures from IEM's NEXRAD storm attributes, today's SPC tornado/wind/hail reports, NHC tropical cyclone cones and tracks; refreshes every 5 min), Snow depth (NOAA NOHRSC daily analysis), Mold risk (an estimate on a grid around the base: share of hours with humidity 80%+ at 50-90°F, past 2 days and next 2, from Open-Meteo), and Pollen (Google Pollen API heatmap through the server, only with `map_layers.google_pollen_api_key`: there is no free US pollen map).

## v1.1.104 (2026-11-22)

- Outlook tab: the cards can be put in any order (up/down arrows on each card, "Reset order"), remembered per browser.
- Outlook tab gains Markets, Local news and World news cards. The market board (delayed Yahoo quotes) is grouped: index futures (S&P 500, Nasdaq-100, Dow, Russell 2000), energy (crude, heating oil, gasoline, natural gas), metals (gold, silver, copper), rates and currency (10-yr yield, dollar index, EUR/USD, CAD/USD), crypto (Bitcoin, Ethereum), commodities (lumber, corn), plus the VIX and Kalshi "closes up today" odds. Configurable as `markets.panel`. The bot's `markets` reply and the phone screen are unchanged.
- Garden card and bot `garden` (or `tomato`): USDA hardiness zone for the base location (2023 map via phzmapi.org), and tomato timing: start seeds indoors 6-8 weeks before the typical last frost, plant out 1-2 weeks after it, checked against this week's forecast lows (50°F+ nights to plant, frost warnings). Frost dates are typical for the zone; set `outlook.garden.last_frost: "05-15"` (and `first_frost`) for local dates.

## v1.1.103 (2026-11-22)

- Mesh bot answers "are you a bot?" (and "r u a bot", "is this a bot?", "are you human?"...) with a whimsical railroad line. New `banter_channels` (live: Public, ch0): the bot answers only that question there, never commands, at most once per 10 minutes per channel (`banter_cooldown_sec`). Other bots' messages and questions addressed to someone else (`@[Bob] are you a bot?`) are ignored.
- NWS warnings on the Public channel, without the noise (`weather_service.public_alerts`): life-safety warnings only (tornado, blizzard, flash flood, high wind, hurricane, civil emergency...; no watches or advisories), one short line per storm ("NWS Blizzard Warning until Tue 7PM: Knox, Waldo. Details on #weather"), updates and continuations not reposted, the same event type at most every 12 h, at most 3 posts a day, and only Extreme alerts during quiet hours (22-7). What was posted is saved in the DB, so a restart doesn't repost active warnings.
- New Outlook (`ech/core/outlook.py`), on a new Outlook tab on the Messages page, at `/api/outlook`, and as bot commands:
  - `sap` (or `maple`): freeze-thaw sap-run forecast for the base location from the NWS gridpoint forecast (good = a 20-28°F night then a 40-50°F day), with the tapping season.
  - `ski`: 7-day outlook for Camden Snow Bowl, Sugarloaf, Sunday River and Saddleback (configurable): new snow, powder days, snowmaking weather (wet-bulb hours), rain.
  - `trains`: scheduled Amtrak trains at the nearest rail stations (for example the Downeaster), from Amtrak's GTFS feed, refreshed weekly. Schedules, not live positions.
  - `doom` (or `apocalypse`): a tongue-in-cheek doom-o-meter built from real data: geomagnetic Kp (with an aurora heads-up), asteroid close approaches (JPL), the week's significant earthquakes (USGS), local NWS warnings and the Doomsday Clock (85 s, Jan 2026). Zombies 0%.
  - Operator feed notes (source "Outlook") when a sap run is coming in season, a powder day is forecast, a geomagnetic storm makes aurora possible, or an asteroid passes inside the Moon's distance.
- Desk phone: who is talking now shows on the Yealink. Asterisk was setting the call name but never sent it to the phone: the endpoints had no identity header turned on, and the connected line had no number. Live PBX: `send_pai`, `send_rpid`, `trust_id_outbound` on 101-110. ECH now sets the number along with the name, and phone provisioning sets `account.N.cid_source = 6` (PAI/RPID before From) so the phone takes the update. Push the phone settings again from Settings to apply that.

## v1.1.102 (2026-11-22)

- Mesh bot help has two pages, each one message: `help` ends with "help 2: more", and `help 2` (or `help more`) lists the rest: anomalies, contest, dad, leaderboard, localnews, mud, repeat, score, sentiment, skywarn, status, strip, trivia, water. A test checks every command appears on one of them.

## v1.1.101 (2026-11-21)

- Meshtastic MQTT gateway announces its NodeInfo on every channel it has a key for (LongFast and MaineNet), not only the TX channel, so MaineNet listeners see its name. `nodeinfo_interval: 0` now really means never (it used to announce back to back).
- Live config: the gateway is now named "SignalMatrix" (short "SM").

## v1.1.100 (2026-11-21)

- Meshtastic MQTT: bridged posts now come from a separate virtual node, "MeshCore Bridge" (short name MCB, its own stable node id), instead of the gateway node, so the gateway's name isn't on every relayed message. It announces its own NodeInfo the first time it posts on a channel, then with the gateway's regular announcements. ECH treats its packets as its own (never re-received or re-bridged). The operator's own posts still come from the gateway. Per adapter: `bridge_node: {long_name, short_name, node_id}`, or `bridge_node: false` to turn it off.

## v1.1.99 (2026-11-21)

- Bridges skip other bots' messages (the same filter the mesh bot uses, now shared in `ech/core/botfilter.py`): names ending a word in "bot", "Pong!", "[a1b2] ..." tags, node lists and other multi-line reports. On by default per rule (`ignore_bots: false` turns it off), counted as `dropped_bot`.
- Live config: the Meshtastic ch1 <-> MeshCore #test bridge is disabled.

## v1.1.98 (2026-11-21)

- Mesh bot privacy fix: "keep mesh off grid" in an @-mention on Public ran the `grid` command, and the bot broadcast the station position to four decimals. On channels a command now has to start the message (after any @-mention), and `grid` with no arguments gives only the 4-character square, never coordinates. Usage examples no longer point near the station.
- Live config: the bot no longer watches Public (ch0) at all, @-mentions included.

## v1.1.97 (2026-11-21)

- M17 voice carries the station position as GNSS META (M17 spec 2.0 layout, same as libm17), so reflector dashboards show our grid square. Default is the centre of the 6-character square (about 5 km), not the exact hub location. Per adapter: `position: grid6 | exact | off`, or `grid: FN54kc` to set it.

## v1.1.96 (2026-11-21)

- Fix: real desk phones on 760/761 heard noise and sent unintelligible M17 audio. Since v1.1.90 the live-audio extension used Dial(AudioSocket/...) without a codec, so the channel took the phone's G.711 u-law and ECH read those bytes as 16-bit linear audio (noise, at half the expected rate). The dialplan now forces c(slin). Simulated test with u-law phones: correlation with the clean speech went from 0.17 to normal.

## v1.1.95 (2026-11-21)

- Desk phones on live audio (760/761) get a 300 ms jitter buffer played out on a steady 20 ms clock, so internet gaps from the reflector (320 ms seen) no longer cause skips. It re-buffers after running dry and never lets the delay grow past 1.5 s.

## v1.1.94 (2026-11-21)

- M17 transmit leveller: hot microphone audio is turned down toward -20 dBFS and peaks limited to -3 dBFS before Codec2, which garbles clipped input (a desk phone sending -6 dBFS average came back unintelligible). Quiet audio is not boosted. The transmit log line says how much it turned the audio down.

## v1.1.93 (2026-11-21)

- M17 transmit log also counts gap frames (40 ms the transmitter had to fill with silence because no microphone audio arrived in time), for diagnosing choppy audio.

## v1.1.92 (2026-11-21)

- M17 echo test from a desk phone: during a 760/761 call press *43 (the PBX echo-test code) instead of *99, talk, then #. The reflector's #PARROT plays it back to that call only.
- The M17 transmit log line now shows the microphone level (peak and average dBFS, or "silent"), so a transmission without audio is obvious.

## v1.1.91 (2026-11-21)

- Who is talking: desk phones on 760/761 now show the M17 caller's callsign as the call name ("M17: W1ABC", "M17 (quiet)", "You are transmitting"), via a connected-line update. AllStar listening on the web page shows the keyed linked node with its callsign and place from the node directory (polled from `rpt xnode` while someone listens), or "local user" when someone on our node keys up.

## v1.1.90 (2026-11-21)

- Push-to-talk. Web Listen page: a "Hold to talk" button (or hold the space bar) for M17 links that can transmit, and for AllStar through a new "Talk on AllStar" button (the web phone calls 750, press sends *99, release sends #). Echo test sends M17 to #PARROT so you hear yourself back. 3 minute limit, on-air timer.
- M17 transmit: ECH Codec2-encodes the microphone and sends a paced M17 voice stream to the reflector under the station callsign. It refuses while someone else is talking, and on listen-only links. Desk phones on 760/761 use the same keys as AllStar: *99, wait for the beep, talk, # to stop.
- Web phone keypad sends key presses during a connected call (IVRs, AllStar commands).
- AllStar node directory on the desk phone: nodes in your state, callsign search and node lookup from AllStarLink's public node list (cached daily). Each node has Link and listen, Link listen-only, Link transceive (asks first) and Disconnect.
- "How to talk" help on the phone (AllStar and M17 menus) and the web page. M17 rows show "RX only" when they can't transmit. Listen page buttons line up.
- Mesh bot: no more "Unrecognized command" spam on #bot. It ignores other bots (names ending in "bot", bot-shaped replies), messages addressed to someone else, and unknown words unless they @-mention it. New `mesh_bot.ignore_senders` and `ignore_bot_names`.
- Mesh bot `max_hops` (off by default): channel requests from farther than N hops are answered only when they @-mention the bot, so ECH serves the local mesh and leaves distant users to their own bots. DMs are not affected.

## v1.1.89 (2026-11-20)

- Market sentiment instead of predictions: VIX with a plain level (calm / normal / elevated / high fear) and Kalshi's daily odds that the S&P 500 and Nasdaq-100 close up today (mid of bid/ask on KXINXDUD / KXNASDAQDUD, public market data, no account).
- Bot: `markets` now fits futures, VIX and Kalshi odds in one message; new `sentiment` (alias `kalshi`). Phone Markets screen shows all three. Series configurable under `markets.kalshi`. Market odds and quotes, not advice.

## v1.1.88 (2026-11-20)

- News and markets: bot commands `news` (world), `news local` / `localnews`, `headlines`, and `markets` / `futures` (NQ and ES index futures, delayed quotes). Desk phone ECH menu: World news and Local news (headline lists; each opens its summary) and Markets (NQ, ES futures with change and day range).
- Sources (no API keys): world = BBC World + NPR World; local = Penobscot Bay Pilot + Bangor Daily News; futures = Yahoo Finance chart data (unofficial, delayed). Headlines cached 15 min, quotes 3 min. Configurable under `news.local`, `news.world`, `markets.symbols`.
- Bot help lists news and markets (status and water still work, dropped from the 160-character help line); the Settings bot test console knows the new commands; double-escaped feed HTML is cleaned.

## v1.1.87 (2026-11-20)

- Pick M17 reflectors and modules from the front end: a "Change…" picker on each M17 source on the Listen page (saved servers, the reflector directory, or Other… for any host; module A-Z), suggestions on the Settings host field, and "Change reflector…" on the phone's M17 panel (20 per page, then a module). Every server you switch to is remembered in config.yaml `m17_reflectors`.
- Reflector directory: Pi-Star's M17 host file, fetched at most daily and cached (m17_reflectors.json next to ech.db), so the picker still works from saved + cached entries when the source is down. Sources configurable under `m17_directory.sources`. API: GET /api/m17/reflectors, POST /api/m17/reflectors/refresh.

## v1.1.86 (2026-11-20)

- Desk phone: new "AllStar" and "M17" line keys (XML panels). AllStar: linked nodes, listen (750-752), link any node by number (listen only), disconnect all. M17: listen live (760), change module A-Z (saved like the Settings switch), recent messages. Both also in the ECH menu. Push to phones places the keys; config pbx_phones.allstar_key / m17_key: false to skip.
- Extensions 760/761 play live M17 voice from the first/second M17 adapter (by name) on any phone; listed in the Audio Streams directory.
- AudioSocket sessions send keepalive silence: Asterisk 22 hangs up an AudioSocket call after 2 s with no audio either way (seen on a quiet M17 module).

## v1.1.85 (2026-11-20)

- Web phone shows "unknown caller" when an inbound call has no caller ID.
- Requirements: O191 marked done (except DMR); O192 records the DMR audio options (hardware vocoder, mbelib-neo with its AMBE+2 patent caveat, md380-emu, or AllStar-bridged talkgroups).

## v1.1.84 (2026-11-20)

- New Listen page (Radio menu, O191): play the PBX internet streams in the browser (ECH relays the MP3), listen live to the AllStar node (with link/unlink controls and W1PBR presets) and to M17 voice (Codec2 decoded on the server), with a talker label and level meter.
- Web phone: extension 111 in the browser. Mark yourself available and calls to 111 ring the page (caller hears ringback); call any extension, stream, AllStar or Hams Over IP number. Microphone needs the HTTPS port. Viewers can listen but not use the phone.
- Under the hood: ECH runs an Asterisk AudioSocket endpoint on 127.0.0.1:9093 and writes /etc/asterisk/ech_audio.conf ([ech-audio]); config `pbx_audio` (allstar_node, webphone_ext, audiosocket_port).

## v1.1.83 (2026-11-19)

- Desk phones get a separate "Audio Streams" directory: internet streams (7xx), AllStar access (750-752) and the Hams Over IP audio feeds (900xx), as a third remote phonebook (/phonebook-streams.xml), a Contacts group and a book in the ECH menu's Directory. Those entries leave the main ECH directory.
- Requirements: O191 (listen to streams and digital-voice adapter audio in the web browser) added.
- PBX AllStar node is now KN0O's registered node 63018 (server config): 751/752 link to W1PBR and listen; 750 joins the node in phone mode.

## v1.1.82 (2026-11-19)

- PBX moved to AllStarLink 3 (Asterisk 22 + app_rpt), replacing the source-built Asterisk 20; all PBX configs carried over (phones, voicemail, HOIP, MeshPhone, AREDN guest, streams, ECH AMI). Desk phones reach AllStar on 750 (local node, phone mode) and 751/752 (W1PBR Pen Bay ARC hub 620860 / 147.060 repeater 620861, listen). Linking to public nodes needs a registered AllStarLink node number. Internet streams now use 700-749.

## v1.1.81 (2026-11-19)

- PBX stream 709: SomaFM Black Rock FM.

## v1.1.80 (2026-11-19)

- Internet audio streams on the PBX: dial 701-723 on a desk phone for SomaFM (Groove Salad, Dub Step Beyond, The Trip, Vaporwaves, DEF CON, Space Station, Drone Zone, Secret Agent), Nightride FM synthwave (Nightride, Chillsynth, Darksynth), 1.FM Amsterdam Trance, RauteMusik Trance and UK Bass Radio. Add or drop streams with `pbx_streams.streams` in config.yaml (ext 700-799, MP3 only); ECH writes /etc/asterisk/ech_streams.conf and reloads the dialplan at startup. Streams are listed in the phone directory as "[STREAM] ...".

## v1.1.79 (2026-11-19)

- Desk-phone ECH menu Directory rebuilt as text menus (the T67 showed "File layout error" for the Yealink directory object): big books open an A-Z index, pages of 20 with Previous/Next, and picking an entry dials it.

## v1.1.78 (2026-11-19)

- Phone directory load reports the phone's real contact count and backs up the full old list (the phone returns contacts 10 per page).

## v1.1.77 (2026-11-19)

- Push to phones now also loads the phone's local directory (the list the Contacts app shows) with the ECH/PBX phonebook (extensions, AREDN PBX, feature codes, AllStar/HamVOIP) and the MeshPhone directory, in groups "ECH" and "MeshPhone". The phone's import replaces the whole local list, so each push keeps it in sync without duplicates; the old list is backed up first. Turn off with `pbx_phones.local_contacts: false`.

## v1.1.76 (2026-11-19)

- Desk-phone menu: "Forecast (7 day)" lists the NWS forecast periods; each opens its detailed forecast and wind. Cached 15 minutes. The bot's short reply stays as "Conditions now".

## v1.1.75 (2026-11-19)

- Desk-phone ECH menu (XML Browser key) gains: a dialable Directory (ECH/PBX and MeshPhone phonebooks, 20 per page with Next/Prev), weather forecast, METAR, aircraft overhead, ships nearby, APRS stations heard (each opens the bot's APRS lookup), satellite passes, space weather, tides, marine/buoy, sun and moon, mesh nodes heard and contests. Each page runs the mesh bot's own command, so the phone shows the same answer a mesh user gets; long replies split into parts.
- Phone text is cleaned to plain ASCII: emoji and accent marks are dropped instead of shown as "?".

## v1.1.74 (2026-11-19)

- Timestamps show the date as well as the time: Logs page (app logs, packets, encrypted, bot activity), dashboard bot "Last:" line, APRS outgoing/bulletins/packets/NWS lists, and Settings bridge/observer activity lines.

## v1.1.73 (2026-11-17)

### Fixed
- Desk phone ECH menu: opening a Winlink message showed "File layout error". The phone
  rejects text screens of a few KB, so a long message now opens as a short list of parts
  ("Part 1 of 3: ...") and each part is a small screen. Text is sent as plain ASCII, and
  the alerts and mesh screens are kept short too.

## v1.1.72 (2026-11-17)

### Added
- **ECH menu on the desk phone** (Yealink XML Browser): **Push to phones** now adds an
  "ECH" line key. It opens a menu on the phone's own screen, no browser or app needed:
  Winlink inbox (open a message to read it; it is marked read in Pat), weather alerts, air
  quality, HF conditions, recent mesh messages and extensions online. The pages need no
  login but only answer on the local network, at a random per-install address that only
  configured phones are given.

## v1.1.71 (2026-11-17)

### Changed
- Desk phones, **Send a file**: choosing a file no longer sends it straight away. The file
  name shows next to the button, the type (wallpaper, screensaver, ringtone, app) is
  picked from the file extension, and an explicit **Send** button sends it. The result
  shows inside that phone's box.

## v1.1.70 (2026-11-17)

### Added
- **Desk phones** (Settings → PBX): ECH logs into Yealink Android desk phones as their
  admin, pulls each phone's full config (kept as a backup) and pushes only ECH's settings:
  the ECH and MeshPhone directories, the voicemail key (`*98`) on the line registered to
  ECH, and the phone's built-in Browser app (un-hidden). **Check phones** shows what
  would change; **Push to phones** imports it, and the phone restarts (~40 s). Lines
  registered to other servers and other directories are left alone. The phone's own
  provisioning server is not changed, so carrier-managed phones keep their provisioning.
- **Send file** to a phone: wallpaper, screensaver image or ringtone (then pick it on the
  phone), or an Android app (.apk) where the phone allows app installs.
- **Phone display** page (`/phone-display`) for a phone's browser: clocks, NWS alerts, air
  quality, HF conditions, extensions online and recent mesh messages.

## v1.1.69 (2026-11-17)

### Fixed
- MeshCore: sending to a hashtag channel by name (e.g. `#weather`) now finds it. The radio
  stores the name with its `#` and the lookup compared it without, so every such send
  fell back to the default channel. A numeric slot hint above 7 is also accepted when the
  radio has that slot.
- **Share Weather**, **Broadcast weather** and **Share Air Quality** now post on the
  configured weather channel (`auto_broadcast_channel`), like automatic alerts. Before,
  they used each adapter's default channel. Adapters without that channel still use their
  default.

## v1.1.68 (2026-11-17)

### Fixed
- Mesh bot: mentioning the radio by its own node name now works. The MeshCore app inserts
  `@[NodeName]` when you tap a node, but the bot only knew its configured mention name, so
  "@[SignalMatrix] …" on Public was ignored. Both `@Name` and `@[Name]` now match, and
  `mention_name` may list several names.
- Mesh bot: hashtag channels (`ch2:#bot`) now match channel names written with the `#`
  in the bot's settings.

### Added
- Mesh bot: `respond_all_channels` lists dedicated bot channels where every message is a
  request. Commands work without a mention, and anything else gets a help reply. It can
  also be set in Settings → Bot ("Bot channels").

## v1.1.67 (2026-11-17)

### Changed
- Messages sidebar: the channel and message-type filter pills for the selected adapter now
  sit directly under that adapter's row, slightly indented, instead of at the bottom of the
  list.

## v1.1.66 (2026-11-17)

### Fixed
- Database: a write that hits "database is locked" (another process briefly writing to
  `ech.db`) no longer wedges ECH's connection. Before, the failed write's transaction stayed
  open on a stale snapshot, and every later write failed until a restart. The connection
  now rolls back on the first lock error and recovers.
- Failed log writes are dropped quietly instead of each producing another error. That
  feedback had turned the outage into hundreds of tracebacks a second.
- Database startup reads the result of its WAL PRAGMAs. Newer Python/aiosqlite otherwise
  failed to start with "database table is locked".

### Changed
- Meshtastic MQTT: direct messages between *other* nodes (some gateways republish decrypted
  DMs as plain JSON) appear on their own **Other DMs** channel as "[to <recipient>] …".
  They are never shown as "[DM]", which looked as if they'd been sent to us, and they're
  never bridged. `PKI` (the DM topic) is no longer listed as a channel.

## v1.1.65 (2026-11-17)

### Changed
- Meshtastic MQTT: direct messages between other nodes were hidden. Superseded by v1.1.66.

## v1.1.64 (2026-11-17)

### Fixed
- Meshtastic MQTT: gateways' plain-JSON uplinks (`msh/.../2/json/<channel>/...`) are now
  decoded like the encrypted packets. They land on their real channel, with node names and
  positions, and copies of a packet already received are dropped. Before, they showed as
  anonymous `mqtt:ME` / `mqtt:msh` messages from a bare number. Typically this is a bot
  posting on its own channel.
- Anomalies: aircraft sightings relayed as text ("Alt:21000ft Sq:5367 Hex:AE0146") no
  longer raise high-altitude warnings. That altitude belongs to the aircraft, not the node.

### Added
- Messages panel: right-click a channel pill to mute that channel. It drops out of
  "All ch" (struck through) but can still be opened on its own. Right-click again to
  unmute. The setting is remembered in this browser.

## v1.1.63 (2026-11-16)

### Fixed
- Anomalies: traffic read from an MQTT broker no longer triggers "position arrived via MQTT"
  alerts or long-range-contact notes. Coming over the internet is the normal case for that
  traffic. Its SNR and hop counts describe some remote gateway's radio link, so they're also
  left out of the ducting and hop-count rules. Altitude, position-jump and stale-position
  checks still run. A radio packet flagged as having come from MQTT still raises the alert.

## v1.1.62 (2026-11-16)

### Fixed
- Meshtastic MQTT messages get a map link (⌖) again. A text carries the sender's last reported
  position, and hovering the link says so.
- Bridge rules in Settings show their state plainly: a **● LIVE**, **● DRY RUN** or
  **● DISABLED** badge, the forwarded (or would-have-forwarded) count, and the rule's last
  action. The toggle reads **Go live** / **Switch to dry run**. The old **Dry run** button
  looked like a status. The add-form checkbox now says it only applies to the bridge
  being added.

## v1.1.61 (2026-11-16)

### Fixed
- Meshtastic MQTT no longer offers DMs. Nodes on current firmware expect DMs encrypted to
  them personally, which a node reached through MQTT can't do, so these DMs were silently
  lost. Sending one now fails with a reason. Clicking **Reply** on an MQTT message fills
  in an `@name` mention and picks the channel the message came from. `allow_dm: true`
  restores the old behavior.
- Failed sends show the adapter's own reason when it gives one, instead of just "send failed".

### Added
- Meshtastic MQTT accepts topics re-homed by a local broker bridge, e.g.
  `mt/<source>/msh/US/ME/2/e/…`, so one adapter can read several upstream brokers through
  the local Mosquitto. Each message records which broker it came from (`raw.source`).
- Map: Meshtastic MQTT nodes are tagged with their protocol, and the map colors and filters
  by that tag before falling back to the adapter name. A shared feed still separates
  Meshtastic from MeshCore.

## v1.1.60 (2026-11-16)

### Changed
- The public Meshtastic MQTT adapter is listen-only in the UI. It no longer appears as a
  Compose send target.

## v1.1.59 (2026-11-16)

### Added
- Meshtastic MQTT: a second, read-only broker can sit next to the main one. Set `dedup_with`
  to the main adapter's name. Texts that both brokers carry then show up once, from the main
  adapter, and the main adapter's own posts relayed through the other broker are hidden. The
  second broker holds each text for `dedup_delay` seconds (3 by default) so the main
  broker's copy arrives first.
- Messages and Nodes panels: an adapter whose name contains `public` gets its own `MQTP`
  badge, "Meshtastic MQTT (public)".

## v1.1.58 (2026-11-16)

### Added
- Nodes tab: filter by adapter, using the drop-down next to the search box or by clicking an
  adapter's chip (click it again to show all). The choice is remembered in the browser. Search
  also matches short names. Meshtastic MQTT nodes carry an `MQTT` badge instead of `MSHT`.

### Changed
- Nodes tab: clicking an adapter chip used to clear that adapter's cached nodes straight away.
  Clearing now has its own ✕ button and asks first.

## v1.1.57 (2026-11-16)

### Fixed
- Meshtastic MQTT node names: names and positions are now saved and reloaded after a restart.
  Before this, every node showed as `!xxxxxxxx` until it sent its next NodeInfo, which nodes
  only do every few hours. Names are also taken from gateways' map reports (`<root>/2/map/`).

## v1.1.56 (2026-11-16)

### Added
- Meshtastic MQTT can send: with `meshtastic_publish: true` the adapter publishes channel text
  (and DMs to `!nodeid`) as encrypted Meshtastic packets under every topic root the channel was
  heard on, so gateways with downlink enabled put it on the air. It announces its own NodeInfo
  (`long_name` / `short_name`) every few hours so people see a name.
- Meshtastic MQTT channels: each channel heard on the broker (e.g. LongFast, MaineNet) gets an
  index, a filter pill in the Messages panel and an entry in the compose channel picker. Channels
  heard without a matching key are listed in the adapter's health. Bridge rules can link a
  channel index to a MeshCore channel.

### Changed
- The Meshtastic MQTT adapter has its own `MQTT` badge, sidebar label and compose toggle. It is
  no longer merged into the local Meshtastic radio's toggle, where a send failure on the MQTT
  side made the whole send report as failed.

### Fixed
- Bridges: text a bridge sent into one adapter and then heard back on a different one (published
  over MQTT, transmitted by a gateway, received by the local radio) is no longer bridged again.

## v1.1.55 (2026-11-16)

### Added
- Meshtastic chat from an MQTT broker: the `mqtt` adapter now decodes Meshtastic protobuf
  uplinks (`msh/<region>/2/e/<channel>/...`) and decrypts them with the channel keys in
  `channel_keys` (the default LongFast key unless you set others). Text messages show up in
  the Meshtastic chat under their channel name, with the sender's node name once a NodeInfo has
  been heard. A packet relayed by several gateways is shown once. Nodes heard over MQTT, with
  names and positions, are listed alongside the radio's own nodes.

### Fixed
- The `mqtt` adapter no longer turns binary payloads (Meshtastic protobuf, map reports) and
  gateway online/offline status into garbled text messages.

## v1.1.54 (2026-11-14)

### Fixed
- PBX text messages: the sender, recipient and text now reach ECH base64-encoded (`From64`,
  `To64`, `Body64` on the ECHTextMessage UserEvent). A comma in a message could otherwise
  relabel who it came from. Plain fields from an older dialplan are still accepted.

## v1.1.53 (2026-11-13)

### Changed
- Calls tab: the AREDN PBX extensions are listed above the local ones. The extension groups and
  each directory category are collapsible. They start collapsed, the browser remembers which
  ones you opened, and typing in the directory filter opens every category that matches.
- Directory: HOIP's own numbers come first. Their test numbers (3191-3198) are the ones that
  actually work from this PBX.

### Fixed
- The five AllStarLink parrot and echo nodes (55553, 42565, 40894, 48230, 2002) no longer have a
  dial button and are left out of the phones' phonebook. They are AllStar node numbers, and the
  PBX's only outside trunk is Hams Over IP, which answers them with "cannot be completed as
  dialed". They are still listed, marked "AllStar only", with their AllStarLink status.

## v1.1.52 (2026-11-13)

### Added
- PBX alerts on the Anomalies page. Repeated failed phone or trunk logins from one address
  raise a finding: the first after 3 failures within 15 minutes, another each time the count
  doubles.
- `watch_extensions` for the PBX adapter. Every registration (with the phone's address), call
  to or from, and blocked dial of a watched extension becomes a finding. A watched phone that
  registers from a new address, or from outside the mesh, is flagged higher.

## v1.1.51 (2026-11-12)

### Changed
- Calls tab MeshPhone offices now show each office's 7-digit number range (OAKLAND `510-52xx`)
  and its admin's number instead of the bare 5-digit office code, which read like a short phone
  number. The office code is still in the tooltip.

## v1.1.50 (2026-11-12)

### Added
- AREDN MeshPhone directory on the Calls tab. Search about 680 MeshPhone users by callsign, name,
  number or office, and dial them with one click. An "all offices" list shows all 97 MeshPhone
  offices with location, office codes, trunks and status. Both refresh hourly over the mesh: the
  offices from the WT0F MeshPhone database, the people from the white pages copies still served
  by other PBXs (the original N2MH source is gone, so that list may be months old).
- `/phonebook-meshphone.xml`: the same people and offices as a Yealink remote phonebook. Add it
  as a second phonebook on the phone. It is only served on the local network and mesh, never
  through a reverse proxy.
- Click-to-call and the phonebook dial MeshPhone numbers as 78 plus the 7-digit number.

## v1.1.49 (2026-11-12)

### Added
- PBX directory live status. ECH now re-reads the HOIP directory lists and AllStarLink's list of
  currently registered nodes every hour (one request each). On the Calls tab, AllStar nodes that
  aren't registered right now are hidden behind a "+N offline" toggle, each entry gets a green or
  red dot, and a refresh button re-checks on demand (admins, at most every 5 minutes). Offline
  nodes are also left out of the Yealink phonebook. Settings' directory shows the same dots.
  An entry is only called offline when it is known to be an AllStar node; others are never hidden.

## v1.1.48 (2026-11-11)

### Added
- Winlink can connect through **Mercury**, the free open-source HF modem from Rhizomatica, as an
  alternative to VARA. Mercury speaks VARA's TCP protocol on the same ports, so Pat drives it
  with its VARA HF transport; pick `mercury` and give a station callsign. The far station must
  run Mercury too — VARA RMS gateways can't decode it.
- Winlink panel connect bar: mode (Telnet, VARA HF, Mercury HF, VARA FM, ARDOP, AX.25), gateway
  callsign, bandwidth, and the last session's result. New `connect_target`, `bandwidth` and
  `session_timeout` adapter settings.

### Fixed
- Winlink connect never started a session: ECH posted JSON, but Pat reads the alias/URL from
  the `url` form field. Sessions now run in the background (they can take minutes over HF), one
  at a time, and auto-connect no longer holds up adapter startup.

### Changed
- Pat on the live server updated to v1.0.1.

## v1.1.47 (2026-11-10)

### Changed
- Calls tab lists only local extensions that have a phone registered; a "+N no phone" button
  shows the idle ones. The "My phone" picker offers only registered phones. Remote PBX
  extensions are always listed (their phones' registration can't be seen from here).

## v1.1.46 (2026-11-10)

### Fixed
- Remote PBX trunk status stayed "trunk unknown": Asterisk 20 reports IAX peers as channel type
  `IAX`, not `IAX2`.

## v1.1.45 (2026-11-10)

### Added
- Calls tab shows extensions on a second PBX linked over an IAX2 trunk (e.g. a portable Asterisk
  on AREDN) under their own heading, each with a call button. Their status dot follows the trunk
  (from the peer's `qualify=yes`), since ECH can't see the far PBX's own phone registrations.
  Configure with `remote_extensions`, `remote_iax_peer` and `remote_pbx_label` on the asterisk
  adapter (also editable on its Settings card).
- The Yealink phonebook (`/phonebook.xml`) now lists the PBX's live extensions instead of a fixed
  101-110, plus the remote extensions.

### Changed
- Intercom and text-to-speech refuse remote extensions with a clear message (they only reach
  phones registered to this PBX); click-to-call to them works through the dialplan.

## v1.1.44 (2026-11-06)

### Added
- IRC channel browser in Settings → Adapter live control: search the server's public channel
  list (by name or topic, with a minimum user count), see users and topic for each, and join with
  one click or by typing a name. Joined channels show as chips with a ✕ to leave. Changes take
  effect immediately and are saved to config.yaml; newly joined channels appear in the compose
  channel picker.

## v1.1.43 (2026-11-02)

### Changed
- Live-update connections now follow your login: they are refused from other websites, close
  when you log out or your session ends (a page left open past its session shows as disconnected
  until you log in again), and wait until a required password change is done.
- Viewer accounts can no longer connect a browser hardware bridge on the Remote Hardware page.

## v1.1.42 (2026-11-02)

### Added
- IRC: the compose box's channel picker now appears when the IRC adapter is selected, listing its
  configured channels (default first), so you can choose where a message goes.

### Changed
- Security hardening: a new install no longer ships a fixed default password (the first admin
  password is generated and saved to `initial-admin-password.txt` next to the database), the
  metrics endpoint now needs a login, form/API requests from other websites are refused, and the
  config file is kept readable by its owner only.

## v1.1.41 (2026-11-02)

### Changed
- The PBX adapter's call records no longer fill the message feed by default. Selecting the PBX
  adapter shows **All types / CALL / MSG** filter pills; it starts on MSG (texts, voicemail), so
  calls are hidden everywhere until you pick CALL or All types - the same way APRS starts on MSG.
  Calls are still saved and still listed in the Calls panel.
- Unread badges no longer count entries an adapter's type filter is hiding.

## v1.1.40 (2026-11-02)

### Added
- Settings -> Adapters: list fields such as the IRC adapter's `channels` now get an editable,
  comma-separated box on the adapter card instead of "edit via raw JSON below". Save all adapters
  and restart ECH to apply.

## v1.1.39 (2026-11-01)

### Fixed
- Logging in on the plain-HTTP port (8766) now works. With HTTPS enabled the login cookie was
  always marked secure-only, so browsers threw it away on the HTTP port and sent you back to the
  login page. It is now secure-only on the HTTPS port only.

## v1.1.37 (2026-11-01)

### Added
- IRC adapter (`type: irc`): joins channels on one IRC server over TLS, logs in with SASL or
  NickServ, shows channel and private messages in the feed, and sends to a channel or a nick.
  Long messages are split to fit IRC's line limit and paced to avoid flood kicks.

## v1.1.10 (2026-10-16)

### Fixed
- Bridges no longer forward ECH's own status notices to other networks. Trace and sweep results
  ("📡 TRACE: no reply …") and traceroute reports had been going out on Meshtastic through the
  meshtastic-meshcore bridge. They now appear only in ECH's feed.

## v1.1.9 (2026-10-16)

### Fixed
- MeshCore: a trace path drawn on the map that started at ECH's own node never left the radio.
  The node was sent as the first hop, and a node never repeats its own packet. ECH now treats its
  own node as the starting point and leaves it out of the hop list.

## v1.1.8 (2026-10-16)

### Changed
- MeshCore: ECH's node now adverts once an hour instead of every 5 minutes. The contact list still
  refreshes every 5 minutes. The interval is set by `advert_interval`, in seconds; 0 turns automatic
  adverts off, leaving only the Announce button.

## v1.1.7 (2026-10-16)

### Added
- MeshCore: when a second MeshCore receiver on the LAN sends its packets to ECH, the trace packets
  it hears now count toward trace and sweep progress. ECH then learns how many hops a probe made
  even when its own radio missed a hop's retransmission.

## v1.1.6 (2026-10-16)

### Changed
- Spoken intercom now waits 1.5 s after the phone auto-answers, then plays a soft two-note chime
  before the speech. The first words were being lost under the phone's own intercom tone.
  Both are configurable (`intercom_lead_s`, `intercom_chime`).

### Fixed
- Intercom calls no longer appear in the Messages pane as "[INBOUND]". They are listed only in
  the Calls panel log, as "[INTERCOM]". Calls ECH places (click-to-call, Ring + speak) are now
  labelled "[OUTBOUND]" instead of "[INBOUND]".
- A text-to-speech failure now reports an error. Before, it could send a call with no audio.

## v1.1.5 (2026-10-16)

### Fixed
- Calls panel: the 🔊 Intercom button was cut off the right edge of the panel. Extension and text
  now sit on one row with "📞 Ring + speak" and "🔊 Intercom" as equal buttons underneath.

## v1.1.4 (2026-10-16)

### Fixed
- The MeshCore link evidence behind the "one-way link" verdicts and the longer repeater IDs is
  now saved with the route map, so a restart or update no longer wipes it (1.1.3 kept it in
  memory only).

## v1.1.3 (2026-10-16)

### Changed
- **MeshCore traces use longer repeater IDs** (2 bytes instead of 1) whenever every hop can be
  pinned to one specific repeater, so a trace no longer gets picked up by a different repeater
  that happens to share the same 1-byte ID.
- **Trace and sweep results now say when a link is one-way**: e.g. "We hear LandOfLucy directly
  (… packets, avg SNR +4.6 dB) but it has not answered a trace from us", which points at your
  node's antenna/height/placement rather than the route.
- Calls panel buttons renamed: "📞 Ring & speak" rings normally; "🔊 Intercom" auto-answers on the
  phone's loudspeaker.

### Fixed
- MeshCore route map treated the same repeater as several when the mesh used 2- or 3-byte IDs,
  splitting known routes apart.
- Traces to repeaters no longer wait 15 s for a route discovery that repeaters don't answer.

## v1.1.2 (2026-10-16)

### Added
- **Calls: choose your phone.** A "📞 My phone" picker on the Calls panel sets which extension
  rings first when you dial from ECH (it then connects you to the number). Previously this was
  always ext 101. Extensions with no phone connected can't be picked.
- **Intercom ("🔊 On speaker")**: the chosen phone(s) answer automatically on the loudspeaker.
  Type text to have it spoken, or leave the text empty and your own phone rings so you can talk
  live; hanging up ends it. Works with Yealink phones (Intercom allowed, which is the default).
  The extension box takes one extension, a list (102,103) or "all".

### Security
- Extensions typed into Calls are checked to be plain extension names before they reach the
  phone system.

## v1.1.1 (2026-10-16)

### Added
- **MeshCore trace sweep** ("Sweep" button next to Trace in a MeshCore node's map popup): tries
  every likely route to the node one hop at a time and posts a single summary to Messages saying
  which link breaks (for example "✓ us → RKDRPTMON, ✗ RKDRPTMON → LandOfLucy"). Hops already
  proven aren't re-probed; at most 8 probes, one at a time. Takes a few minutes.

## v1.1.0 (2026-10-16)

First release numbered without a release-candidate suffix: from here on each release bumps the
third number (1.1.1, 1.1.2, ...). 1.1.0 is v1.0.0-rc291; everything below it is the rc series.

### Added
- **M17 module picker in the compose bar**: with an M17 network selected, choose the reflector
  module (room, A-Z) next to the message box. Switching relinks in a few seconds and is
  remembered until you change it, including across restarts. If the reflector refuses the new
  module, the link stays on the old one and says so.

## v1.0.0-rc290 (2026-10-16)

### Security
- Log masking also covers API keys that sit in a URL path (NASA FIRMS) rather than a `key=`
  parameter: any secret value from the config is masked wherever it appears in a log line.

## v1.0.0-rc289 (2026-10-16)

### Fixed
- **USGS DYFI reports would not send**: the form is ~1,200 characters and the compose box
  capped every message at 900. Messages going only to Winlink now allow far longer bodies
  (radio networks keep the 900 limit). The callsign is filled in automatically from the
  station's Winlink callsign, as Winlink's own form does.
- **MeshCore trace routes**: guessed routes are limited to two relays and every hop must be
  within a plausible radio distance, so traces no longer go out through same-ID repeaters
  hundreds of km away or as 9-hop round trips. (Seeing a repeater twice in a trace is
  normal: a trace returns along the path it went out on.)

### Security
- Log lines now mask `key=`, `token=`, `password=` and similar values, which were appearing
  in the server log in request URLs.

## v1.0.0-rc288 (2026-10-16)

### Added
- **USGS "Did You Feel It?" (DYFI) Winlink template** (USGS group): same JSON format, address and
  subject as Winlink's standard DYFI form, so USGS's automated mailbox can ingest it. Covers the
  main questionnaire and the building-damage checklist (tick all that apply); the estimated
  intensity is computed the same way the official form does. Send through an Internet-connected
  gateway, and mark drills as EXERCISE.

### Fixed
- **Map: 24-hour APRS tracks.** Stations that haven't beaconed in the last hour drop off the live
  map, and their recorded tracks disappeared with them. Tracks now stay visible while their layer
  is on, drawn dashed when the station is no longer live.
- **MeshCore trace** now asks the mesh for the real route to a repeater (path discovery, as the
  official MeshCore apps do) before falling back to a route guessed from overheard traffic.

### Changed
- M17: received messages record the sender's frame type/metadata, to compare with what we send
  when replies go unseen.

## v1.0.0-rc287 (2026-10-16)

### Changed
- **Messages header** (UI refresh, phase 3): fits at 1440 px with full nav labels again
  (it was dropping to icons only). The "live" text is gone (the connection dot shows the
  state, with a tooltip); the clock itself now switches UTC / local / both (the separate
  UTC button is gone); the version number moved to the right end of the system bar; the
  STANDARD mode badge only appears when the hub is in a non-standard mode (e.g. EMERGENCY).
- Header status chips (sessions, bot, operator) share one height and style; Sign out is
  an icon button on every page that has one (Messages, Ham Log).

## v1.0.0-rc286 (2026-10-15)

### Changed
- **Ham Log header** (UI refresh, phase 2): the top bar now holds only the shared nav, clock,
  connection dot and sign-out. Contest/station/operator, QSO count + score + bonuses, CAT /
  Connect Radio, My station (callsign, grid, band, mode, Set) and the colour theme moved
  into a grouped, labelled station toolbar that wraps cleanly on narrow screens. Fits at
  1440 px with full nav labels (previously cut off on the right).
- Clicking the SignalMatrix logo/page name in the header now reloads the page you are on
  instead of jumping to Messages.

## v1.0.0-rc285 (2026-10-15)

### Changed
- **New app shell (UI refresh, phase 1):** every page now shares one header: SignalMatrix
  brand + page title, a labelled grouped nav (Messages, Map, Radio, Incident, Monitor,
  Settings) in place of the 12 unlabelled emoji icons, and a live "links" pill showing how
  many network adapters are connected. Shared stylesheet `/static/ech-ui.css` sharpens
  colours, tables, inputs, tab bars and map popups site-wide. Busy headers degrade to an
  icon-only nav instead of overflowing.
- **Map tracks** are drawn in the adapter's colour (no longer the speed colour); the speed
  glow stays on the moving marker. Each point on a track is a clickable dot showing the
  time, position, average speed since the previous point, and what the node reported there
  (altitude, speed, heading, SNR, battery...). Stored with each server-side track point.
- **PSK Reporter** map layer: listed in the map key; one marker per transmitting station
  with band/mode label; popup shows distance and bearing from you, grid, bands/modes, how
  many stations heard it (farthest, best SNR), recent receptions, and draws lines to the
  receivers while open.

### Fixed
- Map: aircraft/vessels (and other broadcast-only sources) no longer show a Message button.
- Map: on open, layers that are off in your default profile (e.g. ADS-B) no longer flash
  their markers/tracks before clearing - the profile is applied before the first draw, and
  tracks are only drawn for markers actually shown.

### Notes
- Rollback point is tag `v1.0.0-rc284` (local source archive `ECH_rc284_backup.tar.gz`).
- DB: `node_positions` gains an `info` column (auto-migrated).

## v1.0.0-rc284 (2026-10-14)

### Added
- **My layer profiles** (map > Layers, top group): save the layers you have switched on as
  named profiles, pick one from a list, mark one as your default so it loads whenever you
  open the map. Stored per login on the server (follows your account across browsers) with a
  local cache; viewers can keep their own. `GET/PUT /api/user/map-profiles`.

### Fixed
- Layers menu: the new Satellites button shared an id with "Satellite IR" (GOES imagery);
  renamed so both work independently.

## v1.0.0-rc283 (2026-10-14)

### Added
- **Signed release provenance:** the SLSA workflow now builds a real release tarball from
  `VERSION`/`git archive`, signs SLSA L3 provenance (generator v2.1.0) and attaches both to
  the GitHub Release; README gains "Verifying a release" with the `slsa-verifier` command.
- README: **Legal, licensing and interference** section (licence/ID, automatic control,
  bridging onto amateur RF, Part 15/ISM limits, PSTN gateways, service terms, receive-only
  data, privacy, emergency-use limits); the installer prints a short reminder.


### Fixed
- Satellites: retired NOAA 15/18/19 replaced by Meteor-M2 3/4 (LRPT) and GOES-19/18; a
  failed CelesTrak download is retried after 2 h (CelesTrak answers 403 to repeat downloads).

## v1.0.0-rc282 (2026-10-14)

### Added
- **Satellites map layer** (Layers > Satellites): ISS, amateur satellites with CW beacons
  (AO-7, FO-29, AO-73, RS-44, CAS-9, JO-97, LilacSat-2), QO-100 (FT8 narrow-band
  transponder, GEO), NOAA weather satellites, plus **Starlink trains** (a fresh launch still
  in a line) with their next passes over the base. Click a satellite for its ground track.
  Elements from CelesTrak (cached 12 h on disk); positions via vectorised SGP4.
- Layers > Panels: hide the **Moon status** panel and the **Map key** entirely (remembered).

## v1.0.0-rc281 (2026-10-14)

### Added
- **Movement tracks on the map:** a trail is drawn behind anything that moves (aircraft,
  vessels, mobile stations). New "Movement tracks" group in the Layers menu: on/off toggle
  and a length selector (5 min - 6 h); applies to APRS, MeshCore, Meshtastic, aircraft and
  vessels, with a speed glow on the marker and trail (cyan walking, green/yellow vehicle,
  orange highway, red/magenta aircraft). Positions are recorded on the server (new `node_positions`
  table, `track_history` config: enabled/keep_days) and kept 7 days, so trails exist the
  moment the map opens; selectable 5 min - 7 days. Fixed stations (GPS jitter under ~30 m)
  draw nothing. `GET /api/map/tracks?hours=N`.
- **Scheduled backups to a second disk:** `scripts/setup_backup.sh <device|dir>` (and
  `install.sh --backup-disk X`) mounts a USB stick/disk by UUID (`nofail`), installs
  `ech-backup` and a daily timer (03:30) that snapshots the database (consistent SQLite
  backup), `/etc/ech` and `/etc/asterisk`, keeping 14 archives. Never formats a disk and
  skips (rather than filling the root disk) if the stick is missing.
- Map: Winlink RMS stations have their own toggle in "Node types".
- Messages page > Nodes tab: each adapter chip shows its node count (shown/total when
  searching).

### Changed
- POTA and SOTA map layers now show activators worldwide (the 500 km filter is gone);
  `?radius_km=N` still works on the API. Legend entries shortened ("Parks on the Air",
  "WWFF IOTA BOTA").
- Untyped MeshCore/Meshtastic nodes (such as this hub's own radio) count as Companion.

### Fixed
- **AQI layer showed only Rhode Island:** AirNow posts the current hour state by state;
  ECH only fell back to the previous hour when the response was empty. It now merges the
  previous and current hour, newest report per station winning.
- **ADS-B/AIS markers reappeared with the layer switched off:** live position updates
  from the WebSocket bypassed the layer toggles.

## v1.0.0-rc280 (2026-10-13)

### Added
- **Update-available notification:** a bell icon with an amber dot appears in the top
  navigation (admins only) when GitHub's `VERSION` is newer than the running install.
  Hover for the versions; click to open Settings -> Software update. The check is cached
  server-side for 6 hours (retried after 15 minutes on failure) and reads only the raw
  VERSION file, so it costs one small request per 6 h however many pages are open.

## v1.0.0-rc279 (2026-10-13)

### Changed
- **Messages sidebar:** data-input-only adapters (ADS-B, OpenSky, AIS, AISHub, AISstream)
  and the passive compare adapters no longer appear in the channel list. They feed the
  map and node list, not the message pane. Their alerts still show under "All".

## v1.0.0-rc278 (2026-10-13)

### Changed
- **APRS page, Objects tab** is now two panes: your objects and the heard-objects table
  (with search, live/killed filter and a live/killed/mine count) on the left, and a
  persistent **New object** form on the right with remaining-character counters and a
  **live packet preview** showing exactly what will be transmitted. "My beacon position"
  fills the coordinates; "Clear" resets the form.
- Messages and Beacon tabs get status badges (messages waiting for an ack / without one,
  and how many APRS adapters can transmit).
- Passive compare adapters are labelled with their own name in the channel list instead of
  a generic "LetsMesh (compare)", so a leftover one isn't mistaken for a removed adapter.

## v1.0.0-rc277 (2026-10-13)

### Changed
- **Installer:** mDNS (Avahi) and Prometheus are now **optional**. `scripts/install.sh`
  no longer installs/enables Avahi by default; pass `--with-mdns` for `<hostname>.local`
  and `--with-prometheus` for a local Prometheus server. The Prometheus option writes a
  scrape config that works (HTTPS to 127.0.0.1:8765); the hand-made one on the live server
  pointed at `host.docker.internal` over HTTP and never collected anything. ECH does not
  need either; the app's own `/metrics` endpoint is unchanged.

### Fixed
- Settings -> Software update: the **"Update & Restart ECH" button was stuck on
  "Restarting..." (disabled) on every page load** whenever an old update log existed, even
  though nothing was updating. An idle status now leaves the button usable.

## v1.0.0-rc276 (2026-10-12)

### Fixed
- Meshtastic messages you send now show the **channel** they went out on (e.g.
  `ch1:test`, or `DM`) in the Messages window. They were stored as "outbound", a label
  the UI hides. This includes messages the bridge or bots send on your behalf.

## v1.0.0-rc275 (2026-10-12)

### Fixed
- Meshtastic **Configure channel on device** (Settings) always failed with
  `'Node' object has no attribute 'setChannel'`. It now edits the radio's channel
  table and writes the entry with `writeChannel`.

## v1.0.0-rc274 (2026-10-12)

### Fixed
- Meshtastic: the device's channel list was read **once** at connect, so channels the
  radio hadn't finished sending (or that you added afterwards, e.g. from the phone app)
  never appeared and only channel 0 showed. It is now re-read 4 s and 15 s after connect
  and on every status poll, so the Settings channel pickers track the device.

## v1.0.0-rc273 (2026-10-12)

### Added
- README screenshots of the map weather layers and the new APRS page.

### Fixed
- Meshtastic: messages from a node the radio hadn't learned yet showed a **null sender**
  (the library sets `fromId` to None, and the fallback only applied to a missing key). The
  sender is now taken from the numeric node number (`!aabbccdd`) and shown until its name
  arrives; same fix for the destination, so direct messages are no longer mistaken for broadcasts.
- Settings → add adapter: **JS8Call** now offers its fields (host, port, callsign,
  keepalive, activity, filter-own) instead of an empty form; APRS KISS gained `tocall`
  and `beacon_interval_sec` in its field list.

## v1.0.0-rc272 (2026-10-12)

### Added
- **APRS page** (📍 in the top bar, `/aprs`) — APRS as a status system, not just messaging:
  - **Messages:** send/receive with **acks and automatic retries** (30 s / 60 s / 120 s);
    shows waiting / acked / no ack per message.
  - **Bulletins:** BLN bulletins and NWS bulletins heard on APRS.
  - **Objects:** objects and items other stations have set, plus **your own objects** —
    sent on APRS-IS and/or RF, re-sent every 10+ min until you kill them, optionally
    following a mesh node's live position. Manual only: nothing becomes an APRS object
    unless you press Send.
  - **Beacon:** position, symbol, comment and interval per APRS adapter, "Beacon now".
  - **Packets:** raw packet log (last 2000, filter by callsign/text/type/adapter).
  - **Weather:** APRS weather stations with temperature, humidity, wind, gust, pressure,
    rain and a temperature trend.
- **📡 APRS object** link on map popups (mesh nodes, aircraft, vessels, strip reports,
  emergency-status entries) — opens the object form pre-filled.

### Fixed
- Messages addressed to you on APRS are now **acknowledged** (they never were, so the
  sender's radio kept retrying and never saw delivery); retries of an already-delivered
  message are acked but not shown twice.
- APRS RF (KISS/Direwolf): frames were addressed to the first path element (`WIDE1-1`)
  instead of `APRS` via `WIDE1-1,WIDE2-1`; messages went out without the APRS message
  header; the receive loop stopped after 2 s of silence. All three fixed.
- APRS weather from position reports: wind speed is mph (was read as knots).

## v1.0.0-rc271 (2026-10-12)

### Added
- **Special Weather Statements on the map:** the ⛈ Weather warnings layer now shows every
  active NWS alert for your state, neighbouring states and nearby waters, not just alerts
  covering the hub (within 500 km, `map_alert_radius_km`). Zone-based alerts (most SPS, winter/wind/fog advisories) are drawn as
  their NWS zone/county outlines (dashed); SPS use NWS's moccasin colour. Zone outlines are
  cached on the server, so they still draw when the internet is down.
- **GOES from your own receiver (RTL-SDR):** new `goes_receiver` section. Point it at
  goestools/SatDump output and the 🛰 Satellite IR layer uses your own full-disk image
  (reprojected for your area) instead of the internet, and EMWIN text gives warnings and
  SPS with no internet. `auto` (default) uses the internet while it answers and your
  receiver otherwise; `local`/`goes`, `internet` and `both` force a source.
- **APRS weather bulletins:** NWS bulletins on APRS (NWS-WARN/WATCH/ADVIS) are drawn on the
  weather layer in violet with a dotted outline; GOES-received alerts are cyan. NWS / GOES /
  APRS buttons under the layer turn each source on or off. APRS-IS adds `g/NWS-*` to the
  filter automatically (`nws_bulletins: false` to opt out); bulletins don't enter the
  message log.
- **aprs.fi symbols for APRS stations** on the map (Hessu's open aprs.fi symbol set,
  bundled so it works offline), including overlay characters. RF (KISS) stations now
  appear on the map too.

## v1.0.0-rc269 (2026-10-11)

### Added
- **Multiple radios as one station** (e.g. a server MeshCore + one in an operator's browser):
  - one compose button per protocol (`MSHC×2`) sends through all of them; a channel picked
    in the picker is sent by name so each radio uses its own matching channel; DM replies
    go out on the radio that received them;
  - a channel message heard on several radios is one feed entry, marked
    "📡 heard on N radios";
  - one of your radios hearing another's transmission is no longer shown as incoming.
- Bridges between two radios of the same protocol skip a radio that already heard the
  message itself (no double transmissions where sites overlap).

## v1.0.0-rc268 (2026-10-11)

### Fixed
- **Browser-connected devices that silently did nothing:** `/remote-hw` now warns when no
  adapter will use the device you connected — wrong name, or the adapter isn't set to
  transport "browser" — and says exactly what to change.
- Meshtastic with a blank serial port now auto-detects instead of failing with
  "No such file or directory: ''"; the adapter editor no longer saves blank fields.
- Meshtastic nodes connected through the browser are picked up immediately (no up-to-a-
  minute retry gap).

## v1.0.0-rc267 (2026-10-11)

### Fixed
- **MeshCore traces:** the learned mesh topology never forgot anything — a node heard
  directly once (or a different node sharing its 1-byte hash) stayed "heard direct"
  forever, so traces were routed over links that no longer existed. Direct links now
  expire after 24 h and relay links after 72 h unless heard again (configurable:
  `topology_direct_ttl_hours`, `topology_edge_ttl_hours`); older saved topology without
  timestamps is relearned.
- Unanswered traces now post a **"no reply"** result to the feed (route tried, how recently
  the first hop was actually heard) instead of disappearing silently.
- Other observers' reported paths no longer mark nodes as directly heard by your radio,
  and their comma-separated path format is now read correctly.
- No more traceback when a log line races the database closing at shutdown.

## v1.0.0-rc266 (2026-10-11)

### Added
- Caddy configuration for remote MeshCore observers (`deploy/caddy/Caddyfile.observers`):
  MQTT over WebSocket + TLS on 443 for a dedicated hostname. README walks through it.

### Changed
- The observer broker's WebSocket listener is off by default: Mosquitto 2.0.x ignores the
  bind address on WebSocket listeners, so it must be firewalled to localhost before use
  (commands in the config file). The broker's SignalMatrix reader password is kept in a
  root-only file instead of being printed.

## v1.0.0-rc265 (2026-10-11)

### Added
- **Packet-level MeshCore comparison**: every packet this station hears is matched against
  what other observers (LetsMesh or your own observer broker) report, using the same
  path-independent packet hash observers use — showing heard by both / only us / only
  others, per packet type and per observer, and which packets we missed. Settings → MQTT
  and `GET /api/meshcore/compare`.

### Fixed
- The MeshCore MQTT bridge now publishes raw packets in the exact observer format with the
  real packet hash (it used an internal message ID that could never match other
  observers). Publishing decoded (decrypted) messages is now opt-in
  (`meshcore_bridge.publish_decoded`, default off) — it previously sent decrypted text,
  sender and channel to the configured broker.
- The bridge no longer disconnects and reconnects after every idle minute.

## v1.0.0-rc264 (2026-10-11)

### Added
- **Your own observer broker** for MeshCore packet comparison: Mosquitto config, an ACL
  that lets each observer publish only under its own public key (and read nothing), and
  `scripts/observer_broker.sh install|add|revoke|list`. Localhost-only until you choose
  to expose it. See README "Your own observer broker".

## v1.0.0-rc263 (2026-10-11)

### Added
- **💧 River gauges** map layer: NOAA National Water Prediction Service gauges within
  80 km — stage, flow and flood category now and forecast, colour-coded (green no
  flooding → yellow action → orange minor → red moderate → purple major), most severe
  first, with a warning toast when any gauge is at minor flooding or worse.
- **Water temperature** at the nearest NOAA sensor stations, shown on the 🌊 Tides layer.
- **🌧 Radar** (NEXRAD) and **🛰 Satellite IR** (GOES-East, day and night) overlays from the
  Iowa Environmental Mesonet — loaded directly by your browser, nothing stored on the
  server, refreshed every 5 minutes.

## v1.0.0-rc262 (2026-10-11)

### Added
- **More Winlink templates**, grouped in the picker:
  - **ICS-214A Individual Log** — activity log validated line by line (HHMM + activity).
  - **Local Weather Report** and **SHARES Region 1** strips — SKYWARN (GYX/CAR), SITREP,
    Hurricane Report, WXOBS — built from the same definitions as the SHARES Response
    Creator, so the output is byte-for-byte the strip that tool produces.
  - **On-the-Air Spot / Hunter Report** — POTA, SOTA, WWFF, IOTA, BOTA, castles,
    lighthouses…: spot, self-spot or hunter contact formatted like a cluster spot.
- **Field validation on every template**: callsigns, frequencies, UTC times, dates,
  state/NWS office codes, MGRS (or lat,lon converted), Y/N/Unk/NA answers, weather values
  in sensible ranges, length limits, program-specific references (e.g. a SOTA reference
  must look like W1/HA-126), and no "/" inside SHARES answers. Errors show next to each
  field; fixed lists are dropdowns.

## v1.0.0-rc261 (2026-10-11)

### Added
- **📻 On the Air map layer** (replaces the separate IOTA and BOTA buttons): every
  on-the-air activation spotted on the DX cluster in the last hour, worldwide — WWFF,
  IOTA, SOTA, Bunkers (BOTA), lighthouses (ILLW/ARLHS), castles (COTA), LLOTA, and
  Beaches on the Air / HSOTA / boats (/MM) if spotted. Each chip shows the program tags;
  the popup names each program and its reference. POTA keeps its own layer.

### Changed
- Moon panel moved to the bottom centre and can be collapsed to a small 🌙 chip
  (remembered per browser).
- SOTA button no longer sends you to the SOTAwatch website; it reports that SOTA spots
  are unavailable until the layer is updated to SOTA's current API.

## v1.0.0-rc259 (2026-10-11)

### Changed
- **Every install uses its own identity and agreements.** All outbound requests (NWS,
  NOAA, PSKReporter, OpenStreetMap, callsign lookups) send `(SignalMatrix/<your call>,
  <your email>)` from your own config instead of a placeholder; the Settings contact
  email now covers all of them (`operator.contact_email`).
- **Winlink RMS gateways come from your own Pat** (`/api/rmslist`) instead of calling
  Winlink with an access key that belonged to the Pat project.
- No more built-in default callsign in the Asterisk installer, PBX phone book or Winlink
  mail forwarder. README: new "Your own accounts, keys and agreements" section.

### Fixed
- JS8Call stations with 6-character grid squares were plotted ~75 km east / ~50 km
  north of their real location.
- `scripts/forward_winlink_mail.sh` had a bash syntax error and had never run.

## v1.0.0-rc258 (2026-10-11)

### Added
- **Contact email field** (Settings → PSKReporter): each operator enters their own
  address; it's sent to PSKReporter with each query so they can reach you instead of
  blocking you, applies immediately and is saved to `pskreporter.contact_email`.

### Changed
- Bridge-rule endpoints are admin-only, like other configuration changes.

## v1.0.0-rc257 (2026-10-11)

### Added
- **Tides layer** (🌊): nearest NOAA tide stations to base — rising/falling and the next
  high/low on the map, next four highs/lows in the popup. Station list and predictions
  cached in memory only (nothing written to disk).
- **Moon panel**: phase, % illuminated, moonrise/moonset at the base and next full/new
  moon — computed in the browser, no API.
- **Spot-layer legend**: every activity layer now has its own icon, colour and type tag
  (🏞 POTA, ⛰ SOTA, 🏝 IOTA, 🛡 BOTA, 📡 DX) plus a legend entry explaining it.

### Fixed
- **DX cluster / IOTA / BOTA placement**: dxsummit reports longitudes west-positive, so
  spots were plotted in the wrong hemisphere; and US stations were pinned at their FCC
  home address via callook.info. Now sign-corrected, no home-address lookups, the DX
  layer shows what spotters within 500 km of you are hearing, and IOTA/BOTA are
  worldwide. DX chips no longer reuse the MeshCore node colour.
- Spot text from public spotting networks is now HTML-escaped on the map.

## v1.0.0-rc256 (2026-10-11)

### Changed
- **SOTA map spots are off by default.** SOTA deprecated the spots API the layer used (it
  returned a single "DEPRECATED" placeholder, so the map showed nothing), and SOTA's API
  terms require their prior approval for AI-generated software. The ⛰ button now explains
  this and opens SOTAwatch; opt back in with `sota: {api_enabled: true}` only after
  clearing it with SOTA.

## v1.0.0-rc255 (2026-10-10)

### Added
- **Endpoint bridges**: a bridge now links ONE mesh channel (or APRS addressee such as
  `EMCOMM`) on each side, with explicit direction, text/DM selection, per-direction
  rate limit, sender attribution, length limits, optional callsign-only, and dry run.
  Echoes and re-bridging are blocked; duplicates forwarded once. New Settings editor
  with dropdowns, live counters and a decision log; `GET /api/bridge-rules/status`.
- Browser CAT card: Yaesu 5-byte binary CAT (FT-817/818/857/897) — frequency/mode
  readout and PTT.

### Fixed
- **Settings saves failed with "permission denied"** on installs where `/etc/ech` is
  root-owned (every save since rc247): the deploy now gives the service user the
  directory, and saves fall back to a safe in-place write if it still can't.
- MeshCore `transport: browser` now waits for the browser instead of failing into a
  back-off gap (same bug as browser CW in rc250).

## v1.0.0-rc249–rc254 — Sound-card digital modes over browser audio (2026-10-10)

### Added
- **RTTY and PSK31 over browser audio**, alongside CW. One `/remote-hw` audio stream
  now feeds all three decoders at once (`browser_session`, e.g. `radio-audio`).
- **AFC**: PSK31 finds and locks its carrier anywhere in the passband; RTTY finds the
  strongest tone pair at the configured shift; RTTY `reverse` for inverted tones.
- **Message-window modem bar** (appears when a CW/RTTY/PSK adapter is selected in
  compose): pitch/mark/carrier, AFC, TX wpm, shift/baud/reverse, a 1–5 sensitivity
  slider, last-copy readout, **⇆ Match** (copy the other station's speed/pitch) and
  **💾 Save**. API: `GET/POST /api/adapters/<name>/modem`.
- **PTT keyed by the browser** around each transmission over the CAT serial port —
  CI-V, Kenwood/Elecraft, Yaesu text, RTS, DTR or VOX — with TX delay/tail, a
  3-minute stuck-key watchdog, unkey on disconnect/page close, and a *Test PTT* tone.
- `/remote-hw`: audio input/output device pickers, input level meter, server error
  detail on disconnect; the page keeps its bridges alive (links open in a new tab).

### Fixed
- `/remote-hw` bridges closed instantly on every connect ("Server closed the bridge")
  — a missing import crashed the WebSocket handler (rc249).
- Browser CW never attached to the audio (10 s window + up to 60 s back-off) and never
  re-attached after a reconnect (rc250).
- Noise decoded as streams of E/T (CW), single letters (RTTY) and short junk (PSK31):
  glitch filtering, robust CW timing, speed/SNR limits, and per-mode "is this really
  the mode?" checks (CW short dit/dah groups, RTTY tone dominance, PSK31 BPSK
  phase/varicode/carrier checks) (rc251, rc254).
- RTTY tone detection snapped to a 182 Hz grid, so copy depended on where the signal
  sat; now measured at the exact frequency (rc254).
- TX audio over the browser played with no PTT (the server keyed only while queueing)
  and was upsampled crudely; now keyed around playback and resampled by Web Audio.

## v1.0.0-rc244–rc248 (2026-10-09)

### Added
- Emergency-status board entries plotted on the map (O93).
- NWS weather-warning polygons as a map layer (O94).
- Adapter editor field picker driven by each adapter's real config schema.

### Fixed
- Self-restart race and non-atomic `config.yaml` writes that could corrupt the file (O110).
- False "update failed" shown after every successful self-update (O111).
- LetsMesh JWT claim set rebuilt (O75 — broker access still unresolved).

## v1.0.0-rc243 (2026-10-09)

### Added
- **Settings now has a real GUI adapter editor** instead of only a raw JSON
  textarea — each adapter is an editable card (text/number/checkbox fields,
  add/delete fields, enable/disable, delete, "+ Add adapter" with a type
  picker). A serial-port dropdown (listing actually-attached devices) now
  backs any `port`/`device` field instead of requiring you to find and type
  a `/dev/ttyUSBn`/`COMn` path by hand.
- **GPS is now configurable from the GUI** — enable toggle, serial port
  picker, baud rate, minimum satellites, update interval, clock-sync toggle.
  Previously this required SSHing in and hand-editing `config.yaml`.
- The Settings page header now shows the running ECH version, matching the
  messaging page.

### Fixed
- Self-update: the progress log used to just stop updating with no
  indication of whether the update succeeded, failed, or was still running.
  Every outcome now shows an explicit ✅/❌/⚠ message. "Check for updates"
  now shows ECH's own version number (e.g. `v1.0.0-rc243`) instead of a raw
  git commit hash.
- Template/config file reads could throw a `UnicodeDecodeError` on
  Windows-based dev/test environments (harmless on the live Linux
  deployment, which already defaults to UTF-8) — all read/write sites now
  specify UTF-8 explicitly.
- `README.md`'s MeshCore adapter row referenced a nonexistent PyPI package
  (`pyserial-asyncio-fast`) — the real dependency is `pyserial-asyncio`.

## v1.0.0-rc237–rc241 — AREDN awareness, M17 protocol fixes, security audit (2026-10-08)

### Added
- AREDN-facing adapters now sanity-check their configured host against
  real AREDN addressing conventions (`*.local.mesh` hostnames, the actual
  10.x.x.x mesh range) and log a non-blocking warning if it doesn't look
  mesh-typical — catches e.g. a typo'd public IP.
- AREDN PBX/phone service discovery: query a local AREDN node for other
  phone/PBX services already advertised mesh-wide, surfaced in the PBX
  directory with click-to-call for any service with a structured `sip:`
  link.
- A tamper-evident audit log for logins, user management, and
  admin/service actions (Settings → Audit Log), with a one-click chain
  integrity check.

### Fixed
- M17 reflector adapter: the packet-mode TYPE field had a bug that wrongly
  flagged every outgoing message as "stream mode" to any spec-compliant
  receiver (the production reflector used for live testing never checked
  this field, which is why it went unnoticed). Also implemented the
  `#PARROT` self-test echo destination, previously left unimplemented
  rather than guessed at.
- A handful of flaky/stale test failures that had been carried as
  "known, unrelated" for a while — both had real root causes (a never-
  finished helper function in the MeshCore↔MQTT bridge, and an anomaly-
  detection rule unintentionally excluded for APRS).

## v1.0.0-rc230–rc236 — Caddy sub-path support, self-update, M17 picker, HOIP directory (2026-10-08)

### Added
- ECH can now run behind a reverse proxy mounted under a sub-path (e.g.
  `https://host/ech/`), not just a dedicated host/port — see the Caddy
  section below.
- **Self-update from GitHub** — Settings → System can now pull the latest
  code from a chosen branch and restart ECH, without needing the external
  Windows deploy pipeline.
- A local emergency-status board (hospital beds, shelters, vehicles, etc.)
  with a page, a mesh-bot `status` command, and manual entry.
- M17 reflector server/module can now be switched live from Settings
  instead of requiring a config edit + restart.
- The HamVOIP/AllStarLink/AREDN directory (Settings → PBX, and the
  Messages page's Calls tab) now includes HOIP's full published directory
  — ~150 real conference bridges, RF links, test numbers, and audio/
  dispatch-monitor feeds — and the same directory now also populates the
  Yealink phone's remote phonebook.
- Winlink messages can be marked read/unread from the inbox.

## v1.0.0-rc229 (2026-10-08)

### Fixed
- **AirNow AQI data was silently broken since 2026-10-01** — AirNow retired
  the old current-conditions endpoint; air quality polling has been failing
  on every cycle for a week. Switched to the real replacement endpoint.
- **Satellite pass predictions (`satpass`) lost one of three TLE sources** —
  CelesTrak changed its URL scheme; the mesh bot's small curated
  station/weather satellite feeds were 404ing (AMSAT and SatNOGS fallbacks
  kept it working, just with less coverage). Fixed.

### Added
- Winlink message templates: ICS-213, ARRL Radiogram, SITREP, an **AI Query**
  request (the real Winlink Express "Ask AI" feature — To: AIHELP, Subject:
  AI), and a **Catalog Request** template (weather bulletins, propagation,
  satellite imagery, US radar image, nets schedules, and more — pick `LIST`
  to have Winlink mail back its current full catalog). Available from a new
  "📋 Template" button in the Winlink tab.
- Reply / Forward buttons on the Winlink message reader.
- A compose-bar channel picker for MeshCore/Meshtastic — shown only when one
  of those adapters is selected (same pattern as the Winlink Subject field)
  — lets you target a specific channel for one message without changing the
  adapter's tuned default channel in Settings.
- A `trace <node name>` mesh bot command — fires a real active trace probe
  to a named node and replies with the measured hop path, distinct from the
  existing passive `path` command (which only reports the relay chain of
  your own last message).

### Changed
- Dark-themed form fields throughout the Winlink template picker and the
  new compose-bar Subject field — they were rendering with the browser's
  default white background against the app's dark theme.

## v1.0.0-rc228 (2026-10-07/08)

### Fixed
- Meshtastic message retention: there was no Meshtastic entry anywhere
  (reference config, Settings UI, or the save payload) — only APRS and
  MeshCore — so Meshtastic messages were kept forever regardless of the
  retention setting. Added.
- Mesh bot replies on Meshtastic could go out on the wrong channel: the
  adapter was ignoring the origin-channel hint and always sending on
  whichever channel it happened to be tuned to. Fixed (MeshCore already
  handled this correctly).
- Remote Hardware (Web Serial) reconnects could get locked out with an
  "already has a live session" error after a browser tab closed uncleanly
  (refresh, lost network). A new connection now replaces a stale one.
- Winlink's inline message reader always showed a blank subject/body/sender
  — the endpoint was returning Pat's raw API response instead of the
  normalized shape the UI expected.

### Added
- Purged messages (MeshCore/Meshtastic, per retention) are now archived to
  a restorable dated file before deletion, with their own longer retention
  (default 30 days) and a Settings UI to restore a given day.
- Winlink RMS gateway markers can now be restricted to a bounding box
  (`bounding_box:` in the adapter config) instead of showing all ~1,200
  gateways worldwide.
- Analytics: per-series show/hide toggles (with All/None) on both time
  charts, and a 30-day range option (previously capped at 7 days even
  though the underlying data was already retained that long).

## v1.0.0-rc209–rc219 — DMR/BrandMeister, M17, AREDN MeshChat, DAPNET (2026-08-12–16)

- Real `dmr_brandmeister` adapter against the Homebrew/DMRplus repeater
  protocol, with a working SMS payload codec verified over-the-wire against
  a live test rig (both ETSI and Motorola SMS framing).
- M17 reflector adapter — confirmed live against a production M17 reflector.
- AREDN MeshChat adapter.
- DAPNET paging adapter — confirmed live (real page sent and received).
- MQTT/LetsMesh JWT auth reworked to sign on-device (no exported private
  key needed); Pat Winlink RMS discovery fixed (wrong URL, then a missing
  required API key, both found and fixed against real traffic).
- Reply-to-name bug fixed at the root cause for polled MeshCore channel
  messages; `@mention` autocomplete added to the compose box.
- Automated daily database integrity check.

## v1.0.0-rc198–rc208 — UI/backend audit, CAT control, DB corruption guard (2026-08-12)

- Logs page Raw Packets/Encrypted tabs, map "last message", and the
  MeshCore "Reconnect" button were all silently broken — fixed.
- CAT (PTT + rig control) added to Settings and Remote Hardware (Web
  Serial), shared across Ham Log and other pages.
- Timezone toggle now actually affects per-message timestamps, not just
  the header clock.
- Critical file-descriptor exhaustion fixed: the router never released
  adapter resources on reconnect.

---

For anything older than rc198, see `git log` and the early sections of
`ECH_REQUIREMENTS_AND_PROGRESS.md`.
