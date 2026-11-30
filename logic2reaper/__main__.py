"""Command line: python -m logic2reaper <project.logic> [-o out.rpp]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import logic9, rpp
from .convert import arrange


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="logic2reaper",
        description="Convert a Logic Pro 9 project (.logic) to a REAPER project (.rpp). "
                    "Audio clips only: no plug-ins, no MIDI, no automation.")
    ap.add_argument("project", type=Path, help="the .logic package folder")
    ap.add_argument("-o", "--output", type=Path,
                    help="output .rpp file (default: next to the .logic package)")
    ap.add_argument("--audio-root", type=Path,
                    help="folder to search for audio files (default: the folder that holds the .logic package)")
    ap.add_argument("--list", action="store_true", help="print the clips and do not write a file")
    args = ap.parse_args(argv)

    project = args.project.resolve()
    try:
        doc = logic9.load(project)
    except (OSError, logic9.FormatError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    arr = arrange(doc)

    if args.list:
        for i, track in enumerate(arr.tracks, 1):
            print(f"{i:3} {track.name}")
            for c in track.clips:
                flags = "".join(("M" if c.muted else "", "L" if c.looped else ""))
                print(f"      {c.position:10.3f}s  {c.length:9.3f}s  {flags:2} {c.name}  [{c.file.name} @{c.offset:.3f}s]")
    else:
        package = project if project.is_dir() else project.parent.parent
        out = args.output or package.with_suffix(".rpp")
        root = args.audio_root or package.parent
        missing = rpp.write(arr, out, root)
        print(f"wrote {out}")
        if missing:
            print(f"warning: {len(missing)} audio files were not found under {root}:", file=sys.stderr)
            for name in missing[:20]:
                print(f"  {name}", file=sys.stderr)

    clips = sum(len(t.clips) for t in arr.tracks)
    print(f"{len(arr.tracks)} tracks, {clips} clips, tempo {arr.tempo[0][1]:g}, "
          f"project starts at bar {arr.start_bar}")
    print(f"skipped: {arr.skipped_takes} inactive takes, {arr.skipped_midi} MIDI or empty regions")
    if arr.trimmed_overlaps:
        print(f"trimmed: {arr.trimmed_overlaps} clips that overlapped the next clip on the track")
    for w in dict.fromkeys(arr.warnings):
        print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
