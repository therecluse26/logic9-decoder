# Logic Pro 9 `documentData` layout

These notes come from reverse-engineering seven sample projects (Logic 9, 2011 to 2013).
`logic2reaper/logic9.py` is the reference reader. All integers are little-endian.

A Logic 9 project is a package folder: `<name>.logic/LgDoc/documentData`.
This layout is not the Logic X `ProjectData` layout. There are no FourCC chunks.

Status words: **verified** = checked against a screenshot (`LgDoc/windowImage.jpg`) or a bounce.
**assumed** = consistent with the data, but not checked against ground truth.

## Header

| Offset | Type | Meaning |
|---|---|---|
| `0x00` | 4 bytes | magic `23 47 c0 ab` |
| `0x0c` | u32 | pointer base. File offset = pointer − base |
| `0x8a`, `0x8e`, `0x11a` | u32 | copies of the tempo × 10000 |
| `0x1e4`, `0x1ec` | u32 | left and right locator, in ticks, bar 1 = 38400 (verified) |
| `0xe84` | 36 × u32 | list-head pointers |

## Object lists

Head `i` points to an array of object pointers. The array ends where head `i + 1` starts.
Head 34 points to the null object. An empty slot points to the null object. Head 35 is the end of the data.
A handle in an event is `list index × 4`.

| List | Content |
|---|---|
| 1 | signature sequence |
| 3 | tempo sequence |
| 11 | audio files |
| 20 | instruments (channel strips) |
| 23 | sequences. 0 = trash, 1 = arrange, 2 = automation, others = folders and MIDI regions |
| 28 | undo history |

Lists 4, 12, 14, 17 and 22 hold text styles, score styles, environment objects, groups and locator events (assumed).

## Events

An object starts with a u16 header size. Events follow the header as 16-byte rows.
A row with the high bit of byte 7 set continues the event before it.

First row: byte 0 = status, u16 at 2 = tick fraction / 65536, u32 at 4 = position in ticks.
One quarter note is 960 ticks. Status `0xf1` ends the list.

| Status | Event |
|---|---|
| `0x20` | region that points to a sequence (folder, take folder, MIDI region) |
| `0x24` | region that points to an audio region |
| `0x30` | signature. Row 0 byte 12 = numerator, byte 11 = log2(denominator) |
| `0x60` | tempo. Row 1 u32 at 0 = bpm × 10000 |

### Region event rows

| Row | Offset | Meaning |
|---|---|---|
| 0 | u32 at 12 | flags |
| 1 | u32 at 0 | instrument handle |
| 1 | u8 at 4 | track number, 1-based, in the sequence that holds the event (verified) |
| 1 | u32 at 12 | length in ticks with loops, if the loop flag is set. Else `0x3fffffff`, `0` or `0xf0` |
| 2 | u32 at 0 | `0x20` only: sequence handle |
| 2 | u32 at 8 | `0x24` only: index of the region in the audio file |
| 2 | u32 at 12 | `0x24` only: audio file handle |
| 4 | u32 at 8, 12 | fade in, fade out. Milliseconds (assumed) |
| 5+ | | rows of type `0xaa`: sample position ↔ tick pairs (flex or follow-tempo, not decoded) |

Flags: `0x1` = muted (verified). `0x10` = inactive take or comp (verified). `0x1000` = loop.
Not decoded: `0x100`, `0x200`, `0x4000`, `0x10000000`, `0x20000000`, `0x80000000`.

The loop length is a whole multiple of the region length in all 16 samples.

## Positions

- In each sequence, position 34560 is the start of that sequence. This applies to the arrange sequence too.
- Position in the parent = folder position + inner position − 34560.
- Ticks from the project start = arrange position − 34560.
- Sequence header `+0x2f8` (i32) = start of the sequence in ticks from bar 1.
  For the arrange sequence it gives the bar number at the project start: `1 + value / ticks per bar`.
- Tempo and signature events use a different origin: bar 1 = 38400.

Verified: each track of a converted project has the same lag against the bounce (onset correlation).
For `Robot Dreams Backtrack`, the bounce starts 9.375 s after the project start. The left locator is at 9.426 s.

## Sequence object

`+16` name (C string). Header size = `0x32e` + 60 × track count.
Track record: `+2` u16 flags (`0x10` normal, `0x18` record-armed), `+8` u32 instrument handle.
Instrument 0 marks a placeholder row below an open take folder.

A take folder is a sequence with one track for each take, plus one track for the comp.
Only the regions without flag `0x10` play.

## Audio file object

| Offset | Meaning |
|---|---|
| `+4` u32 | object size (`+0` u16 wraps above `0xffff`) |
| `+16` u16, `+18` | name length, name in UTF-16LE. Absent in older saves |
| `+0x210` | tag `LFUA`. `+10` name (8-bit), `+0x8a` folder path |
| `+0x3d8` | tag `FFIA` (AIFF) or `EVAW` (WAV). `+12` u32 frames, `+20` u32 sample rate, `+24` u16 channels, `+26` u16 bits |
| `+0x452` | region records, `0x2c8` bytes each. Count = (size − `0x71a`) / `0x2c8` + 1 |

Region record: `+0x06` u64 first sample, `+0x0e` u64 file time stamp (1 hour = bar 1), `+0x16` u64 length in samples, `+0x2a` name.

## Instrument object

`+0x74` name (C string).

## Open items

- Region anchor. The reader assumes the anchor is at the region start.
- Fade units, fade curves and crossfade types.
- `0xaa` rows (flex markers).
- Track mute, solo, volume and pan.
- MIDI region content.
- Projects with more than one tempo or signature event. No sample has one.
