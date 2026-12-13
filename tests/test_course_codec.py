from tests import isolation
import contextlib
from fractions import Fraction
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import wave
from unittest.mock import patch

import av
import numpy as np

from sonalore_app.course_codec import _codec_worker, run_codec
from sonalore_app.course_download import RATE, stream_audio
from sonalore_app.smartclass import SmartClassError


def local_codec_worker(connection, request):
    from sonalore_app import course_download
    @contextlib.contextmanager
    def local_media(url, stop):
        with open(request['sources'][0]['test_path'], 'rb') as stream:
            yield stream
    course_download.parallel_media = local_media
    _codec_worker(connection, request)


def stalled_worker(connection, request):
    time.sleep(60)


def crashed_worker(connection, request):
    os._exit(7)


class ReplayCodecTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'audio.wav'
        self.pcm = b'\x01\x00' * (100 * 16000)
        with wave.open(str(self.path), 'wb') as audio:
            audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(16000)
            audio.writeframes(self.pcm)
        self.sources = [dict(url='https://njuptvod7.smartclass.cn:8010/test.mp4',
            duration=100, video_id='test', segment_id=1, title='test', start='2026-01-01',
            test_path=str(self.path))]
        self.before = {p.pid for p in multiprocessing.active_children()}

    def tearDown(self):
        self.assertEqual({p.pid for p in multiprocessing.active_children()} - self.before, set())

    def aac_with_gap(self, gap_samples, gap_frame, frames=3300):
        # Encode a continuous tone. Only the timestamps jump, so any silence
        # in the decoded PCM must come from the streaming decoder.
        path = self.path.with_suffix('.m4a')
        rate = 44100
        with av.open(str(path), 'w', format='mp4') as container:
            stream = container.add_stream('aac', rate=rate)
            stream.layout = 'mono'
            tone = np.sin(np.arange(1024) * (2 * np.pi / 64)).astype('float32') * .5
            for index in range(frames):
                frame = av.AudioFrame.from_ndarray(tone[None, :], format='fltp', layout='mono')
                frame.sample_rate = rate
                frame.time_base = Fraction(1, rate)
                frame.pts = index * 1024 + (gap_samples if index >= gap_frame else 0)
                container.mux(stream.encode(frame))
            container.mux(stream.encode())
        duration = (frames * 1024 + gap_samples) / rate
        self.sources[0].update(test_path=str(path), duration=duration)
        return duration

    def test_small_aac_timestamp_gap_is_silent_and_counted_once_after_seek(self):
        # 1918 samples at 44.1 kHz correspond to the observed 696-sample gap.
        duration = self.aac_with_gap(gap_samples=1918, gap_frame=3200)
        chunks, resumed = [], []
        with patch('sonalore_app.course_codec._codec_worker', local_codec_worker):
            result = stream_audio(self.sources, lambda raw, cursor: chunks.append((raw, cursor)))
            first, checkpoint = chunks[0]
            self.assertEqual(checkpoint, {'source': 0, 'samples': len(first) // 2})
            stream_audio(self.sources, lambda raw, cursor: resumed.append(raw), resume=checkpoint)
        full = b''.join(raw for raw, _ in chunks)
        self.assertEqual(result[0]['duration_seconds'], len(full) / (2 * RATE))
        self.assertAlmostEqual(result[0]['duration_seconds'], duration, delta=.001)
        gap_position = round(3200 * 1024 * RATE / 44100)
        for raw in (full, first + b''.join(resumed)):
            pcm = np.frombuffer(raw, dtype='<i2')
            self.assertAlmostEqual(len(pcm), len(full) // 2, delta=1)
            window = pcm[gap_position - 100:gap_position + 796]
            # Allow one sample of resampler rounding after the seek.
            silence = np.diff(np.flatnonzero(window)) - 1
            self.assertAlmostEqual(silence.max(), 696, delta=1)

    def test_large_aac_timestamp_gap_stops_before_emitting_a_chunk(self):
        self.aac_with_gap(gap_samples=2 * 44100, gap_frame=100, frames=200)
        with patch('sonalore_app.course_codec._codec_worker', local_codec_worker):
            with self.assertRaisesRegex(SmartClassError, '媒体时间戳不连续'):
                stream_audio(self.sources, lambda *_: self.fail('unexpected audio checkpoint'))

    def test_checkpoint_inside_one_second_gap_only_pads_remaining_silence_on_resume(self):
        self.aac_with_gap(gap_samples=44100, gap_frame=2400)
        chunks, resumed = [], []
        with patch('sonalore_app.course_codec._codec_worker', local_codec_worker):
            stream_audio(self.sources, lambda raw, cursor: chunks.append((raw, cursor)))
            first, checkpoint = chunks[0]
            gap_start = round(2400 * 1024 * RATE / 44100)
            self.assertLess(gap_start, checkpoint['samples'])
            self.assertLess(checkpoint['samples'], gap_start + RATE)
            stream_audio(self.sources, lambda raw, cursor: resumed.append(raw), resume=checkpoint)
        self.assertEqual(len(first), 2 * checkpoint['samples'])
        tail = np.frombuffer(chunks[1][0], dtype='<i2')
        recovered = np.frombuffer(b''.join(resumed), dtype='<i2')
        self.assertAlmostEqual(len(recovered), len(tail), delta=1)
        self.assertAlmostEqual(np.flatnonzero(recovered)[0], np.flatnonzero(tail)[0], delta=1)

    def test_real_codec_checkpoint_and_resume_are_sample_exact(self):
        chunks, resumed, progress = [], [], []
        with patch('sonalore_app.course_codec._codec_worker', local_codec_worker):
            result = run_codec('stream', self.sources, on_chunk=lambda raw, cursor: chunks.append((raw, cursor)),
                               progress=lambda *values: progress.append(values))
            run_codec('stream', self.sources, on_chunk=lambda raw, cursor: resumed.append(raw), resume=chunks[0][1])
        self.assertEqual(b''.join(raw for raw, _ in chunks), self.pcm)
        self.assertEqual(chunks[0][0] + b''.join(resumed), self.pcm)
        self.assertEqual(result[0]['duration_seconds'], 100)
        self.assertTrue(progress)

    def test_callback_failure_reaps_worker_without_acknowledging_chunk(self):
        def fail(raw, cursor):
            raise ValueError('checkpoint write failed')
        with patch('sonalore_app.course_codec._codec_worker', local_codec_worker):
            with self.assertRaisesRegex(ValueError, 'checkpoint'):
                run_codec('stream', self.sources, on_chunk=fail)

    def test_stop_interrupts_blocked_network_decoder(self):
        stop = threading.Event()
        timer = threading.Timer(.3, stop.set)
        timer.start()
        started = time.monotonic()
        try:
            with patch('sonalore_app.course_codec._codec_worker', stalled_worker):
                with self.assertRaises(SmartClassError):
                    run_codec('stream', self.sources, stop=stop)
        finally:
            timer.cancel();timer.join()
        self.assertLess(time.monotonic() - started, 4)

    def test_worker_crash_does_not_hang(self):
        with patch('sonalore_app.course_codec._codec_worker', crashed_worker):
            with self.assertRaises(SmartClassError):
                run_codec('stream', self.sources)

    def test_pre_stopped_task_never_spawns(self):
        stop = threading.Event();stop.set()
        with patch('sonalore_app.course_codec.mp.get_context') as context:
            with self.assertRaises(SmartClassError):
                run_codec('stream', self.sources, stop=stop)
            context.assert_not_called()
