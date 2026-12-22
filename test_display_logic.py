#!/usr/bin/env python3
"""Headless unit tests for pi_display_clean.py (no rgbmatrix hardware needed)."""
from datetime import datetime
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
import sys
import types

if 'flask' not in sys.modules:
    _flask = types.ModuleType('flask')
    class _DummyFlask:
        def __init__(self, *args, **kwargs):
            pass
        def route(self, *args, **kwargs):
            return lambda fn: fn
        def run(self, *args, **kwargs):
            pass
    _flask.Flask = _DummyFlask
    _flask.jsonify = lambda *a, **kw: (a, kw)
    _flask.request = types.SimpleNamespace(get_json=lambda **kw: {})
    sys.modules['flask'] = _flask
if 'flask_cors' not in sys.modules:
    _fc = types.ModuleType('flask_cors')
    _fc.CORS = lambda *a, **kw: None
    sys.modules['flask_cors'] = _fc

import pi_display_clean as pdc
import clock_agent as ca

NY = ZoneInfo('America/New_York')


class DisplayLogicTests(unittest.TestCase):
    def test_transiter_string_timestamps_and_home_matcher(self):
        cfg = pdc.default_state()['subwayPages']['home']
        now = 1_700_000_000.0
        sample = {
            'stopTimes': [
                {'trip': {'route': {'id': 'A'}}, 'headsign': 'Downtown & Brooklyn', 'departure': {'time': str(int(now + 240))}},
                {'trip': {'route': {'id': 'A'}}, 'headsign': 'Uptown', 'departure': {'time': str(int(now + 120))}},
                {'trip': {'route': {'id': 'L'}}, 'headsign': 'Brooklyn', 'departure': {'time': str(int(now + 420))}},
                {'trip': {'route': {'id': 'C'}}, 'headsign': 'Downtown', 'departure': {'time': str(int(now + 180))}},
                {'trip': {'route': {'id': 'L'}}, 'headsign': '8 Av', 'departure': {'time': str(int(now + 300))}},
                {'trip': {'route': {'id': 'A'}}, 'headsign': 'Downtown', 'departure': {'time': 'bad'}},
            ]
        }
        trains = pdc.parse_transiter_stop(sample, cfg, now_ts=now)
        self.assertEqual([(t['line'], t['minutes'], t['direction']) for t in trains], [('A', 4, 'D'), ('L', 7, 'D')])

    def test_quiet_hours_overnight_and_weekends(self):
        qh = {'enabled': True, 'start': '20:00', 'end': '07:30', 'weekdaysOnly': True}
        self.assertTrue(pdc.is_quiet_hours(qh, datetime(2026, 12, 22, 21, 0, tzinfo=NY)))   # Tue 9pm
        self.assertTrue(pdc.is_quiet_hours(qh, datetime(2026, 12, 22, 6, 30, tzinfo=NY)))   # Tue 6:30am
        self.assertFalse(pdc.is_quiet_hours(qh, datetime(2026, 12, 22, 14, 0, tzinfo=NY)))  # Tue 2pm
        self.assertTrue(pdc.is_quiet_hours(qh, datetime(2026, 12, 26, 14, 0, tzinfo=NY)))   # Sat 2pm
        self.assertFalse(pdc.is_quiet_hours({'enabled': False}, datetime(2026, 12, 22, 23, 0, tzinfo=NY)))

    def test_merge_state_clamps_values(self):
        merged = pdc.merge_state(pdc.default_state(), {
            'screen': 'invalid_screen',
            'brightness': 500,
            'rotateSeconds': 1,
            'rotateScreens': ['off', 'clock'],
            'pixelArt': {'pixels': {'1,2': '#ff00aa'}},
        })
        self.assertEqual(merged['screen'], 'subway')
        self.assertEqual(merged['brightness'], 100)
        self.assertEqual(merged['rotateSeconds'], 3)
        self.assertEqual(merged['rotateScreens'], ['clock'])
        self.assertEqual(merged['pixelArt']['pixels'], {'1,2': '#ff00aa'})

    def test_render_message_clock_and_pixel_art(self):
        mat = pdc.MemoryMatrix()
        disp = pdc.MatrixDisplay(mat)
        pdc.render_message(disp, {'text': 'HELLO\nTEST OK', 'color': '#00ff78', 'scroll': False})
        self.assertTrue(len(mat.last_canvas.pixels) > 40)

        pdc.render_clock(disp, datetime(2026, 12, 22, 15, 4, 2, tzinfo=NY))
        self.assertTrue(len(mat.last_canvas.pixels) > 30)

        pdc.render_pixel_art(disp, {'pixels': {'10,5': '#112233', 'bad': '#ffffff'}})
        self.assertEqual(mat.last_canvas.pixels.get((10, 5)), (0x11, 0x22, 0x33))
        self.assertEqual(len(mat.last_canvas.pixels), 1)

    def test_offline_subway_shows_error_dot_not_fake_trains(self):
        mat = pdc.MemoryMatrix()
        disp = pdc.MatrixDisplay(mat)
        sub = pdc.SubwayDisplay(disp, 'home')
        with patch.object(pdc, '_fetch_transiter_stop', side_effect=RuntimeError('offline')):
            ok = sub.fetch_trains(pdc.default_state()['subwayPages']['home'])
        self.assertFalse(ok)
        self.assertEqual(sub.trains, [])
        sub.render(pdc.default_state()['subwayPages']['home'])
        self.assertEqual(mat.last_canvas.pixels.get((63, 0)), (220, 40, 40))

    def test_message_expiration_and_state_file_reload(self):
        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, 'state.json')
            rp = os.path.join(td, 'runtime.json')
            with patch.object(pdc, 'STATE_PATH', sp), patch.object(pdc, 'RUNTIME_PATH', rp):
                mat = pdc.MemoryMatrix()
                disp = pdc.MatrixDisplay(mat)
                ctl = pdc.DisplayController(disp)
                pdc.atomic_write_json(sp, {
                    'screen': 'message',
                    'previousScreen': 'weather',
                    'brightness': 42,
                    'message': {'text': 'HI', 'expiresAtMs': 1000},
                })
                self.assertTrue(ctl.reload_state_file())
                self.assertEqual(mat.brightness, 42)
                scr, _ = ctl.effective_screen(now_ts=5.0)
                self.assertEqual(scr, 'weather')

    def test_feed_config_change_invalidates_fetch_timer(self):
        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, 'state.json')
            rp = os.path.join(td, 'runtime.json')
            with patch.object(pdc, 'STATE_PATH', sp), patch.object(pdc, 'RUNTIME_PATH', rp):
                mat = pdc.MemoryMatrix()
                ctl = pdc.DisplayController(pdc.MatrixDisplay(mat))
                ctl._last_fetch = {'subway': 999.0, 'weather': 999.0, 'mlb': 999.0, 'bus': 999.0}
                pdc.atomic_write_json(sp, {'mlb': {'divisionId': 201}})
                self.assertTrue(ctl.reload_state_file())
                self.assertEqual(ctl._last_fetch['mlb'], 0.0)
                self.assertEqual(ctl._last_fetch['weather'], 999.0)

    def test_clock_agent_patch_and_allowlists(self):
        self.assertIn('piwifi', ca.ALLOWED_WIFI_PROFILES)
        self.assertIn('Google-Guest-Legacy', ca.ALLOWED_WIFI_PROFILES)
        self.assertNotIn('Google', ca.ALLOWED_WIFI_PROFILES)
        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, 'state.json')
            with patch.object(ca, 'STATE_PATH', sp):
                agent = ca.ClockAgent({
                    'apiBase': 'https://example.com',
                    'deviceToken': 'tok',
                    'rtdbUrl': 'https://db.example.com',
                    'firebaseApiKey': 'key',
                })
                agent.apply_patch('/', {'state': {'screen': 'clock', 'brightness': 55}})
                agent.apply_patch('/state', {'brightness': 72}, is_patch=True)
                with open(sp, 'r', encoding='utf-8') as fp:
                    saved = json.load(fp)
                self.assertEqual(saved, {'screen': 'clock', 'brightness': 72})

    def test_mlb_team_ids_and_five_team_render(self):
        self.assertEqual(len(pdc.MLB_TEAMS_BY_ID), 30)
        self.assertEqual(pdc._mlb_team_info({'id': 143, 'name': 'Phillies'})[0], 'PHI')
        self.assertEqual(pdc._mlb_team_info({'id': 144, 'name': 'Braves'})[0], 'ATL')
        self.assertEqual(pdc._mlb_team_info({'id': 121, 'name': 'Mets'})[0], 'NYM')
        self.assertEqual(pdc._mlb_team_info({'name': 'Nationals'})[0], 'WSH')
        self.assertEqual(pdc._fmt_gb('6.0'), '6')
        self.assertEqual(pdc._fmt_gb('1.5'), '1.5')
        mat = pdc.MemoryMatrix()
        disp = pdc.MatrixDisplay(mat)
        mlb = pdc.MLBDisplay(disp)
        mlb.standings = [
            {'rank': i + 1, 'name': ab, 'color': (200, 40, 60), 'wins': 100 - i * 5, 'losses': 62 + i * 5,
             'gb': '-' if i == 0 else str(i * 5), 'l10': '6-4', 'streak': 'W2' if i % 2 == 0 else 'L1', 'clinch': ''}
            for i, ab in enumerate(('ATL', 'PHI', 'MIA', 'WSH', 'NYM'))
        ]
        for t in (0, 5, 10, 15):
            mlb.render({'divisionId': 204, 'favoriteTeam': 'PHI', 'showExtras': True}, now_ts=t)
            self.assertTrue(len(mat.last_canvas.pixels) > 80)

    def test_nfl_parse_sort_and_render(self):
        sample = {
            'season': {'type': 2, 'year': 2026},
            'week': {'number': 16},
            'events': [
                {
                    'id': '1', 'date': '2026-12-27T18:00Z',
                    'competitions': [{
                        'competitors': [
                            {'homeAway': 'away', 'team': {'abbreviation': 'NYG'}, 'score': '0'},
                            {'homeAway': 'home', 'team': {'abbreviation': 'DAL'}, 'score': '0'},
                        ],
                        'status': {'type': {'state': 'pre', 'shortDetail': '12/27 - 1:00 PM EST'}},
                    }],
                },
                {
                    'id': '2', 'date': '2026-12-25T01:15Z',
                    'competitions': [{
                        'competitors': [
                            {'homeAway': 'away', 'team': {'abbreviation': 'HOU'}, 'score': '14'},
                            {'homeAway': 'home', 'team': {'abbreviation': 'PHI'}, 'score': '21'},
                        ],
                        'status': {'period': 3, 'displayClock': '4:12', 'type': {'state': 'in', 'shortDetail': '4:12 - 3rd'}},
                        'situation': {'isRedZone': True},
                    }],
                },
                {
                    'id': '3', 'date': '2026-12-21T18:00Z',
                    'competitions': [{
                        'competitors': [
                            {'homeAway': 'away', 'team': {'abbreviation': 'BUF'}, 'score': '24'},
                            {'homeAway': 'home', 'team': {'abbreviation': 'NE'}, 'score': '17'},
                        ],
                        'status': {'type': {'state': 'post', 'shortDetail': 'Final'}},
                    }],
                },
            ],
        }
        stype, wk, games = pdc.parse_espn_nfl_scoreboard(sample)
        self.assertEqual((stype, wk, len(games)), (2, 16, 3))
        ordered = pdc.sort_nfl_games(games, 'PHI')
        self.assertEqual([g['id'] for g in ordered], ['2', '1', '3'])
        mat = pdc.MemoryMatrix()
        nfl = pdc.NFLDisplay(pdc.MatrixDisplay(mat))
        nfl.games = games
        nfl.week_label = 'NFL W16'
        nfl.render({'favoriteTeam': 'PHI', 'mode': 'all'}, now_ts=10)
        self.assertTrue(len(mat.last_canvas.pixels) > 100)
        nfl.render({'favoriteTeam': 'PHI', 'mode': 'favorite'}, now_ts=10)
        self.assertTrue(len(mat.last_canvas.pixels) > 80)

    def test_calendar_timer_status_notification_and_animations(self):
        import animations as anim_mod
        mat = pdc.MemoryMatrix()
        disp = pdc.MatrixDisplay(mat)
        now_ms = 1_797_974_000_000

        with tempfile.TemporaryDirectory() as td:
            cp = os.path.join(td, 'cal.json')
            with patch.object(pdc, 'CALENDAR_PATH', cp):
                pdc.atomic_write_json(cp, {
                    'configured': True,
                    'events': [
                        {'id': 'e1', 'title': 'Standup Sync', 'startMs': now_ms + 4 * 60_000, 'endMs': now_ms + 34 * 60_000, 'color': '#4f9cff'},
                        {'id': 'e2', 'title': 'Trivia Prep', 'startMs': now_ms + 90 * 60_000, 'endMs': now_ms + 120 * 60_000, 'color': '#ffcc00'},
                    ],
                })
                cal = pdc.CalendarDisplay(disp)
                cal.render({'privacyMode': False}, scroll_tick=0, now_ts=now_ms / 1000)
                self.assertTrue(len(mat.last_canvas.pixels) > 80)
                rem = cal.check_reminder({'remindMinutes': 5, 'privacyMode': True}, now_ms)
                self.assertIsNotNone(rem)
                self.assertEqual(rem['body'], 'BUSY')
                # Same event only reminds once.
                self.assertIsNone(cal.check_reminder({'remindMinutes': 5, 'privacyMode': True}, now_ms + 1000))

        pdc.render_timer(disp, {'label': 'FOCUS', 'totalSec': 1500, 'endAtMs': now_ms + 600_000, 'color': '#4f9cff'}, now_ts=now_ms / 1000)
        self.assertTrue(len(mat.last_canvas.pixels) > 60)
        pdc.render_desk_status(disp, {'title': 'ON AIR', 'subtitle': 'IN A CALL', 'color': '#ff3b30', 'pulse': True}, now_ts=now_ms / 1000)
        self.assertTrue(len(mat.last_canvas.pixels) > 100)
        pdc.render_notification_overlay(disp, {'id': 'n1', 'icon': 'trivia', 'title': 'HEADS UP', 'body': 'Coffee ready!', 'color': '#00ff78', 'durationSec': 30, 'createdAtMs': now_ms}, now_ms=now_ms + 500)
        self.assertTrue(len(mat.last_canvas.pixels) > 100)

        eng = anim_mod.AnimationEngine(seed=42)
        for scene in anim_mod.SCENES:
            eng.render(disp, {'scene': scene, 'showClock': True, 'line': 'A'}, line_colors=pdc.LINE_COLORS, draw_clock_overlay=pdc.draw_clock_corner_overlay)
            self.assertTrue(len(mat.last_canvas.pixels) > 20, f'scene {scene} drew too few pixels')


if __name__ == '__main__':
    unittest.main()
