#!/usr/bin/env python3
"""
circuit_display.py — macro knob companion display for the Novation Circuit.

Pages (Menu, top right, reaches all of them; Done comes back):
  Macros        — what the eight knobs are wired to on the current patch.
  Library       — all 64 patch slots by name; Scan reads them.
  Patch detail  — every setting of the current sound, and its mod matrix.
  Drums         — what the drum knobs are set to; the display follows drum mode.
  Drum samples  — pick a drum's sample by number.
  Mixer & FX    — levels, pans and sends as the Circuit's knobs turn (read-only).
  FX settings   — session settings with no knob on the Circuit (sent from here).
  Setlist       — sessions in order; Next and Prev queue them for the pattern end.
  Backup        — every complete scan saves the 64-patch bank as a .syx file.

What it sends: patch dump requests, program changes during a scan, drum sample
selection, session FX settings and session changes. Never anything that writes
the Circuit's flash. See CLAUDE.md.

Usage:
  python3 circuit_display.py                # window, real Circuit over USB
  python3 circuit_display.py --fullscreen   # for the 800x480 panel on the Pi
  python3 circuit_display.py --demo         # no Circuit needed; keys simulate knobs
  python3 circuit_display.py --demo --page drums --screenshot out.png

Keys:  1 / 2   show Synth 1 / 2          L    open / close the library
       M       open / close the menu     S    scan this synth's library
       R       re-read both patches      F    fullscreen
       PgDn / PgUp   setlist next / previous (queued)
       Esc     stop a scan, leave a page, or quit
  demo only:   1-8 turn Synth 1 knobs, Q W E R T Y U I turn Synth 2 (Shift = down)

Setup (macOS):  pip install -r requirements.txt
"""

import argparse
import json
import math
import sys
import time
from pathlib import Path

import pygame

import circuit_patch as cp

# ---- Behaviour knobs ----------------------------------------------------------

FPS = 30                  # a Pi 3 can't hold 60 (see CLAUDE.md); also paces MIDI polling
TAB_DWELL_S = 0.50        # min time between automatic tab switches
LIVE_GLOW_S = 0.90        # how long a moved knob stays highlighted
NRPN_REDUMP_S = 1.00      # throttle for re-reading a patch after Components edits
DUMP_SPACING_S = 0.03     # >= 20 ms between sysex sends (per the reference guide)
RECONNECT_S = 2.0
PC_DUMP_DELAY_S = 0.02    # wait for patch load after a program change (guide: 10 ms)

SCAN_STEP_S = 0.035       # per-slot pacing during a library scan
SCAN_TIMEOUT_S = 0.60     # give up on a slot, retry once, then move on
SCAN_ARM_S = 3.0          # after a first tap on Scan, how long a second tap starts it
LIBRARY_FILE = Path(__file__).with_name("library.json")

FX_SEND_S = 0.04          # min gap between sends while dragging an FX setting
SESSION_LOAD_S = 0.30     # after an instant session change, wait before re-reading patches
SESSION_WATCH_S = 30.0    # after queueing a session, keep re-reading patches this long...
SESSION_POLL_S = 1.0      # ...this often, to notice when the switch lands
HIT_FLASH_S = 0.15        # drum hit indicator
BACKUP_DIR = Path(__file__).with_name("backups")
BACKUP_KEEP = 30          # newest bank files kept
SETLIST_FILE = Path(__file__).with_name("setlist.json")

# ---- Look ---------------------------------------------------------------------

W, H = 800, 480
TABS_H, FOOT_H = 58, 26
CARD_W, CARD_H = 157, 188
CARD_POS = {1: (18, 8), 3: (191, 8), 5: (364, 8), 7: (537, 8),
            2: (104, 202), 4: (277, 202), 6: (450, 202), 8: (623, 202)}

BG, PANEL, LINE = (12, 12, 15), (20, 20, 24), (38, 38, 45)
TEXT, MUTED = (236, 236, 240), (125, 125, 137)
FAINT, GHOST = (85, 85, 95), (67, 67, 76)
S1, S1_DIM = (255, 60, 174), (90, 31, 67)
S2, S2_DIM = (53, 227, 163), (26, 90, 68)
AMBER = (224, 162, 74)
S3, S3_DIM = (96, 160, 255), (33, 55, 92)      # drums and session pages
ACCENT = {0: S1, 1: S2}
ACCENT_DIM = {0: S1_DIM, 1: S2_DIM}

FONT_FAMILIES = "helveticaneue,helvetica,arial,dejavusans,freesans"
RENDER_CACHE_MAX = 2000   # rendered strings and layouts kept before the cache is flushed

CHIPS_H = 27
GRID_X, GRID_PAD_Y = 18, 6
CELL_W, CELL_H, CELL_GAP = 92, 40, 4
PAGE_GAP = 9
# Menu / Done button: drawn chip-sized in the top-right corner, but its touch
# area fills the strip between the tabs and the library grid, clear of the cards.
MENU_BTN_HIT = pygame.Rect(700, TABS_H, W - 700, CHIPS_H + GRID_PAD_Y)
BODY_Y = TABS_H + CHIPS_H + GRID_PAD_Y       # where page content starts below the chip row

KNOB_PAGES = ("macros", "drums", "mixer")    # pages the display may switch between by itself
MENU_ITEMS = [("Library", "64 patch names", "library"),
              ("Patch detail", "every setting of the sound", "patch"),
              ("Drums", "what the drum knobs do", "drums"),
              ("Drum samples", "pick a sample by number", "samples"),
              ("Mixer & FX", "levels, pans and sends", "mixer"),
              ("FX settings", "no knob on the Circuit", "fx"),
              ("Setlist", "queue sessions in order", "setlist"),
              ("Backup", "save all 64 patches", "backup")]
PATCH_TABS = [title for title, _ in cp.PATCH_PAGES] + ["Mod matrix"]


# ==============================================================================
#  Library cache
# ==============================================================================

class Library:
    """Patch names per synth, cached on disk between runs."""

    def __init__(self):
        self.slots = {0: [None] * 64, 1: [None] * 64}   # each: {"name", "category"}
        self.scanned_at = {0: None, 1: None}
        self.load()

    def load(self):
        try:
            raw = json.loads(LIBRARY_FILE.read_text())
        except Exception:
            return
        for loc in (0, 1):
            d = raw.get(str(loc)) or {}
            s = d.get("slots")
            if isinstance(s, list) and len(s) == 64:
                self.slots[loc] = s
                self.scanned_at[loc] = d.get("scanned_at")

    def save(self):
        try:
            LIBRARY_FILE.write_text(json.dumps(
                {str(loc): {"scanned_at": self.scanned_at[loc], "slots": self.slots[loc]}
                 for loc in (0, 1)}, indent=1))
        except Exception as e:
            print(f"Could not write {LIBRARY_FILE.name}: {e}", file=sys.stderr)

    def entry(self, loc, slot):
        e = self.slots[loc][slot]
        return e if isinstance(e, dict) else None

    def set(self, loc, slot, name, category):
        self.slots[loc][slot] = {"name": name, "category": category}

    def categories(self, loc):
        seen = {e["category"] for e in self.slots[loc]
                if isinstance(e, dict) and e.get("name")}
        return sorted(seen, key=cp.category_name)


class Setlist:
    """An ordered list of sessions (0–31) and where you are in it, kept on disk."""

    def __init__(self, persist=True):
        self.persist = persist
        self.sessions, self.pos, self.selected = [], 0, None
        if persist:
            self.load()

    def load(self):
        try:
            raw = json.loads(SETLIST_FILE.read_text())
            self.sessions = [s for s in raw.get("sessions", [])
                             if isinstance(s, int) and 0 <= s < cp.SESSION_COUNT]
            self.pos = min(max(int(raw.get("pos", 0)), 0), max(len(self.sessions) - 1, 0))
        except Exception:
            pass

    def save(self):
        if not self.persist:
            return
        try:
            SETLIST_FILE.write_text(json.dumps({"sessions": self.sessions, "pos": self.pos}))
        except Exception as e:
            print(f"Could not write {SETLIST_FILE.name}: {e}", file=sys.stderr)

    def add(self, session):
        self.sessions.append(session)
        self.save()

    def remove(self, i):
        del self.sessions[i]
        self.pos = min(self.pos, max(len(self.sessions) - 1, 0))
        self.selected = None if not self.sessions else min(i, len(self.sessions) - 1)
        self.save()

    def move(self, i, step):
        j = i + step
        if not 0 <= j < len(self.sessions):
            return i
        s = self.sessions
        s[i], s[j] = s[j], s[i]
        if self.pos in (i, j):
            self.pos = j if self.pos == i else i
        self.save()
        return j

    def clear(self):
        self.sessions, self.pos, self.selected = [], 0, None
        self.save()


class SessionState:
    """
    What the display knows about the current session's drums, mixer and FX.

    None of it can be asked for: values arrive as the Circuit's knobs turn, or as
    they are set from the screen, and a session change forgets them. None means
    unknown, and the pages show it dimmed, like an untouched macro.
    """

    def __init__(self):
        n = len(cp.DRUM_PARAMS)
        self.drums = [[None] * n for _ in range(4)]
        self.drum_live = [[0.0] * n for _ in range(4)]
        self.drum_hit = [0.0] * 4
        self.mix = {}                  # (row, part) -> value; row in reverb/delay/level/pan
        self.mix_live = {}
        self.master_filter = None
        self.fx = {}                   # FX_SETTINGS key -> value
        self.nrpn = [None, None]       # MSB, LSB last selected on channel 16

    def part_value(self, row, part):
        """Mixer page value; drum levels and pans live with the drums on channel 10."""
        if part >= 2 and row in ("level", "pan"):
            d = part - 2
            i = cp.DRUM_PARAMS.index(row)
            return self.drums[d][i], self.drum_live[d][i]
        return self.mix.get((row, part)), self.mix_live.get((row, part), 0.0)


# ==============================================================================
#  Library scanner
# ==============================================================================

class Scanner:
    """
    Reads all 64 patch names for one synth.

    There is no "send me every patch" message. The only documented way to see a
    stored patch is to load it (program change) and then ask for the current
    patch dump — so this genuinely changes the sound on the synth while it runs,
    which is why it is never automatic.

    Putting things back: the live sound is captured first, and afterwards the
    scan looks for the slot whose contents match it byte for byte and returns
    there. If nothing matches — the sound had unsaved edits — the captured bytes
    are written straight back into the live sound instead, and the user is told
    the slot number shown on the Circuit may not agree.

    Cancelling goes through the same restore with whatever has been read so far,
    falling back to the slot the synth was on before the scan.
    """

    def __init__(self, app, loc):
        self.app, self.loc = app, loc
        self.phase = "capture"
        self.slot = 0
        self.before = None
        self.data = [None] * 64
        self.next_at = 0.0
        self.awaiting = False
        self.retried = False
        self.cancelled = False
        self.note = ""
        self.started = time.monotonic()

    @property
    def progress(self):
        return self.slot / 64

    @property
    def finished(self):
        return self.phase in ("done", "failed", "cancelled")

    def send_pc(self, slot):
        import mido
        self.app.outport.send(mido.Message("program_change", channel=self.loc, program=slot))

    def send_dump_request(self):
        import mido
        self.app.outport.send(mido.Message("sysex", data=cp.dump_request_bytes(self.loc)))

    # -- driven from the main loop ------------------------------------------------

    def tick(self, now):
        if self.app.outport is None:
            self.fail("Circuit disconnected")
            return
        if now < self.next_at:
            return

        if self.phase == "capture":
            self.send_dump_request()
            self.awaiting, self.phase = True, "capture_wait"
            self.next_at = now + SCAN_TIMEOUT_S

        elif self.phase == "step":
            self.send_pc(self.slot)
            self.phase, self.next_at = "step_request", now + PC_DUMP_DELAY_S

        elif self.phase == "step_request":
            self.send_dump_request()
            self.awaiting, self.phase = True, "step_wait"
            self.next_at = now + SCAN_TIMEOUT_S

        elif self.phase in ("capture_wait", "step_wait"):
            self.timeout(now)

        elif self.phase == "restore":
            self.do_restore(now)

    def timeout(self, now):
        if not self.retried:
            self.retried, self.awaiting = True, False
            self.phase = "capture" if self.phase == "capture_wait" else "step"
            self.next_at = now
            return
        if self.phase == "capture_wait":
            self.fail("no answer from the Circuit")
            return
        self.data[self.slot] = None          # leave this slot unknown
        self.advance(now)

    # -- fed by App.handle when a dump arrives --------------------------------------

    def receive(self, data, now):
        if not self.awaiting:
            return
        self.awaiting, self.retried = False, False
        payload = cp.patch_bytes(data)
        if self.phase == "capture_wait":
            self.before = payload
            self.phase, self.slot, self.next_at = "step", 0, now
        elif self.phase == "step_wait":
            self.data[self.slot] = payload
            patch = cp.decode_patch(data)
            self.app.library.set(self.loc, self.slot, patch["name"], patch["category"])
            self.advance(now)

    def advance(self, now):
        self.slot += 1
        if self.slot >= 64:
            self.phase, self.next_at = "restore", now
        else:
            self.phase, self.next_at = "step", now + SCAN_STEP_S

    # -- finish -----------------------------------------------------------------------

    def do_restore(self, now):
        import mido
        home = next((i for i, d in enumerate(self.data)
                     if d is not None and d == self.before), None)
        exact = home is not None
        if home is None:
            home = self.app.current_slot[self.loc]
        if home is not None:
            self.send_pc(home)
            self.app.current_slot[self.loc] = home
        if not exact and self.before is not None:
            time.sleep(DUMP_SPACING_S)
            self.app.outport.send(mido.Message(
                "sysex", data=cp.replace_current_patch_bytes(self.loc, self.before)))
            # A cancelled scan read only some slots, so no match proves nothing:
            # going back to the known starting slot is as good as a match.
            if not self.cancelled or home is None:
                self.note = "sound restored, but the slot on the Circuit may not match"
        if not self.cancelled:
            self.app.library.scanned_at[self.loc] = time.time()
        self.app.library.save()
        self.app.request_dump(self.loc, PC_DUMP_DELAY_S)
        if self.cancelled:
            self.phase = "cancelled"
            self.app.last_msg = (f"Scan stopped · Synth {self.loc + 1} put back"
                                 + (f" · {self.note}" if self.note else ""))
            return
        self.phase = "done"
        # Both synths share one bank, so any complete scan is a full patch backup.
        missing = sum(d is None for d in self.data)
        if missing:
            backup = f"not backed up: {missing} slots unread"
        else:
            backup = "backed up" if self.app.save_backup(self.data) else "backup failed"
        self.app.last_msg = (f"Scanned Synth {self.loc + 1} in {now - self.started:.0f} s"
                             + (f" · {self.note}" if self.note else "") + f" · {backup}")

    def cancel(self):
        if self.before is None:              # nothing loaded yet, so nothing to put back
            self.fail("cancelled")
            return
        self.cancelled, self.awaiting = True, False
        self.phase, self.next_at = "restore", 0.0

    def fail(self, why):
        self.phase, self.note = "failed", why
        self.app.last_msg = f"Scan stopped: {why}"


# ==============================================================================
#  State
# ==============================================================================

class SynthState:
    def __init__(self):
        self.patch = None
        self.payload = None
        self.values = [0] * 8
        self.touched = set()
        self.live_until = [0.0] * 8
        self.read_at = None


class App:
    def __init__(self, demo=False):
        self.demo = demo
        self.synths = [SynthState(), SynthState()]
        self.library = Library()
        self.current = 0
        self.current_slot = [None, None]
        self.page = "macros"
        self.filter = None
        self.scanner = None
        self.armed = {}                     # two-tap buttons: name -> armed until
        self.hits, self.drags = [], []      # touch targets from the last frame drawn
        self.dragging = None
        self.session = SessionState()
        self.setlist = Setlist(persist=not demo)
        self.session_index = None           # session known to be loaded (0–31)
        self.session_next = None            # session queued, not yet landed
        self.session_watch_until = 0.0
        self.next_session_poll = 0.0
        self.watch_from = [None, None]      # patch bytes when the queued switch was sent
        self.samples_drum = 0
        self.patch_tab = 0
        self.setlist_edit = False
        self.fx_sent, self.fx_pending = {}, {}
        self.backups = []
        self.last_switch = 0.0
        self.last_msg = "Waiting for first knob move"
        self.inport = self.outport = None
        self.next_reconnect = 0.0
        self.send_queue = []
        self.last_send = 0.0
        self.nrpn_redump_at = [0.0, 0.0]
        self.nrpn_pending = [False, False]
        if demo:
            self._load_demo()

    # ---- MIDI --------------------------------------------------------------------

    def connect(self):
        import mido
        ins = [n for n in mido.get_input_names() if "circuit" in n.lower()]
        outs = [n for n in mido.get_output_names() if "circuit" in n.lower()]
        if not ins or not outs:
            return False
        self.inport = mido.open_input(ins[0])
        self.outport = mido.open_output(outs[0])
        for s in self.synths:
            s.touched.clear()
        self.request_dump(0)
        self.request_dump(1)
        return True

    def disconnect(self):
        for p in (self.inport, self.outport):
            try:
                p.close()
            except Exception:
                pass
        self.inport = self.outport = None

    @property
    def connected(self):
        return self.demo or self.inport is not None

    @property
    def scanning(self):
        return self.scanner is not None and not self.scanner.finished

    def request_dump(self, location, delay=0.0):
        if self.demo:
            return
        self.send_queue.append((time.monotonic() + delay, location))

    def pump_sends(self, now):
        if not self.outport or not self.send_queue:
            return
        if now - self.last_send < DUMP_SPACING_S:
            return
        for i, (t, loc) in enumerate(self.send_queue):
            if t <= now:
                import mido
                self.send_queue.pop(i)
                self.outport.send(mido.Message("sysex", data=cp.dump_request_bytes(loc)))
                self.last_send = now
                return

    def poll_midi(self, now):
        if self.demo:
            return
        if self.inport is None:
            if now >= self.next_reconnect:
                self.next_reconnect = now + RECONNECT_S
                try:
                    self.connect()
                except Exception as e:
                    self.last_msg = f"MIDI error: {e}"
            return
        try:
            for msg in self.inport.iter_pending():
                self.handle(msg, now)
        except Exception as e:
            self.last_msg = f"Lost connection: {e}"
            self.disconnect()
            return

        if self.scanning:
            self.scanner.tick(now)
            return

        self.pump_sends(now)
        self.pump_fx(now)
        for loc in (0, 1):
            if self.nrpn_pending[loc] and now >= self.nrpn_redump_at[loc]:
                self.nrpn_pending[loc] = False
                self.request_dump(loc)
        if now < self.session_watch_until and now >= self.next_session_poll:
            self.next_session_poll = now + SESSION_POLL_S
            self.request_dump(0)
            self.request_dump(1, DUMP_SPACING_S)

    def handle(self, msg, now):
        t = msg.type

        if t == "sysex":
            if not cp.is_patch_dump(msg.data):
                return
            if self.scanning:
                self.scanner.receive(msg.data, now)
                return
            patch = cp.decode_patch(msg.data)
            loc = patch["location"]
            s = self.synths[loc]
            payload = cp.patch_bytes(msg.data)
            if (now < self.session_watch_until and self.watch_from[loc] is not None
                    and payload != self.watch_from[loc]):
                self.session_landed(loc, now)
            s.patch, s.payload, s.read_at = patch, payload, now
            for k in range(8):
                if k not in s.touched:
                    s.values[k] = patch["macros"][k]["position"]
            # keep the cached library honest as slots are visited
            slot = self.current_slot[loc]
            if slot is not None:
                e = self.library.entry(loc, slot)
                if (not e or e.get("name") != patch["name"]
                        or e.get("category") != patch["category"]):
                    self.library.set(loc, slot, patch["name"], patch["category"])
                    self.library.save()
            return

        if self.scanning:
            return                              # our own echo; ignore

        ch = getattr(msg, "channel", None)

        if t == "program_change":
            if ch in (0, 1):
                self.current_slot[ch] = msg.program
                self.synths[ch].touched.clear()
                self.request_dump(ch, PC_DUMP_DELAY_S)
                self.switch_to(ch, now, force=True)
                self.last_msg = f"Synth {ch + 1} · patch {msg.program + 1:02d}"
            elif ch == cp.SESSION_CHANNEL:
                p = msg.program
                if 64 <= p < 64 + cp.SESSION_COUNT:
                    self.session_queued(p - 64, now)
                else:
                    self.session_loaded(p if p < cp.SESSION_COUNT else None, now)
                    self.last_msg = "Session change"
            return

        if t == "control_change" and ch in (0, 1):
            c = msg.control
            if cp.MACRO_CC_FIRST <= c < cp.MACRO_CC_FIRST + 8:
                self.knob_moved(ch, c - cp.MACRO_CC_FIRST, msg.value, now)
            elif c in (6, 38, 98, 99):
                self.nrpn_pending[ch] = True
                self.nrpn_redump_at[ch] = max(self.nrpn_redump_at[ch], now + NRPN_REDUMP_S)
            return

        if ch == cp.DRUM_CHANNEL:
            self.handle_drum(msg, now)
        elif ch == cp.SESSION_CHANNEL and t == "control_change":
            self.handle_session_cc(msg.control, msg.value, now)

    def handle_drum(self, msg, now):
        ss = self.session
        if msg.type == "note_on" and msg.velocity > 0 and msg.note in cp.DRUM_NOTES:
            ss.drum_hit[cp.DRUM_NOTES[msg.note]] = now + HIT_FLASH_S
        elif msg.type == "control_change" and msg.control in cp.DRUM_CC_LOOKUP:
            d, i = cp.DRUM_CC_LOOKUP[msg.control]
            ss.drums[d][i] = msg.value
            ss.drum_live[d][i] = now + LIVE_GLOW_S
            param = cp.DRUM_PARAMS[i]
            # Level and pan are mixer-mode knobs; following them to the drum page
            # would bounce between pages while mixing. Unverified on hardware.
            self.follow("mixer" if param in ("level", "pan") else "drums", now)
            self.last_msg = f"Drum {d + 1} · {param} · CC {msg.control} = {msg.value}"

    def handle_session_cc(self, c, v, now):
        ss = self.session
        if c in (99, 98):
            ss.nrpn[0 if c == 99 else 1] = v
            return
        if c == 6:
            s = cp.FX_BY_NRPN.get(tuple(ss.nrpn))
            if s:
                ss.fx[s["key"]] = min(v, s["max"])
            return
        if c == 38:
            return
        if c in cp.FX_BY_CC:
            ss.fx[cp.FX_BY_CC[c]["key"]] = v
        elif c == cp.MASTER_FILTER_CC:
            # The master filter has its own knob and is ridden while playing, so it
            # updates the mixer page without pulling the display there.
            ss.master_filter = v
            ss.mix_live["filter"] = now + LIVE_GLOW_S
        elif c in cp.SESSION_CC_LOOKUP:
            row, part = cp.SESSION_CC_LOOKUP[c]
            ss.mix[(row, part)] = v
            ss.mix_live[(row, part)] = now + LIVE_GLOW_S
            self.follow("mixer", now)
            self.last_msg = f"{cp.PARTS[part]} · {row} · CC {c} = {v}"

    # ---- Behaviour -------------------------------------------------------------------

    def knob_moved(self, synth, k, value, now):
        s = self.synths[synth]
        s.values[k] = value
        s.touched.add(k)
        s.live_until[k] = now + LIVE_GLOW_S
        if self.page in KNOB_PAGES and self.page != "macros":
            if now - self.last_switch >= TAB_DWELL_S:
                self.page, self.current, self.last_switch = "macros", synth, now
        else:
            self.switch_to(synth, now)
        self.last_msg = f"Synth {synth + 1} · knob {k + 1} · CC {cp.MACRO_CC_FIRST + k} = {value}"

    def switch_to(self, synth, now, force=False):
        if synth == self.current:
            return
        if force or now - self.last_switch >= TAB_DWELL_S:
            self.current, self.last_switch, self.filter = synth, now, None
            self.armed.clear()

    def follow(self, page, now):
        """Show the page for knobs the Circuit is sending, if the user isn't elsewhere."""
        if self.page in KNOB_PAGES and self.page != page and now - self.last_switch >= TAB_DWELL_S:
            self.page, self.last_switch = page, now

    def open_page(self, page):
        self.page, self.filter = page, None
        self.armed.clear()
        if page == "backup":
            self.refresh_backups()

    def toggle_library(self):
        self.open_page("macros" if self.page == "library" else "library")

    def tap_twice(self, name, now):
        """True on the second tap within SCAN_ARM_S; a first tap only arms `name`."""
        if now < self.armed.get(name, 0.0):
            self.armed.clear()
            return True
        self.armed = {name: now + SCAN_ARM_S}
        return False

    def is_armed(self, name, now):
        return now < self.armed.get(name, 0.0)

    def scan_tapped(self, now):
        # Touch needs two taps: a stray one only arms it, and it disarms on its own.
        if self.tap_twice("scan", now):
            self.start_scan()

    def backup_tapped(self, now):
        if self.tap_twice("backup", now):
            self.start_scan()

    # ---- Touch dispatch ---------------------------------------------------------------

    def press(self, x, y, now):
        for r, fn in reversed(self.drags):
            if r.collidepoint(x, y):
                self.dragging = fn
                fn(x, now, False)
                return
        for r, fn in reversed(self.hits):
            if r.collidepoint(x, y):
                fn(now)
                return

    def drag_to(self, x, now):
        if self.dragging:
            self.dragging(x, now, False)

    def release(self, x, now):
        if self.dragging:
            fn, self.dragging = self.dragging, None
            fn(x, now, True)

    # ---- Sending -------------------------------------------------------------------------

    def send_blocked(self):
        """Why nothing can be sent right now, or None. A scan owns the port."""
        if self.scanning:
            return "a scan is running"
        if not self.demo and self.outport is None:
            return "Circuit not connected"
        return None

    def send(self, kind, **fields):
        """Send one message to the Circuit. Demo mode pretends."""
        reason = self.send_blocked()
        if reason:
            self.last_msg = f"Not sent: {reason}"
            return False
        if self.demo:
            return True
        import mido
        self.outport.send(mido.Message(kind, **fields))
        return True

    def set_drum_sample(self, d, sample, now):
        ss = self.session
        if self.send("control_change", channel=cp.DRUM_CHANNEL,
                     control=cp.DRUM_CCS[d][0], value=sample):
            ss.drums[d][0] = sample
            ss.drum_live[d][0] = now + LIVE_GLOW_S
            self.last_msg = f"Drum {d + 1} · sample {sample + 1}"

    def set_fx(self, key, value, now, final=True):
        """Set a session FX setting. While dragging, sends are throttled to FX_SEND_S."""
        s = cp.FX_BY_KEY[key]
        value = max(0, min(s["max"], value))
        reason = self.send_blocked()
        if reason:
            self.last_msg = f"Not sent: {reason}"
            return
        self.session.fx[key] = value
        last = self.fx_sent.get(key)
        if final or last is None or now - last >= FX_SEND_S:
            self._send_fx(key, value, now)
        else:
            self.fx_pending[key] = value

    def step_fx(self, key, step, now):
        # An unknown value steps from the guide's default: the Circuit can't be asked.
        v = self.session.fx.get(key)
        self.set_fx(key, (cp.FX_BY_KEY[key]["default"] if v is None else v) + step, now)

    def _send_fx(self, key, value, now):
        s = cp.FX_BY_KEY[key]
        pairs = (((s["cc"], value),) if "cc" in s else cp.nrpn_controls(*s["nrpn"], value))
        for control, v in pairs:
            if not self.send("control_change", channel=cp.SESSION_CHANNEL, control=control, value=v):
                return
        self.fx_sent[key] = now
        self.fx_pending.pop(key, None)
        names = s.get("names")
        self.last_msg = f"{s['group']} {s['label']} = {names[value] if names else value}"

    def pump_fx(self, now):
        for key, value in list(self.fx_pending.items()):
            if now - self.fx_sent.get(key, 0.0) >= FX_SEND_S:
                self._send_fx(key, value, now)

    # ---- Sessions and the setlist -------------------------------------------------------

    def select_session(self, index, now, queued=True):
        if not self.send("program_change", channel=cp.SESSION_CHANNEL,
                         program=cp.session_program(index, queued)):
            return False
        if queued:
            self.session_queued(index, now)
            self.last_msg = f"Session {index + 1} queued · switches at the end of the pattern"
        else:
            self.session_loaded(index, now)
            self.last_msg = f"Session {index + 1}"
        return True

    def session_queued(self, index, now):
        """A queued switch: nothing changes until the pattern ends, so watch for it."""
        self.session_next = index
        self.session = SessionState()
        self.watch_from = [s.payload for s in self.synths]
        self.session_watch_until = now + SESSION_WATCH_S
        self.next_session_poll = now + SESSION_POLL_S

    def session_loaded(self, index, now):
        self.session_index, self.session_next = index, None
        self.session = SessionState()
        self.watch_from = [None, None]
        self.session_watch_until = now + 5 * SESSION_POLL_S     # a slow load still gets read
        self.next_session_poll = now + SESSION_LOAD_S + SESSION_POLL_S
        for loc in (0, 1):
            self.synths[loc].touched.clear()
            self.current_slot[loc] = None
            self.request_dump(loc, SESSION_LOAD_S + loc * DUMP_SPACING_S)

    def session_landed(self, loc, now):
        """A re-read found a different sound after a queued switch: it has happened."""
        self.synths[loc].touched.clear()
        self.current_slot[loc] = None
        self.watch_from[loc] = None
        if self.session_next is not None:
            self.session_index, self.session_next = self.session_next, None
            self.last_msg = f"Session {self.session_index + 1} loaded"
        self.session_watch_until = min(self.session_watch_until, now + 2 * SESSION_POLL_S)

    def setlist_step(self, step, now):
        sl = self.setlist
        if not sl.sessions:
            self.last_msg = "The setlist is empty: add sessions in Edit"
            return
        target = sl.pos + step
        if not 0 <= target < len(sl.sessions):
            self.last_msg = "End of the setlist" if step > 0 else "Start of the setlist"
            return
        if self.select_session(sl.sessions[target], now, queued=True):
            sl.pos = target
            sl.save()

    def setlist_now(self, now):
        sl = self.setlist
        if sl.sessions:
            self.select_session(sl.sessions[sl.pos], now, queued=False)

    def setlist_row(self, i, now):
        sl = self.setlist
        if self.setlist_edit:
            sl.selected = i
        elif self.select_session(sl.sessions[i], now, queued=True):
            sl.pos = i
            sl.save()

    def set_setlist_edit(self, on):
        self.setlist_edit = on
        self.setlist.selected = None
        self.armed.clear()

    def setlist_move(self, step):
        sl = self.setlist
        if sl.selected is not None:
            sl.selected = sl.move(sl.selected, step)

    def setlist_remove(self):
        sl = self.setlist
        if sl.selected is not None:
            removed = sl.sessions[sl.selected]
            sl.remove(sl.selected)
            self.last_msg = f"Removed session {removed + 1}"

    def setlist_clear(self, now):
        if self.setlist.sessions and self.tap_twice("clear", now):
            self.setlist.clear()
            self.last_msg = "Setlist cleared"

    def open_samples(self, d):
        self.samples_drum = d
        self.open_page("samples")

    def session_tapped(self, index, now):
        sl = self.setlist
        if self.setlist_edit:
            sl.add(index)
            sl.selected = len(sl.sessions) - 1
            self.last_msg = f"Added session {index + 1} as entry {len(sl.sessions)}"
        elif self.select_session(index, now, queued=True) and index in sl.sessions:
            sl.pos = sl.sessions.index(index)
            sl.save()

    # ---- Backups ------------------------------------------------------------------------

    def save_backup(self, payloads):
        try:
            BACKUP_DIR.mkdir(exist_ok=True)
            path = BACKUP_DIR / time.strftime("circuit-patches-%Y%m%d-%H%M%S.syx")
            path.write_bytes(cp.bank_file(payloads))
            for old in sorted(BACKUP_DIR.glob("circuit-patches-*.syx"))[:-BACKUP_KEEP]:
                old.unlink()
        except Exception as e:
            print(f"Could not write a backup: {e}", file=sys.stderr)
            return None
        self.refresh_backups()
        return path

    def refresh_backups(self):
        try:
            files = sorted(BACKUP_DIR.glob("circuit-patches-*.syx"), reverse=True)
            self.backups = [(f.name, f.stat().st_mtime, f.stat().st_size) for f in files]
        except Exception:
            self.backups = []

    def cancel_scan(self):
        if self.scanning:
            self.scanner.cancel()

    def start_scan(self):
        if self.demo:
            self.last_msg = "Demo mode: nothing to scan"
            return
        if self.outport is None or self.scanning:
            return
        self.send_queue.clear()
        self.scanner = Scanner(self, self.current)
        self.last_msg = f"Scanning Synth {self.current + 1} — the sound will change"

    # ---- Demo data ------------------------------------------------------------------------

    def _load_demo(self):
        def mk(name, cat, slots, positions, mm, tweaks={}):
            p = cp.default_payload(name)
            p[16] = cat
            for o, v in tweaks.items():
                p[o] = v
            for n, (s1, s2, d, dst) in mm.items():
                o = cp.MODMATRIX_BASE + (n - 1) * 4
                p[o:o + 4] = [s1, s2, d + 64, dst]
            for k in range(8):
                b = cp.MACRO_BASE + k * cp.MACRO_STRIDE
                p[b] = positions[k]
                for i, (dest, st, en, dp) in enumerate(slots[k]):
                    o = b + 1 + i * 4
                    p[o:o + 4] = [dest, st, en, dp + 64]
            return p

        chill = mk("Chill Waves", 9, [
            [(53, 0, 93, 1), (57, 120, 127, 3)],
            [(51, 0, 127, 51), (30, 47, 127, -37), (18, 0, 127, -60)],
            [(52, 0, 117, 63)],
            [(26, 64, 127, -24), (29, 0, 68, 26)],
            [(54, 0, 127, 29)],
            [(55, 0, 127, 43), (2, 0, 127, -2)],
            [(46, 0, 127, 33)],
            [(56, 0, 127, 15)],
        ], [0, 0, 17, 17, 10, 0, 0, 0],
            {1: (6, 0, 30, 12), 2: (11, 0, 20, 1), 3: (9, 0, 12, 12), 4: (7, 0, 25, 5),
             5: (4, 0, 40, 11), 6: (8, 0, 10, 14), 7: (12, 0, 33, 7)},
            {36: 14, 45: 21, 55: 90, 63: 0, 64: 70, 66: 40, 70: 60, 73: 90, 84: 1, 89: 30,
             91: 0b010110, 102: 50, 118: 1})
        init = mk("Initial Patch", 10, [
            [(6, 0, 50, 36), (7, 60, 127, 43), (53, 0, 127, -18), (21, 20, 127, 22)],
            [(51, 0, 127, 23)], [(33, 0, 127, 34)], [(52, 0, 127, -22)],
            [(54, 0, 127, 1)], [(45, 0, 127, 9)], [(1, 0, 127, 47)], [(46, 0, 127, 54)],
        ], [0, 97, 57, 0, 76, 0, 0, 30],
            {1: (7, 0, 20, 0), 2: (11, 0, 40, 12), 3: (9, 0, 15, 13), 4: (8, 0, 22, 8)})
        for loc, raw in ((0, chill), (1, init)):
            data = cp.CIRCUIT_HEADER + (0, loc, 0) + tuple(raw)
            patch = cp.decode_patch(data)
            s = self.synths[loc]
            s.patch, s.payload, s.read_at = patch, tuple(raw), time.monotonic()
            s.values = [m["position"] for m in patch["macros"]]
        self.current_slot = [34, 43]

        # Session knowledge as if a few knobs had been turned: drum 4 untouched.
        ss = self.session
        for d, vals in enumerate([(0, 110, 64, 40, 0, 70, 64), (12, 95, 58, 80, 20, 64, 40),
                                  (33, 70, None, 55, None, None, 88)]):
            ss.drums[d] = list(vals)
        ss.mix = {("level", 0): 100, ("level", 1): 88, ("pan", 0): 64, ("pan", 1): 30,
                  ("reverb", 0): 40, ("reverb", 1): 72, ("reverb", 2): 10,
                  ("delay", 0): 25, ("delay", 3): 60}
        ss.master_filter = 50
        ss.fx = {"rev_type": 3, "rev_decay": 90, "dly_sync": 20, "dly_ratio": 4, "sc1_src": 0,
                 "sc1_depth": 70}
        self.session_index = 2
        self.setlist.sessions, self.setlist.pos = [0, 4, 2, 7, 11, 5], 2
        names = [
            ("Deep Sub",2),("Rubber Bass",2),("Acid Line",2),("Fat Saw Bass",2),("Wood Bass",2),
            ("Reese",2),("FM Thump",2),("Sub Drone",2),("Chill Waves",9),("Glass Pad",9),
            ("Slow Bloom",9),("Tape Choir",9),("Grain Wash",9),("Dust Pad",9),("Cold Front",9),
            ("Long Now",9),("Bright Lead",7),("Square Lead",7),("Portamento",7),("Detune Stack",7),
            ("Whistle",7),("Buzz Lead",7),("Thin Lead",7),("Octave Lead",7),("Bell Tine",3),
            ("Dark Bell",3),("Music Box",3),("Metal Strike",3),("Glass Bell",3),("Prayer Bell",3),
            ("Toy Piano",3),("Struck Rod",3),("Rhodes-ish",6),("Clav Stab",6),("Chill Waves",9),
            ("House Organ",6),("Wurli",6),("Dub Chord",6),("Stab Poly",10),("Warm Poly",10),
            ("Wide Poly",10),("Thin Poly",10),("Slow Strings",12),("Initial Patch",10),
            ("Bowed Wire",12),("Section",12),("Solo Violin",12),("Pizz",12),("Riser",11),
            ("Downlift",11),("Static",11),("Radio Ghost",11),("Vinyl Crackle",11),("Siren",11),
            ("Alarm",11),("Feedback",11),("Arp Pluck",1),("Arp Bells",1),("Arp Bass",1),
            ("Sequence 1",1),("Drift",8),("Slow Morph",8),("Pulse Field",8),("",0)]
        for loc in (0, 1):
            for i, (n, c) in enumerate(names):
                self.library.set(loc, i, n, c)
            self.library.scanned_at[loc] = time.time() - 6 * 86400


# ==============================================================================
#  Rendering
# ==============================================================================

class Renderer:
    def __init__(self, surface):
        self.surf = surface
        f = lambda size, bold=False: pygame.font.SysFont(FONT_FAMILIES, size, bold=bold)
        self.f_tab = f(22, True)
        self.f_patch = f(17)
        self.f_slot = f(13)
        self.f_num = f(34, True)
        self.f_ring = f(12, True)
        self.f_dest = f(14)
        self.f_mm = f(11)
        self.f_depth = f(13)
        self.f_foot = f(12)
        self.f_chip = f(11)
        self.f_cellnum = f(9, True)
        self.f_cellname = f(11)
        self.f_big = f(19, True)
        self.f_menu = f(20, True)
        self.f_btn = f(16, True)
        self.f_samp = f(30, True)
        self.f_sect = f(11, True)
        self.f_val = f(12, True)
        self.chips_end = GRID_X
        # Redrawing everything every frame is too slow on a Pi 3 (see CLAUDE.md), so
        # anything that comes out the same each time is built once and reused.
        self._cache = {}
        self._rings = {}
        self._tints = {}
        self._veil = None

    # ---- helpers -----------------------------------------------------------------------

    def cached(self, key, make):
        v = self._cache.get(key)
        if v is None:
            if len(self._cache) >= RENDER_CACHE_MAX:
                self._cache.clear()
            v = self._cache[key] = make()
        return v

    def text(self, font, s, color, x, y, anchor="topleft"):
        img = self.cached(("text", id(font), s, color), lambda: font.render(s, True, color))
        r = img.get_rect(**{anchor: (x, y)})
        self.surf.blit(img, r)
        return r

    def size(self, font, s):
        return self.cached(("size", id(font), s), lambda: font.size(s))

    def ellipsize(self, font, s, max_w):
        return self.cached(("ellipsize", id(font), s, max_w),
                           lambda: self._ellipsize(font, s, max_w))

    def wrap(self, font, s, max_w, max_lines=2):
        return self.cached(("wrap", id(font), s, max_w, max_lines),
                           lambda: self._wrap(font, s, max_w, max_lines))

    def _ellipsize(self, font, s, max_w):
        if font.size(s)[0] <= max_w:
            return s
        while s and font.size(s + "…")[0] > max_w:
            s = s[:-1]
        return s.rstrip() + "…"

    def _wrap(self, font, s, max_w, max_lines):
        if font.size(s)[0] <= max_w:
            return [s]
        words, lines, line = s.split(" "), [], ""
        for i, w in enumerate(words):
            trial = (line + " " + w).strip()
            if font.size(trial)[0] <= max_w:
                line = trial
                continue
            if not line:
                return [self._ellipsize(font, s, max_w)]
            lines.append(line)
            line = " ".join(words[i:])
            break
        else:
            lines.append(line)
            line = ""
        if line and len(lines) < max_lines:
            lines.append(self._ellipsize(font, line, max_w))
        return lines[:max_lines]

    def rounded(self, rect, color, radius, width=0):
        pygame.draw.rect(self.surf, color, rect, width, border_radius=radius)

    def arc(self, cx, cy, r, frac, color, thick=5):
        if frac <= 0:
            return
        key = (r, frac, color, thick)
        img = self._rings.get(key)
        if img is None:
            img = self._rings[key] = self._ring(r, frac, color, thick)
        self.surf.blit(img, (cx - r - thick, cy - r - thick))

    def _ring(self, r, frac, color, thick):
        o = r + thick
        img = pygame.Surface((2 * o + 1, 2 * o + 1), pygame.SRCALPHA)
        start, sweep = math.radians(135), math.radians(270) * frac
        steps = max(2, int(sweep / math.radians(2)))
        for i in range(steps + 1):
            a = start + sweep * i / steps
            pygame.draw.circle(img, color,
                               (round(o + r * math.cos(a)), round(o + r * math.sin(a))),
                               thick // 2)
        return img

    # ---- chrome --------------------------------------------------------------------------

    def tabs(self, app):
        S = self.surf
        for i in (0, 1):
            x0, active = i * (W // 2), (i == app.current)
            s, col = app.synths[i], ACCENT[i]
            if active:
                tint = self._tints.get(col)
                if tint is None:
                    tint = self._tints[col] = pygame.Surface((W // 2, TABS_H), pygame.SRCALPHA)
                    tint.fill((*col, 14))
                S.blit(tint, (x0, 0))
                pygame.draw.rect(S, col, (x0, TABS_H - 3, W // 2, 3))
            who = col if active else tuple(int(c * 0.55) for c in col)
            r = self.text(self.f_tab, f"Synth {i + 1}", who, x0 + 22, TABS_H // 2 - 1, "midleft")
            name = s.patch["name"] if s.patch else "No patch read"
            right = cp.category_name(s.patch["category"]) if s.patch else ""
            slot = app.current_slot[i]
            if slot is not None:
                right = f"{slot + 1:02d} · {right}"
            rr = self.text(self.f_slot, right, MUTED, x0 + W // 2 - 22, TABS_H // 2 + 1, "midright")
            max_w = rr.left - (r.right + 14) - 12
            self.text(self.f_patch, self.ellipsize(self.f_patch, name, max_w),
                      TEXT if active else MUTED, r.right + 14, TABS_H // 2 + 1, "midleft")
        pygame.draw.line(S, LINE, (0, TABS_H - 1), (W, TABS_H - 1))

    def footer(self, app, right_text, right_x=W - 18):
        fy = H - FOOT_H
        pygame.draw.line(self.surf, LINE, (0, fy), (W, fy))
        ok = app.connected
        pygame.draw.circle(self.surf, S2 if ok else AMBER, (22, fy + FOOT_H // 2), 4)
        status = "Demo mode" if app.demo else ("Circuit connected" if ok else "Looking for Circuit…")
        r = self.text(self.f_foot, status, MUTED, 34, fy + FOOT_H // 2, "midleft")
        self.text(self.f_foot, app.last_msg, MUTED, r.right + 18, fy + FOOT_H // 2, "midleft")
        if right_text:
            self.text(self.f_foot, right_text, MUTED, right_x, fy + FOOT_H // 2, "midright")

    # ---- macro view -----------------------------------------------------------------------

    def page_macros(self, app, now):
        S, cur = self.surf, app.current
        acc, acc_dim = ACCENT[cur], ACCENT_DIM[cur]
        s = app.synths[cur]
        for n in range(1, 9):
            k = n - 1
            cx, cy = CARD_POS[n]
            x, y = cx, cy + TABS_H
            rect = pygame.Rect(x, y, CARD_W, CARD_H)
            self.hit(app, rect, lambda now: app.open_page("patch"))
            live, touched = now < s.live_until[k], k in s.touched
            self.rounded(rect, PANEL, 10)
            self.rounded(rect, acc if live else LINE, 10, 2 if live else 1)
            self.text(self.f_num, str(n), acc if live else TEXT, x + 12, y + 10)
            rx, ry = x + 76, y + 30
            self.arc(rx, ry, 17, 1.0, LINE)
            self.arc(rx, ry, 17, s.values[k] / 127, acc if (live or touched) else acc_dim)
            self.text(self.f_ring, str(s.values[k]), TEXT, rx, ry, "center")

            dy, inner_w, bottom = y + 60, CARD_W - 24, y + CARD_H - 10
            if not s.patch:
                self.text(self.f_dest, "—", MUTED, x + 12, dy)
                continue
            slots = s.patch["macros"][k]["slots"]
            if not slots:
                self.text(self.f_dest, "Not assigned", MUTED, x + 12, dy)
                continue
            one_line = len(slots) >= 4
            for sl in slots:
                head, suffix = cp.dest_label(sl["dest"], s.patch)
                dtxt = f"{sl['depth']:+d}"
                dcol = AMBER if sl["depth"] < 0 else MUTED
                name_w = inner_w - self.size(self.f_depth, dtxt)[0] - 8
                lines = ([self.ellipsize(self.f_dest, head, name_w)] if one_line
                         else self.wrap(self.f_dest, head, name_w, 2))
                line_h = self.f_dest.get_linesize() - 2
                if dy + line_h * len(lines) + 9 > bottom:
                    break
                ly = dy
                for i, ln in enumerate(lines):
                    r = self.text(self.f_dest, ln, TEXT, x + 12, ly)
                    if (i == len(lines) - 1 and suffix
                            and r.right + 4 + self.size(self.f_mm, suffix)[0] <= x + 12 + name_w):
                        self.text(self.f_mm, suffix, MUTED, r.right + 4, ly + 3)
                    ly += line_h
                self.text(self.f_depth, dtxt, dcol, x + 12 + inner_w, dy + 1, "topright")
                by = ly + 1
                pygame.draw.rect(S, LINE, (x + 12, by, inner_w, 3), border_radius=2)
                bx = x + 12 + inner_w * sl["start"] / 127
                bw = max(2, inner_w * (sl["end"] - sl["start"]) / 127)
                pygame.draw.rect(S, acc if (live or touched) else acc_dim,
                                 (bx, by, bw, 3), border_radius=2)
                dy = by + 9

        self.footer(app, f"Patch read {now - s.read_at:.0f} s ago" if s.read_at else "")

    # ---- library -------------------------------------------------------------------------------

    def page_library(self, app, now):
        cur = app.current
        acc, acc_dim = ACCENT[cur], ACCENT_DIM[cur]
        lib = app.library

        chips = [("All 64", None)] + [(cp.category_name(c), c) for c in lib.categories(cur)]
        self.chips(app, chips, app.filter, acc, lambda v: setattr(app, "filter", v))

        for idx in range(64):
            rect = self.pad_rect(idx)
            x, y = rect.topleft
            e = lib.entry(cur, idx)
            name = (e or {}).get("name", "")
            here = (app.current_slot[cur] == idx)
            dim = (app.filter is not None
                   and (not e or not name or e.get("category") != app.filter))

            self.rounded(rect, acc_dim if here else PANEL, 5)
            self.rounded(rect, acc if here else ((26, 26, 31) if dim else LINE), 5, 1)
            self.text(self.f_cellnum, f"{idx + 1:02d}",
                      acc if here else (GHOST if dim else FAINT), x + 5, y + 3)
            if e is None:
                self.text(self.f_cellname, "not scanned", GHOST, x + 5, y + 14)
                continue
            if not name:
                self.text(self.f_cellname, "empty", GHOST, x + 5, y + 14)
                continue
            tcol = (255, 255, 255) if here else (GHOST if dim else (201, 201, 210))
            ly = y + 14
            for ln in self.wrap(self.f_cellname, name, CELL_W - 10, 2):
                self.text(self.f_cellname, ln, tcol, x + 5, ly)
                ly += 13

        when = lib.scanned_at[cur]
        right = "Never scanned" if when is None else f"Scanned {ago(when)}"
        btn = self.scan_button(app, now)
        self.footer(app, right, btn.left - 12)

    def scan_button(self, app, now):
        armed = app.is_armed("scan", now)
        label = f"Tap again to scan Synth {app.current + 1}" if armed else "Scan"
        w = self.size(self.f_chip, label)[0] + 18
        fy = H - FOOT_H
        r = pygame.Rect(W - 18 - w, fy + (FOOT_H - 19) // 2, w, 19)
        self.rounded(r, AMBER if armed else PANEL, 10)
        if not armed:
            self.rounded(r, LINE, 10, 1)
        self.text(self.f_chip, label, BG if armed else MUTED, r.centerx, r.centery, "center")
        # Touch area: the button plus the gap above the footer and the corner to its right.
        self.hit(app, (r.left - 10, fy - 4, W - r.left + 10, FOOT_H + 4), app.scan_tapped)
        return r

    def scan_overlay(self, app):
        sc = app.scanner
        if self._veil is None:
            self._veil = pygame.Surface((W, H - TABS_H - FOOT_H), pygame.SRCALPHA)
            self._veil.fill((12, 12, 15, 234))
        self.surf.blit(self._veil, (0, TABS_H))
        acc = ACCENT[sc.loc]
        cy = TABS_H + (H - TABS_H - FOOT_H) // 2
        self.text(self.f_big, f"Reading Synth {sc.loc + 1} patches", TEXT, W // 2, cy - 42, "center")
        bar = pygame.Rect(W // 2 - 200, cy, 400, 6)
        pygame.draw.rect(self.surf, LINE, bar, border_radius=3)
        pygame.draw.rect(self.surf, acc, (bar.x, bar.y, int(400 * sc.progress), 6), border_radius=3)
        self.text(self.f_foot, f"slot {min(sc.slot + 1, 64)} of 64", MUTED, W // 2, cy + 22, "center")
        self.text(self.f_foot, "Each patch loads in turn — the synth goes back where it was afterwards.",
                  MUTED, W // 2, cy + 46, "center")
        stop = pygame.Rect(0, 0, self.size(self.f_chip, "Stop")[0] + 36, 24)
        stop.center = (W // 2, cy + 82)
        self.rounded(stop, PANEL, 12)
        self.rounded(stop, LINE, 12, 1)
        self.text(self.f_chip, "Stop", MUTED, stop.centerx, stop.centery, "center")
        self.hit(app, stop.inflate(60, 24), lambda now: app.cancel_scan())

    def menu_button(self, app):
        home = app.page == "macros"
        label = "Menu" if home else "Done"
        w = self.size(self.f_chip, label)[0] + 18
        r = pygame.Rect(W - 18 - w, TABS_H + 4, w, 19)
        self.rounded(r, PANEL, 10)
        self.rounded(r, LINE, 10, 1)
        self.text(self.f_chip, label, MUTED, r.centerx, r.centery, "center")
        self.hit(app, MENU_BTN_HIT, lambda now: app.open_page("menu" if home else "macros"))

    # ---- menu -----------------------------------------------------------------------------

    def page_menu(self, app, now):
        self.hint("Open a page · Done returns to the knobs")
        gap = 12
        w, h = (W - 2 * GRID_X - 3 * gap) // 4, 150
        for i, (label, sub, page) in enumerate(MENU_ITEMS):
            row, col = divmod(i, 4)
            r = (GRID_X + col * (w + gap), BODY_Y + 6 + row * (h + gap), w, h)
            self.button(app, r, label, lambda now, p=page: app.open_page(p), sub=sub,
                        font=self.f_menu)
        self.footer(app, "")

    # ---- patch detail -------------------------------------------------------------------

    def page_patch(self, app, now):
        s, acc = app.synths[app.current], ACCENT[app.current]
        self.chips(app, list(zip(PATCH_TABS, range(len(PATCH_TABS)))), app.patch_tab, acc,
                   lambda v: setattr(app, "patch_tab", v))
        if not s.patch or s.payload is None:
            self.text(self.f_dest, "No patch read yet", MUTED, W // 2, 250, "center")
            self.footer(app, "")
            return
        if app.patch_tab == len(cp.PATCH_PAGES):
            self.mod_matrix_list(s.patch, acc)
        else:
            self.param_columns(cp.patch_page(s.payload, app.patch_tab), acc)
        self.footer(app, f"{s.patch['name']} · read {now - s.read_at:.0f} s ago" if s.read_at else "")

    def param_columns(self, sections, acc):
        col_w, top, bottom = 248, BODY_Y + 4, H - FOOT_H - 8
        x, y = GRID_X, top
        for title, rows in sections:
            if y + 20 + 17 * len(rows) > bottom and y > top:
                x, y = x + col_w + 10, top
            self.text(self.f_sect, title.upper(), acc, x, y)
            y += 20
            for label, val in rows:
                self.text(self.f_foot, label, MUTED, x, y)
                self.text(self.f_val, self.ellipsize(self.f_val, val, 140), TEXT,
                          x + col_w - 12, y, "topright")
                y += 17
            y += 8

    def mod_matrix_list(self, patch, acc):
        rows = cp.mod_matrix_rows(patch)
        if not rows:
            self.text(self.f_dest, "No mod-matrix slots in use", MUTED, W // 2, 250, "center")
            return
        used = {}                                     # slot -> macro knobs driving its depth
        for k, m in enumerate(patch["macros"], 1):
            for sl in m["slots"]:
                if 51 <= sl["dest"] <= 70:
                    used.setdefault(sl["dest"] - 50, []).append(str(k))
        col_w = (W - 2 * GRID_X - 10) // 2
        for i, (n, route, depth) in enumerate(rows):
            c, r = divmod(i, 10)
            x, y = GRID_X + c * (col_w + 10), BODY_Y + 6 + r * 34
            self.text(self.f_mm, f"MM{n}", MUTED, x, y + 2)
            self.text(self.f_dest, self.ellipsize(self.f_dest, route, col_w - 90), TEXT, x + 40, y)
            self.text(self.f_depth, f"{depth:+d}", AMBER if depth < 0 else MUTED,
                      x + col_w - 8, y, "topright")
            if n in used:
                self.text(self.f_mm, "depth on macro " + ", ".join(used[n]), acc, x + 40, y + 17)

    # ---- drums ----------------------------------------------------------------------------

    def page_drums(self, app, now):
        ss = app.session
        self.hint("Drum knobs · tap a drum to choose its sample")
        gap = 8
        w = (W - 2 * GRID_X - 3 * gap) // 4
        top = BODY_Y + 2
        h = H - FOOT_H - 8 - top
        for d in range(4):
            x = GRID_X + d * (w + gap)
            rect = pygame.Rect(x, top, w, h)
            vals, live = ss.drums[d], ss.drum_live[d]
            hot = any(now < t for t in live)
            self.rounded(rect, PANEL, 10)
            self.rounded(rect, S3 if hot else LINE, 10, 2 if hot else 1)
            self.text(self.f_tab, f"Drum {d + 1}", TEXT, x + 12, top + 10)
            if now < ss.drum_hit[d]:
                pygame.draw.circle(self.surf, S3, (x + w - 20, top + 23), 6)
            samp = vals[0]
            self.text(self.f_foot, "sample", MUTED, x + 12, top + 46)
            self.text(self.f_samp, "—" if samp is None else str(samp + 1),
                      S3 if now < live[0] else (TEXT if samp is not None else GHOST), x + 12, top + 60)
            y = top + 106
            for i, p in enumerate(cp.DRUM_PARAMS[1:], 1):
                v, lit = vals[i], now < live[i]
                bip = p in cp.DRUM_BIPOLAR
                self.text(self.f_dest, p, TEXT if v is not None else MUTED, x + 12, y)
                txt = "—" if v is None else pan_text(v) if p == "pan" else f"{v - 64:+d}" if bip else str(v)
                self.text(self.f_val, txt, S3 if lit else (TEXT if v is not None else GHOST),
                          x + w - 12, y + 1, "topright")
                self.bar((x + 12, y + 20, w - 24, 4), v, 127, S3 if lit else S3_DIM, bip)
                y += 40
            self.hit(app, rect, lambda now, d=d: app.open_samples(d))
        self.footer(app, "Values appear as the drum knobs turn")

    def page_samples(self, app, now):
        d, ss = app.samples_drum, app.session
        cur = ss.drums[d][0]
        self.chips(app, [(f"Drum {i + 1}", i) for i in range(4)], d, S3,
                   lambda v: setattr(app, "samples_drum", v))
        x = self.chips_end
        self.text(self.f_foot, "Tap a sample to load it on this drum", MUTED, x + 8, TABS_H + 13, "midleft")
        for idx in range(cp.DRUM_SAMPLE_COUNT):
            rect = self.pad_rect(idx)
            here = cur == idx
            self.rounded(rect, S3_DIM if here else PANEL, 5)
            self.rounded(rect, S3 if here else LINE, 5, 2 if here else 1)
            self.text(self.f_btn, str(idx + 1), TEXT if here else (201, 201, 210),
                      rect.centerx, rect.centery, "center")
            self.hit(app, rect, lambda now, i=idx: app.set_drum_sample(d, i, now))
        self.footer(app, f"Drum {d + 1} · " + ("current sample unknown" if cur is None
                                                else f"sample {cur + 1}"))

    # ---- mixer & FX (read-only) -----------------------------------------------------------

    def page_mixer(self, app, now):
        ss = app.session
        self.hint("Read-only · values appear as the Circuit's knobs turn")
        x0 = GRID_X + 96
        cw = (W - GRID_X - x0) // 6
        y = BODY_Y + 4
        for p, name in enumerate(cp.PARTS):
            self.text(self.f_val, name, ACCENT[p] if p < 2 else S3, x0 + p * cw + cw // 2, y, "midtop")
        y += 24
        for key, title in (("level", "Level"), ("pan", "Pan"), ("reverb", "Reverb send"),
                           ("delay", "Delay send")):
            self.text(self.f_foot, title, MUTED, GRID_X, y + 20, "midleft")
            for p in range(6):
                v, until = ss.part_value(key, p)
                lit = now < until
                cell = pygame.Rect(x0 + p * cw + 5, y, cw - 10, 52)
                self.rounded(cell, PANEL, 6)
                self.rounded(cell, S3 if lit else LINE, 6, 1)
                txt = "—" if v is None else pan_text(v) if key == "pan" else str(v)
                self.text(self.f_val, txt, TEXT if v is not None else GHOST, cell.centerx, cell.y + 10, "midtop")
                self.bar((cell.x + 10, cell.bottom - 14, cell.w - 20, 4), v, 127,
                         S3 if lit else S3_DIM, key == "pan")
            y += 62
        y += 8
        v, lit = ss.master_filter, now < ss.mix_live.get("filter", 0.0)
        self.text(self.f_foot, "Master filter", MUTED, GRID_X, y + 6, "midleft")
        bar = pygame.Rect(x0 + 5, y + 2, 6 * cw - 10, 8)
        self.bar(bar, v, 127, S3 if lit else S3_DIM, bipolar=True)
        self.text(self.f_mm, "low-pass", GHOST, bar.x, bar.bottom + 4)
        self.text(self.f_mm, "high-pass", GHOST, bar.right, bar.bottom + 4, "topright")
        self.text(self.f_val, "—" if v is None else cp.master_filter_text(v),
                  TEXT if v is not None else GHOST, bar.centerx, bar.bottom + 4, "midtop")
        self.footer(app, "")

    # ---- FX settings (editable) ----------------------------------------------------------

    def page_fx(self, app, now):
        self.hint("Session settings with no knob on the Circuit")
        columns = (("Reverb", "Master filter"), ("Delay",), ("Sidechain synth 1", "Sidechain synth 2"))
        col_w = (W - 2 * GRID_X - 2 * 16) // 3
        for c, groups in enumerate(columns):
            x, y = GRID_X + c * (col_w + 16), BODY_Y + 2
            for g in groups:
                self.text(self.f_sect, g.upper(), S3, x, y)
                y += 18
                for s in cp.FX_SETTINGS:
                    if s["group"] == g:
                        self.fx_control(app, s, x, y, col_w)
                        y += 30
                y += 4
        self.footer(app, "Live session only · save the session on the Circuit to keep changes")

    def fx_control(self, app, s, x, y, w):
        key, names = s["key"], s.get("names")
        v = app.session.fx.get(key)
        self.text(self.f_foot, s["label"], MUTED if v is None else TEXT, x, y)
        self.text(self.f_val, "—" if v is None else (names[v] if names else str(v)),
                  GHOST if v is None else TEXT, x + w, y, "topright")
        by = y + 15
        minus, plus = pygame.Rect(x, by, 26, 12), pygame.Rect(x + w - 26, by, 26, 12)
        track = pygame.Rect(x + 32, by + 3, w - 64, 6)
        for r, t in ((minus, "-"), (plus, "+")):
            self.rounded(r, PANEL, 4)
            self.rounded(r, LINE, 4, 1)
            self.text(self.f_val, t, MUTED, r.centerx, r.centery, "center")
        self.bar(track, v, s["max"], S3)
        self.hit(app, minus.inflate(8, 14), lambda now: app.step_fx(key, -1, now))
        self.hit(app, plus.inflate(8, 14), lambda now: app.step_fx(key, 1, now))

        def drag(px, now, final):
            frac = max(0.0, min(1.0, (px - track.x) / track.w))
            app.set_fx(key, round(frac * s["max"]), now, final)
        app.drags.append((track.inflate(0, 18), drag))

    # ---- setlist ----------------------------------------------------------------------------

    def page_setlist(self, app, now):
        sl, edit = app.setlist, app.setlist_edit
        self.chips(app, [("Play", False), ("Edit", True)], edit, S3, app.set_setlist_edit)

        lx, ly, lw, rh = GRID_X, BODY_Y + 2, 252, 24
        fit = (H - FOOT_H - 8 - ly) // rh
        if not sl.sessions:
            self.text(self.f_foot, "Empty: tap Edit, then sessions", MUTED, lx, ly + 4)
            self.text(self.f_foot, "on the grid to add them in order.", MUTED, lx, ly + 20)
        focus = sl.selected if edit and sl.selected is not None else sl.pos
        first = max(0, min(focus - fit // 2, len(sl.sessions) - fit))
        for i in range(first, min(len(sl.sessions), first + fit)):
            r = pygame.Rect(lx, ly + (i - first) * rh, lw, rh - 3)
            cur, sel = i == sl.pos, edit and i == sl.selected
            self.rounded(r, S3_DIM if cur else PANEL, 5)
            self.rounded(r, AMBER if sel else (S3 if cur else LINE), 5, 2 if sel else 1)
            self.text(self.f_foot, f"{i + 1}.", MUTED, r.x + 8, r.centery, "midleft")
            self.text(self.f_dest, f"Session {sl.sessions[i] + 1}", TEXT, r.x + 40, r.centery, "midleft")
            if cur:
                self.text(self.f_chip, "here", S3, r.right - 8, r.centery, "midright")
            self.hit(app, r, lambda now, i=i: app.setlist_row(i, now))

        gx, gy, cw, ch, g = 290, BODY_Y + 2, 58, 40, 4
        for n in range(cp.SESSION_COUNT):
            row, col = divmod(n, 8)
            r = pygame.Rect(gx + col * (cw + g), gy + row * (ch + g), cw, ch)
            loaded, queued = app.session_index == n, app.session_next == n
            self.rounded(r, S3_DIM if loaded else PANEL, 5)
            self.rounded(r, AMBER if queued else (S3 if loaded else LINE), 5, 2 if loaded or queued else 1)
            self.text(self.f_btn, str(n + 1), TEXT, r.centerx, r.centery, "center")
            if n in sl.sessions:
                pygame.draw.circle(self.surf, S3, (r.right - 7, r.y + 7), 3)
            self.hit(app, r, lambda now, n=n: app.session_tapped(n, now))

        by, gw = gy + 4 * (ch + g) + 10, W - GRID_X - gx
        if edit:
            sel = sl.selected
            bw = (gw - 3 * 10) // 4
            clear_armed = app.is_armed("clear", now)
            for i, (label, fn, ok) in enumerate((
                    ("Move up", lambda now: app.setlist_move(-1), sel is not None and sel > 0),
                    ("Move down", lambda now: app.setlist_move(1),
                     sel is not None and sel < len(sl.sessions) - 1),
                    ("Remove", lambda now: app.setlist_remove(), sel is not None),
                    ("Tap again" if clear_armed else "Clear list", app.setlist_clear, bool(sl.sessions)))):
                tone = "armed" if i == 3 and clear_armed else ("normal" if ok else "disabled")
                self.button(app, (gx + i * (bw + 10), by, bw, 56), label, fn, tone=tone)
            lines = ["Tap a session on the grid to add it to the end.",
                     "Tap an entry on the left to select it.",
                     "A dot marks sessions already in the list."]
        else:
            bw = (gw - 2 * 10) // 3
            for i, (label, sub, fn) in enumerate((
                    ("Prev", "queued", lambda now: app.setlist_step(-1, now)),
                    ("Now", "instant", app.setlist_now),
                    ("Next", "queued", lambda now: app.setlist_step(1, now)))):
                self.button(app, (gx + i * (bw + 10), by, bw, 70), label, fn, sub=sub)
            nxt = sl.pos + 1
            lines = [(f"Entry {sl.pos + 1} of {len(sl.sessions)}: session {sl.sessions[sl.pos] + 1}"
                      if sl.sessions else "No setlist yet"),
                     (f"Next queues session {sl.sessions[nxt] + 1}" if nxt < len(sl.sessions)
                      else "This is the last entry" if sl.sessions else ""),
                     "Queued changes switch at the end of the pattern.",
                     "Tap any session or entry to queue it directly."]
        ty = by + (56 if edit else 70) + 14
        for ln in lines:
            self.text(self.f_foot, ln, MUTED, gx, ty)
            ty += 17
        if app.session_next is not None:
            right = f"Session {app.session_next + 1} queued"
        elif app.session_index is not None:
            right = f"Session {app.session_index + 1} loaded"
        else:
            right = "Loaded session unknown"
        self.footer(app, right)

    # ---- backup -----------------------------------------------------------------------------

    def page_backup(self, app, now):
        self.hint("Patch backups")
        x, y = GRID_X, BODY_Y + 6
        armed = app.is_armed("backup", now)
        self.button(app, (x, y, 352, 64),
                    f"Tap again to scan Synth {app.current + 1}" if armed else "Back up now",
                    app.backup_tapped, sub="runs a scan", tone="armed" if armed else "normal")
        ty = y + 80
        for ln in ("Both synths share one bank of 64 patches, so a",
                   "complete scan of either synth is a full backup.",
                   "",
                   "Every complete scan saves the bank as a .syx file",
                   "in Novation's format, which Components can load.",
                   "Scanning changes the sound while it runs:",
                   "stop playback first.",
                   "",
                   f"Saved in {BACKUP_DIR}",
                   f"The newest {BACKUP_KEEP} are kept. Copy them off with:",
                   "scp circuit-pi.local:CircuitCompanion/backups/*.syx ."):
            self.text(self.f_foot, ln, MUTED, x, ty)
            ty += 17

        rx = 400
        self.text(self.f_sect, "RECENT BACKUPS", S3, rx, y)
        if not app.backups:
            self.text(self.f_foot, "None yet", MUTED, rx, y + 22)
        for i, (name, mtime, size) in enumerate(app.backups[:12]):
            ry = y + 22 + i * 26
            self.text(self.f_foot, name, TEXT, rx, ry)
            self.text(self.f_foot, f"{ago(mtime)} · {size // 1024} KB", MUTED, W - GRID_X, ry, "topright")
        self.footer(app, "")

    # ---- shared widgets -------------------------------------------------------------------

    def hit(self, app, rect, fn):
        app.hits.append((pygame.Rect(rect), fn))

    def hint(self, s):
        self.text(self.f_foot, s, MUTED, GRID_X, TABS_H + 13, "midleft")

    def pad_rect(self, idx):
        """Cell idx of the two 8x4 blocks that mirror the Circuit's two pages of pads."""
        page, within = divmod(idx, 32)
        row, col = divmod(within, 8)
        return pygame.Rect(GRID_X + col * (CELL_W + CELL_GAP),
                           BODY_Y + page * (4 * (CELL_H + CELL_GAP) + PAGE_GAP) + row * (CELL_H + CELL_GAP),
                           CELL_W, CELL_H)

    def chips(self, app, items, selected, acc, on_tap):
        """A row of chips under the tabs, stopping before the Menu button's touch area."""
        x = GRID_X
        for label, val in items:
            w = self.size(self.f_chip, label)[0] + 18
            if x + w > MENU_BTN_HIT.left:
                break
            r = pygame.Rect(x, TABS_H + 4, w, 19)
            on = selected == val
            self.rounded(r, acc if on else PANEL, 10)
            if not on:
                self.rounded(r, LINE, 10, 1)
            self.text(self.f_chip, label, BG if on else MUTED, r.centerx, r.centery, "center")
            self.hit(app, r, lambda now, v=val: on_tap(v))
            x += w + 5
        self.chips_end = x

    def button(self, app, rect, label, fn, sub=None, tone="normal", font=None):
        """A large touch button. tone: normal, armed (amber, second tap fires) or disabled."""
        rect = pygame.Rect(rect)
        fill, col, subcol = PANEL, TEXT, MUTED
        if tone == "armed":
            fill, col, subcol = AMBER, BG, BG
        elif tone == "disabled":
            col = subcol = GHOST
        self.rounded(rect, fill, 10)
        if tone != "armed":
            self.rounded(rect, LINE, 10, 1)
        font = font or self.f_btn
        if sub:
            self.text(font, label, col, rect.centerx, rect.centery - 9, "center")
            self.text(self.f_foot, sub, subcol, rect.centerx, rect.centery + 14, "center")
        else:
            self.text(font, label, col, rect.centerx, rect.centery, "center")
        if tone != "disabled":
            self.hit(app, rect, fn)

    def bar(self, rect, value, vmax, color, bipolar=False):
        r = pygame.Rect(rect)
        pygame.draw.rect(self.surf, LINE, r, border_radius=2)
        if value is None:
            return
        end = r.x + round(r.w * value / vmax)
        start = r.x + r.w // 2 if bipolar else r.x
        a, b = sorted((start, end))
        pygame.draw.rect(self.surf, color, (a, r.y, max(2, b - a), r.h), border_radius=2)

    # ---- entry point ---------------------------------------------------------------------------

    def draw(self, app, now):
        app.hits, app.drags = [], []
        self.surf.fill(BG)
        self.tabs(app)
        getattr(self, "page_" + app.page)(app, now)
        self.menu_button(app)
        if app.scanning:                 # the scan owns the screen and the port: only Stop works
            app.hits, app.drags = [], []
            self.surf.fill(BG, (0, H - FOOT_H, W, FOOT_H))
            self.scan_overlay(app)
            self.footer(app, "")


def ago(t):
    d = max(0.0, time.time() - t)
    return ("just now" if d < 90 else f"{d / 60:.0f} min ago" if d < 3600 else
            f"{d / 3600:.0f} h ago" if d < 172800 else f"{d / 86400:.0f} days ago")


def pan_text(v):
    d = v - 64
    return "C" if d == 0 else f"L{-d}" if d < 0 else f"R{d}"


# ==============================================================================
#  Main loop
# ==============================================================================

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--demo", action="store_true", help="run without a Circuit")
    ap.add_argument("--library", action="store_true", help="start with the library open")
    ap.add_argument("--page", choices=["macros", "menu"] + [p for _, _, p in MENU_ITEMS],
                    help="start on this page")
    ap.add_argument("--screenshot", metavar="PNG", help="render one frame and exit")
    args = ap.parse_args()

    # Not pygame.init(): that also starts the mixer, which opens an audio device
    # the app never uses and keeps the sound server busy.
    pygame.display.init()
    pygame.font.init()
    pygame.display.set_caption("Circuit macros")
    screen = pygame.display.set_mode((W, H), pygame.FULLSCREEN if args.fullscreen else 0)
    if args.fullscreen:
        pygame.mouse.set_visible(False)
    clock = pygame.time.Clock()

    app = App(demo=args.demo)
    app.open_page(args.page or ("library" if args.library else "macros"))
    rend = Renderer(screen)
    if not args.demo:
        try:
            if not app.connect():
                app.last_msg = "Plug in the Circuit; retrying"
        except Exception as e:
            app.last_msg = f"MIDI error: {e}"

    s1keys = [pygame.K_1, pygame.K_2, pygame.K_3, pygame.K_4,
              pygame.K_5, pygame.K_6, pygame.K_7, pygame.K_8]
    s2keys = [pygame.K_q, pygame.K_w, pygame.K_e, pygame.K_r,
              pygame.K_t, pygame.K_y, pygame.K_u, pygame.K_i]

    running = True
    while running:
        now = time.monotonic()
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                running = False

            elif ev.type == pygame.KEYDOWN:
                k, shift = ev.key, ev.mod & pygame.KMOD_SHIFT
                if k == pygame.K_ESCAPE:
                    if app.scanning:
                        app.cancel_scan()
                    elif app.page != "macros":
                        app.open_page("macros")
                    else:
                        running = False
                elif app.scanning:
                    pass
                elif app.demo and app.page == "macros" and k in s1keys:
                    i = s1keys.index(k)
                    v = max(0, min(127, app.synths[0].values[i] + (-4 if shift else 4)))
                    app.knob_moved(0, i, v, now)
                elif app.demo and app.page == "macros" and k in s2keys:
                    i = s2keys.index(k)
                    v = max(0, min(127, app.synths[1].values[i] + (-4 if shift else 4)))
                    app.knob_moved(1, i, v, now)
                elif k == pygame.K_l:
                    app.toggle_library()
                elif k == pygame.K_m:
                    app.open_page("macros" if app.page == "menu" else "menu")
                elif k == pygame.K_PAGEDOWN:
                    app.setlist_step(1, now)
                elif k == pygame.K_PAGEUP:
                    app.setlist_step(-1, now)
                elif k == pygame.K_s:
                    app.open_page("library")
                    app.start_scan()
                elif k == pygame.K_1:
                    app.switch_to(0, now, force=True)
                elif k == pygame.K_2:
                    app.switch_to(1, now, force=True)
                elif k == pygame.K_r:
                    app.request_dump(0)
                    app.request_dump(1)
                elif k == pygame.K_f:
                    pygame.display.toggle_fullscreen()

            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                mx, my = ev.pos
                if my < TABS_H:
                    app.switch_to(0 if mx < W // 2 else 1, now, force=True)
                else:
                    app.press(mx, my, now)       # targets come from the last frame drawn
            elif ev.type == pygame.MOUSEMOTION and app.dragging:
                app.drag_to(ev.pos[0], now)
            elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                app.release(ev.pos[0], now)

        app.poll_midi(now)
        rend.draw(app, now)
        pygame.display.flip()

        if args.screenshot:
            pygame.image.save(screen, args.screenshot)
            break
        clock.tick(FPS)

    if not app.demo:
        app.disconnect()
    pygame.quit()


if __name__ == "__main__":
    main()
