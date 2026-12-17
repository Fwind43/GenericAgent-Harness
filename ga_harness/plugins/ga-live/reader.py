# Adapted from lsdefine/GenericAgent, plugins/ga_live (MIT, see LICENSE.GenericAgent).
"""Read only new audio and the latest changed frame from the growing MPEG-TS."""
import base64
import io
import wave
from pathlib import Path
import re
import subprocess
import tempfile
import time

from .capture import AUDIO_HZ, NO_WINDOW


def _text(value):
    return {'type': 'text', 'text': f'[Live {value}]'}


class Reader:
    # Measure cursor and decoded sample counts on the same clock, even for older recordings.
    def __init__(self, exe, path, video='screen'):
        self.exe = exe
        self.source = 'screen' if video == 'screen' else 'camera'
        self.path = path
        self.cursor = 0  # first unconsumed audio sample, not wall time
        self.frame = -1
        self.last_sent = None
        self.wav = False  # Direct GA audio is Opus; independent input_audio uses WAV.

    def _run(self, seek, *args):
        cmd = [self.exe, '-nostdin', '-hide_banner', '-nostats', '-y', '-copyts',
               *seek, '-f', 'mpegts', '-i', str(self.path), *args]
        return subprocess.run(cmd, capture_output=True, check=True, timeout=15,
                              creationflags=NO_WINDOW)

    def _audio_from(self, start, filters, *output):
        # Seek a little early, then trim exactly in sample units. Do not count PTS gaps as sound.
        hz = AUDIO_HZ
        seek = ['-ss', str(start / hz - 2)] if start > 2 * hz else []
        return self._run(seek, '-map', '0:a:0', '-af',
                         f'aresample={hz},asettb=1/{hz},atrim=start_pts={start},{filters}', *output)

    def _levels(self, start):
        # Metadata only. Recheck the last (possibly partial) 100 ms window next poll.
        block = AUDIO_HZ // 10
        result = self._audio_from(start,
            f'asetnsamples=n={block}:p=0,astats=metadata=1:reset=1:measure_perchannel=none:'
            'measure_overall=RMS_level,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-',
            '-f', 'null', '-')
        for pts, level in re.findall(rb'pts:\s*(\d+)[^\n]*\nlavfi.astats.Overall.RMS_level=(\S+)', result.stdout):
            yield int(pts), float(level) > -42

    def speech(self, *, final=False):
        """Return one utterance with 200 ms of pre-roll and 300 ms of quiet.

        Revisit the unfinished utterance next poll. Keep the scan bounded even
        when an independent transcriber lags behind the growing recording.
        """
        tick = AUDIO_HZ // 10
        first = last = None
        for pts, loud in self._levels(self.cursor):
            if loud:
                if first is None:
                    first = pts
                    self.cursor = max(self.cursor, first - 2 * tick)
                last = pts
            if first is None:
                self.cursor = max(self.cursor, pts - 2 * tick)
            elif pts - last >= 4 * tick or pts - first >= 50 * tick:
                return self._audio(end_pts=pts)
        if final and first is not None:
            return self._audio()
        return []

    def _audio(self, end_pts=None):
        hz = AUDIO_HZ
        codec = (['-c:a', 'pcm_s16le', '-f', 's16le'] if self.wav else
                 ['-c:a', 'libopus', '-b:a', '32k', '-f', 'ogg'])
        filters = 'ashowinfo' if end_pts is None else f'atrim=end_pts={end_pts},ashowinfo'
        result = self._audio_from(self.cursor, filters, '-ac', '1', *codec, 'pipe:1')
        times = re.findall(rb'pts:(\d+) .*?nb_samples:(\d+)', result.stderr)
        if not times: return []
        first = int(times[0][0]); end = sum(map(int, times[-1]))
        data = result.stdout
        if self.wav:
            # FFmpeg cannot finalize a WAV header on a non-seekable pipe.
            buf = io.BytesIO()
            with wave.open(buf, 'wb') as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(hz)
                wav.writeframes(data)
            data = buf.getvalue()
        block = {'type': 'input_audio', 'input_audio': {
            'format': 'wav' if self.wav else 'opus', 'data': base64.b64encode(data).decode('ascii')}}
        self.cursor = end
        return [_text(f'audio {first/hz:.3f}–{end/hz:.3f}s'), block]

    def _video(self, *, probe=False):
        # Overwrite one temporary image, not the TS. Preserve the native video PTS.
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'last.jpg'
            small = Path(tmp) / 'preview.rgb'
            result = self._run(['-sseof', '-2'], '-map', '0:v:0', '-vf',
                               'settb=AVTB,showinfo=checksum=0',
                               '-fps_mode', 'passthrough', '-q:v', '3', '-update', '1', str(image),
                               '-map', '0:v:0', '-vf', 'scale=160:90', '-pix_fmt', 'rgb24',
                               '-c:v', 'rawvideo', '-threads', '1', '-f', 'image2', '-update', '1', str(small))
            times = re.findall(rb'\bpts:\s*(\d+)\s+pts_time:', result.stderr)
            if not times or int(times[-1]) <= self.frame: return False if probe else []
            pts = int(times[-1])
            label = f'{self.source} {pts/1e6:.3f}s'
            # Compare to the last delivered image, not the last sample: small edits accumulate.
            preview = small.read_bytes()
            if self.last_sent is not None:
                # Absolute RGB changes; tolerate encoder noise without requiring Pillow.
                changes = [abs(a - b) for a, b in zip(preview, self.last_sent)]
                if sum(c >= 16 for c in changes) < 12 and sum(c >= 6 for c in changes) < 192:
                    if probe: return False
                    self.frame = pts
                    return [_text(f'{label} 无变化')]
            if probe: return True
            block = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg',
                                             'data': base64.b64encode(image.read_bytes()).decode('ascii')}}
            self.frame, self.last_sent = pts, preview
            return [_text(label), block]

    def wait_for_change(self, proc, audio, interrupted):
        # Local probe state only: read() still gets every sample, including silence.
        scan = self.cursor
        last_sound = deadline = None
        while proc.poll() is None and not interrupted():
            now = time.monotonic()
            if deadline is not None and now >= deadline: return
            if self.path.exists() and self.path.stat().st_size:
                if audio:
                    for scan, loud in self._levels(scan):
                        if loud: last_sound = scan
                if last_sound is not None:
                    # Start of last loud block + 100 ms block + 300 ms quiet.
                    if scan - last_sound >= AUDIO_HZ * 4 // 10: return
                    if deadline is None: deadline = now + 5
                elif self._video(probe=True):
                    return
            # Deduct probe time and wake immediately on recorder exit.
            wake = min(now + 0.5, deadline) if deadline is not None else now + 0.5
            try: proc.wait(timeout=max(0, wake - time.monotonic()))
            except subprocess.TimeoutExpired: pass

    def read(self, audio=True):
        if not self.path.exists() or not self.path.stat().st_size: return []
        blocks = []
        for extract in ([self._audio, self._video] if audio else [self._video]):
            try:
                blocks.extend(extract())
            except (OSError, subprocess.SubprocessError) as exc:
                source = self.source if extract == self._video else 'audio'
                blocks.append(_text(f'{source} unavailable: {type(exc).__name__}'))
        return blocks
