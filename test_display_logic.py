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


if __name__ == '__main__':
    unittest.main()
