"""Write an arrangement as a REAPER project file (.rpp)."""
from __future__ import annotations

import os
from pathlib import Path

from .convert import Arrangement, Clip, MidiClip

SOURCE_TYPES = {".mp3": "MP3", ".flac": "FLAC", ".ogg": "VORBIS"}


def _q(text: str) -> str:
    """Quote a string for an RPP file."""
    if '"' not in text:
        return f'"{text}"'
    if "'" not in text:
        return f"'{text}'"
    return "`" + text.replace("`", "'") + "`"


def _n(value: float) -> str:
    return f"{value:.10f}".rstrip("0").rstrip(".") or "0"


def find_audio(clip_file, index: dict[str, Path]) -> Path | None:
    stored = Path(clip_file.folder) / clip_file.name
    if stored.is_file():
        return stored
    return index.get(clip_file.name.lower())


def index_audio(search_root: Path) -> dict[str, Path]:
    """Map lower-case file names to paths. `Audio Files` wins over other folders."""
    index: dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(search_root):
        dirnames[:] = [d for d in dirnames if not d.endswith(".logic")]
        preferred = os.path.basename(dirpath) == "Audio Files"
        for fn in filenames:
            key = fn.lower()
            if preferred or key not in index:
                index[key] = Path(dirpath) / fn
    return index


def _source(lines, indent, path_text: str):
    kind = SOURCE_TYPES.get(Path(path_text).suffix.lower(), "WAVE")
    lines.append(f"{indent}<SOURCE {kind}")
    lines.append(f"{indent}  FILE {_q(path_text)}")
    lines.append(f"{indent}>")


def _item(lines, clip: Clip, path_text: str):
    lines.append("    <ITEM")
    lines.append(f"      POSITION {_n(clip.position)}")
    lines.append(f"      LENGTH {_n(clip.length)}")
    lines.append(f"      LOOP {1 if clip.looped else 0}")
    lines.append(f"      MUTE {1 if clip.muted else 0} 0")
    # Shape 0 is linear. Shape 1 is REAPER's default curve, which is equal power in a crossfade.
    # Always write both lines: an absent line gives the item REAPER's default fade.
    shape = 1 if clip.fade_in_equal_power else 0
    lines.append(f"      FADEIN {shape} {_n(clip.fade_in)} 0 {shape} 0 0 0")
    shape = 1 if clip.fade_out_equal_power else 0
    lines.append(f"      FADEOUT {shape} {_n(clip.fade_out)} 0 {shape} 0 0 0")
    lines.append(f"      NAME {_q(clip.name)}")
    if clip.looped or clip.stretch:
        # A section source makes REAPER loop the region, not the whole file.
        # It also makes the stretch marker times count from the clip start.
        lines.append("      SOFFS 0")
        lines.append("      PLAYRATE 1 1 0 -1 0 0.0025")
        lines.append("      <SOURCE SECTION")
        lines.append(f"        LENGTH {_n(clip.source_length)}")
        lines.append(f"        STARTPOS {_n(clip.offset)}")
        _source(lines, "        ", path_text)
        lines.append("      >")
        if clip.stretch:
            lines.append("      SM " + " + ".join(f"{_n(t)} {_n(src)}" for t, src in clip.stretch))
    else:
        lines.append(f"      SOFFS {_n(clip.offset)}")
        # Rate, then 1 = keep the pitch.
        lines.append(f"      PLAYRATE {_n(clip.rate)} 1 0 -1 0 0.0025")
        _source(lines, "      ", path_text)
    lines.append("    >")


def _midi_item(lines, clip: MidiClip):
    lines.append("    <ITEM")
    lines.append(f"      POSITION {_n(clip.position)}")
    lines.append(f"      LENGTH {_n(clip.length)}")
    lines.append(f"      LOOP {1 if clip.looped else 0}")
    lines.append(f"      MUTE {1 if clip.muted else 0} 0")
    lines.append("      FADEIN 0 0 0 0 0 0 0")
    lines.append("      FADEOUT 0 0 0 0 0 0 0")
    lines.append(f"      NAME {_q(clip.name)}")
    lines.append("      SOFFS 0")
    lines.append("      <SOURCE MIDI")
    # Event times are ticks, 960 for each quarter note. The source follows the project tempo.
    lines.append("        HASDATA 1 960 QN")
    last = 0
    for tick, status, data1, data2 in clip.events:
        lines.append(f"        E {tick - last} {status:02x} {data1:02x} {data2:02x}")
        last = tick
    # The "all notes off" event gives the length of the source: one pass of the loop.
    lines.append(f"        E {clip.source_ticks - last} b0 7b 00")
    lines.append("      >")
    lines.append("    >")


def _tempo_points(arr):
    """Merge tempo and signature changes: (seconds, bpm, signature or None), sorted."""
    changes = {sec: (num, den) for sec, num, den in arr.signatures}
    changes[arr.tempo[0][0]] = arr.signature if arr.tempo[0][0] not in changes else changes[arr.tempo[0][0]]
    points = []
    for sec in sorted(set(changes) | {sec for sec, _ in arr.tempo}):
        bpm = [b for s, b in arr.tempo if s <= sec][-1] if sec >= arr.tempo[0][0] else arr.tempo[0][1]
        points.append((sec, bpm, changes.get(sec)))
    return points


def _envelope(lines, tag, points):
    lines.append(f"    <{tag}")
    lines.append("      ACT 1 -1")
    lines.append("      VIS 1 1 1")
    lines.append("      LANEHEIGHT 0 0")
    lines.append("      ARM 0")
    lines.append("      DEFSHAPE 0 -1 -1")
    for sec, value in points:
        lines.append(f"      PT {_n(sec)} {_n(value)} 0")
    lines.append("    >")


def write(arr: Arrangement, out_path: Path, search_root: Path) -> list[str]:
    """Write the project. Return the names of audio files that were not found."""
    out_path = Path(out_path)
    index = index_audio(search_root)
    missing: dict[str, None] = {}
    num, den = arr.signature
    lines = ['<REAPER_PROJECT 0.1 "7.0" 0']
    # Measure offset: REAPER shows the first bar as (1 + offset).
    lines.append(f"  PROJOFFS 0 {arr.start_bar - 1} 0")
    lines.append(f"  SAMPLERATE {arr.sample_rate} 0 0")
    lines.append(f"  TEMPO {_n(arr.tempo[0][1])} {num} {den}")
    points = _tempo_points(arr)
    if len(points) > 1:
        lines.append("  <TEMPOENVEX")
        for sec, bpm, signature in points:
            # shape 1 = square: the tempo holds until the next point, as in Logic.
            sig = f" {signature[0] + 65536 * signature[1]} 0 1" if signature else ""
            lines.append(f"    PT {_n(sec)} {_n(bpm)} 1{sig}")
        lines.append("  >")
    number = {id(t): i for i, t in enumerate(arr.tracks)}
    for track in arr.tracks:
        lines.append("  <TRACK")
        lines.append(f"    NAME {_q(track.name)}")
        # Volume (gain), pan (-1 = left), pan law (-1 = project default).
        lines.append(f"    VOLPAN {_n(track.gain)} {_n(track.pan)} -1 -1 1")
        lines.append(f"    MUTESOLO {1 if track.muted else 0} 0 0")
        # Bus routing: a bus track receives from each source track, after the fader and pan (mode 0).
        # Fields: source track, mode, gain, pan, mute, ...
        for source in arr.tracks:
            if any(bus is track for bus in source.outputs):
                lines.append(f"    AUXRECV {number[id(source)]} 0 1 0 0 0 0 0 0 -1:U 0 -1 ''")
            for bus, gain, muted in source.sends:
                if bus is track:
                    lines.append(f"    AUXRECV {number[id(source)]} 0 {_n(gain)} 0 {1 if muted else 0} "
                                 "0 0 0 0 -1:U 0 -1 ''")
        if track.outputs:
            lines.append("    MAINSEND 0 0")     # the audio goes to the bus track only
        if track.volume:
            # Track volume envelope. No VOLTYPE line: the values are plain gain (1 = 0 dB, 2 = +6 dB).
            _envelope(lines, "VOLENV2", track.volume)
        if track.pan_points:
            # A REAPER pan envelope has the opposite sign of the pan control: 1 = left, -1 = right.
            _envelope(lines, "PANENV2", [(sec, -pan) for sec, pan in track.pan_points])
        for clip in track.midi:
            _midi_item(lines, clip)
        for clip in track.clips:
            path = find_audio(clip.file, index)
            if path is None:
                missing[clip.file.name] = None
                path_text = str(Path(clip.file.folder) / clip.file.name)
            else:
                try:
                    path_text = str(path.resolve().relative_to(out_path.resolve().parent))
                except ValueError:
                    path_text = str(path.resolve())
            _item(lines, clip, path_text)
        lines.append("  >")
    lines.append(">")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return list(missing)
