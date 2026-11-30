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
L_INSTRUMENTS = 20
L_SEQUENCES = 23
MAIN_SEQUENCE = 1         # index of the arrange sequence in L_SEQUENCES

TICKS_PER_QUARTER = 960
FOLDER_START = 34560      # event position that means "start of this folder"
BAR_1 = 38400             # position of bar 1 in the tempo and signature lists

SEQ_BASE_SIZE = 0x32E     # sequence header size without track records
SEQ_START = 0x2F8         # i32: start of the sequence, in ticks from bar 1
TRACK_REC_SIZE = 60
AUDIO_FILE_BASE_SIZE = 0x71A   # audio file object with one region
AUDIO_REGION_SIZE = 0x2C8
AUDIO_REGION_0 = 0x452    # offset of the first region record

EV_FOLDER = 0x20          # region that points to another sequence
EV_AUDIO = 0x24           # region that points to an audio region
EV_SIGNATURE = 0x30
EV_TEMPO = 0x60
EV_END = 0xF1

FLAG_MUTE = 0x1
FLAG_TAKE_OFF = 0x10      # inactive take or comp inside a take folder
FLAG_LOOP = 0x1000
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
class Instrument:
    index: int
    name: str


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
        return self.u32(4, 8)

    @property
    def fade_out_ms(self):
        return self.u32(4, 12)


@dataclass
class Sequence:
    index: int
    name: str
    start: int            # start in ticks from bar 1 (Logic keeps this as a cache)
    tracks: list[Track]
    events: list[Event]

    @property
    def regions(self):
        return [e for e in self.events if e.is_region]


@dataclass
class Document:
    audio_files: dict[int, AudioFile]
    instruments: dict[int, Instrument]
    sequences: dict[int, Sequence]
    tempo_events: list[tuple[float, float]]         # (position, bpm)
    signature_events: list[tuple[float, int, int]]  # (position, numerator, denominator)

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
    )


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
    instruments = {n: Instrument(n, _cstr(data, o + 0x74, 32)) for n, o in live(L_INSTRUMENTS)}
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
    return Document(audio_files, instruments, sequences, sorted(tempo), sorted(sig))


def load(path) -> Document:
    """Load a `.logic` package folder or a `documentData` file."""
    p = Path(path)
    if p.is_dir():
        p = p / "LgDoc" / "documentData"
    return parse(p.read_bytes())
