"""Turn a Logic 9 document into a flat arrangement: tracks with clips."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import logic9
from .logic9 import EV_AUDIO, FOLDER_START, GLOBAL_START, TICKS_PER_QUARTER


FLEX_TOLERANCE = 0.0005   # seconds. Smaller flex moves are rounding, not edits.
LOOP_REST = 0.01          # seconds. Do not add a loop pass that is shorter.
# A played note can start a little before its MIDI region. Up to this many ticks, keep the note.
EARLY_NOTE_TICKS = TICKS_PER_QUARTER // 4

# How to convert the points that Logic generated between two automation nodes.
POINTS_FIT = "fit"        # keep the nodes, plus the fewest generated points that keep the curve
POINTS_NODES = "nodes"    # keep the nodes only
POINTS_ALL = "all"        # keep each point
# "fit" tolerance: largest difference from Logic's curve. Gain: 1 = 0 dB. Pan: full range = 2.
FIT_TOLERANCE = 0.02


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
    fade_in_equal_power: bool = False    # False = linear
    fade_out_equal_power: bool = False
    crossfade: float = 0.0               # seconds: crossfade into the next clip, centred on the clip end
    rate: float = 1.0                    # play rate (source seconds for each project second), pitch kept
    # Stretch markers as [clip seconds, source seconds], both from the clip start. Empty = no markers.
    stretch: list[list[float]] = field(default_factory=list)


@dataclass
class MidiClip:
    name: str
    position: float       # seconds from the project start
    length: float         # seconds, with the loops
    source_ticks: int     # length of the MIDI region in ticks (one pass of the loop)
    # (tick from the clip start, status, data 1, data 2), sorted. A note is a note-on and a note-off.
    events: list[tuple[int, int, int, int]] = field(default_factory=list)
    notes: int = 0
    muted: bool = False
    looped: bool = False


@dataclass
class OutTrack:
    name: str
    instrument: int = 0   # index of the Logic channel strip
    clips: list[Clip] = field(default_factory=list)
    midi: list[MidiClip] = field(default_factory=list)
    gain: float = 1.0     # fader. 1 = 0 dB
    pan: float = 0.0      # -1 = left, 1 = right
    volume: list[tuple[float, float]] = field(default_factory=list)       # (seconds, gain) automation points
    pan_points: list[tuple[float, float]] = field(default_factory=list)   # (seconds, pan) automation points
    # Bus tracks that get the output of this track. Empty = the output goes to the master.
    outputs: list["OutTrack"] = field(default_factory=list)
    # Sends: (bus track, gain, muted). The track output is not changed by a send.
    sends: list[tuple["OutTrack", float, bool]] = field(default_factory=list)
    muted: bool = False


@dataclass
class Arrangement:
    tracks: list[OutTrack]
    tempo: list[tuple[float, float]]   # (seconds from project start, bpm)
    signature: tuple[int, int]         # signature at the project start
    start_bar: int                     # bar number at the project start (Logic has a bar 0)
    sample_rate: int
    # Signature changes after the project start: (seconds, numerator, denominator).
    signatures: list[tuple[float, int, int]] = field(default_factory=list)
    early_notes: int = 0               # MIDI notes that start just before their region; moved to its start
    skipped_takes: int = 0
    skipped_midi: int = 0
    trimmed_overlaps: int = 0
    crossfades: int = 0
    flexed: int = 0
    added_buses: int = 0               # bus tracks that are not in the Logic arrange window
    automation_points: int = 0         # points in the Logic file, before the generated points are dropped
    soloed: list[str] = field(default_factory=list)               # tracks with solo on in Logic
    muted_returns: list[str] = field(default_factory=list)        # effect bus tracks, muted: they have no plug-in
    muted_tracks: list[str] = field(default_factory=list)         # tracks with mute on in Logic
    skipped_automation: list[str] = field(default_factory=list)   # channel strips with no track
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


def arrange(doc: logic9.Document, points: str = POINTS_FIT) -> Arrangement:
    """Flatten the document. `points` selects which automation points to keep (POINTS_*)."""
    main = doc.main
    # Tempo and automation positions: GLOBAL_START is the project start.
    # Region positions: FOLDER_START is the project start.
    tempo_ticks = [(pos - GLOBAL_START, bpm) for pos, bpm in doc.tempo_events] or [(0.0, 120.0)]
    tmap = TempoMap(tempo_ticks)
    # The signature at the project start is the last event at or before it.
    num, den = 4, 4
    signatures = []
    for pos, n, d in doc.signature_events:
        if pos <= GLOBAL_START:
            num, den = n, d
        else:
            signatures.append((tmap.seconds(pos - GLOBAL_START), n, d))
    ticks_per_bar = TICKS_PER_QUARTER * 4 * num // den

    rates = [f.sample_rate for f in doc.audio_files.values() if f.sample_rate]
    arr = Arrangement(
        tracks=[OutTrack(_instrument_name(doc, t.instrument), t.instrument) for t in main.tracks],
        tempo=[(tmap.seconds(max(t, 0.0)), bpm) for t, bpm in tempo_ticks],
        signature=(num, den),
        signatures=signatures,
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

        def flex(start):
            """Flex markers of a pass that starts at tick `start`: [seconds, source seconds], or None.

            The audio at `sample` plays at `ticks` after the region start.
            """
            t0 = tmap.seconds(start)
            points = [[0.0, 0.0]]
            for sample, ticks in ev.flex_markers:
                t, src = tmap.seconds(start + ticks) - t0, sample / rate
                if t > points[-1][0] and src > points[-1][1] and sample <= region.length:
                    points.append([t, src])
            if len(points) < 2 or all(abs(t - src) <= FLEX_TOLERANCE for t, src in points):
                return None
            if points[-1][1] < source_length:      # keep the play rate up to the region end
                points.append([points[-1][0] + source_length - points[-1][1], source_length])
            return points

        def clip(position, length, looped, points, first=True, last=True):
            if position < 0:
                arr.warnings.append(f"clip '{region.name}' starts before the project start; it was moved to 0")
                position = 0.0
            play_rate, stretch = 1.0, []
            if points and len(points) == 2:
                play_rate = source_length / points[-1][0]
            elif points:
                stretch = points
            fade_out = ev.fade_out_ms / 1000.0 if last else 0.0
            out.clips.append(Clip(
                name=region.name or f.name, file=f, position=position, length=length,
                offset=region.start / rate, source_length=source_length,
                muted=muted or bool(ev.flags & logic9.FLAG_MUTE), looped=looped,
                fade_in=min(ev.fade_in_ms / 1000.0, length) if first else 0.0,
                fade_out=0.0 if ev.crossfade else min(fade_out, length),
                crossfade=fade_out if ev.crossfade else 0.0,
                rate=play_rate, stretch=stretch,
            ))

        points = flex(tick)
        if points:
            arr.flexed += 1
        if ev.loop_ticks is None:
            clip(position, points[-1][0] if points else source_length, False, points)
        elif not points:
            clip(position, tmap.seconds(tick + ev.loop_ticks) - position, True, None)
        else:
            # A REAPER loop does not repeat stretch markers. So write one clip for each pass.
            end = tmap.seconds(tick + ev.loop_ticks)
            # Length of one pass in ticks, if the last flex marker is at the region end.
            period = max((ticks for _, ticks in ev.flex_markers), default=0)
            if abs(tmap.seconds(tick + period) - position - points[-1][0]) > FLEX_TOLERANCE:
                period = 0
            start_tick, start, first = tick, position, True
            while end - start > LOOP_REST:
                length = min(points[-1][0], end - start)
                last = end - start - length <= LOOP_REST
                clip(start, length, False, points, first, last)
                start, first = start + points[-1][0], False
                if period:
                    # The tempo can change in the loop. Then each pass has its own marker times.
                    start_tick += period
                    start = tmap.seconds(start_tick)
                    points = flex(start_tick) or points

    def add_midi(ev, sub, out, origin, muted):
        """Add a MIDI region. In its sequence, GLOBAL_START is the region start."""
        events = sub.midi
        ends = [e.tick + e.length for e in events]
        # Older saves can have no length. Then use the last event, up to the next whole bar.
        source_ticks = sub.length or -(-int(max(ends)) // ticks_per_bar) * ticks_per_bar
        tick = origin + ev.pos - FOLDER_START
        position = tmap.seconds(tick)
        total = ev.loop_ticks if ev.loop_ticks is not None else source_ticks
        clip = MidiClip(name=sub.name, position=max(position, 0.0),
                        length=tmap.seconds(tick + total) - position, source_ticks=source_ticks,
                        muted=muted or bool(ev.flags & logic9.FLAG_MUTE), looped=ev.loop_ticks is not None)
        for e in events:
            start = int(round(e.tick))
            if -EARLY_NOTE_TICKS <= start < 0:
                start = 0
                arr.early_notes += e.status & 0xF0 == logic9.MIDI_NOTE
            if not 0 <= start < source_ticks:
                continue
            if e.status & 0xF0 == logic9.MIDI_NOTE:
                # REAPER stops a note at the item end. Order: a note-off sorts before a note-on.
                end = min(max(int(round(e.tick + e.length)), start + 1), source_ticks)
                clip.events.append((start, e.status, e.data1, max(e.data2, 1)))
                clip.events.append((end, e.status & 0x0F | 0x80, e.data1, 0))
                clip.notes += 1
            else:
                clip.events.append((start, e.status, e.data1, e.data2))
        clip.events.sort(key=lambda m: (m[0], m[1] & 0xF0 == logic9.MIDI_NOTE))
        out.midi.append(clip)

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
        if sub is not None and not sub.regions and sub.midi:
            add_midi(ev, sub, out, origin, muted)
            return
        if sub is None or not sub.regions:
            arr.skipped_midi += 1      # empty MIDI region or empty folder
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
        out = arr.tracks[ev.track - 1]
        # On a muted track, each region has the "off" flag. Keep the regions and mute the track.
        track_muted = bool(main.tracks[ev.track - 1].flags & logic9.TRACK_MUTE)
        if ev.flags & logic9.FLAG_TAKE_OFF and not track_muted:
            arr.skipped_takes += 1
            continue
        if track_muted and not out.muted:
            out.muted = True
            arr.muted_tracks.append(out.name)
        add_region(ev, out, 0.0, False, 0)
    # An open take folder puts placeholder tracks (instrument 0) below its track. Drop them.
    arr.tracks = [t for t in arr.tracks if t.instrument or t.clips or t.midi]
    _apply_mixer(doc, arr, tmap, points)
    for t in arr.tracks:
        t.midi.sort(key=lambda c: c.position)
        t.clips.sort(key=lambda c: c.position)
        _trim_overlaps(t.clips, arr)
        _apply_crossfades(t.clips, arr)
    return arr


def _thin(curve, mode):
    """Drop generated automation points. `curve` is a sorted list of (seconds, value, is node).

    Logic draws a ramp between two nodes as a straight line in fader position.
    REAPER draws a straight line in gain. So a long fade needs some points between its nodes.
    """
    if mode == POINTS_ALL or len(curve) < 3:
        return [(t, v) for t, v, _ in curve]
    # The first and the last point are always kept.
    keep = [i for i, p in enumerate(curve) if p[2] or i in (0, len(curve) - 1)]
    if mode == POINTS_FIT:
        spans = list(zip(keep, keep[1:]))
        while spans:
            a, b = spans.pop()
            (t0, v0, _), (t1, v1, _) = curve[a], curve[b]
            worst, error = None, FIT_TOLERANCE
            for i in range(a + 1, b):
                t, v, _ = curve[i]
                line = v0 + (v1 - v0) * (t - t0) / (t1 - t0) if t1 > t0 else v1
                if abs(v - line) > error:
                    worst, error = i, abs(v - line)
            if worst is not None:
                keep.append(worst)
                spans += [(a, worst), (worst, b)]
    return [(curve[i][0], curve[i][1]) for i in sorted(keep)]


def _apply_mixer(doc, arr, tmap, mode):
    """Give each track the fader, pan, automation and bus routing of its channel strip.

    A Logic track can send its output to a bus. An aux strip that has this bus as input gets the audio.
    The aux becomes a REAPER track that receives from the source tracks.
    If the aux has no track in the arrange window, add a track for it.

    A send works the same way, but the track keeps its output. The aux of a send is an effect bus
    (reverb, delay). The plug-in does not convert, so the bus would add a second copy of the dry audio.
    So a bus track that gets only sends is muted.
    """
    by_instrument: dict[int, OutTrack] = {}
    for t in arr.tracks:
        if t.instrument:
            by_instrument.setdefault(t.instrument, t)
    listeners: dict[int, list[int]] = {}     # bus -> aux strips with this bus as input
    for i, ins in sorted(doc.instruments.items()):
        s = ins.strip
        if s and s.input_bus is not None:
            listeners.setdefault(s.input_bus, []).append(i)

    def bus_tracks(bus, source):
        """The tracks of the aux strips that listen to `bus`. Add a track if an aux has none."""
        found = []
        for i in listeners.get(bus, []):
            if i == source.instrument:
                continue
            track = by_instrument.get(i)
            if track is None:
                track = OutTrack(_instrument_name(doc, i), i)
                by_instrument[i] = track
                arr.tracks.append(track)
                arr.added_buses += 1
                todo.append(track)
            found.append(track)
        return found

    todo = list(arr.tracks)
    while todo:
        out = todo.pop(0)
        points = doc.automation.get(out.instrument, []) if out.instrument else []

        def curve(controller, convert):
            pts = sorted(((p, v, node) for p, c, v, node in points if c == controller), key=lambda x: x[0])
            arr.automation_points += len(pts)
            return _thin([(max(tmap.seconds(p - GLOBAL_START), 0.0), convert(v), node) for p, v, node in pts], mode)

        out.volume = curve(logic9.CC_VOLUME, fader_gain)
        out.pan_points = curve(logic9.CC_PAN, fader_pan)
        ins = doc.instruments.get(out.instrument)
        strip = ins.strip if ins else None
        if strip is None:
            continue
        # With automation, the stored fader value is only the value at the playhead. The curve has the level.
        if not out.volume:
            out.gain = fader_gain(strip.volume)
        if not out.pan_points:
            out.pan = fader_pan(strip.pan)
        if strip.solo:
            arr.soloed.append(out.name)
        for send in strip.sends:
            for bus in bus_tracks(send.bus, out):
                out.sends.append((bus, fader_gain(send.level), send.bypassed))
        if strip.output_bus is None:
            continue                         # an output pair: the REAPER master
        out.outputs = bus_tracks(strip.output_bus, out)
        if not out.outputs:
            arr.warnings.append(f"track '{out.name}' sends its output to a bus that no aux uses; "
                                "it was sent to the master")

    submix = {id(bus) for t in arr.tracks for bus in t.outputs}
    for t in arr.tracks:
        for n, (bus, gain, muted) in enumerate(t.sends):
            if id(bus) in submix:
                t.sends[n] = (bus, gain, True)       # the bus also has dry audio: mute the send only
            elif not bus.muted:
                bus.muted = True
                arr.muted_returns.append(bus.name)
    arr.skipped_automation = sorted(_instrument_name(doc, i) for i in doc.automation if i not in by_instrument)


def _apply_crossfades(clips, arr):
    """Turn Logic crossfades into overlapped REAPER items with equal-power fades.

    Logic centres the crossfade on the edit point and plays audio from outside both regions.
    So: move the end of the first clip later by half, and the start of the next clip earlier by half.
    """
    live = [c for c in clips if not c.muted]
    following = {id(a): b for a, b in zip(live, live[1:])}
    for a in clips:
        if not a.crossfade:
            continue
        b = following.get(id(a))
        half = a.crossfade / 2
        file_length = a.file.frames / (a.file.sample_rate or arr.sample_rate)
        joined = (b is not None and abs(a.position + a.length - b.position) < 0.001
                  and not a.looped and not b.looped
                  and b.offset >= half * b.rate and b.position >= half
                  and a.offset + a.source_length + half * a.rate <= file_length)
        if not joined:
            # No clip to crossfade with: keep a plain fade-out that stops at the clip end.
            a.fade_out = min(a.crossfade, a.length)
            a.fade_out_equal_power = True
            continue
        a.length += half
        a.source_length += half * a.rate
        a.fade_out = a.crossfade
        a.fade_out_equal_power = True
        b.position -= half
        b.offset -= half * b.rate
        b.length += half
        b.source_length += half * b.rate
        for point in b.stretch:        # the new lead-in plays at rate 1
            point[0] += half
            point[1] += half
        b.fade_in = a.crossfade
        b.fade_in_equal_power = True
        arr.crossfades += 1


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


def fader_gain(value):
    """Logic fader value (0..127) to linear gain. 90 = 0 dB, 127 = +6 dB: dB = 40 * log10(value / 90)."""
    return (value / logic9.FADER_0_DB) ** 2


def fader_pan(value):
    """Logic pan value (0..127, 64 = centre) to -1 (left) .. 1 (right)."""
    return max(-1.0, min(1.0, (value - logic9.PAN_CENTRE) / 63.0))


def _instrument_name(doc, index):
    ins = doc.instruments.get(index)
    return ins.name if ins and ins.name else f"Track {index}"


def _bar_number(ticks_from_bar_1, ticks_per_bar):
    """Logic bar number: ..., -1, 0, 1, 2, ... (bar 0 exists)."""
    return 1 + ticks_from_bar_1 // ticks_per_bar
