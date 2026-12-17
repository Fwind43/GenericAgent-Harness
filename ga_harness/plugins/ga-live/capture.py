# Adapted from lsdefine/GenericAgent, plugins/ga_live (MIT, see LICENSE.GenericAgent).
"""Capture in the worker's own FFmpeg child process; no Python recorder subprocess."""
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def ffmpeg():
    if exe := shutil.which('ffmpeg'):
        return exe
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError('Install FFmpeg with libx264 and libopus or install imageio-ffmpeg') from exc


def devices(exe):
    # List only: FFmpeg prints inputs to stderr and exits non-zero without recording.
    source = ['avfoundation', '-i', ''] if sys.platform == 'darwin' else ['dshow', '-i', 'dummy']
    result = subprocess.run([exe, '-hide_banner', '-list_devices', 'true', '-f', *source],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=8, creationflags=NO_WINDOW)
    return result.stderr.decode('utf-8', errors='replace')


def available_inputs():
    """Return only device selectors the capture backend can use, never raw FFmpeg logs."""
    audio, video = [], []
    if sys.platform == 'win32':
        for name, kind in re.findall(r'"([^"\r\n]+)"\s+\((audio|video)\)', devices(ffmpeg())):
            if ':' not in name:
                (audio if kind == 'audio' else video).append(name)
    elif sys.platform == 'darwin':
        target = None
        for line in devices(ffmpeg()).splitlines():
            if 'AVFoundation video devices:' in line:
                target = video
            elif 'AVFoundation audio devices:' in line:
                target = audio
            elif target is not None and (match := re.search(r'\[\d+\]\s+(.+)$', line)):
                name = match[1].strip()
                if ':' not in name and not re.match(r'([+-]?\d|Capture screen |none|default)', name):
                    target.append(name)
    elif sys.platform.startswith('linux'):
        video = sorted(str(p) for p in Path('/dev').glob('video[0-9]*') if re.fullmatch('video[0-9]+', p.name))
        if pactl := shutil.which('pactl'):
            result = subprocess.run([pactl, 'list', 'short', 'sources'], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=5, check=True)
            for line in result.stdout.decode('utf-8', 'replace').splitlines():
                fields = line.split('\t')
                if len(fields) > 1 and not fields[1].endswith('.monitor'):
                    audio.append(fields[1])
    else:
        raise RuntimeError(f'Unsupported platform: {sys.platform}')
    # A repeated friendly name cannot identify one specific device.
    return {'audio': [n for n in audio if audio.count(n) == 1 and n not in ('default', 'none')],
            'video': [n for n in video if video.count(n) == 1 and n not in ('screen', 'camera')]}



def resolve_audio(exe, audio, demo):
    if demo or sys.platform != 'win32' or audio != 'default':
        return audio
    names = re.findall(r'"([^"\r\n]+)"\s+\(audio\)', devices(exe))
    if not names:
        raise RuntimeError('No DirectShow audio input found. Set audio=none to record video only.')
    return next((n for n in names if re.search(r'microphone|麦克风', n, re.I)), names[0])


def inputs(exe, fps, audio, demo, source='screen'):
    if not source.strip() or (demo and source != 'screen'):
        raise ValueError('Specify a video source or --demo, not both')
    if demo:
        video = ['-re', '-f', 'lavfi', '-i', f'testsrc2=size=640x360:rate={fps}']
        sound = ['-re', '-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000']
    elif sys.platform == 'darwin':
        # Keep both tracks on one capture clock. Use FFmpeg 9.1+ for the AVFoundation buffer fix.
        if source != 'screen':
            # AVFoundation accepts screen indices as cameras and ':' starts the audio selector.
            if ':' in source or re.match(r'\s*([+-]?\d|Capture screen |none|default)', source):
                raise ValueError('Use --video camera or an AVFoundation camera name from --list')
            name = 'default' if source == 'camera' else source
            return ['-f', 'avfoundation', '-framerate', '30', '-pixel_format', 'nv12', '-i', f'{name}:{audio}']
        return ['-f', 'avfoundation', '-framerate', fps, '-capture_cursor', '1',
                '-pixel_format', 'uyvy422', '-i', f'Capture screen 0:{audio}']
    elif sys.platform == 'win32':
        if source != 'screen':
            if source == 'camera':
                listing = devices(exe)
                first = re.search(r'"([^"\n]+)" \(video\)', listing)
                if not first: raise ValueError('No DirectShow camera found')
                source = first[1]
            if ':' in source: raise ValueError('Use a DirectShow camera name without colons')
            video = ['-f', 'dshow', '-i', f'video={source}']
        else:
            video = ['-f', 'gdigrab', '-framerate', fps, '-i', 'desktop']
        sound = ['-f', 'dshow', '-i', f'audio={audio}']
    elif sys.platform.startswith('linux'):
        if source != 'screen':
            device = '/dev/video0' if source == 'camera' else source
            if not re.fullmatch(r'/dev/video[0-9]+', device): raise ValueError('Expected a /dev/videoN device')
            video = ['-f', 'v4l2', '-i', device]
        else:
            display = os.getenv('DISPLAY')
            if not display or os.getenv('XDG_SESSION_TYPE') == 'wayland' or os.getenv('WAYLAND_DISPLAY'):
                raise ValueError('Requires an X11 desktop; native Wayland capture is not supported')
            video = ['-f', 'x11grab', '-framerate', fps, '-i', display]
        sound = ['-f', 'pulse', '-i', audio]
    else:
        raise ValueError(f'Unsupported platform: {sys.platform}')
    return video if audio == 'none' else video + sound


AUDIO_HZ = 24000
MAX_EDGE = 1024  # Limit Live frames without reducing ordinary screenshot resolution.


def command(exe, path, audio, demo, video):
    fps = "5"
    sources = inputs(exe, fps, audio, demo, video)
    cmd = [exe, '-hide_banner', '-loglevel', 'warning', '-nostats', '-n', *sources, '-map', '0:v:0']
    if audio != 'none':
        track = '0:a:0' if sys.platform == 'darwin' and not demo else '1:a:0'
        cmd += ['-map', track, '-c:a', 'aac', '-ac', '1', '-ar', str(AUDIO_HZ), '-b:a', '40k']
    # Short GOP and immediate TS writes for readers seeking near the live edge.
    scale = (f"scale='min(iw,{MAX_EDGE})':'min(ih,{MAX_EDGE})':"
             'force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear')
    # Cameras often reject low capture rates. Drop frames before scaling instead.
    filters = scale if video == 'screen' else f'fps={fps},{scale}'
    return cmd + ['-vf', filters, '-pix_fmt', 'yuv420p',
                  '-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'zerolatency', '-crf', '23', '-g', fps,
                  '-muxdelay', '0', '-flush_packets', '1', '-f', 'mpegts', str(path.absolute())]


def error_message(path, code):
    try:
        with path.with_suffix('.log').open('rb') as log:
            log.seek(max(0, log.seek(0, os.SEEK_END) - 2048))
            tail = log.read().decode('utf-8', 'replace').strip().splitlines()[-3:]
    except OSError:
        tail = []
    return f'Recorder exited ({code}): ' + (' | '.join(tail) or 'no media written')


def stop(proc):
    try:
        proc.communicate(b'q\n' if proc.poll() is None else None, timeout=4)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
        proc.wait()
    finally:
        if proc.stdin:
            proc.stdin.close()


def launch(exe, path, audio, demo, video, *, timeout=20):
    cmd = command(exe, path, audio, demo, video)
    with path.with_suffix('.log').open('wb') as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=log, creationflags=NO_WINDOW)
    try:
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            if path.is_file() and path.stat().st_size:
                return proc
            if time.monotonic() >= deadline:
                raise RuntimeError(error_message(path, 'startup timeout'))
            time.sleep(0.08)
        raise RuntimeError(error_message(path, proc.returncode))
    except BaseException:
        stop(proc)
        raise
