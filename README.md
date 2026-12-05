# Disklavier Tools

Convert Yamaha PianoSoft Plus Audio CD WAV rips to MIDI with synchronized MP3 accompaniment where present. The project also converts Yamaha floppy exports and includes file management and cover art tools for the DKC-900.

## Architecture and formats

- [PianoSoft 16-DPSK decoder architecture](DPSK_DECODER.md) covers waveform alignment, phase transitions, and sample-based MIDI timing.
- [Disklavier file formats and playback](FILE_FORMATS.md) covers the MIDI/MP3 layout, ESEQ floppy exports, XF metadata, and cover art registration.

## Setup

Install Python 3.12 or later and the project's dependencies.

```powershell
python -m pip install -r requirements.txt
```

To encode accompaniment, install [FFmpeg](https://ffmpeg.org/download.html) with the `libmp3lame` encoder and put `ffmpeg` on your `PATH`. MIDI-only conversion works without FFmpeg.

## PianoSoft Plus Audio CDs

Start with unmodified 44.1 kHz WAV rips. On the supported stereo discs, the right channel carries the piano performance as 16-DPSK and the left channel carries any accompaniment. The converter aligns the DPSK symbols and uses their positions in the original WAV for MIDI timing. It copies the accompaniment to both MP3 channels and preserves the WAV's lead-in. A digitally silent left channel or a mono DPSK rip produces MIDI only.

```powershell
python pianosoft_cd.py "track-01.wav" "C:\Music\Disklavier\Album"
python pianosoft_cd.py "C:\Music\CD Rips\Album" "C:\Music\Disklavier\Album"
python pianosoft_cd.py "unlabeled.wav" "C:\Music\Disklavier\Album" --track-number 1 --title "Track Name"
```

The folder command processes the WAVs directly in that folder. It writes Type 0 MIDI and protects existing output files. Optional `--album` and `--bitrate` flags set the MP3 album tag and bitrate. The default MP3 is stereo, 44.1 kHz, 192 kbps, with ID3v2.3 metadata.

The converter writes `01 - Track Name.mid` using the original CD track number. Tracks with accompaniment also get `01 - Track Name.mp3`. It recognizes numbered WAV names such as `track-01.wav`, `01 Track01.wav`, and `01 - Track Name.wav`. A title supplied in the filename takes priority over the embedded PianoSoft title. Use `--track-number` or `--title` on a single WAV to override these values or supply missing information. The MP3 receives the selected title and track number as tags. Keep paired files together for playback.

Run `python wav_to_midi_decoder.py --help` for MIDI-only conversion or `python extract_audio_lchannel.py --help` for accompaniment-only conversion. Keep `fsk_reference_waveforms.json` beside the scripts. Its 16 short waveforms are the decoder's calibration data.

## PianoSoft floppies

Use [Mark Fontana's Player Piano Floppy Backup Utility](https://www.kinura.net/ppfbu/) on Windows to export from a compatible floppy or disk image. PPFBU can export native FIL/ESEQ or standard MIDI and write `.tags.txt` metadata. Download PPFBU separately from the author.

Convert a native `.fil` export with `fil2mid.py`, or use the `.mid` file directly if you exported standard MIDI. The converter also accepts `.fil.b64` and can convert a folder recursively.

```powershell
python fil2mid.py "01 - Track Name.fil" "01 - Track Name.mid"
python fil2mid.py --recursive "C:\Music\Floppy Export"
python embed_tags_metadata.py --dry-run "C:\Music\Floppy Export"
python embed_tags_metadata.py --add-xf-metadata "C:\Music\Floppy Export"
```

Keep the `.tags.txt` sidecars with their matching MIDI files for metadata import. `fil2mid.py` writes Type 0 MIDI with XF Solo metadata. For existing MIDI files, `convert_midi_type.py` merges Type 1 tracks into Type 0 and `add_xf_solo_metadata.py` adds XF Solo metadata to Type 0 MIDI.

## File and collection tools

| Tool | Purpose |
| --- | --- |
| `clean_filenames.py` | Clean filenames and apply the same change to matching MIDI/MP3 pairs. Supports `--dry-run` and `--recursive`. |
| `Number-Files.ps1` | Preview sequential numbering of MIDI files in the current folder. |
| `Fix-Numbering.ps1` | Preview three-digit padding for MIDI folders with at least 100 files. |
| `Rename-Titlecase.ps1` | Preview normalization of MIDI track prefixes and title case. |
| `Rename-FindReplace.ps1` | Preview a find-and-replace operation on filenames. Defaults to `*.mid`. |
| `analyze_collection.py` | Report exact duplicates, MIDI format and XF metadata across a collection. |
| `find_duplicates_fuzzy.py` | Report similar filenames across classical and composer folders for review. |

The numbering scripts operate on MIDI filenames. Review changes to any library that contains paired MP3s so their stems continue to match.

## DKC-900 cover art

Put a `cover.jpg` inside each album folder. Normalize the artwork to 265 × 265 pixels, then register it in the DKC-900 library database. Both tools offer `--dry-run`. Artwork normalization backs up the original image and the database patcher makes a timestamped database backup.

```powershell
python normalize_coverart.py "E:\Albums" --recursive --dry-run
python patch_dkvsong_coverart.py "E:\.dkvsong.db" --dry-run
```

Rerun the commands after reviewing the preview, omitting `--dry-run` to apply the changes.

Thanks to [Alexander Peppe](https://www.alexanderpeppe.com/) for assistance with DKC-900 tools and workflows.
