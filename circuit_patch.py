"""
circuit_patch.py — Novation Circuit (original) synth patch sysex handling.

Sources:
  * Circuit Programmer's Reference Guide 1.3 (Novation) — message formats,
    patch byte layout, value tables, drum (channel 10) and session
    (channel 16) control numbers.
  * Macro destination table (0–70) is not printed in Novation's guide; it was
    recovered from the GPL-3 "Circuit Web Synth Editor"
    (framagit.org/pumpkin, mirrored at github.com/ewe2/circuit-web-synth-editor).

No third-party imports: this module only turns bytes into dicts.
"""

# ---- Sysex constants ---------------------------------------------------------

NOVATION_ID = (0x00, 0x20, 0x29)
CIRCUIT_HEADER = NOVATION_ID + (0x01, 0x60)     # product type 01, product 60h
CMD_REPLACE_CURRENT = 0x00
CMD_REPLACE_PATCH = 0x01       # writes a flash slot; only used to build backup files
CMD_DUMP_REQUEST = 0x40

PATCH_DATA_LEN = 340
PATCH_DATA_OFFSET = 8          # header bytes before patch data (F0 excluded)
DUMP_DATA_LEN = PATCH_DATA_OFFSET + PATCH_DATA_LEN   # 348; +F0/F7 = 350

MODMATRIX_BASE = 124           # ModMatrix1_Source1, 4 bytes/slot, 20 slots
MACRO_BASE = 204               # MacroKnob1_Position
MACRO_STRIDE = 17              # position + 4 slots x (dest, start, end, depth)

MACRO_CC_FIRST = 80            # CC 80–87 = macro knobs 1–8 on ch 1 / ch 2
DRUM_CHANNEL = 9               # 0-based; "channel 10" in the guide
SESSION_CHANNEL = 15           # 0-based; "channel 16" in the guide
SESSION_COUNT = 32

# ---- Lookup tables ----------------------------------------------------------

MACRO_DEST_NAMES = {
    0: "Off",
    1: "Portamento rate",
    2: "Post-FX level",
    3: "Osc1 wave interp", 4: "Osc1 PW/index", 5: "Osc1 vsync depth",
    6: "Osc1 density", 7: "Osc1 density detune", 8: "Osc1 semitones", 9: "Osc1 cents",
    10: "Osc2 wave interp", 11: "Osc2 PW/index", 12: "Osc2 vsync depth",
    13: "Osc2 density", 14: "Osc2 density detune", 15: "Osc2 semitones", 16: "Osc2 cents",
    17: "Osc1 level", 18: "Osc2 level", 19: "Ring mod level", 20: "Noise level",
    21: "Filter freq", 22: "Filter res", 23: "Filter drive", 24: "Filter tracking",
    25: "Filter env → freq",
    26: "Amp attack", 27: "Amp decay", 28: "Amp sustain", 29: "Amp release",
    30: "Filter attack", 31: "Filter decay", 32: "Filter sustain", 33: "Filter release",
    34: "Env3 delay", 35: "Env3 attack", 36: "Env3 decay", 37: "Env3 sustain", 38: "Env3 release",
    39: "LFO1 rate", 40: "LFO1 rate sync", 41: "LFO1 slew",
    42: "LFO2 rate", 43: "LFO2 rate sync", 44: "LFO2 slew",
    45: "Distortion level", 46: "Chorus level", 47: "Chorus rate",
    48: "Chorus feedback", 49: "Chorus mod depth", 50: "Chorus delay",
}
for _n in range(1, 21):
    MACRO_DEST_NAMES[50 + _n] = f"Mod matrix {_n} depth"

MOD_SOURCES = {0: "direct", 4: "velocity", 5: "keyboard", 6: "LFO1+", 7: "LFO1±",
               8: "LFO2+", 9: "LFO2±", 10: "amp env", 11: "filter env", 12: "env3"}
MOD_DESTS = {0: "osc1&2 pitch", 1: "osc1 pitch", 2: "osc2 pitch", 3: "osc1 vsync",
             4: "osc2 vsync", 5: "osc1 PW/idx", 6: "osc2 PW/idx", 7: "osc1 level",
             8: "osc2 level", 9: "noise level", 10: "ring mod level", 11: "filter drive",
             12: "filter freq", 13: "filter res", 14: "LFO1 rate", 15: "LFO2 rate",
             16: "amp decay", 17: "filter decay"}

PATCH_CATEGORIES = {0: "None", 1: "Arp", 2: "Bass", 3: "Bell", 4: "Classic", 5: "Drum",
                    6: "Keyboard", 7: "Lead", 8: "Movement", 9: "Pad", 10: "Poly",
                    11: "SFX", 12: "String", 13: "User", 14: "Vocal"}

POLY_MODES = ("mono", "mono AG", "poly")
OSC_WAVES = ("sine", "triangle", "sawtooth", "saw 9:1 PW", "saw 8:2 PW", "saw 7:3 PW",
             "saw 6:4 PW", "saw 5:5 PW", "saw 4:6 PW", "saw 3:7 PW", "saw 2:8 PW",
             "saw 1:9 PW", "pulse width", "square", "sine table", "analogue pulse",
             "analogue sync", "triangle-saw blend", "digital nasty 1", "digital nasty 2",
             "digital saw-square", "digital vocal 1", "digital vocal 2", "digital vocal 3",
             "digital vocal 4", "digital vocal 5", "digital vocal 6",
             "random collection 1", "random collection 2", "random collection 3")
FILTER_ROUTING = ("normal", "osc 1 bypasses", "osc 1+2 bypass")
FILTER_TYPES = ("low pass 12dB", "low pass 24dB", "band pass 6/6dB", "band pass 12/12dB",
                "high pass 12dB", "high pass 24dB")
DISTORTION_TYPES = ("diode", "valve", "clipper", "cross-over", "rectifier", "bit reducer",
                    "rate reducer")
LFO_WAVES = ("sine", "triangle", "sawtooth", "square", "random S/H", "time S/H",
             "piano envelope", "sequence 1", "sequence 2", "sequence 3", "sequence 4",
             "sequence 5", "sequence 6", "sequence 7", "alternative 1", "alternative 2",
             "alternative 3", "alternative 4", "alternative 5", "alternative 6",
             "alternative 7", "alternative 8", "chromatic", "chromatic 16", "major",
             "major 7", "minor 7", "min arp 1", "min arp 2", "diminished", "dec minor",
             "minor 3rd", "pedal", "4ths", "4ths x12", "1625 maj", "1625 min", "2511")
LFO_FADE_MODES = ("fade in", "fade out", "gate in", "gate out")
CHORUS_TYPES = ("phaser", "chorus")

# Patch detail: (title, [(offset, label, kind)]). Offsets are into the 340-byte
# payload, from the guide's "Synth Patch Format". Kinds are handled by format_param.
PATCH_PAGES = [
    ("Oscillators", [
        ("Voice", [(32, "polyphony", POLY_MODES), (33, "portamento", "raw"),
                   (34, "pre-glide", "semis"), (35, "octave", "signed")]),
        ("Osc 1", [(36, "wave", OSC_WAVES), (37, "wave interp", "raw"), (38, "PW / index", "signed"),
                   (39, "virtual sync", "raw"), (40, "density", "raw"), (41, "density detune", "raw"),
                   (42, "semitones", "signed"), (43, "cents", "signed"), (44, "pitch bend", "semis")]),
        ("Osc 2", [(45, "wave", OSC_WAVES), (46, "wave interp", "raw"), (47, "PW / index", "signed"),
                   (48, "virtual sync", "raw"), (49, "density", "raw"), (50, "density detune", "raw"),
                   (51, "semitones", "signed"), (52, "cents", "signed"), (53, "pitch bend", "semis")]),
    ]),
    ("Mixer & filter", [
        ("Mixer", [(54, "osc 1 level", "raw"), (55, "osc 2 level", "raw"), (56, "ring mod", "raw"),
                   (57, "noise", "raw"), (58, "pre-FX level", "db"), (59, "post-FX level", "db")]),
        ("Filter", [(60, "routing", FILTER_ROUTING), (63, "type", FILTER_TYPES),
                    (64, "frequency", "raw"), (66, "resonance", "raw"), (61, "drive", "raw"),
                    (62, "drive type", DISTORTION_TYPES), (65, "tracking", "raw"),
                    (67, "Q normalise", "raw"), (68, "env 2 → freq", "signed")]),
    ]),
    ("Envelopes", [
        ("Amp (env 1)", [(70, "attack", "raw"), (71, "decay", "raw"), (72, "sustain", "raw"),
                         (73, "release", "raw"), (69, "velocity", "signed")]),
        ("Filter (env 2)", [(75, "attack", "raw"), (76, "decay", "raw"), (77, "sustain", "raw"),
                            (78, "release", "raw"), (74, "velocity", "signed")]),
        ("Env 3", [(79, "delay", "raw"), (80, "attack", "raw"), (81, "decay", "raw"),
                   (82, "sustain", "raw"), (83, "release", "raw")]),
    ]),
    ("LFOs", [
        ("LFO 1", [(84, "wave", LFO_WAVES), (89, "rate", "raw"), (90, "rate sync", "sync"),
                   (85, "phase", "phase"), (86, "slew", "raw"), (87, "delay", "raw"),
                   (88, "delay sync", "sync"), (91, "", "lfo_flags")]),
        ("LFO 2", [(92, "wave", LFO_WAVES), (97, "rate", "raw"), (98, "rate sync", "sync"),
                   (93, "phase", "phase"), (94, "slew", "raw"), (95, "delay", "raw"),
                   (96, "delay sync", "sync"), (99, "", "lfo_flags")]),
    ]),
    ("FX & EQ", [
        ("Distortion", [(100, "level", "raw"), (116, "type", DISTORTION_TYPES),
                        (117, "compensation", "raw")]),
        ("Chorus", [(102, "level", "raw"), (118, "type", CHORUS_TYPES), (119, "rate", "raw"),
                    (120, "rate sync", "sync"), (121, "feedback", "signed"),
                    (122, "mod depth", "raw"), (123, "delay", "raw")]),
        ("EQ", [(105, "bass freq", "raw"), (106, "bass level", "signed"),
                (107, "mid freq", "raw"), (108, "mid level", "signed"),
                (109, "treble freq", "raw"), (110, "treble level", "signed")]),
    ]),
]

# Default values for payload bytes 32–123, from the guide's "Default" column.
_DEFAULTS_FROM_32 = (
    2, 0, 64, 64, 2, 127, 64, 0, 0, 0, 64, 64, 76, 2, 127, 64, 0, 0, 0, 64,    # 32–51
    64, 76, 127, 0, 0, 0, 64, 64, 0, 0, 0, 1, 127, 127, 0, 64, 64, 64, 2, 90,   # 52–71
    127, 40, 64, 2, 75, 35, 45, 0, 10, 70, 64, 40, 0, 0, 0, 0, 0, 68, 0, 0,     # 72–91
    0, 0, 0, 0, 0, 68, 0, 0, 0, 0, 0, 0, 0, 64, 64, 64, 64, 125, 64, 0,         # 92–111
    0, 0, 0, 0, 0, 100, 1, 20, 0, 74, 64, 64)                                   # 112–123


def default_payload(name="Initial Patch"):
    """A 340-byte patch at the guide's defaults: no mod-matrix routes, no macros."""
    p = [0] * PATCH_DATA_LEN
    p[0:16] = list(name[:16].ljust(16).encode("ascii", errors="replace"))
    p[32:124] = _DEFAULTS_FROM_32
    for n in range(20):
        p[MODMATRIX_BASE + n * 4 + 2] = 64          # depth 0
    for k in range(8):
        for s in range(4):
            p[MACRO_BASE + k * MACRO_STRIDE + 1 + s * 4 + 3] = 64
    return p


# ---- Drums (channel 10) ----------------------------------------------------------

DRUM_PARAMS = ("sample", "level", "pitch", "decay", "distortion", "EQ", "pan")
DRUM_BIPOLAR = {"pitch", "EQ", "pan"}
DRUM_CCS = ((8, 12, 14, 15, 16, 17, 77),        # per drum, in DRUM_PARAMS order
            (18, 23, 34, 40, 42, 43, 78),
            (44, 45, 46, 47, 48, 49, 79),
            (50, 53, 55, 57, 61, 76, 80))
DRUM_CC_LOOKUP = {cc: (d, i) for d, ccs in enumerate(DRUM_CCS) for i, cc in enumerate(ccs)}
DRUM_NOTES = {60: 0, 62: 1, 64: 2, 65: 3}
DRUM_SAMPLE_COUNT = 64

# ---- Session (channel 16) ----------------------------------------------------------

PARTS = ("Synth 1", "Synth 2", "Drum 1", "Drum 2", "Drum 3", "Drum 4")
REVERB_SEND_CCS = (88, 89, 90, 106, 109, 110)    # per part, in PARTS order
DELAY_SEND_CCS = (111, 112, 113, 114, 115, 116)
SYNTH_LEVEL_CCS = (12, 14)
SYNTH_PAN_CCS = (117, 118)
MASTER_FILTER_CC = 74
SESSION_CC_LOOKUP = {}                          # cc -> (row, part index) for the mixer page
for _p, _cc in enumerate(REVERB_SEND_CCS):
    SESSION_CC_LOOKUP[_cc] = ("reverb", _p)
for _p, _cc in enumerate(DELAY_SEND_CCS):
    SESSION_CC_LOOKUP[_cc] = ("delay", _p)
for _p, _cc in enumerate(SYNTH_LEVEL_CCS):
    SESSION_CC_LOOKUP[_cc] = ("level", _p)
for _p, _cc in enumerate(SYNTH_PAN_CCS):
    SESSION_CC_LOOKUP[_cc] = ("pan", _p)

SIDECHAIN_SOURCES = ("drum 1", "drum 2", "drum 3", "drum 4", "off")
# The guide prints synth 2 sidechain depth as NRPN 1:69; every neighbour is 2:6x,
# so 2:69 is assumed. Unverified on hardware.
SIDECHAIN2_DEPTH_NRPN = (2, 69)

# Session settings edited from the screen. "nrpn" is (MSB, LSB); "cc" a plain CC.
FX_SETTINGS = [
    dict(key="rev_type", group="Reverb", label="type", nrpn=(1, 18), max=5, default=2,
         names=("chamber", "small room", "large room", "small hall", "large hall", "great hall")),
    dict(key="rev_decay", group="Reverb", label="decay", nrpn=(1, 19), max=127, default=64),
    dict(key="rev_damp", group="Reverb", label="damping", nrpn=(1, 20), max=127, default=64),
    dict(key="filt_res", group="Master filter", label="resonance", cc=71, max=127, default=30),
    dict(key="fx_bypass", group="Master filter", label="FX bypass", nrpn=(1, 21), max=1, default=0,
         names=("off (FX on)", "on (FX off)")),
    dict(key="dly_time", group="Delay", label="time", nrpn=(1, 6), max=127, default=64),
    dict(key="dly_sync", group="Delay", label="time sync", nrpn=(1, 7), max=35, default=20),
    dict(key="dly_fb", group="Delay", label="feedback", nrpn=(1, 8), max=127, default=64),
    dict(key="dly_width", group="Delay", label="width", nrpn=(1, 9), max=127, default=127),
    dict(key="dly_ratio", group="Delay", label="left : right", nrpn=(1, 10), max=12, default=4,
         names=("1:1", "4:3", "3:4", "3:2", "2:3", "2:1", "1:2", "3:1", "1:3", "4:1", "1:4",
                "1:off", "off:1")),
    dict(key="dly_slew", group="Delay", label="slew", nrpn=(1, 11), max=127, default=5),
]
for _s, _base in ((1, 55), (2, 65)):
    _g = f"Sidechain synth {_s}"
    FX_SETTINGS += [
        dict(key=f"sc{_s}_src", group=_g, label="source", nrpn=(2, _base), max=4, default=0,
             names=SIDECHAIN_SOURCES),
        dict(key=f"sc{_s}_att", group=_g, label="attack", nrpn=(2, _base + 1), max=127, default=0),
        dict(key=f"sc{_s}_hold", group=_g, label="hold", nrpn=(2, _base + 2), max=127, default=50),
        dict(key=f"sc{_s}_dec", group=_g, label="decay", nrpn=(2, _base + 3), max=127, default=70),
        dict(key=f"sc{_s}_depth", group=_g, label="depth",
             nrpn=(2, _base + 4) if _s == 1 else SIDECHAIN2_DEPTH_NRPN, max=127, default=0),
    ]
FX_BY_KEY = {s["key"]: s for s in FX_SETTINGS}
FX_BY_NRPN = {s["nrpn"]: s for s in FX_SETTINGS if "nrpn" in s}
FX_BY_CC = {s["cc"]: s for s in FX_SETTINGS if "cc" in s}


# ---- Messages ----------------------------------------------------------------

def dump_request_bytes(location):
    """Sysex data (without F0/F7) asking for the current patch of synth 0 or 1."""
    return CIRCUIT_HEADER + (CMD_DUMP_REQUEST, location)


def replace_current_patch_bytes(location, patch_data):
    """Sysex data (without F0/F7) writing `patch_data` into a synth's live sound."""
    return CIRCUIT_HEADER + (CMD_REPLACE_CURRENT, location, 0) + tuple(patch_data)


def replace_patch_bytes(slot, patch_data):
    """Sysex data (without F0/F7) that would write `patch_data` into flash slot 0–63."""
    return CIRCUIT_HEADER + (CMD_REPLACE_PATCH, slot, 0) + tuple(patch_data)


def bank_file(payloads):
    """
    A 64-patch bank .syx file, as the guide defines it: 64 Replace Patch messages
    for slots 0–63 in order. Both synths share this one bank.
    """
    if len(payloads) != 64 or any(p is None or len(p) != PATCH_DATA_LEN for p in payloads):
        raise ValueError("a bank needs all 64 patches")
    out = bytearray()
    for slot, p in enumerate(payloads):
        out += bytes((0xF0,) + replace_patch_bytes(slot, p) + (0xF7,))
    return bytes(out)


def nrpn_controls(msb, lsb, value):
    """The (control, value) CC pairs that set an NRPN: select MSB, LSB, then data."""
    return ((99, msb), (98, lsb), (6, value))


def session_program(index, queued):
    """Program number selecting session 0–31: instantly, or queued for the pattern end."""
    return index + (64 if queued else 0)


def is_patch_dump(data):
    """True if `data` (bytes between F0 and F7) is a Replace Current Patch dump."""
    return (len(data) == DUMP_DATA_LEN
            and tuple(data[:5]) == CIRCUIT_HEADER
            and data[5] == CMD_REPLACE_CURRENT)


# ---- Decoding ----------------------------------------------------------------

def patch_bytes(data):
    """The 340 payload bytes of a dump, for comparison or re-sending."""
    return tuple(data[PATCH_DATA_OFFSET:])


def decode_patch(data):
    """Decode a patch dump into a dict. `data` excludes F0/F7."""
    location = data[6]
    p = data[PATCH_DATA_OFFSET:]
    name = bytes(p[0:16]).decode("ascii", errors="replace").rstrip()

    modmatrix = []
    for n in range(20):
        o = MODMATRIX_BASE + n * 4
        modmatrix.append(dict(src1=p[o], src2=p[o + 1], depth=p[o + 2] - 64, dest=p[o + 3]))

    macros = []
    for k in range(8):
        base = MACRO_BASE + k * MACRO_STRIDE
        slots = []
        for s in range(4):
            o = base + 1 + s * 4
            dest, start, end, depth = p[o], p[o + 1], p[o + 2], p[o + 3]
            if dest != 0:
                slots.append(dict(dest=dest, start=start, end=end, depth=depth - 64))
        macros.append(dict(position=p[base], slots=slots))

    return dict(location=location, name=name, category=p[16], genre=p[17],
                macros=macros, modmatrix=modmatrix)


def dest_label(dest, patch):
    """
    (headline, suffix) for a macro destination.
    Plain parameter  -> ("Filter freq", "")
    Mod matrix depth -> ("LFO1+ → filter freq", "MM1")
    """
    if 51 <= dest <= 70:
        return mm_route(patch["modmatrix"][dest - 51]), f"MM{dest - 50}"
    return MACRO_DEST_NAMES.get(dest, f"dest#{dest}"), ""


def mm_route(mm):
    """'LFO1+ → filter freq' for one decoded mod-matrix slot."""
    srcs = [MOD_SOURCES.get(mm["src1"], f"src{mm['src1']}")]
    if mm["src2"] != 0:
        srcs.append(MOD_SOURCES.get(mm["src2"], f"src{mm['src2']}"))
    target = MOD_DESTS.get(mm["dest"], f"dst{mm['dest']}")
    return f"{'×'.join(srcs)} → {target}"


def category_name(code):
    return PATCH_CATEGORIES.get(code, f"cat {code}")


def format_param(kind, v):
    """Human-readable value for one patch byte. `kind` comes from PATCH_PAGES."""
    if isinstance(kind, tuple):
        return kind[v] if v < len(kind) else f"#{v}"
    if kind == "signed":
        return f"{v - 64:+d}"
    if kind == "semis":
        return f"{v - 64:+d} st"
    if kind == "db":
        return f"{v - 64:+d} dB"
    if kind == "phase":
        return f"{v * 3}°"
    if kind == "sync":
        return "off" if v == 0 else f"sync {v}"
    return str(v)


def lfo_flags(v):
    """The packed LFO flag byte, as (label, value) rows."""
    on = lambda bit: "on" if v >> bit & 1 else "off"
    return [("one shot", on(0)), ("key sync", on(1)), ("common sync", on(2)),
            ("delay trigger", on(3)), ("fade mode", LFO_FADE_MODES[v >> 4 & 3])]


def patch_page(payload, page):
    """[(section title, [(label, value text)])] for one PATCH_PAGES page."""
    out = []
    for title, params in PATCH_PAGES[page][1]:
        rows = []
        for offset, label, kind in params:
            if kind == "lfo_flags":
                rows += lfo_flags(payload[offset])
            else:
                rows.append((label, format_param(kind, payload[offset])))
        out.append((title, rows))
    return out


def mod_matrix_rows(patch):
    """(slot number, route text, depth) for every mod-matrix slot that does something."""
    return [(n, mm_route(mm), mm["depth"])
            for n, mm in enumerate(patch["modmatrix"], 1) if mm["depth"] != 0]


def master_filter_text(v):
    """CC 74 on channel 16: 0–63 low-pass, 64 off, 65–127 high-pass."""
    if v == 64:
        return "off"
    return f"low-pass {64 - v}" if v < 64 else f"high-pass {v - 64}"
