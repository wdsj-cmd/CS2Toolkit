"""Bounded round-end banner checks when spectating hides our GSI statistics."""
import ctypes
import re
import threading
import time
import unicodedata

from PySide6.QtCore import QObject, Qt, Signal

from .flash_background import BufferedDesktopFrameSource
from .game_window import GameWindowTracker
from .music_round_clock import WindowsClockReader

MAX_READS = 12
READ_WINDOW = 3.
READ_INTERVAL = .2


def mvp_banner_region(geometry):
    x, y, width, height = geometry
    size = min(width, max(1, round(height*.8)))
    return x+(width-size)//2, y+round(height*.25), size, max(1, round(height*.13))


def _text(value):
    return ''.join(c for c in unicodedata.normalize('NFKC', str(value)).casefold()
                   if not c.isspace() and unicodedata.category(c) != 'Cf')


def _mvp_label(text):
    return (text.startswith(('回合王牌', '最有价值选手', '最有价值玩家'))
            or text == 'roundmvp' or bool(re.search(r'(?<![a-z0-9])mvp(?![a-z0-9])', text)))


class MvpBannerMatcher:
    def __init__(self, expected_name):
        self.name = _text(expected_name)
        self.marker_at = self.last_name_at = None
        self.hits = 0
        self.fired = False

    def observe(self, lines, now):
        if self.fired or not self.name:
            return False
        lines = [_text(line) for line in lines]
        names = [i for i, line in enumerate(lines) if line == self.name]
        paired = any(name == i+1 for i, line in enumerate(lines) if _mvp_label(line) for name in names)
        if paired:
            self.marker_at = now
        if not names or self.marker_at is None or not 0 <= now-self.marker_at <= .75:
            self.hits = 0
            return False
        if self.last_name_at is None or not 0 <= now-self.last_name_at <= .75:
            self.hits = 0
        self.last_name_at = now
        self.hits += 1
        if self.hits >= 2:
            self.fired = True
            return True
        return False


class MvpVisualMonitor(QObject):
    detected = Signal(object, float)
    diagnostic = Signal(str, dict)

    def __init__(self, parent=None, source_factory=None, tracker_factory=None, reader_factory=None):
        super().__init__(parent)
        self.source_factory = source_factory or BufferedDesktopFrameSource
        self.tracker_factory = tracker_factory or GameWindowTracker
        self.reader_factory = reader_factory or (lambda: WindowsClockReader(language='zh-Hans-CN', scale=1))
        self._lock = threading.Lock()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread = None
        self._restart_pending = False
        self._context = None
        self._generation = 0

    def set_context(self, key, name, active, received_at):
        signature = (key, name) if active and name and received_at is not None else None
        with self._lock:
            if signature == (self._context[1:3] if self._context else None):
                return
            self._generation += 1
            now = time.monotonic()
            self._context = (self._generation, key, name, now) if signature and 0 <= now-received_at <= 3 else None
        self._wake.set()

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                if self._stop.is_set():
                    self._restart_pending = True
                return
            self._spawn_worker()

    def _spawn_worker(self):
        # Caller holds the lifecycle/context lock. Old capture resources have
        # already been released before a deferred restart reaches this point.
        self._restart_pending = False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='CS2Toolkit-MVP-HUD', daemon=True)
        self._thread.start()

    def stop(self):
        with self._lock:
            self._restart_pending = False
            self._stop.set()
            thread = self._thread
        self._wake.set()
        if thread:
            thread.join(1)
            if thread.is_alive():
                return False
        with self._lock:
            if self._thread is thread:
                self._thread = None
        return True

    def _report(self, details):
        if not self._stop.is_set():
            try:
                self.diagnostic.emit('music_mvp_detection', details)
            except RuntimeError:
                pass  # A slow read can finish after its Qt owner was closed.

    def _run(self):
        source = reader = None
        generation = None
        reads = 0
        finished = False
        try:
            try:
                ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            except (OSError, AttributeError):
                pass
            tracker = self.tracker_factory()
            while not self._stop.is_set():
                with self._lock:
                    context = self._context
                if context and context[0] != generation:
                    generation = context[0]
                    matcher = MvpBannerMatcher(context[2])
                    reads, finished = 0, False
                expired = not context or time.monotonic()-context[3] > READ_WINDOW
                if expired or reads >= MAX_READS or finished:
                    if context and not finished:
                        self._report({'confirmed': False, 'reads': reads,
                            'name_seen': matcher.last_name_at is not None, 'marker_seen': matcher.marker_at is not None})
                        finished = True
                    if source is not None:
                        source.close(); source = None
                    self._wake.wait(.25); self._wake.clear()
                    continue
                hwnd = tracker.foreground_game()
                geometry = tracker.client_geometry(hwnd) if hwnd else None
                if geometry:
                    try:
                        if source is None:
                            source = self.source_factory()
                        if reader is None:
                            reader = self.reader_factory()
                        captured_at = time.monotonic()
                        image = source.grab(mvp_banner_region(geometry))
                        if image is not None and not image.isNull():
                            reader.scale = max(1, min(4, round(1440/geometry[3])))
                            if image.width()*reader.scale > 2048:
                                image = image.scaledToWidth(2048//reader.scale, Qt.SmoothTransformation)
                            reads += 1
                            lines = reader.read_lines(image)
                            matched = matcher.observe(lines, time.monotonic())
                            with self._lock:
                                valid = self._context == context and not self._stop.is_set()
                            if matched and valid and time.monotonic()-context[3] <= READ_WINDOW:
                                self.detected.emit(context[1], captured_at)
                                self._report({'confirmed': True, 'reads': reads})
                                finished = True
                    except Exception as exc:
                        self._report({'confirmed': False, 'error': type(exc).__name__})
                        finished = True
                self._wake.wait(READ_INTERVAL); self._wake.clear()
        except Exception as exc:
            self._report({'confirmed': False, 'error': type(exc).__name__})
        finally:
            for resource in (source, reader):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception as exc:
                        self._report({'confirmed': False, 'error': type(exc).__name__})
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                    if self._restart_pending:
                        self._spawn_worker()
