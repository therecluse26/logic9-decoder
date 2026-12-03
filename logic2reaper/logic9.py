"""Reader for Logic Pro 9 project files (`<name>.logic/LgDoc/documentData`).

The layout was reverse-engineered from sample projects. See FORMAT.md.
All integers are little-endian.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = bytes.fromhex("2347c0ab")
TABLE = 0xE84             # file offset of the 36 list-head pointers
N_HEADS = 36

# Indexes into the object lists.
L_SIGNATURE = 1
L_TEMPO = 3
L_AUDIO_FILES = 11
L_ENVIRONMENT = 14        # environment objects. One of them is the mixer
L_INSTRUMENTS = 20
L_SEQUENCES = 23
MAIN_SEQUENCE = 1         # index of the arrange sequence in L_SEQUENCES
AUTOMATION_SEQUENCE = 2   # folder with one automation sequence for each channel strip

TICKS_PER_QUARTER = 960
FOLDER_START = 34560      # event position that means "start of this folder"
GLOBAL_START = 38400      # position of the project start in the tempo and automation lists

SEQ_BASE_SIZE = 0x32E     # sequence header size without track records
SEQ_START = 0x2F8         # i32: start of the sequence, in ticks from bar 1
SEQ_LENGTH = 0x254        # u32 in the sequence header: length of a MIDI region in ticks
TRACK_REC_SIZE = 60
AUDIO_FILE_BASE_SIZE = 0x71A   # audio file object with one region
AUDIO_REGION_SIZE = 0x2C8
AUDIO_REGION_0 = 0x452    # offset of the first region record

EV_FOLDER = 0x20          # region that points to another sequence
EV_AUDIO = 0x24           # region that points to an audio region
EV_SIGNATURE = 0x30
EV_TEMPO = 0x60
EV_FADER = 0xB0           # automation point
EV_END = 0xF1
CC_VOLUME = 7
CC_PAN = 10
POINT_GENERATED = 0x40    # byte 15 of an automation point that Logic wrote between two nodes
FADER_0_DB = 90.0         # fader value for 0 dB. The range is 0 to 127 (+6 dB)
ROW_FLEX = 0xAA           # byte 7 of a flex marker row

# Channel strip records in the mixer object.
MIXER_TABLE = 0x84        # offset of the record offset table in the mixer object
OBJECT_TAG = 0x1234       # u16 at +0x0a of the mixer object and of each record
STRIP_HEADER_MIN = 0x7C   # the part with fixed offsets. The record header is 0xa8 to 0xb4 bytes
STRIP_BLOCKS = 0x7C       # table of block offsets (sends, plug-ins). It ends at the header end
SEND_BLOCK_SIZE = 0x2C
N_BUSES = 64
STRIP_AUDIO = 0x40        # record types
STRIP_INPUT = 0x41
STRIP_AUX = 0x42
STRIP_INSTRUMENT = 0x43
STRIP_OUTPUT = 0x44
INS_CHANNEL = 0x29E       # u16 in the instrument object: which channel strip it is
PAN_CENTRE = 64           # pan range is 0 (left) to 127 (right)

FLAG_MUTE = 0x1
FLAG_TAKE_OFF = 0x10      # the region does not play: inactive take or comp, or a region on a muted track
TRACK_MUTE = 0x100        # track flag: the mute button of the track is on
FLAG_LOOP = 0x200         # the region loops. Row 1 has its length with the loops
MIDI_KINDS = (0x90, 0xA0, 0xB0, 0xC0, 0xD0, 0xE0)   # status high nibble of the MIDI events in a MIDI region
MIDI_NOTE = 0x90
NO_LENGTH = (0, 0xF0, 0x3FFFFFFF)


class FormatError(Exception):
    pass


def _u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def _u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def _i32(b, o):
    return struct.unpack_from("<i", b, o)[0]


def _u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def _cstr(b, o, n):
    return b[o:o + n].split(b"\0")[0].decode("mac_roman", "replace").strip()


@dataclass
class AudioRegion:
    name: str
    start: int            # first sample of the region in the file
    length: int           # length in samples


@dataclass
class AudioFile:
    index: int            # index in the audio file list
    name: str
    folder: str           # folder path that Logic stored
    frames: int
    sample_rate: int
    channels: int
    bits: int
    regions: list[AudioRegion]


@dataclass
class Send:
    bus: int              # 0-based: "Bus 1" is 0
    level: float          # fader value 0..127. 90 = 0 dB
    bypassed: bool


@dataclass
class Strip:
    """Settings of one channel strip, from its record in the mixer object."""
    kind: int             # STRIP_AUDIO, STRIP_AUX or STRIP_INSTRUMENT
    number: int           # 0-based: "Audio 1" is 0
    volume: float         # fader value 0..127. 90 = 0 dB. For an automated strip: the value at the playhead
    pan: int              # 0..127. 64 = centre
    solo: bool
    flex: bool            # Flex Time is on for the track
    stereo: bool
    output_bus: int | None    # bus (0-based) that gets the output. None = an output pair
    input_bus: int | None     # aux only: bus (0-based) that the aux listens to
    sends: list[Send] = field(default_factory=list)


@dataclass
class Instrument:
    index: int
    name: str
    strip: Strip | None = None    # None for MIDI instruments, outputs and the master


@dataclass
class Track:
    instrument: int       # index in the instrument list
    flags: int


@dataclass
class Event:
    status: int
    pos: float            # position in ticks (960 per quarter note)
    rows: list[bytes] = field(repr=False, default_factory=list)

    def u32(self, row, off):
        return _u32(self.rows[row], off)

    # The properties below are valid for region events only.
    @property
    def is_region(self):
        return self.status in (EV_FOLDER, EV_AUDIO) and len(self.rows) >= 5

    @property
    def flags(self):
        return self.u32(0, 12)

    @property
    def instrument(self):
        return self.u32(1, 0) // 4

    @property
    def track(self):
        """1-based track number in the sequence that holds the event."""
        return self.rows[1][4]

    @property
    def loop_ticks(self):
        """Length of the region with its loops, or None if it does not loop."""
        n = self.u32(1, 12)
        if self.flags & FLAG_LOOP and n not in NO_LENGTH:
            return n
        return None

    @property
    def sequence(self):
        return self.u32(2, 0) // 4

    @property
    def audio_file(self):
        return self.u32(2, 12) // 4

    @property
    def audio_region(self):
        return self.u32(2, 8)

    @property
    def fade_in_ms(self):
        """Linear fade at the region start."""
        return self.u32(4, 12)

    @property
    def fade_out_ms(self):
        """Fade at the region end. See `crossfade` for its type."""
        return self.u32(4, 8)

    @property
    def crossfade(self):
        """True if the end fade is an equal-power crossfade into the next region.

        The crossfade is centred on the region end: half before it, half after it.
        If False, the end fade is a linear fade-out that stops at the region end.
        """
        return self.rows[4][3] != 0

    @property
    def flex_markers(self):
        """Flex markers as (sample, ticks) pairs, both counted from the region start.

        The audio at `sample` plays at `ticks`. The last marker is the region end.
        """
        return [(_u32(r, 0), _u32(r, 12) + _u16(r, 10) / 65536.0)
                for r in self.rows[5:] if r[7] == ROW_FLEX]


@dataclass
class MidiEvent:
    tick: float           # ticks from the region start
    status: int           # MIDI status byte with the channel: 0x90 note, 0xb0 controller
    data1: int            # pitch, or controller number
    data2: int            # velocity, or controller value
    length: float = 0.0   # notes only: ticks


@dataclass
class Sequence:
    index: int
    name: str
    start: int            # start in ticks from bar 1 (Logic keeps this as a cache)
    tracks: list[Track]
    events: list[Event]
    length: int = 0       # MIDI region: length in ticks, without loops

    @property
    def regions(self):
        return [e for e in self.events if e.is_region]

    @property
    def midi(self):
        """The MIDI events of a MIDI region. GLOBAL_START is the region start."""
        out = []
        for e in self.events:
            kind = e.status & 0xF0
            if kind not in MIDI_KINDS:
                continue
            length = 0.0
            if kind == MIDI_NOTE:
                if len(e.rows) < 2:
                    continue
                length = _u32(e.rows[1], 12) + _u16(e.rows[1], 10) / 65536.0
            out.append(MidiEvent(e.pos - GLOBAL_START, e.status, e.rows[0][12] & 0x7F, e.rows[0][11] & 0x7F, length))
        return out


@dataclass
class Document:
    audio_files: dict[int, AudioFile]
    instruments: dict[int, Instrument]
    sequences: dict[int, Sequence]
    tempo_events: list[tuple[float, float]]         # (position, bpm)
    signature_events: list[tuple[float, int, int]]  # (position, numerator, denominator)
    # Instrument index -> automation points (position, controller, fader value 0..127, is node).
    # GLOBAL_START is the project start. A node is a point that the user made.
    # Logic writes more points between two nodes to draw the ramp; for those, "is node" is False.
    automation: dict[int, list[tuple[float, int, float, bool]]] = field(default_factory=dict)

    @property
    def main(self) -> Sequence:
        return self.sequences[MAIN_SEQUENCE]


def read_events(data: bytes, off: int) -> list[Event]:
    """Read 16-byte event rows until the end event.

    A row whose byte 7 has the high bit set continues the event before it.
    """
    events: list[Event] = []
    while off + 16 <= len(data):
        row = data[off:off + 16]
        off += 16
        if row[7] & 0x80 and events:
            events[-1].rows.append(row)
            continue
        status = row[0]
        if status == EV_END:
            break
        pos = _u32(row, 4) + _u16(row, 2) / 65536.0
        events.append(Event(status, pos, [row]))
    return events


def _read_audio_file(data, off, index) -> AudioFile:
    size = _u32(data, off + 4)
    n = _u16(data, off + 16)
    name = data[off + 18:off + 18 + 2 * n].decode("utf-16-le", "replace")
    aufl = off + 0x210
    if data[aufl:aufl + 4] != b"LFUA":
        raise FormatError(f"audio file {index}: no LFUA tag at {aufl:#x}")
    if not name:
        # Older saves have no UTF-16 name. The LFUA record has the name as 8-bit text.
        name = _cstr(data, aufl + 10, 0x80)
    folder = _cstr(data, aufl + 0x8A, 0x100)
    info = off + 0x3D8
    if data[info:info + 4] not in (b"FFIA", b"EVAW"):
        raise FormatError(f"audio file {index}: no FFIA or EVAW tag at {info:#x}")
    count = (size - AUDIO_FILE_BASE_SIZE) // AUDIO_REGION_SIZE + 1
    regions = []
    for i in range(count):
        r = off + AUDIO_REGION_0 + i * AUDIO_REGION_SIZE
        regions.append(AudioRegion(
            name=_cstr(data, r + 0x2A, 32),
            start=_u64(data, r + 0x06),
            length=_u64(data, r + 0x16),
        ))
    return AudioFile(
        index=index, name=name, folder=folder,
        frames=_u32(data, info + 12), sample_rate=_u32(data, info + 20),
        channels=_u16(data, info + 24), bits=_u16(data, info + 26),
        regions=regions,
    )


def _read_sequence(data, off, index) -> Sequence:
    size = _u16(data, off)
    tracks = []
    for t in range(off + SEQ_BASE_SIZE, off + size - TRACK_REC_SIZE + 1, TRACK_REC_SIZE):
        tracks.append(Track(instrument=_u32(data, t + 8) // 4, flags=_u16(data, t + 2)))
    return Sequence(
        index=index, name=_cstr(data, off + 16, 32) or _cstr(data, off + 0x22C, 32),
        start=_i32(data, off + SEQ_START) if size >= SEQ_BASE_SIZE else 0,
        tracks=tracks, events=read_events(data, off + size),
        length=_u32(data, off + SEQ_LENGTH) if size >= SEQ_BASE_SIZE else 0,
    )


def _read_mixer(data, offsets) -> dict[tuple[int, int], bytes]:
    """Find the mixer in the environment objects. Return its records by (type, number)."""
    for o in offsets:
        if o + MIXER_TABLE + 4 > len(data) or _u16(data, o + 0x0A) != OBJECT_TAG:
            continue
        first = _u32(data, o)         # offset of the first record = end of the offset table
        if first < MIXER_TABLE + 4 or o + first > len(data) or _u32(data, o + MIXER_TABLE) != first:
            continue
        records = {}
        for q in range(o + MIXER_TABLE, o + first, 4):
            rel = _u32(data, q)
            if rel == 0:
                break
            r = o + rel
            if r + STRIP_HEADER_MIN <= len(data) and _u16(data, r + 0x0A) == OBJECT_TAG:
                # The record is the header plus its blocks (sends, plug-in data).
                size = max(_u32(data, r + 0x10), _u32(data, r), STRIP_HEADER_MIN)
                records[(_u16(data, r + 4), _u16(data, r + 6))] = data[r:r + size]
        if records:
            return records
    return {}


def _read_strip(data, off, mixer, n_inputs, n_outputs, n_aux) -> Strip | None:
    """Find the channel strip record of the instrument object at `off`."""
    if _u16(data, off) < INS_CHANNEL + 2:
        return None
    code = _u16(data, off + INS_CHANNEL)
    # Codes 1.. are audio strips. The prelisten strip (0x100), the inputs, the aux strips
    # and the software instruments follow, in this order.
    if 0 < code < 0x100:
        key = (STRIP_AUDIO, code - 1)
    elif code - 0x101 - n_inputs < n_aux:
        key = (STRIP_AUX, code - 0x101 - n_inputs)
    else:
        key = (STRIP_INSTRUMENT, code - 0x101 - n_inputs - n_aux)
    r = mixer.get(key)
    if r is None:
        return None
    volume = _u32(r, 0x74) / 2 ** 24
    if int(volume) != r[0x55]:        # +0x55 has the integer part
        volume = float(r[0x55])
    stereo = bool(r[0x56])

    def bus(code, first):
        """A routing code counts the hardware channels first. The 64 buses follow them."""
        return code - first if first <= code < first + N_BUSES else None

    sends = []
    header = min(_u32(r, 0), len(r))
    for q in range(STRIP_BLOCKS, header - 3, 4):
        b = _u32(r, q)
        if (header <= b and b + SEND_BLOCK_SIZE <= len(r) and _u32(r, b) == SEND_BLOCK_SIZE
                and _u16(r, b + 0x0A) == OBJECT_TAG):
            # A send counts the outputs one by one. A strip output counts them in pairs.
            to = bus(_u32(r, b + 0x14), n_outputs)
            if to is not None:
                sends.append(Send(bus=to, level=_u32(r, b + 0x18) / 2 ** 24, bypassed=bool(r[b + 0x13])))
    return Strip(kind=key[0], number=key[1], volume=volume, pan=r[0x59],
                 solo=bool(r[0x58] & 0x01), flex=bool(r[0x54] & 0x04), stereo=stereo,
                 output_bus=bus(_u16(r, 0x5C), n_outputs // 2),
                 # A stereo aux counts the inputs in pairs. A mono aux counts them one by one.
                 input_bus=bus(_u16(r, 0x5E), n_inputs // 2 if stereo else n_inputs) if key[0] == STRIP_AUX else None,
                 sends=sends)


def parse(data: bytes) -> Document:
    if data[:4] != MAGIC:
        raise FormatError("not a Logic 9 documentData file (bad magic)")
    # Pointers are memory addresses. The file was loaded at `base`.
    base = _u32(data, 0x0C)
    heads = [_u32(data, TABLE + 4 * i) - base for i in range(N_HEADS)]
    null = heads[N_HEADS - 2]     # empty list slots point to this object
    lists = []
    for i in range(N_HEADS - 2):
        a, b = heads[i], heads[i + 1]
        if not (TABLE < a <= b <= null <= len(data)):
            raise FormatError(f"bad list table entry {i}")
        lists.append([_u32(data, o) - base for o in range(a, b, 4)])

    def live(i):
        return [(n, o) for n, o in enumerate(lists[i]) if o != null]

    audio_files = {n: _read_audio_file(data, o, n) for n, o in live(L_AUDIO_FILES)}
    mixer = _read_mixer(data, [o for _, o in live(L_ENVIRONMENT)])
    n_inputs = sum(1 for kind, _ in mixer if kind == STRIP_INPUT)
    n_outputs = sum(1 for kind, _ in mixer if kind == STRIP_OUTPUT)
    n_aux = sum(1 for kind, _ in mixer if kind == STRIP_AUX)
    instruments = {n: Instrument(n, _cstr(data, o + 0x74, 32), _read_strip(data, o, mixer, n_inputs, n_outputs, n_aux))
                   for n, o in live(L_INSTRUMENTS)}
    sequences = {n: _read_sequence(data, o, n) for n, o in live(L_SEQUENCES)}
    if MAIN_SEQUENCE not in sequences:
        raise FormatError("no arrange sequence")

    tempo = []
    for _, o in live(L_TEMPO):
        for ev in read_events(data, o + _u16(data, o)):
            if ev.status == EV_TEMPO and len(ev.rows) > 1:
                tempo.append((ev.pos, ev.u32(1, 0) / 10000.0))
    sig = []
    for _, o in live(L_SIGNATURE):
        for ev in read_events(data, o + _u16(data, o)):
            if ev.status == EV_SIGNATURE and ev.rows[0][8] == 0:
                sig.append((ev.pos, ev.rows[0][12], 1 << ev.rows[0][11]))
    automation: dict[int, list[tuple[float, int, float, bool]]] = {}
    folder = sequences.get(AUTOMATION_SEQUENCE)
    for ev in folder.regions if folder else []:
        sub = sequences.get(ev.sequence) if ev.status == EV_FOLDER else None
        if sub is None:
            continue
        points = [(e.pos, e.rows[0][12], _u32(e.rows[0], 8) / 2 ** 24, e.rows[0][15] != POINT_GENERATED)
                  for e in sub.events if e.status == EV_FADER]
        if points:
            automation.setdefault(ev.instrument, []).extend(points)
    # A tempo or signature event can be in the file two times.
    return Document(audio_files, instruments, sequences, sorted(set(tempo)), sorted(set(sig)), automation)


def load(path) -> Document:
    """Load a `.logic` package folder or a `documentData` file."""
    p = Path(path)
    if p.is_dir():
        p = p / "LgDoc" / "documentData"
    return parse(p.read_bytes())
