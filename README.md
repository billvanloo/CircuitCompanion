# CircuitCompanion — Novation Circuit macro & patch display

Two files:

- `circuit_patch.py` — decodes Circuit patch dumps, macro destinations, mod matrix.
- `circuit_display.py` — the 800×480 display. Listens to the Circuit, requests
  patch dumps, follows knob moves and patch changes.

## Setup

    python3 -m venv ~/circuit-env
    source ~/circuit-env/bin/activate
    pip install -r requirements.txt

Uses **pygame-ce** (the community fork), not the original `pygame` package —
the original has no Python 3.14 wheels as of this writing and will fail to
build the font module from source. If you ever `pip install pygame` into this
venv by habit, remove it first (`pip uninstall pygame`); the two packages
both install as `pygame` and can't coexist.

## Run

    python3 circuit_display.py            # real Circuit over USB (Live can stay open)
    python3 circuit_display.py --demo     # no Circuit; 1-8 and Q-I simulate knobs
    python3 circuit_display.py --fullscreen
    python3 circuit_display.py --library  # start on the library view
    python3 circuit_display.py --demo --page fx --screenshot out.png   # any page, headless

Everything works by touch. **Menu** at the top right opens a grid of pages;
**Done** in the same corner returns to the knobs. Tap a synth tab to switch
synth, or a knob card to open that sound's patch detail.

Keys, for a keyboard if one is attached: `1`/`2` switch synth, `M` menu, `L`
library, `S` scan this synth, `R` re-read both patches, `PgDn`/`PgUp` setlist
next/previous, `F` fullscreen, `Esc` stop a scan, leave a page, or quit.

## Pages

| Page | What it shows | Sends to the Circuit? |
|---|---|---|
| Macros | What the eight knobs do on the current patch | No |
| Library | All 64 patch names; Scan reads them | Program changes during a scan |
| Patch detail | Every setting of the current sound: oscillators, mixer, filter, envelopes, LFOs, FX and EQ, and the mod matrix with the macros driving each slot | No |
| Drums | Each drum's sample, level, pitch, decay, distortion, EQ and pan | No |
| Drum samples | 64 numbered samples per drum; tap one to load it | CC 8/18/44/50 on channel 10 |
| Mixer & FX | Part levels, pans, reverb and delay sends, master filter | No |
| FX settings | Reverb type, decay and damping; delay time, sync, feedback, width, ratio and slew; master filter resonance; sidechain per synth; FX bypass | NRPNs and CC 71 on channel 16 |
| Setlist | Sessions in your order, with Prev, Now and Next | Program change on channel 16 |
| Backup | Saved bank files, and Back up now | Program changes during the scan it runs |

**Nothing ever writes the Circuit's flash.** Drum samples, FX settings and
session changes go to the live session, as if you'd done them on the unit; save
the session on the Circuit to keep them.

**The display follows the Circuit's mode.** Turn a drum knob and it shows the
Drums page; turn a mixer or FX knob and it shows Mixer & FX; turn a synth macro
and it returns to the knobs, with the same 500 ms dwell the synth tabs use. The
master filter knob updates Mixer & FX without switching to it, since it's
ridden while playing. Pages you open yourself (Library, Patch detail, FX
settings, Setlist, Backup, Drum samples) are never left by themselves.

**Values on Drums, Mixer & FX and FX settings start unknown** (shown as —),
because the Circuit has no way to be asked for them: they appear as knobs turn
or as you set them here, and a session change forgets them. A − or + on an
unknown setting steps from the guide's default.

**Setlist.** In Edit, tap sessions on the grid to add them in order, and select
an entry to move or remove it. In Play, Next and Prev queue the next or previous
entry so the switch lands at the end of the pattern; Now switches instantly.
Tapping any session or entry queues it directly. The list is saved in
`setlist.json` next to the script.

**Backup.** Both synths share one bank of 64 patches, so every complete scan
also saves the bank to `backups/circuit-patches-<date>-<time>.syx`, in the
bank format from Novation's guide, which Components can load. The newest 30
are kept. Back up now runs a scan, with the same two-tap guard as Scan.

## The library view

A full-screen overlay showing all 64 patch slots in the hardware's own geometry:
two blocks of 8x4, matching the two pages of pads on the Circuit, so a slot sits
in the same place on screen as it does under your finger. The current patch is
highlighted. Category chips filter by dimming rather than reordering, so nothing
ever moves.

### Scanning

There is no "send me every patch name" message. The only documented way to read
a stored patch is to load it and then request the current patch dump, so a scan
**changes the sound on that synth while it runs**. That is why it is never
automatic. Press `S`, or on a touchscreen tap **Scan** at the bottom right of
the library twice: the first tap only arms it (it turns amber for 3 s), so a
stray tap does nothing. It takes a few seconds. **Stop** on the scan screen, or
`Esc`, cancels it, and puts the synth back where it was, as a finished scan
does.

Stop playback before scanning. Patch changes are silent on their own, but very
audible if the sequencer is running.

The scan captures the live sound first, walks all 64 slots, then finds the slot
whose contents match what it captured and returns there. If the sound had
unsaved edits nothing will match, so the captured bytes are written back into
the live sound instead and the footer warns that the slot number shown on the
Circuit may not agree.

Results are cached in `library.json` next to the script, so a scan is only
needed after loading a new pack. Between scans the cache self-corrects: every
time you land on a slot the display reads that patch anyway and updates the
cached name if it changed. Slots that fail to answer are marked "not scanned"
rather than guessed.

## Behaviour

- The macro view watches only channels 1 and 2. Drum (channel 10) and
  session (channel 16) traffic feeds the Drums and Mixer & FX pages instead.
- A knob move on the other synth switches tabs, subject to a 500 ms dwell.
- A patch change switches immediately and re-reads that patch; a session
  change re-reads both.
- Ring and range bars show dim until a knob has sent its first CC.
- NRPN traffic (Components editing) triggers a re-read, at most once per second.
- If the Circuit disappears, the footer says so and the app retries every 2 s.

Tunables are at the top of `circuit_display.py`.

## Hardware

The planned standalone build runs this on a Raspberry Pi 3 or 4 with a 7″
800×480 DSI touchscreen. Live talks to the Circuit over DIN MIDI; the Pi only
hosts the Circuit's USB port for the display. Wiring: `docs/wiring.svg`. SD card and
autostart setup: `docs/pi-setup.md`. Specs and phases are in `CLAUDE.md`.

## Working on this

`CLAUDE.md` holds the project context: verified protocol facts, the reasoning
behind settled design decisions, known sharp edges, and open work. Read it
before making changes.

`python3 test_scanner.py` exercises the library scanner and backups against a
simulated Circuit, and `python3 test_features.py` drives the touch pages
through their real tap targets and checks every message sent. Neither needs
hardware. Run both after any change.

## Reference

`circuit_patch.py` implements the sysex formats and patch layout from
Novation's *Circuit Programmer's Reference Guide 1.3*, plus the macro
destination table (0–70), which isn't printed in Novation's guide and was
recovered from the GPL-3 "Circuit Web Synth Editor"
(framagit.org/pumpkin, mirrored at github.com/ewe2/circuit-web-synth-editor).

Neither document is included in this repo. The Programmer's Reference Guide
is Novation's copyrighted material — download it directly from
[downloads.novationmusic.com/novation/circuit/circuit](https://downloads.novationmusic.com/novation/circuit/circuit)
if you need to check the byte layout yourself.
