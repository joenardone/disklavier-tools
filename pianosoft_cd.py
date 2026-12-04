#!/usr/bin/env python3
"""Convert a PianoSoft Plus Audio CD WAV rip to matching MIDI and MP3 files."""

import argparse
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from convert_midi_type import convert_to_type0
from extract_audio_lchannel import extract_left_channel_to_mp3
from wav_to_midi_decoder import decode_wav_to_midi


def publish_pair(staged_files, destinations):
    """Publish both files, removing files created by this run if copying fails."""
    created = []
    try:
        for staged, destination in zip(staged_files, destinations):
            with staged.open('rb') as source, destination.open('xb') as output:
                created.append(destination)
                shutil.copyfileobj(source, output)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise


def convert_track(wav_path, output_dir, bitrate, album):
    midi = output_dir / wav_path.with_suffix('.mid').name
    mp3 = output_dir / wav_path.with_suffix('.mp3').name
    for path in (midi, mp3):
        if path.exists():
            raise FileExistsError(f'Output already exists: {path}')

    with TemporaryDirectory(prefix='.pianosoft-cd-', dir=output_dir) as stage:
        staged_midi = Path(stage) / midi.name
        staged_mp3 = Path(stage) / mp3.name
        stats = decode_wav_to_midi(wav_path, staged_midi, verbose=False)
        if not stats['success']:
            raise ValueError('No MIDI events recovered')
        if not convert_to_type0(staged_midi, backup=False):
            raise ValueError('Could not produce Type 0 MIDI for playback')
        if not extract_left_channel_to_mp3(
            wav_path, staged_mp3, bitrate=bitrate, album=album,
            title=stats.get('track_name') or wav_path.stem,
        ):
            raise ValueError('Accompaniment encoding failed')
        publish_pair((staged_midi, staged_mp3), (midi, mp3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Stereo WAV file or folder of stereo WAV files')
    parser.add_argument('output_dir', type=Path, help='Destination folder for MIDI and MP3 pairs')
    parser.add_argument('--bitrate', default='192k', help='MP3 bitrate (default: 192k)')
    parser.add_argument('--album', default='PianoSoft Plus Audio CD', help='MP3 album tag')
    args = parser.parse_args()

    if args.input.is_dir():
        tracks = sorted(
            path for path in args.input.iterdir()
            if path.is_file() and path.suffix.lower() == '.wav'
        )
    elif args.input.is_file() and args.input.suffix.lower() == '.wav':
        tracks = [args.input]
    else:
        parser.error(f'Expected a WAV file or folder: {args.input}')

    if not tracks:
        parser.error(f'No WAV files in {args.input}')
    if shutil.which('ffmpeg') is None:
        parser.error('Install FFmpeg with libmp3lame and add it to PATH')

    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        parser.error(str(error))

    succeeded = 0
    for track in tracks:
        print(f'Converting {track.name}')
        try:
            convert_track(track, args.output_dir, args.bitrate, args.album)
        except (OSError, ValueError) as error:
            print(f'{track.name}: {error}', file=sys.stderr)
        else:
            succeeded += 1

    print(f'Created {succeeded} of {len(tracks)} MIDI/MP3 pairs in {args.output_dir}')
    return 0 if succeeded == len(tracks) else 1


if __name__ == '__main__':
    sys.exit(main())
