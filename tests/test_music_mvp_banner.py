import time
import threading
import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest

from app.logic.music_mvp_visual import MvpBannerMatcher, MvpVisualMonitor, mvp_banner_region
from app.logic.music_box_events import MusicEventEngine

import test_music_finish_before_switch as base
from test_music_spectator_mvp import packet, SELF, OTHER


class BannerMonitor(QObject):
    detected = Signal(object, float)
    diagnostic = Signal(str, dict)
    def start(self): pass
    def stop(self): pass
    def set_context(self, key, name, active, received_at):
        self.context = (key, name, active, received_at)


class MvpBannerPlaybackTests(unittest.TestCase):
    assign = base.FinishBeforeSwitchTests.assign
    names = base.FinishBeforeSwitchTests.names

    def setUp(self):
        self.banner = BannerMonitor()
        with patch('app.logic.music_box_controller.MvpVisualMonitor', return_value=self.banner):
            base.FinishBeforeSwitchTests.setUp(self)
        self.assign('round_won', protected=False)
        self.assign('mvp', protected=False)
        state = packet()
        state['player']['name'] = '测试玩家'
        self.controller.process_gsi(state)
        self.controller.process_gsi(packet(health=0))
        self.controller.process_gsi(packet(player=OTHER))
        self.controller.process_gsi(packet('over', player=OTHER, winner='CT'))
        self.key = ('de_dust2', 4, SELF, '测试玩家')

    def test_banner_plays_mvp_during_round_end_before_local_stats_return(self):
        self.assertEqual(self.names(), ['round_won'])
        self.banner.detected.emit(self.key, time.monotonic())
        self.assertEqual(self.names(), ['round_won', 'mvp'])

    def test_respawn_counter_does_not_replay_mvp_already_confirmed_from_banner(self):
        self.banner.detected.emit(self.key, time.monotonic())
        self.controller.process_gsi(packet('freezetime', mvps=3, round_number=5))
        self.assertEqual(self.names(), ['round_won', 'mvp', 'freeze_time'])

    def test_repeated_banner_confirmation_does_not_restart_mvp(self):
        self.banner.detected.emit(self.key, time.monotonic())
        self.banner.detected.emit(self.key, time.monotonic())
        self.assertEqual(self.names(), ['round_won', 'mvp'])

    def test_banner_keeps_existing_complete_win_playback_option(self):
        self.controller.stop(); self.player.calls.clear()
        self.assign('round_won', protected=True)
        self.controller._play_cue(self.controller.engine.current_cue)
        self.banner.detected.emit(self.key, time.monotonic())
        self.assertEqual(self.names(), ['round_won'])
        self.player.finished.emit()
        self.assertEqual(self.names(), ['round_won', 'mvp'])

    def test_old_banner_after_new_round_is_ignored(self):
        self.controller.process_gsi(packet('freezetime', round_number=5))
        self.banner.detected.emit(self.key, time.monotonic())
        self.assertEqual(self.names(), ['round_won', 'freeze_time'])

    def test_stale_capture_is_ignored(self):
        self.banner.detected.emit(self.key, time.monotonic()-5)
        self.assertEqual(self.names(), ['round_won'])

    def test_gsi_award_before_banner_does_not_play_a_second_mvp(self):
        self.controller.process_gsi(packet('over', mvps=3, winner='CT'))
        self.banner.detected.emit(self.key, time.monotonic())
        self.assertEqual(self.names(), ['round_won', 'mvp'])

    def test_dead_player_with_present_but_unchanged_stats_can_use_banner(self):
        self.controller.process_gsi(packet('over', activity='spectating', winner='CT'))
        self.banner.detected.emit(self.key, time.monotonic())
        self.assertEqual(self.names(), ['round_won', 'mvp'])

    def test_t_explosion_override_still_replaces_visual_mvp_and_late_counter(self):
        self.controller.stop(); self.controller.engine.reset(); self.player.calls.clear()
        self.controller.library.assign(self.kit['id'], 'bomb_ten_seconds',
            [{'path': str(self.audio), 'name': 'warning', 'start': 0, 'duration': 12, 'loop': False}],
            {'finish_before_switch': True, 't_round_end_override': True})
        self.controller.reload_library()
        def terrorist(state):
            state['player']['team'] = 'T'
            return state
        state = terrorist(packet()); state['player']['name'] = '测试玩家'
        self.controller.process_gsi(state)
        state = terrorist(packet()); state['bomb'] = {'state': 'planted', 'countdown': '9'}
        self.controller.process_gsi(state)
        state = terrorist(packet('over', player=OTHER, winner='T')); state['round']['bomb'] = 'exploded'
        self.controller.process_gsi(state)
        self.banner.detected.emit(self.key, time.monotonic())
        self.controller.process_gsi(terrorist(packet('freezetime', mvps=3, round_number=5)))
        self.player.finished.emit()
        self.assertEqual(self.names(), ['warning', 'freeze_time'])


class MvpBannerMatcherTests(unittest.TestCase):
    def setUp(self):
        self.matcher = MvpBannerMatcher('测试玩家')

    def test_tag_and_exact_name_in_one_frame_confirm_once(self):
        lines = ['回合王牌 MVP', '测 试 玩 家', 'Artist - Song']
        self.assertTrue(self.matcher.observe(lines, 100.))
        self.assertFalse(self.matcher.observe(lines, 100.2))
        self.assertFalse(self.matcher.observe(lines, 100.4))

    def test_sparse_valid_pair_does_not_wait_for_a_second_successful_read(self):
        observations = [([], 100.), (['回 合 + 牌 MVP', '测试玩家'], 100.2),
                        ([], 101.1), (['回0+胆習卯', '测试玩家'], 101.4)]
        self.assertEqual([self.matcher.observe(lines, now) for lines, now in observations],
                         [False, True, False, False])

    def test_other_player_and_partial_name_are_not_our_mvp(self):
        for name in ('其他玩家', '测试玩家2', '战队测试玩家', '测试'):
            with self.subTest(name=name):
                self.assertFalse(self.matcher.observe(['ROUND MVP', name], 100.))
                self.assertFalse(self.matcher.observe(['ROUND MVP', name], 100.2))

    def test_name_without_mvp_label_never_triggers(self):
        self.assertFalse(self.matcher.observe(['测试玩家'], 100.))
        self.assertFalse(self.matcher.observe(['测试玩家'], 100.2))

    def test_music_title_below_name_is_not_an_mvp_label(self):
        lines = ['测试玩家', 'MVP']
        self.assertFalse(self.matcher.observe(lines, 100.))
        self.assertFalse(self.matcher.observe(lines, 100.2))

    def test_our_name_below_another_winner_does_not_count_as_our_mvp(self):
        lines = ['ROUND MVP', '其他玩家', '测试玩家']
        self.assertFalse(self.matcher.observe(lines, 100.))
        self.assertFalse(self.matcher.observe(lines, 100.2))

    def test_old_marker_cannot_confirm_later_unrelated_text(self):
        self.assertFalse(self.matcher.observe(['MVP'], 100.))
        self.assertFalse(self.matcher.observe(['测试玩家'], 102.))

    def test_own_name_is_cached_even_if_match_statistics_are_temporarily_missing(self):
        engine = MusicEventEngine()
        state = packet(); state['player']['name'] = '测试玩家'
        del state['player']['match_stats']
        engine.process(state)
        self.assertEqual(engine.local_name, '测试玩家')


class MvpMonitorWorkerTests(unittest.TestCase):
    def setUp(self):
        self.captures, self.detections = [], []
        self.foreground = True
        owner = self
        class Tracker:
            def foreground_game(self): return 1 if owner.foreground else None
            def client_geometry(self, hwnd): return (40, 80, 2560, 1440)
        class Source:
            closed = False
            def grab(self, region):
                owner.captures.append(region)
                image = QImage(160, 32, QImage.Format_ARGB32); image.fill(0xffffffff)
                return image
            def close(self): self.closed = True
        class Reader:
            closed = False
            calls = 0
            def read_lines(self, image):
                self.calls += 1
                return owner.read_lines()
            def close(self): self.closed = True
        self.source, self.reader = Source(), Reader()
        self.read_lines = lambda: ['ROUND MVP', '测试玩家']
        self.monitor = MvpVisualMonitor(source_factory=lambda: self.source,
            tracker_factory=Tracker, reader_factory=lambda: self.reader)
        self.monitor.detected.connect(lambda key, observed: self.detections.append(key))
        self.addCleanup(self.monitor.stop)

    def wait_for(self, predicate, seconds=1.):
        deadline = time.monotonic()+seconds
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(predicate())

    def arm(self):
        self.monitor.set_context(('map', 1), '测试玩家', True, time.monotonic())
        self.monitor.start()

    def test_real_worker_confirms_once_and_releases_native_resources(self):
        self.arm()
        self.wait_for(lambda: bool(self.detections))
        QTest.qWait(60)
        self.assertEqual(self.detections, [('map', 1)])
        self.assertTrue(self.monitor.stop())
        self.assertTrue(self.source.closed)
        self.assertTrue(self.reader.closed)

    def test_inactive_context_does_not_capture(self):
        self.monitor.set_context(('map', 1), '测试玩家', False, time.monotonic())
        self.monitor.start(); QTest.qWait(80)
        self.assertEqual(self.captures, [])

    def test_background_game_does_not_capture(self):
        self.foreground = False
        self.arm(); QTest.qWait(80)
        self.assertEqual(self.captures, [])

    def test_cleared_context_discards_inflight_ocr_result(self):
        entered, release = threading.Event(), threading.Event()
        def read():
            if self.reader.calls == 1:
                entered.set(); release.wait(1)
            return ['MVP', '测试玩家']
        self.read_lines = read
        self.arm()
        self.wait_for(entered.is_set)
        self.monitor.set_context(('map', 2), '测试玩家', False, time.monotonic())
        release.set()
        self.wait_for(lambda: self.source.closed)
        self.assertEqual(self.detections, [])

    def test_unrecognized_banner_has_a_fixed_read_budget(self):
        self.read_lines = lambda: []
        with patch('app.logic.music_mvp_visual.MAX_READS', 3), patch('app.logic.music_mvp_visual.READ_INTERVAL', .01):
            self.arm()
            self.wait_for(lambda: self.reader.calls >= 3)
            QTest.qWait(100)
            self.assertEqual(self.reader.calls, 3)
            self.assertEqual(self.detections, [])
            self.monitor.stop()

    def block_first_read(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def read():
            if self.reader.calls == 1:
                entered.set(); release.wait(10)
            return ['MVP', '测试玩家']
        self.read_lines = read
        self.arm()
        self.wait_for(entered.is_set)
        return release

    def test_reenable_after_slow_stop_restarts_when_old_reader_exits(self):
        release = self.block_first_read()
        self.assertFalse(self.monitor.stop())
        self.monitor.set_context(('map', 2), '测试玩家', True, time.monotonic())
        self.monitor.start()
        release.set()
        self.wait_for(lambda: bool(self.detections), seconds=1.5)
        self.assertEqual(self.detections, [('map', 2)])

    def test_shutdown_cancels_pending_restart_during_slow_ocr(self):
        release = self.block_first_read()
        self.assertFalse(self.monitor.stop())
        self.monitor.start()
        self.assertFalse(self.monitor.stop())
        release.set()
        self.wait_for(lambda: not self.monitor._thread or not self.monitor._thread.is_alive())
        self.assertEqual(self.reader.calls, 1)
        self.assertEqual(self.detections, [])

    def test_region_stays_inside_small_and_large_game_windows(self):
        for width, height in ((720, 480), (1440, 900), (1920, 1080), (3840, 2160)):
            with self.subTest(size=(width, height)):
                x, y, w, h = mvp_banner_region((83, 61, width, height))
                self.assertGreaterEqual(x, 83); self.assertGreaterEqual(y, 61)
                self.assertLessEqual(x+w, 83+width); self.assertLessEqual(y+h, 61+height)
                self.assertGreater(w, 0); self.assertGreater(h, 0)


if __name__ == '__main__':
    unittest.main()
