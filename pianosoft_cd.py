#!/usr/bin/env python3
"""Convert a PianoSoft Plus Audio CD WAV rip to MIDI and optional accompaniment MP3."""

import argparse
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory

from clean_filenames import sanitize_filename
from convert_midi_type import convert_to_type0
from extract_audio_lchannel import extract_left_channel_to_mp3
from wav_to_midi_decoder import decode_wav_to_midi


TRACK_FILENAME = re.compile(
    r'(?:track[\s_.-]*|[a-z]+[-_])?([0-9]{1,2})(?:[\s_.-]+(.+))?',
    re.IGNORECASE,
)
TRACK_PLACEHOLDER = re.compile(r'track[\s_.-]*[0-9]+', re.IGNORECASE)


def track_number_and_title(stem, track_number):
    match = TRACK_FILENAME.fullmatch(stem)
    if match:
        number, title = match.groups()
        if track_number is None:
            track_number = int(number)
        if title and TRACK_PLACEHOLDER.fullmatch(title.strip()):
            title = None
    else:
        title = None
    if track_number is None or not 1 <= track_number <= 99:
        raise ValueError('Track number must be 1–99. Use --track-number or add the number to the WAV name.')
    return track_number, title


def publish_outputs(staged_files, destinations):
    """Publish the staged files and remove partial outputs if copying fails."""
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


def convert_track(wav_path, output_dir, bitrate, album, *, track_number=None, title=None):
    track_number, filename_title = track_number_and_title(wav_path.stem, track_number)
    with TemporaryDirectory(prefix='.pianosoft-cd-', dir=output_dir) as stage:
        staged_midi = Path(stage) / 'piano.mid'
        staged_mp3 = Path(stage) / 'accompaniment.mp3'
        stats = decode_wav_to_midi(wav_path, staged_midi, verbose=False)
        if not stats['success']:
            raise ValueError('No MIDI events recovered')

        title = ' '.join((title or filename_title or stats.get('track_name') or '').split())
        filename_title = sanitize_filename(title)
        if not filename_title:
            raise ValueError('Track title is missing. Use --title or include the title in the WAV name.')
        stem = f'{track_number:02d} - {filename_title}'
        midi = output_dir / f'{stem}.mid'
        mp3 = output_dir / f'{stem}.mp3'
        for path in (midi, mp3):
            if path.exists():
                raise FileExistsError(f'Output already exists: {path}')

        if not convert_to_type0(staged_midi, backup=False):
            raise ValueError('Could not produce Type 0 MIDI for playback')
        encoded = extract_left_channel_to_mp3(
            wav_path, staged_mp3, bitrate=bitrate, album=album,
            title=title, track_number=track_number,
        )
        if encoded is False:
            raise ValueError('Accompaniment encoding failed')

        if encoded:
            publish_outputs((staged_midi, staged_mp3), (midi, mp3))
            print(f'Created {midi.name} and {mp3.name}')
        else:
            publish_outputs((staged_midi,), (midi,))
            print(f'Created {midi.name}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='PianoSoft WAV file or folder of WAV files')
    parser.add_argument('output_dir', type=Path, help='Destination folder for MIDI and accompaniment MP3s')
    parser.add_argument('--bitrate', default='192k', help='MP3 bitrate (default: 192k)')
    parser.add_argument('--album', default='PianoSoft Plus Audio CD', help='MP3 album tag')
    parser.add_argument('--track-number', type=int, choices=range(1, 100), metavar='1–99',
                        help='Override the track number for a single WAV')
    parser.add_argument('--title', help='Override the track title for a single WAV')
    args = parser.parse_args()

    if args.input.is_dir():
        if args.track_number is not None or args.title is not None:
            parser.error('--track-number and --title require a single WAV file')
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
    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        parser.error(str(error))

    succeeded = 0
    for track in tracks:
        print(f'Converting {track.name}')
        try:
            convert_track(track, args.output_dir, args.bitrate, args.album,
                          track_number=args.track_number, title=args.title)
        except (OSError, ValueError) as error:
            print(f'{track.name}: {error}', file=sys.stderr)
        else:
            succeeded += 1

    print(f'Converted {succeeded} of {len(tracks)} WAVs in {args.output_dir}')
    return 0 if succeeded == len(tracks) else 1


if __name__ == '__main__':
    sys.exit(main())
