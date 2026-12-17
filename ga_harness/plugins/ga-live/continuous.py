"""Run-local GA Live control plane. No model, FFmpeg or tool runs under its lock."""
from __future__ import annotations

import threading
from collections import deque
from types import SimpleNamespace

from .reader import _text


class Controller:
    """Coalesce vision, retain speech in order and invalidate stale dispatches.

    The agent consumes a snapshot before chat. New user input after that point
    invalidates ALL remaining calls in that plan, not the tool already running.
    Only typed text and transcribed speech count as input: a raw audio segment
    may be room noise or the tail of the same sentence, and an open microphone
    produces one almost every turn, so it wakes the agent but cancels nothing.
    ga-steer owns text delivery and history; never copy the user's text here.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.listening = True
        self.speech = deque(maxlen=8)
        self.dropped = False
        self.spoken = False  # undelivered transcribed speech
        self.frame = None
        self.errors = {}
        self.finished = threading.Event()
        self.text_pending = False
        self.closed = False

    def publish(self, channel, blocks, *, failed=False, spoken=False):
        with self.lock:
            # A backend that cannot consume audio must not be woken by it or
            # have pending tool calls invalidated by undeliverable speech.
            if self.closed or (channel == 'audio' and not self.listening):
                return
            if failed:
                # Repeated decoder/provider failures must not spin idle turns.
                if channel in self.errors:
                    return
                self.errors[channel] = blocks
            elif channel == 'audio':
                self.errors.pop(channel, None)
                self.dropped |= len(self.speech) == self.speech.maxlen
                self.speech.append(blocks)
                self.spoken |= spoken
            else:
                self.errors.pop(channel, None)
                self.frame = blocks
            self.ready.set()

    def steer(self, pending):
        # A text arriving between turn_end and llm_before is NOT in this
        # prompt. Only the original steering queue can acknowledge delivery.
        with self.lock:
            if not self.closed:
                self.text_pending = pending
                if pending:
                    self.ready.set()

    def take(self, *, listen=True):
        with self.lock:
            if self.closed:
                return []
            # Backend capabilities are known only at chat time, and can change.
            self.listening = listen
            if not listen:
                self.speech.clear()
                self.dropped = False
                self.errors.pop('audio', None)
            if not self.text_pending and not self.finished.is_set():
                self.ready.clear()
            blocks = [_text('older speech omitted: backlog')] if self.dropped else []
            self.dropped = False
            self.spoken = False
            while self.speech:
                blocks.extend(self.speech.popleft())
            if self.frame:
                blocks.extend(self.frame)
                self.frame = None
            for channel, error in self.errors.items():
                blocks.extend(error)
                self.errors[channel] = []
            return blocks

    def start(self, handler, reader, proc, done, vision_model, speech_model, *, audio_enabled):
        """One producer per channel. A slow model never stalls the other channel or chat."""
        from .routing import _observe as observe

        channels = [('video', vision_model)]
        # As with video, an empty model means direct delivery, not a disabled source.
        if audio_enabled:
            channels.append(('audio', speech_model))
        self.remaining = len(channels)

        def stopped():
            return done.is_set() or handler.code_stop_signal

        def pump(channel, model):
            audio = channel == 'audio'
            try:
                while not stopped():
                    final = proc.poll() is not None
                    delay = 0.25 if audio else 0.75
                    try:
                        blocks = []
                        if reader.path.exists() and reader.path.stat().st_size:
                            blocks = reader.speech(final=final) if audio else reader._video()
                        if stopped():
                            return
                        # Ignore unchanged-frame notices; they must not wake the agent.
                        if blocks and blocks[-1]['type'] in ('image', 'input_audio'):
                            if model:
                                text = observe(model, blocks[-1])
                                if audio and text.casefold() == '[inaudible]':
                                    continue
                                label = 'transcript' if audio else 'visual observation'
                                blocks[-1] = {'type': 'text', 'text': f'[Live {label}]\n{text}'}
                            if not stopped():
                                self.publish(channel, blocks, spoken=audio and bool(model))
                            # Drain complete utterances in order, including the last at EOF.
                            if audio:
                                continue
                    except Exception:
                        # No provider details, media fallback or tight retry loop.
                        if not stopped():
                            self.publish(channel, [_text(f'{channel} unavailable; check source and model')], failed=True)
                        delay = 2
                    if final or done.wait(delay):
                        return
            finally:
                with self.lock:
                    self.remaining -= 1
                    if not self.remaining:
                        self.finished.set()
                        self.ready.set()

        for channel, model in channels:
            threading.Thread(target=pump, args=(channel, model), daemon=True,
                             name=f'ga_live_{channel}').start()

    def guard(self, handler):
        original = handler.dispatch
        local = 'dispatch' in vars(handler)

        def dispatch(tool_name, *args, **kwargs):
            with self.lock:
                skip = (self.text_pending or self.spoken) and not self.closed and tool_name != 'no_tool'
            if skip:
                # GA consumes a generator's return value as a StepOutcome. Keep
                # one result per call ID, even for a whole cancelled batch.
                return SimpleNamespace(data='[Live] Not executed: newer user input.',
                                       next_prompt='[Live] Replan with the latest input.', should_exit=False)
            return (yield from original(tool_name, *args, **kwargs))

        handler.dispatch = dispatch
        handler._gah_live_steer = self.steer

        def restore():
            with self.lock:
                self.closed = True
                self.ready.set()
                self.frame = None
                self.speech.clear()
                self.errors.clear()
            if getattr(handler, '_gah_live_steer', None) == self.steer:
                del handler._gah_live_steer
            if getattr(handler, 'dispatch', None) is dispatch:
                if local:
                    handler.dispatch = original
                else:
                    del handler.dispatch

        return restore
