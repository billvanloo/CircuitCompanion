#!/usr/bin/env python3
"""
test_features.py — the touch pages, against a fake MIDI port. No hardware needed.

Taps go through the same hit targets the renderer registers for the frame on
screen, so a test fails if a button isn't where it's drawn. Every message the
app sends is recorded, so the tests check the exact bytes the Circuit would get.

  python3 test_features.py
"""

import os
import tempfile
import time
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import mido
import pygame

import circuit_patch as cp
import circuit_display as cd

_TMP = Path(tempfile.mkdtemp(prefix="circuit-test-"))
cd.BACKUP_DIR = _TMP / "backups"
cd.SETLIST_FILE = _TMP / "setlist.json"


class FakePort:
    """Both MIDI ports: records what the app sends, and replays queued input."""

    def __init__(self):
        self.sent, self.incoming = [], []

    def send(self, msg):
        self.sent.append(msg)

    def iter_pending(self):
        while self.incoming:
            yield self.incoming.pop(0)

    def close(self):
        pass

    def take(self, kind=None):
        out = [m for m in self.sent if kind is None or m.type == kind]
        self.sent.clear()
        return out


def make_app():
    app = cd.App()
    app.inport = app.outport = FakePort()
    app.library.save = lambda: None
    app.setlist.sessions, app.setlist.pos = [], 0
    return app


REND = None


def frame(app, now):
    """Draw one frame, which is what registers the touch targets."""
    REND.draw(app, now)


def cc(msg):
    return (msg.channel, msg.control, msg.value)


# ---- navigation ----------------------------------------------------------------

def test_menu_navigation():
    app, now = make_app(), 100.0
    frame(app, now)
    app.press(760, 71, now)
    assert app.page == "menu", app.page
    for label, _, page in cd.MENU_ITEMS:
        frame(app, now)
        app.press(*_menu_rect(label).center, now)
        assert app.page == page, f"{label} opened {app.page}"
        frame(app, now)
        app.press(760, 71, now)                       # Done
        assert app.page == "macros", f"Done on {page} went to {app.page}"
        frame(app, now)
        app.press(760, 71, now)                       # Menu again
    print("menu navigation       OK  (all 8 pages open, Done returns)")


def _menu_rect(label):
    i = [m[0] for m in cd.MENU_ITEMS].index(label)
    gap = 12
    w, h = (cd.W - 2 * cd.GRID_X - 3 * gap) // 4, 150
    row, col = divmod(i, 4)
    return pygame.Rect(cd.GRID_X + col * (w + gap), cd.BODY_Y + 6 + row * (h + gap), w, h)


def test_card_opens_patch():
    app, now = make_app(), 100.0
    frame(app, now)
    x, y = cd.CARD_POS[3]
    app.press(x + 40, y + cd.TABS_H + 100, now)
    assert app.page == "patch", app.page
    print("knob card tap         OK  (opens patch detail)")


# ---- following the Circuit's mode -------------------------------------------------

def feed(app, now, *msgs):
    app.inport.incoming.extend(msgs)
    app.poll_midi(now)


def test_follow_mode():
    app, t = make_app(), 100.0
    drum_pitch = mido.Message("control_change", channel=9, control=14, value=70)
    feed(app, t, drum_pitch)
    assert app.page == "drums", app.page
    assert app.session.drums[0][2] == 70
    # within the dwell, a mixer knob doesn't switch yet
    feed(app, t + 0.1, mido.Message("control_change", channel=15, control=88, value=40))
    assert app.page == "drums", "switched inside the dwell"
    assert app.session.mix[("reverb", 0)] == 40
    feed(app, t + 0.7, mido.Message("control_change", channel=15, control=89, value=41))
    assert app.page == "mixer", app.page
    # drum level and pan belong to the mixer page
    feed(app, t + 1.4, mido.Message("control_change", channel=9, control=23, value=99))
    assert app.page == "mixer", "drum level should not pull the display to the drum page"
    # the master filter knob updates without moving the display
    app.page = "macros"
    feed(app, t + 2.2, mido.Message("control_change", channel=15, control=74, value=20))
    assert app.page == "macros" and app.session.master_filter == 20
    # a synth macro brings the macro view back from a knob page
    app.page = "drums"
    feed(app, t + 3.0, mido.Message("control_change", channel=1, control=82, value=10))
    assert app.page == "macros" and app.current == 1, (app.page, app.current)
    # pages opened deliberately are never left by themselves
    for page in ("library", "fx", "setlist", "patch", "samples", "backup", "menu"):
        app.page = page
        feed(app, t + 10, drum_pitch, mido.Message("control_change", channel=15, control=88, value=1))
        assert app.page == page, f"left {page}"
    # drum hits flash without switching anything
    app.page = "macros"
    feed(app, t + 20, mido.Message("note_on", channel=9, note=62, velocity=100))
    assert app.page == "macros" and app.session.drum_hit[1] > t + 20
    print("follow mode           OK  (drums/mixer follow with dwell; filter and hits don't)")


# ---- drum samples ---------------------------------------------------------------------

def test_drum_sample_browser():
    app, now = make_app(), 100.0
    app.open_samples(2)
    frame(app, now)
    r = REND.pad_rect(40)
    app.press(*r.center, now)
    sent = app.outport.take()
    assert [cc(m) for m in sent] == [(9, 44, 40)], [cc(m) for m in sent]
    assert app.session.drums[2][0] == 40
    print("drum sample browser   OK  (tap sends CC 44 = 40 on channel 10)")


# ---- FX settings -----------------------------------------------------------------------

def fx_rects(app, now, key):
    """(minus, plus, track) for one FX control, from what the page draws."""
    app.open_page("fx")
    frame(app, now)
    s = cp.FX_BY_KEY[key]
    # the same layout arithmetic as Renderer.page_fx
    columns = (("Reverb", "Master filter"), ("Delay",), ("Sidechain synth 1", "Sidechain synth 2"))
    col_w = (cd.W - 2 * cd.GRID_X - 2 * 16) // 3
    for c, groups in enumerate(columns):
        x, y = cd.GRID_X + c * (col_w + 16), cd.BODY_Y + 2
        for g in groups:
            y += 18
            for t in cp.FX_SETTINGS:
                if t["group"] == g:
                    if t is s:
                        by = y + 15
                        return (pygame.Rect(x, by, 26, 12), pygame.Rect(x + col_w - 26, by, 26, 12),
                                pygame.Rect(x + 32, by + 3, col_w - 64, 6))
                    y += 30
            y += 4
    raise KeyError(key)


def test_fx_settings():
    app, now = make_app(), 100.0
    minus, plus, track = fx_rects(app, now, "rev_type")
    app.press(*plus.center, now)                      # unknown -> default 2, plus one = 3
    sent = [cc(m) for m in app.outport.take()]
    assert sent == [(15, 99, 1), (15, 98, 18), (15, 6, 3)], sent
    assert app.session.fx["rev_type"] == 3
    frame(app, now)
    app.press(*plus.center, now)
    app.press(*plus.center, now)
    app.press(*plus.center, now)                      # clamps at 5
    assert app.session.fx["rev_type"] == 5, app.session.fx["rev_type"]
    app.outport.take()

    # dragging is throttled, and the final value is always sent
    minus, plus, track = fx_rects(app, now, "dly_fb")
    t = now
    app.press(track.x, track.centery, t)
    for i in range(1, 21):
        app.drag_to(track.x + track.w * i // 20, t + i * 0.005)
    app.release(track.right, t + 0.2)
    data = [m.value for m in app.outport.take() if m.control == 6]
    assert data[0] == 0 and data[-1] == 127, data
    assert len(data) <= 4, f"{len(data)} sends for a 0.2 s drag"
    app.pump_fx(t + 1)
    assert not app.outport.take(), "nothing should be left pending after release"

    # resonance is a plain CC
    minus, plus, track = fx_rects(app, now, "filt_res")
    app.press(*minus.center, now)                     # default 30 - 1
    assert [cc(m) for m in app.outport.take()] == [(15, 71, 29)]

    # sidechain synth 2 depth uses the assumed NRPN 2:69
    minus, plus, track = fx_rects(app, now, "sc2_depth")
    app.press(*plus.center, now)
    assert [cc(m) for m in app.outport.take()][:2] == [(15, 99, 2), (15, 98, 69)]

    # values the Circuit sends are picked up
    feed(app, now, *(mido.Message("control_change", channel=15, control=c, value=v)
                     for c, v in cp.nrpn_controls(1, 19, 101)))
    assert app.session.fx["rev_decay"] == 101
    print("FX settings           OK  (NRPN/CC bytes, clamping, drag throttle, incoming values)")


# ---- setlist ------------------------------------------------------------------------------

def test_setlist():
    app, now = make_app(), 100.0
    app.open_page("setlist")
    frame(app, now)
    app.set_setlist_edit(True)
    for n in (4, 0, 9):
        app.session_tapped(n, now)
    assert app.setlist.sessions == [4, 0, 9]
    assert not app.outport.take(), "editing must not send anything"
    app.setlist.selected = 2
    app.setlist_move(-1)
    assert app.setlist.sessions == [4, 9, 0] and app.setlist.selected == 1
    app.set_setlist_edit(False)

    app.setlist_now(now)                              # entry 1, instant
    assert [(m.channel, m.program) for m in app.outport.take("program_change")] == [(15, 4)]
    assert app.session_index == 4
    app.setlist_step(1, now + 1)                      # queue entry 2
    assert [(m.channel, m.program) for m in app.outport.take("program_change")] == [(15, 64 + 9)]
    assert app.session_next == 9 and app.setlist.pos == 1
    app.setlist_step(-1, now + 2)
    app.setlist_step(-1, now + 3)
    assert "Start of the setlist" in app.last_msg
    assert len(app.outport.take("program_change")) == 1, "one step back, then nothing"

    # the setlist survives a restart
    again = cd.Setlist()
    assert again.sessions == [4, 9, 0] and again.pos == 0, (again.sessions, again.pos)

    # clearing needs two taps
    app.setlist_clear(now)
    assert app.setlist.sessions
    app.setlist_clear(now + 0.5)
    assert not app.setlist.sessions
    print("setlist               OK  (edit sends nothing; Now/Next/Prev send PC on ch 16)")


def test_queued_session_lands():
    app, now = make_app(), time.monotonic()          # request_dump schedules on the real clock
    old = cp.default_payload("Old Sound")
    new = cp.default_payload("New Sound")
    for loc in (0, 1):
        app.handle(mido.Message("sysex", data=cp.CIRCUIT_HEADER + (0, loc, 0) + tuple(old)), now)
        app.synths[loc].touched.add(3)
    app.session.fx["rev_type"] = 1
    app.select_session(6, now, queued=True)
    assert app.session.fx == {}, "a queued switch should forget the old session's settings"
    app.outport.take()
    app.poll_midi(now + 1.1)                         # watch: re-reads both synths
    app.pump_sends(now + 1.2)
    app.pump_sends(now + 1.3)
    dumps = [m for m in app.outport.take("sysex") if m.data[5] == cp.CMD_DUMP_REQUEST]
    assert len(dumps) == 2, f"expected 2 dump requests while watching, got {len(dumps)}"
    # same sound: nothing has landed yet
    app.handle(mido.Message("sysex", data=cp.CIRCUIT_HEADER + (0, 0, 0) + tuple(old)), now + 1.4)
    assert app.session_next == 6 and 3 in app.synths[0].touched
    # a different sound means the switch happened
    app.handle(mido.Message("sysex", data=cp.CIRCUIT_HEADER + (0, 0, 0) + tuple(new)), now + 3)
    assert app.session_index == 6 and app.session_next is None
    assert 3 not in app.synths[0].touched, "knobs should read as untouched in the new session"
    assert app.session_watch_until <= now + 3 + 2 * cd.SESSION_POLL_S
    print("queued session lands  OK  (polls, detects the new sound, stops watching)")


def test_incoming_session_change():
    app, now = make_app(), 100.0
    app.session.drums[0][0] = 5
    feed(app, now, mido.Message("program_change", channel=15, program=3))
    assert app.session_index == 3 and app.session.drums[0][0] is None
    feed(app, now + 1, mido.Message("program_change", channel=15, program=64 + 8))
    assert app.session_next == 8 and app.session_index == 3
    print("incoming session      OK  (instant resets, queued waits)")


# ---- guards ---------------------------------------------------------------------------------

def test_nothing_sent_while_scanning_or_offline():
    app, now = make_app(), 100.0
    app.scanner = cd.Scanner(app, 0)                 # a scan in progress owns the port
    app.set_drum_sample(0, 3, now)
    app.set_fx("rev_decay", 50, now)
    app.select_session(2, now)
    assert not app.outport.take(), "sent while scanning"
    assert app.session.drums[0][0] is None and "rev_decay" not in app.session.fx
    frame(app, now)
    assert len(app.hits) == 1 and not app.drags, "only Stop should be tappable during a scan"

    off = cd.App()
    off.set_drum_sample(0, 3, now)
    off.setlist.sessions = [1]
    off.setlist_now(now)
    assert off.session.drums[0][0] is None and off.session_index is None
    assert "not connected" in off.last_msg, off.last_msg
    print("send guards           OK  (nothing during a scan or while disconnected)")


def test_every_page_draws():
    for app in (make_app(), cd.App(demo=True)):     # all-unknown, and demo values
        for page in ["macros", "menu"] + [p for _, _, p in cd.MENU_ITEMS]:
            app.open_page(page)
            for tab in range(len(cd.PATCH_TABS)):
                app.patch_tab = tab
                frame(app, 100.0)
        app.setlist_edit = True
        app.open_page("setlist")
        frame(app, 100.0)
    print("every page draws      OK  (unknown and demo values, all patch tabs)")


def test_patch_decode():
    p = cp.default_payload()
    rows = {(t, l): v for page in range(len(cp.PATCH_PAGES)) for t, rs in cp.patch_page(p, page)
            for l, v in rs}
    expect = {("Voice", "polyphony"): "poly", ("Osc 1", "wave"): "sawtooth",
              ("Filter", "type"): "low pass 24dB", ("Amp (env 1)", "decay"): "90",
              ("Chorus", "feedback"): "+10", ("EQ", "treble freq"): "125",
              ("LFO 1", "fade mode"): "fade in", ("Osc 1", "pitch bend"): "+12 st"}
    for k, v in expect.items():
        assert rows[k] == v, f"{k}: {rows[k]} != {v}"
    assert cp.mod_matrix_rows(cp.decode_patch(cp.CIRCUIT_HEADER + (0, 0, 0) + tuple(p))) == []
    print("patch decode          OK  (guide defaults decode to the guide's values)")


if __name__ == "__main__":
    pygame.display.init()
    pygame.font.init()
    REND = cd.Renderer(pygame.display.set_mode((cd.W, cd.H)))
    test_patch_decode()
    test_menu_navigation()
    test_card_opens_patch()
    test_follow_mode()
    test_drum_sample_browser()
    test_fx_settings()
    test_setlist()
    test_queued_session_lands()
    test_incoming_session_change()
    test_nothing_sent_while_scanning_or_offline()
    test_every_page_draws()
    pygame.quit()
    print("\nall feature tests passed")
