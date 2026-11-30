"""Turn a Logic 9 document into a flat arrangement: tracks with clips."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import logic9
from .logic9 import BAR_1, EV_AUDIO, FOLDER_START, TICKS_PER_QUARTER


@dataclass
class Clip:
    name: str
    file: logic9.AudioFile
    position: float       # seconds from the project start
    length: float         # seconds
    offset: float         # seconds into the audio file
    source_length: float  # seconds of audio in the region (differs from length if it loops)
    muted: bool = False
    looped: bool = False
    fade_in: float = 0.0  # seconds
    fade_out: float = 0.0


@dataclass
class OutTrack:
    name: str
    clips: list[Clip] = field(default_factory=list)


@dataclass
class Arrangement:
    tracks: list[OutTrack]
    tempo: list[tuple[float, float]]   # (seconds from project start, bpm)
    signature: tuple[int, int]
    start_bar: int                     # bar number at the project start (Logic has a bar 0)
    sample_rate: int
    skipped_takes: int = 0
    skipped_midi: int = 0
    trimmed_overlaps: int = 0
    warnings: list[str] = field(default_factory=list)


class TempoMap:
    """Convert ticks from the project start to seconds."""

    def __init__(self, events):
        # events: (tick from project start, bpm), sorted. The first tempo also applies before it.
        self.points = []   # (tick, seconds, bpm)
        sec = 0.0
        prev_tick, prev_bpm = None, None
        for tick, bpm in events:
            if prev_tick is None:
                sec = self._span(tick, bpm)      # time from tick 0 to the first event
            else:
                sec += self._span(tick - prev_tick, prev_bpm)
            self.points.append((tick, sec, bpm))
            prev_tick, prev_bpm = tick, bpm

    @staticmethod
    def _span(ticks, bpm):
        return ticks / TICKS_PER_QUARTER * 60.0 / bpm

    def seconds(self, tick):
        tick0, sec0, bpm = self.points[0]
        for p in self.points:
            if p[0] > tick:
                break
            tick0, sec0, bpm = p
        return sec0 + self._span(tick - tick0, bpm)


def arrange(doc: logic9.Document) -> Arrangement:
    main = doc.main
    # Tempo positions count from a fixed origin where bar 1 is BAR_1.
    # Region positions count from the project start, which is main.start ticks from bar 1.
    tempo_ticks = [(pos - BAR_1 - main.start, bpm) for pos, bpm in doc.tempo_events] or [(0.0, 120.0)]
    tmap = TempoMap(tempo_ticks)
    num, den = (doc.signature_events[0][1:] if doc.signature_events else (4, 4))
    ticks_per_bar = TICKS_PER_QUARTER * 4 * num // den

    rates = [f.sample_rate for f in doc.audio_files.values() if f.sample_rate]
    arr = Arrangement(
        tracks=[OutTrack(_instrument_name(doc, t.instrument)) for t in main.tracks],
        tempo=[(tmap.seconds(max(t, 0.0)), bpm) for t, bpm in tempo_ticks],
        signature=(num, den),
        start_bar=_bar_number(main.start, ticks_per_bar),
        sample_rate=max(set(rates), key=rates.count) if rates else 44100,
    )

    def add_audio(ev, out, origin, muted):
        f = doc.audio_files.get(ev.audio_file)
        if f is None or ev.audio_region >= len(f.regions):
            arr.warnings.append(f"region at tick {ev.pos:.0f} points to a missing audio region")
            return
        region = f.regions[ev.audio_region]
        rate = f.sample_rate or arr.sample_rate
        tick = origin + ev.pos - FOLDER_START
        position = tmap.seconds(tick)
        source_length = region.length / rate
        length = source_length
        if ev.loop_ticks is not None:
            length = tmap.seconds(tick + ev.loop_ticks) - position
        if position < 0:
            arr.warnings.append(f"clip '{region.name}' starts before the project start; it was moved to 0")
            position = 0.0
        out.clips.append(Clip(
            name=region.name or f.name, file=f, position=position, length=length,
            offset=region.start / rate, source_length=source_length,
            muted=muted or bool(ev.flags & logic9.FLAG_MUTE),
            looped=ev.loop_ticks is not None,
            fade_in=min(ev.fade_in_ms / 1000.0, length),
            fade_out=min(ev.fade_out_ms / 1000.0, length),
        ))

    def walk(seq, out, origin, muted, depth):
        """Add the regions of a folder to one output track."""
        for ev in seq.regions:
            if ev.flags & logic9.FLAG_TAKE_OFF:
                arr.skipped_takes += 1
                continue
            add_region(ev, out, origin, muted, depth)

    def add_region(ev, out, origin, muted, depth):
        if ev.status == EV_AUDIO:
            add_audio(ev, out, origin, muted)
            return
        sub = doc.sequences.get(ev.sequence)
        if sub is None or not sub.regions:
            arr.skipped_midi += 1      # MIDI region or empty folder
            return
        if depth > 16:
            arr.warnings.append(f"folder '{sub.name}' is nested too deep; it was skipped")
            return
        if any(t.instrument != ev.instrument for t in sub.tracks):
            arr.warnings.append(f"folder '{sub.name}' has its own tracks; its regions were put on one track")
        walk(sub, out, origin + ev.pos - FOLDER_START, muted or bool(ev.flags & logic9.FLAG_MUTE), depth + 1)

    for ev in main.regions:
        if not 1 <= ev.track <= len(arr.tracks):
            arr.warnings.append(f"region at tick {ev.pos:.0f} is on unknown track {ev.track}")
            continue
        if ev.flags & logic9.FLAG_TAKE_OFF:
            arr.skipped_takes += 1
            continue
        add_region(ev, arr.tracks[ev.track - 1], 0.0, False, 0)
    # An open take folder puts placeholder tracks (instrument 0) below its track. Drop them.
    arr.tracks = [out for t, out in zip(main.tracks, arr.tracks) if t.instrument or out.clips]
    for t in arr.tracks:
        t.clips.sort(key=lambda c: c.position)
        _trim_overlaps(t.clips, arr)
    return arr


def _trim_overlaps(clips, arr):
    """A Logic track plays one region at a time: the region that starts later wins.

    REAPER plays overlapped items together, so cut each clip where the next clip starts.
    Muted clips do not cut other clips.
    """
    live = [c for c in clips if not c.muted]
    for a, b in zip(live, live[1:]):
        # Ignore overlaps below 0.5 ms: they are rounding, not edits.
        if a.position + a.length > b.position + 0.0005 and b.position > a.position:
            a.length = b.position - a.position
            a.fade_in = min(a.fade_in, a.length)
            a.fade_out = min(a.fade_out, a.length)
            arr.trimmed_overlaps += 1


def _instrument_name(doc, index):
    ins = doc.instruments.get(index)
    return ins.name if ins and ins.name else f"Track {index}"


def _bar_number(ticks_from_bar_1, ticks_per_bar):
    """Logic bar number: ..., -1, 0, 1, 2, ... (bar 0 exists)."""
    return 1 + ticks_from_bar_1 // ticks_per_bar
