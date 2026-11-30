"""Write an arrangement as a REAPER project file (.rpp)."""
from __future__ import annotations

import os
from pathlib import Path

from .convert import Arrangement, Clip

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
    if clip.fade_in:
        lines.append(f"      FADEIN 1 {_n(clip.fade_in)} 0 1 0 0 0")
    if clip.fade_out:
        lines.append(f"      FADEOUT 1 {_n(clip.fade_out)} 0 1 0 0 0")
    lines.append(f"      NAME {_q(clip.name)}")
    if clip.looped:
        # A section source makes REAPER loop the region, not the whole file.
        lines.append("      SOFFS 0")
        lines.append("      <SOURCE SECTION")
        lines.append(f"        LENGTH {_n(clip.source_length)}")
        lines.append(f"        STARTPOS {_n(clip.offset)}")
        _source(lines, "        ", path_text)
        lines.append("      >")
    else:
        lines.append(f"      SOFFS {_n(clip.offset)}")
        _source(lines, "      ", path_text)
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
    if len(arr.tempo) > 1:
        lines.append("  <TEMPOENVEX")
        for i, (sec, bpm) in enumerate(arr.tempo):
            # shape 1 = square: the tempo holds until the next point, as in Logic.
            sig = f" {num + 65536 * den} 0 1" if i == 0 else ""
            lines.append(f"    PT {_n(sec)} {_n(bpm)} 1{sig}")
        lines.append("  >")
    for track in arr.tracks:
        lines.append("  <TRACK")
        lines.append(f"    NAME {_q(track.name)}")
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
