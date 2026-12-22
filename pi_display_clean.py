#!/usr/bin/env python3
"""
RGB Matrix Display for Raspberry Pi (64x32)
Preserves DeskThing April 2026 hardware wiring (RBG, regular, disable_hardware_pulsing),
7x7 MTA circle badges, 14-8AV + Fulton screens, and USB clicker control.

Reads live desired state written atomically by clock_agent.py at STATE_PATH
(/tmp/subway_clock_state.json) and publishes runtime status to RUNTIME_PATH
(/tmp/subway_clock_runtime.json) so the matrix process can stay privilege-dropped
as `daemon` with zero flicker during cloud sync or git updates.
"""

from datetime import datetime
import json
import os
import tempfile
import threading
import time
from zoneinfo import ZoneInfo

import requests
from flask import Flask, jsonify, request
from flask_cors import CORS

try:
    from rgbmatrix import RGBMatrix, RGBMatrixOptions
except ImportError:  # Allows headless unit testing / simulation off the Pi.
    RGBMatrix = None
    RGBMatrixOptions = None

os.environ['FLASK_SKIP_DOTENV'] = '1'

MATRIX_WIDTH = 64
MATRIX_HEIGHT = 32
TIMEZONE = ZoneInfo('America/New_York')
STATE_PATH = os.environ.get('SUBWAY_CLOCK_STATE_PATH', '/tmp/subway_clock_state.json')
RUNTIME_PATH = os.environ.get('SUBWAY_CLOCK_RUNTIME_PATH', '/tmp/subway_clock_runtime.json')
REFRESH_TRIGGER_PATH = os.environ.get('SUBWAY_CLOCK_REFRESH_PATH', '/tmp/subway_clock_refresh')

VALID_SCREENS = (
    'subway',
    'subway_fulton',
    'weather',
    'mlb',
    'bus',
    'clock',
    'message',
    'pixel_art',
    'off',
)
DEFAULT_ROTATE_SCREENS = ['subway', 'subway_fulton', 'weather']
STALE_SUBWAY_SEC = 180
SUBWAY_REFRESH_SEC = 15
WEATHER_REFRESH_SEC = 300
MLB_REFRESH_SEC = 900
BUS_REFRESH_SEC = 45

# Hardware configuration verified on graham-pi (Raspberry Pi 4 Model B Rev 1.5).
def configure_matrix(brightness=60):
    if RGBMatrix is None or RGBMatrixOptions is None:
        raise RuntimeError('rgbmatrix library is not installed on this host')
    options = RGBMatrixOptions()
    options.led_rgb_sequence = 'RBG'  # Fix blue/green swap
    options.rows = MATRIX_HEIGHT
    options.cols = MATRIX_WIDTH
    options.hardware_mapping = 'regular'
    options.brightness = max(5, min(100, int(brightness)))
    options.disable_hardware_pulsing = True
    return RGBMatrix(options=options)


# 5-wide pixel font (plus narrow punctuation for clock & custom messages).
FONT = {
    '0': [[0,1,1,1,0],[1,0,0,0,1],[1,0,0,0,1],[1,0,0,0,1],[0,1,1,1,0]],
    '1': [[0,0,1,0,0],[0,1,1,0,0],[0,0,1,0,0],[0,0,1,0,0],[0,1,1,1,0]],
    '2': [[0,1,1,1,0],[1,0,0,0,1],[0,0,1,1,0],[0,1,0,0,0],[1,1,1,1,1]],
    '3': [[1,1,1,1,0],[0,0,0,1,0],[0,1,1,1,0],[0,0,0,1,0],[1,1,1,1,0]],
    '4': [[1,0,0,1,0],[1,0,0,1,0],[1,1,1,1,1],[0,0,0,1,0],[0,0,0,1,0]],
    '5': [[1,1,1,1,1],[1,0,0,0,0],[1,1,1,1,0],[0,0,0,0,1],[1,1,1,1,0]],
    '6': [[0,1,1,1,0],[1,0,0,0,0],[1,1,1,1,0],[1,0,0,0,1],[0,1,1,1,0]],
    '7': [[1,1,1,1,1],[0,0,0,0,1],[0,0,0,1,0],[0,0,1,0,0],[0,1,0,0,0]],
    '8': [[0,1,1,1,0],[1,0,0,0,1],[0,1,1,1,0],[1,0,0,0,1],[0,1,1,1,0]],
    '9': [[0,1,1,1,0],[1,0,0,0,1],[0,1,1,1,1],[0,0,0,0,1],[0,1,1,1,0]],
    'A': [[0,1,1,1,0],[1,0,0,0,1],[1,1,1,1,1],[1,0,0,0,1],[1,0,0,0,1]],
    'B': [[1,1,1,1,0],[1,0,0,0,1],[1,1,1,1,0],[1,0,0,0,1],[1,1,1,1,0]],
    'C': [[0,1,1,1,0],[1,0,0,0,1],[1,0,0,0,0],[1,0,0,0,1],[0,1,1,1,0]],
    'D': [[1,1,1,1,0],[1,0,0,0,1],[1,0,0,0,1],[1,0,0,0,1],[1,1,1,1,0]],
    'E': [[1,1,1,1,1],[1,0,0,0,0],[1,1,1,1,0],[1,0,0,0,0],[1,1,1,1,1]],
    'F': [[1,1,1,1,1],[1,0,0,0,0],[1,1,1,1,0],[1,0,0,0,0],[1,0,0,0,0]],
    'G': [[0,1,1,1,0],[1,0,0,0,0],[1,0,1,1,1],[1,0,0,0,1],[0,1,1,1,0]],
    'H': [[1,0,0,0,1],[1,0,0,0,1],[1,1,1,1,1],[1,0,0,0,1],[1,0,0,0,1]],
    'I': [[1,1,1,1,1],[0,0,1,0,0],[0,0,1,0,0],[0,0,1,0,0],[1,1,1,1,1]],
    'J': [[0,0,1,1,1],[0,0,0,1,0],[0,0,0,1,0],[1,0,0,1,0],[0,1,1,0,0]],
    'K': [[1,0,0,0,1],[1,0,0,1,0],[1,1,1,0,0],[1,0,0,1,0],[1,0,0,0,1]],
    'L': [[1,0,0,0,0],[1,0,0,0,0],[1,0,0,0,0],[1,0,0,0,0],[1,1,1,1,1]],
    'M': [[1,0,0,0,1],[1,1,0,1,1],[1,0,1,0,1],[1,0,0,0,1],[1,0,0,0,1]],
    'N': [[1,0,0,0,1],[1,1,0,0,1],[1,0,1,0,1],[1,0,0,1,1],[1,0,0,0,1]],
    'O': [[0,1,1,1,0],[1,0,0,0,1],[1,0,0,0,1],[1,0,0,0,1],[0,1,1,1,0]],
    'P': [[1,1,1,1,0],[1,0,0,0,1],[1,1,1,1,0],[1,0,0,0,0],[1,0,0,0,0]],
    'Q': [[0,1,1,1,0],[1,0,0,0,1],[1,0,0,0,1],[1,0,0,1,0],[0,1,1,0,1]],
    'R': [[1,1,1,1,0],[1,0,0,0,1],[1,1,1,1,0],[1,0,0,1,0],[1,0,0,0,1]],
    'S': [[0,1,1,1,1],[1,0,0,0,0],[0,1,1,1,0],[0,0,0,0,1],[1,1,1,1,0]],
    'T': [[1,1,1,1,1],[0,0,1,0,0],[0,0,1,0,0],[0,0,1,0,0],[0,0,1,0,0]],
    'U': [[1,0,0,0,1],[1,0,0,0,1],[1,0,0,0,1],[1,0,0,0,1],[0,1,1,1,0]],
    'V': [[1,0,0,0,1],[1,0,0,0,1],[1,0,0,0,1],[0,1,0,1,0],[0,0,1,0,0]],
    'W': [[1,0,0,0,1],[1,0,0,0,1],[1,0,1,0,1],[1,1,0,1,1],[1,0,0,0,1]],
    'X': [[1,0,0,0,1],[0,1,0,1,0],[0,0,1,0,0],[0,1,0,1,0],[1,0,0,0,1]],
    'Y': [[1,0,0,0,1],[0,1,0,1,0],[0,0,1,0,0],[0,0,1,0,0],[0,0,1,0,0]],
    'Z': [[1,1,1,1,1],[0,0,0,1,0],[0,0,1,0,0],[0,1,0,0,0],[1,1,1,1,1]],
    ' ': [[0,0,0],[0,0,0],[0,0,0],[0,0,0],[0,0,0]],
    '-': [[0,0,0],[0,0,0],[1,1,1],[0,0,0],[0,0,0]],
    ':': [[0],[1],[0],[1],[0]],
    '.': [[0],[0],[0],[0],[1]],
    ',': [[0],[0],[0],[1],[1]],
    '!': [[1],[1],[1],[0],[1]],
    '?': [[1,1,1],[0,0,1],[0,1,0],[0,0,0],[0,1,0]],
    '/': [[0,0,1],[0,0,1],[0,1,0],[1,0,0],[1,0,0]],
    '+': [[0,0,0],[0,1,0],[1,1,1],[0,1,0],[0,0,0]],
    "'": [[1],[1],[0],[0],[0]],
    '&': [[0,1,0],[1,0,1],[0,1,0],[1,0,1],[0,1,1]],
    '%': [[1,1,0,0,1],[1,1,0,1,0],[0,0,1,0,0],[0,1,0,1,1],[1,0,0,1,1]],
}

# Compact 3x5 font used for multi-line custom messages so ~15 chars fit per line.
FONT_3X5 = {
    '0': [[1,1,1],[1,0,1],[1,0,1],[1,0,1],[1,1,1]],
    '1': [[0,1,0],[1,1,0],[0,1,0],[0,1,0],[1,1,1]],
    '2': [[1,1,1],[0,0,1],[1,1,1],[1,0,0],[1,1,1]],
    '3': [[1,1,1],[0,0,1],[1,1,1],[0,0,1],[1,1,1]],
    '4': [[1,0,1],[1,0,1],[1,1,1],[0,0,1],[0,0,1]],
    '5': [[1,1,1],[1,0,0],[1,1,1],[0,0,1],[1,1,1]],
    '6': [[1,1,1],[1,0,0],[1,1,1],[1,0,1],[1,1,1]],
    '7': [[1,1,1],[0,0,1],[0,0,1],[0,0,1],[0,0,1]],
    '8': [[1,1,1],[1,0,1],[1,1,1],[1,0,1],[1,1,1]],
    '9': [[1,1,1],[1,0,1],[1,1,1],[0,0,1],[1,1,1]],
    'A': [[0,1,0],[1,0,1],[1,1,1],[1,0,1],[1,0,1]],
    'B': [[1,1,0],[1,0,1],[1,1,0],[1,0,1],[1,1,0]],
    'C': [[1,1,1],[1,0,0],[1,0,0],[1,0,0],[1,1,1]],
    'D': [[1,1,0],[1,0,1],[1,0,1],[1,0,1],[1,1,0]],
    'E': [[1,1,1],[1,0,0],[1,1,0],[1,0,0],[1,1,1]],
    'F': [[1,1,1],[1,0,0],[1,1,0],[1,0,0],[1,0,0]],
    'G': [[1,1,1],[1,0,0],[1,0,1],[1,0,1],[1,1,1]],
    'H': [[1,0,1],[1,0,1],[1,1,1],[1,0,1],[1,0,1]],
    'I': [[1,1,1],[0,1,0],[0,1,0],[0,1,0],[1,1,1]],
    'J': [[0,0,1],[0,0,1],[0,0,1],[1,0,1],[1,1,1]],
    'K': [[1,0,1],[1,0,1],[1,1,0],[1,0,1],[1,0,1]],
    'L': [[1,0,0],[1,0,0],[1,0,0],[1,0,0],[1,1,1]],
    'M': [[1,0,1],[1,1,1],[1,0,1],[1,0,1],[1,0,1]],
    'N': [[1,0,1],[1,1,1],[1,1,1],[1,0,1],[1,0,1]],
    'O': [[1,1,1],[1,0,1],[1,0,1],[1,0,1],[1,1,1]],
    'P': [[1,1,1],[1,0,1],[1,1,1],[1,0,0],[1,0,0]],
    'Q': [[1,1,1],[1,0,1],[1,0,1],[1,1,1],[0,0,1]],
    'R': [[1,1,0],[1,0,1],[1,1,0],[1,0,1],[1,0,1]],
    'S': [[1,1,1],[1,0,0],[1,1,1],[0,0,1],[1,1,1]],
    'T': [[1,1,1],[0,1,0],[0,1,0],[0,1,0],[0,1,0]],
    'U': [[1,0,1],[1,0,1],[1,0,1],[1,0,1],[1,1,1]],
    'V': [[1,0,1],[1,0,1],[1,0,1],[1,0,1],[0,1,0]],
    'W': [[1,0,1],[1,0,1],[1,0,1],[1,1,1],[1,0,1]],
    'X': [[1,0,1],[1,0,1],[0,1,0],[1,0,1],[1,0,1]],
    'Y': [[1,0,1],[1,0,1],[0,1,0],[0,1,0],[0,1,0]],
    'Z': [[1,1,1],[0,0,1],[0,1,0],[1,0,0],[1,1,1]],
    ' ': [[0,0],[0,0],[0,0],[0,0],[0,0]],
    '-': [[0,0,0],[0,0,0],[1,1,1],[0,0,0],[0,0,0]],
    ':': [[0],[1],[0],[1],[0]],
    '.': [[0],[0],[0],[0],[1]],
    ',': [[0],[0],[0],[1],[1]],
    '!': [[1],[1],[1],[0],[1]],
    '?': [[1,1,1],[0,0,1],[0,1,0],[0,0,0],[0,1,0]],
    '/': [[0,0,1],[0,0,1],[0,1,0],[1,0,0],[1,0,0]],
    '+': [[0,0,0],[0,1,0],[1,1,1],[0,1,0],[0,0,0]],
    "'": [[1],[1],[0],[0],[0]],
    '&': [[0,1,0],[1,0,1],[0,1,0],[1,0,1],[0,1,1]],
    '%': [[1,0,1],[0,0,1],[0,1,0],[1,0,0],[1,0,1]],
}

# MTA Official Line Colors
LINE_COLORS = {
    'A': (0, 90, 255), 'C': (0, 90, 255), 'E': (0, 90, 255),
    '1': (255, 40, 40), '2': (255, 40, 40), '3': (255, 40, 40),
    '4': (100, 200, 100), '5': (100, 200, 100), '6': (100, 200, 100),
    '7': (185, 51, 173),
    'J': (180, 100, 50), 'Z': (180, 100, 50),
    'R': (255, 200, 0), 'W': (255, 200, 0), 'N': (255, 200, 0), 'Q': (255, 200, 0),
    'L': (160, 160, 170), 'S': (128, 129, 131), 'G': (74, 167, 71),
    'B': (255, 80, 0), 'D': (255, 80, 0), 'F': (255, 80, 0), 'M': (255, 80, 0),
}

MLB_ABBR = {
    'Arizona Diamondbacks': 'ARI', 'Atlanta Braves': 'ATL', 'Baltimore Orioles': 'BAL',
    'Boston Red Sox': 'BOS', 'Chicago Cubs': 'CHC', 'Chicago White Sox': 'CWS',
    'Cincinnati Reds': 'CIN', 'Cleveland Guardians': 'CLE', 'Colorado Rockies': 'COL',
    'Detroit Tigers': 'DET', 'Houston Astros': 'HOU', 'Kansas City Royals': 'KC',
    'Los Angeles Angels': 'LAA', 'Los Angeles Dodgers': 'LAD', 'Miami Marlins': 'MIA',
    'Milwaukee Brewers': 'MIL', 'Minnesota Twins': 'MIN', 'New York Mets': 'NYM',
    'New York Yankees': 'NYY', 'Athletics': 'ATH', 'Oakland Athletics': 'OAK',
    'Philadelphia Phillies': 'PHI', 'Pittsburgh Pirates': 'PIT', 'San Diego Padres': 'SD',
    'San Francisco Giants': 'SF', 'Seattle Mariners': 'SEA', 'St. Louis Cardinals': 'STL',
    'Tampa Bay Rays': 'TB', 'Texas Rangers': 'TEX', 'Toronto Blue Jays': 'TOR',
    'Washington Nationals': 'WSH',
}

MLB_DIVISIONS = {
    200: ('AL WEST', 103), 201: ('AL EAST', 103), 202: ('AL CENT', 103),
    203: ('NL WEST', 104), 204: ('NL EAST', 104), 205: ('NL CENT', 104),
}

WMO_CODES = {
    0: 'CLEAR', 1: 'MOST CLR', 2: 'PT CLDY', 3: 'OVERCAST',
    45: 'FOGGY', 48: 'RIME FOG',
    51: 'LT DRIZ', 53: 'DRIZZLE', 55: 'HVY DRIZ',
    61: 'LT RAIN', 63: 'RAINY', 65: 'HVY RAIN',
    66: 'FRZ RAIN', 67: 'FRZ RAIN',
    71: 'LT SNOW', 73: 'SNOWY', 75: 'HVY SNOW', 77: 'SNOW GRN',
    80: 'SHOWERS', 81: 'SHOWERS', 82: 'HVY SHWR',
    85: 'SNOW SHW', 86: 'SNOW SHW',
    95: 'TSTORM', 96: 'TSTORM', 99: 'TSTORM',
}

UP_ARROW = [[0,0,1,0,0],[0,1,1,1,0],[1,0,1,0,1],[0,0,1,0,0],[0,0,1,0,0]]
DOWN_ARROW = [[0,0,1,0,0],[0,0,1,0,0],[1,0,1,0,1],[0,1,1,1,0],[0,0,1,0,0]]
TRAIN_ICON = [[1,1,1,1,1,1],[1,0,1,1,0,1],[1,1,1,1,1,1],[1,1,1,1,1,1],[0,1,0,0,1,0]]


def default_state():
    return {
        'screen': 'subway',
        'previousScreen': 'subway',
        'autoRotate': False,
        'rotateSeconds': 15,
        'rotateScreens': list(DEFAULT_ROTATE_SCREENS),
        'brightness': 60,
        'autoUpdateFromGithub': False,
        'subwayPages': {
            'home': {
                'label': '14-8AV',
                'stopIds': ['A31', 'L02'],
                'routes': [],
                'direction': 'home_default',  # Downtown A + Brooklyn L
            },
            'fulton': {
                'label': 'FULTON',
                'stopIds': ['A38', '418'],
                'routes': [],
                'direction': 'all',
            },
        },
        'weather': {
            'label': 'NYC',
            'zip': '10038',
            'lat': 40.7093,
            'lon': -74.0059,
        },
        'mlb': {
            'divisionId': 204,
        },
        'bus': {
            'label': 'M15',
            'subtitle': 'WALL ST',
            'apiKey': '',
            'stopId': '',
            'lineRef': 'M15',
        },
        'message': {
            'text': 'HELLO\nTEST OK',
            'color': '#00ff78',
            'scroll': False,
            'compact': False,
            'expiresAtMs': 0,
        },
        'pixelArt': {
            'name': 'Custom',
            'pixels': {},  # Sparse {"x,y": "#rrggbb"}
        },
        'quietHours': {
            'enabled': False,
            'start': '20:00',
            'end': '07:30',
            'weekdaysOnly': True,
        },
        'updatedAtMs': 0,
    }


def merge_state(base, override):
    if not isinstance(override, dict):
        return base
    out = json.loads(json.dumps(base))
    for k, v in override.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict) and k != 'pixels':
            out[k] = merge_state(out[k], v)
        elif k == 'pixels' and isinstance(v, dict):
            out[k] = v
        elif v is not None:
            out[k] = v
    if out.get('screen') not in VALID_SCREENS:
        out['screen'] = 'subway'
    try:
        out['brightness'] = max(5, min(100, int(out.get('brightness', 60))))
    except Exception:
        out['brightness'] = 60
    try:
        out['rotateSeconds'] = max(3, min(3600, int(out.get('rotateSeconds', 15))))
    except Exception:
        out['rotateSeconds'] = 15
    rot = out.get('rotateScreens')
    if not isinstance(rot, list) or not rot:
        out['rotateScreens'] = list(DEFAULT_ROTATE_SCREENS)
    else:
        filtered = [s for s in rot if s in VALID_SCREENS and s != 'off']
        out['rotateScreens'] = filtered or list(DEFAULT_ROTATE_SCREENS)
    return out


def parse_hex_color(value, fallback=(0, 255, 120)):
    s = str(value or '').strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(ch * 2 for ch in s)
    if len(s) != 6:
        return fallback
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return fallback


def is_quiet_hours(qh, now_dt=None):
    if not isinstance(qh, dict) or not qh.get('enabled'):
        return False
    dt = now_dt or datetime.now(TIMEZONE)
    if qh.get('weekdaysOnly') and dt.weekday() >= 5:
        return True
    try:
        sh, sm = [int(p) for p in str(qh.get('start', '20:00')).split(':')[:2]]
        eh, em = [int(p) for p in str(qh.get('end', '07:30')).split(':')[:2]]
    except Exception:
        return False
    cur = dt.hour * 60 + dt.minute
    start = sh * 60 + sm
    end = eh * 60 + em
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


def text_width(text, font=FONT):
    if not text:
        return 0
    total = 0
    for ch in str(text).upper():
        glyph = font.get(ch)
        if glyph:
            total += len(glyph[0]) + 1
    return max(0, total - 1)


def wrap_lines(text, max_width=MATRIX_WIDTH, font=FONT, max_lines=4):
    raw_lines = str(text or '').replace('\r\n', '\n').split('\n')
    out = []
    for raw in raw_lines:
        raw = raw.strip()
        if not raw:
            if out and len(out) < max_lines:
                out.append('')
            continue
        words = raw.split(' ')
        current = ''
        for word in words:
            candidate = f'{current} {word}'.strip()
            if text_width(candidate, font) <= max_width:
                current = candidate
            else:
                if current:
                    out.append(current)
                    if len(out) >= max_lines:
                        return out
                if text_width(word, font) <= max_width:
                    current = word
                else:
                    chunk = ''
                    for ch in word:
                        if text_width(chunk + ch, font) <= max_width:
                            chunk += ch
                        else:
                            if chunk:
                                out.append(chunk)
                                if len(out) >= max_lines:
                                    return out
                            chunk = ch
                    current = chunk
        if current and len(out) < max_lines:
            out.append(current)
        if len(out) >= max_lines:
            return out
    return out or ['']


def atomic_write_json(path, payload, mode=0o644):
    directory = os.path.dirname(path) or '/tmp'
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.sc_', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fp:
            json.dump(payload, fp, separators=(',', ':'))
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def match_subway_trip(route, headsign, page_cfg):
    route_u = str(route or '').upper().strip()
    h = str(headsign or '')
    hl = h.lower()
    direction = str(page_cfg.get('direction') or 'all').lower().strip()
    if direction == 'home_default':
        if route_u == 'A':
            return 'downtown' in hl or 'brooklyn' in hl or 'rockaway' in hl or 'lefferts' in hl
        if route_u == 'L':
            return 'brooklyn' in hl or 'canarsie' in hl
        return False
    routes = page_cfg.get('routes') or []
    if routes:
        allowed = {str(r).upper().strip() for r in routes if str(r).strip()}
        if allowed and route_u not in allowed:
            return False
    if direction == 'uptown':
        return 'uptown' in hl or 'bronx' in hl or 'queens' in hl or 'manhattan' in hl and 'downtown' not in hl
    if direction == 'downtown':
        return 'downtown' in hl or 'brooklyn' in hl
    return True


def parse_transiter_stop(data, page_cfg, now_ts=None):
    now = time.time() if now_ts is None else float(now_ts)
    trains = []
    for st in (data or {}).get('stopTimes') or []:
        route = str(st.get('trip', {}).get('route', {}).get('id', '') or '').upper().strip()
        headsign = str(st.get('headsign', '') or '')
        if not route or not match_subway_trip(route, headsign, page_cfg):
            continue
        dep = st.get('departure') or {}
        dep_time = dep.get('time')
        if dep_time is None or dep_time == '':
            continue
        try:
            dep_val = float(dep_time)
        except (TypeError, ValueError):
            continue
        minutes = int((dep_val - now) / 60)
        if 0 <= minutes < 60:
            hl = headsign.lower()
            direction = 'U' if ('uptown' in hl or 'bronx' in hl or '8 av' in hl) and 'downtown' not in hl else 'D'
            trains.append({'line': route, 'minutes': minutes, 'direction': direction})
    return trains


def _fetch_transiter_stop(stop_id):
    url = f'https://demo.transiter.dev/systems/us-ny-subway/stops/{stop_id}'
    try:
        r = requests.get(url, timeout=12)
        r.raise_for_status()
        return r.json()
    except Exception as e1:
        proxied = f'https://api.allorigins.win/get?url={requests.utils.quote(url)}'
        try:
            r = requests.get(proxied, timeout=15)
            r.raise_for_status()
            return json.loads(r.json()['contents'])
        except Exception as e2:
            raise RuntimeError(f'transiter {stop_id}: {e1!r}; proxy: {e2!r}') from e2


class MemoryCanvas:
    """In-memory 64x32 canvas used for unit tests without physical hardware."""

    def __init__(self):
        self.pixels = {}

    def Clear(self):
        self.pixels.clear()

    def SetPixel(self, x, y, r, g, b):
        if r == 0 and g == 0 and b == 0:
            self.pixels.pop((x, y), None)
        else:
            self.pixels[(x, y)] = (r, g, b)


class MemoryMatrix:
    def __init__(self, brightness=60):
        self.brightness = brightness
        self.last_canvas = MemoryCanvas()

    def CreateFrameCanvas(self):
        return MemoryCanvas()

    def SwapOnVSync(self, canvas):
        prev = self.last_canvas
        self.last_canvas = canvas
        return prev


class MatrixDisplay:
    def __init__(self, matrix):
        self.matrix = matrix
        self.canvas = matrix.CreateFrameCanvas()
        self._brightness = getattr(matrix, 'brightness', 60)

    def set_brightness(self, brightness):
        val = max(5, min(100, int(brightness)))
        if val != self._brightness:
            self.matrix.brightness = val
            self._brightness = val

    def clear(self):
        self.canvas.Clear()

    def set_pixel(self, x, y, r, g, b):
        if 0 <= x < MATRIX_WIDTH and 0 <= y < MATRIX_HEIGHT:
            self.canvas.SetPixel(int(x), int(y), int(r), int(g), int(b))

    def draw_text(self, text, x, y, r, g, b, font=FONT):
        current_x = int(x)
        for char in str(text).upper():
            char_data = font.get(char)
            if char_data:
                for row_i, row in enumerate(char_data):
                    for col_i, bit in enumerate(row):
                        if bit == 1:
                            self.set_pixel(current_x + col_i, int(y) + row_i, r, g, b)
                current_x += len(char_data[0]) + 1

    def draw_icon(self, icon_data, x, y, r, g, b):
        for row_i, row in enumerate(icon_data):
            for col_i, bit in enumerate(row):
                if bit == 1:
                    self.set_pixel(int(x) + col_i, int(y) + row_i, r, g, b)

    def draw_circle(self, x, y, letter, r, g, b):
        """Draw filled 7x7 circle with negative-space 5x5 letter centered inside."""
        for py in range(7):
            for px in range(7):
                if (px == 0 or px == 6) and (py == 0 or py == 6):
                    continue
                self.set_pixel(x + px, y + py, r, g, b)
        ch = str(letter or '').upper()[:1]
        char_data = FONT.get(ch)
        if char_data:
            ox = max(1, (7 - len(char_data[0])) // 2)
            oy = 1
            for row_i, row in enumerate(char_data):
                for col_i, bit in enumerate(row):
                    if bit == 1:
                        self.set_pixel(x + ox + col_i, y + oy + row_i, 0, 0, 0)

    def draw_status_dot(self, stale=False, error=False):
        if error:
            self.set_pixel(MATRIX_WIDTH - 1, 0, 220, 40, 40)
        elif stale:
            self.set_pixel(MATRIX_WIDTH - 1, 0, 220, 140, 0)

    def show(self):
        self.canvas = self.matrix.SwapOnVSync(self.canvas)


class SubwayDisplay:
    def __init__(self, display, page_key='home'):
        self.display = display
        self.page_key = page_key
        self.trains = []
        self.last_ok_ts = 0.0
        self.last_error = ''
        self.lock = threading.Lock()

    def fetch_trains(self, page_cfg):
        stop_ids = [str(s).strip() for s in (page_cfg.get('stopIds') or []) if str(s).strip()]
        label = str(page_cfg.get('label') or self.page_key).upper()[:6]
        all_trains = []
        succeeded = 0
        errors = []
        for stop_id in stop_ids:
            try:
                data = _fetch_transiter_stop(stop_id)
                all_trains.extend(parse_transiter_stop(data, page_cfg))
                succeeded += 1
            except Exception as e:
                errors.append(str(e)[:120])
                print(f'  Stop {stop_id}: {e}')
        if succeeded > 0:
            ranked = sorted(all_trains, key=lambda x: x['minutes'])[:6]
            with self.lock:
                self.trains = ranked
                self.last_ok_ts = time.time()
                self.last_error = '' if not errors else errors[0]
            print(f'Subway [{label}]: {len(ranked)} trains at {time.strftime("%H:%M:%S")}')
            return True
        err = errors[0] if errors else 'no stop IDs configured'
        with self.lock:
            self.last_error = err
        print(f'Subway [{label}] ERROR: {err}')
        return False

    def render(self, page_cfg):
        self.display.clear()
        label = str(page_cfg.get('label') or self.page_key).upper()[:7]
        self.display.draw_icon(TRAIN_ICON, 0, 0, 100, 150, 255)
        self.display.draw_text(label, 8, 1, 200, 200, 220)
        with self.lock:
            trains = list(self.trains)
            last_ok = self.last_ok_ts
            last_err = self.last_error
        age = time.time() - last_ok if last_ok else 1e9
        if not last_ok and last_err:
            self.display.draw_text('OFFLINE', 11, 14, 255, 110, 70)
            self.display.draw_status_dot(error=True)
            self.display.show()
            return
        if not trains:
            msg = 'LOAD...' if not last_ok else 'NO TRAINS'
            color = (255, 220, 0) if not last_ok else (180, 180, 200)
            x = max(0, (MATRIX_WIDTH - text_width(msg, FONT)) // 2)
            self.display.draw_text(msg, x, 14, *color)
            self.display.draw_status_dot(stale=age > STALE_SUBWAY_SEC, error=bool(last_err))
            self.display.show()
            return

        for idx, train in enumerate(trains[:6]):
            col_x = 0 if idx < 3 else 32
            row_idx = idx % 3
            y = 9 + (row_idx * 7)
            line = train['line']
            minutes = train['minutes']
            direction = train['direction']
            line_color = LINE_COLORS.get(line[:1], (180, 180, 200))
            time_color = (255, 50, 50) if minutes <= 1 else (255, 200, 0) if minutes <= 5 else (100, 255, 100)
            self.display.draw_circle(col_x, y, line, *line_color)
            arrow = UP_ARROW if direction == 'U' else DOWN_ARROW
            arrow_color = (100, 255, 100) if direction == 'U' else (255, 150, 100)
            self.display.draw_icon(arrow, col_x + 8, y + 1, *arrow_color)
            time_str = 'NOW' if minutes <= 0 else f'{minutes}M'
            self.display.draw_text(time_str, col_x + 14, y + 1, *time_color)

        self.display.draw_status_dot(stale=age > STALE_SUBWAY_SEC, error=bool(last_err))
        self.display.show()


class WeatherDisplay:
    def __init__(self, display):
        self.display = display
        self.weather = None
        self.last_ok_ts = 0.0
        self.last_error = ''
        self.lock = threading.Lock()

    def fetch_weather(self, cfg):
        lat = cfg.get('lat', 40.7093)
        lon = cfg.get('lon', -74.0059)
        zip_code = str(cfg.get('zip') or '10038').strip()
        try:
            url = (
                f'https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}'
                '&current=temperature_2m,apparent_temperature,weather_code'
                '&temperature_unit=fahrenheit'
            )
            r = requests.get(url, timeout=10)
            r.raise_for_status()
            cur = r.json()['current']
            code = int(cur.get('weather_code', 0))
            info = {
                'temp': round(float(cur['temperature_2m'])),
                'feels': round(float(cur.get('apparent_temperature', cur['temperature_2m']))),
                'condition': WMO_CODES.get(code, 'CLEAR'),
            }
            with self.lock:
                self.weather = info
                self.last_ok_ts = time.time()
                self.last_error = ''
            print(f'Weather: {info["temp"]}F ({info["condition"]})')
            return True
        except Exception as e1:
            try:
                r = requests.get(f'https://wttr.in/{zip_code}?format=j1', timeout=10)
                r.raise_for_status()
                cc = r.json()['current_condition'][0]
                info = {
                    'temp': round(float(cc['temp_F'])),
                    'feels': round(float(cc.get('FeelsLikeF', cc['temp_F']))),
                    'condition': str(cc['weatherDesc'][0]['value'])[:9].upper(),
                }
                with self.lock:
                    self.weather = info
                    self.last_ok_ts = time.time()
                    self.last_error = ''
                print(f'Weather (wttr): {info["temp"]}F')
                return True
            except Exception as e2:
                err = f'{e1!r}; wttr: {e2!r}'[:120]
                with self.lock:
                    self.last_error = err
                print(f'Weather ERROR: {err}')
                return False

    def render(self, cfg):
        self.display.clear()
        label = str(cfg.get('label') or 'NYC').upper()[:6]
        with self.lock:
            w = dict(self.weather) if self.weather else None
            last_err = self.last_error
        self.display.draw_text(label, 1, 2, 100, 180, 255)
        if not w:
            msg = 'OFFLINE' if last_err else 'LOAD...'
            self.display.draw_text(msg, 8, 14, 255, 180, 60)
            self.display.draw_status_dot(error=bool(last_err))
            self.display.show()
            return
        self.display.draw_text(f"{w['temp']}F", 30, 2, 255, 200, 100)
        self.display.draw_text(w['condition'][:10], 1, 12, 200, 200, 255)
        self.display.draw_text(f"FL {w['feels']}F", 1, 22, 140, 180, 210)
        self.display.draw_status_dot(error=bool(last_err))
        self.display.show()


class MLBDisplay:
    def __init__(self, display):
        self.display = display
        self.standings = None
        self.season = datetime.now(TIMEZONE).year
        self.last_ok_ts = 0.0
        self.last_error = ''
        self.lock = threading.Lock()

    def fetch_standings(self, cfg):
        try:
            div_id = int(cfg.get('divisionId', 204))
        except Exception:
            div_id = 204
        _, league_id = MLB_DIVISIONS.get(div_id, ('NL EAST', 104))
        year = datetime.now(TIMEZONE).year
        for season in (year, year - 1):
            try:
                url = (
                    f'https://statsapi.mlb.com/api/v1/standings?leagueId={league_id}'
                    f'&season={season}&standingsTypes=regularSeason'
                )
                r = requests.get(url, timeout=10)
                r.raise_for_status()
                records = r.json().get('records') or []
                div = next((rec for rec in records if rec.get('division', {}).get('id') == div_id), None)
                if div and div.get('teamRecords'):
                    rows = []
                    for team in div['teamRecords'][:3]:
                        name = team['team']['name']
                        rows.append({
                            'name': MLB_ABBR.get(name, name[:3].upper()),
                            'wins': team['wins'],
                            'losses': team['losses'],
                        })
                    with self.lock:
                        self.standings = rows
                        self.season = season
                        self.last_ok_ts = time.time()
                        self.last_error = ''
                    print(f'MLB {season}: {len(rows)} teams')
                    return True
            except Exception as e:
                err = str(e)[:120]
                with self.lock:
                    self.last_error = err
                print(f'MLB {season} ERROR: {e}')
        return False

    def render(self, cfg):
        self.display.clear()
        try:
            div_id = int(cfg.get('divisionId', 204))
        except Exception:
            div_id = 204
        title, _ = MLB_DIVISIONS.get(div_id, ('NL EAST', 104))
        with self.lock:
            rows = list(self.standings) if self.standings else None
            last_err = self.last_error
        self.display.draw_text(title, max(0, (MATRIX_WIDTH - text_width(title)) // 2), 0, 255, 100, 100)
        if not rows:
            msg = 'OFFLINE' if last_err else 'LOAD...'
            self.display.draw_text(msg, 8, 14, 255, 200, 60)
            self.display.draw_status_dot(error=bool(last_err))
            self.display.show()
            return
        for idx, team in enumerate(rows[:3]):
            y = 9 + (idx * 7)
            color = (100, 255, 100) if idx == 0 else (180, 180, 200)
            self.display.draw_text(team['name'], 0, y, *color)
            self.display.draw_text(str(team['wins']), 22, y, 100, 200, 255)
            self.display.draw_text('-', 40, y, 120, 120, 130)
            self.display.draw_text(str(team['losses']), 45, y, 255, 150, 100)
        self.display.draw_status_dot(error=bool(last_err))
        self.display.show()


class BusDisplay:
    def __init__(self, display):
        self.display = display
        self.buses = []
        self.live = False
        self.last_ok_ts = 0.0
        self.last_error = ''
        self.lock = threading.Lock()

    def fetch_buses(self, cfg):
        api_key = str(cfg.get('apiKey') or '').strip()
        stop_id = str(cfg.get('stopId') or '').strip()
        line_ref = str(cfg.get('lineRef') or 'M15').strip()
        if not api_key or not stop_id:
            with self.lock:
                self.live = False
                self.buses = []
                self.last_error = ''
            return True
        try:
            url = (
                'https://bustime.mta.info/api/siri/stop-monitoring.json'
                f'?key={requests.utils.quote(api_key)}&MonitoringRef={requests.utils.quote(stop_id)}'
            )
            r = requests.get(url, timeout=10)
            r.raise_for_status()
            deliveries = (
                r.json()
                .get('Siri', {})
                .get('ServiceDelivery', {})
                .get('StopMonitoringDelivery', [])
            )
            now = datetime.now(TIMEZONE).timestamp()
            found = []
            for delivery in deliveries:
                for visit in delivery.get('MonitoredStopVisit') or []:
                    mvj = visit.get('MonitoredVehicleJourney') or {}
                    pub = str(mvj.get('PublishedLineName') or mvj.get('LineRef') or '')
                    if line_ref and line_ref.upper() not in pub.upper():
                        continue
                    call = mvj.get('MonitoredCall') or {}
                    eta = call.get('ExpectedArrivalTime') or call.get('ExpectedDepartureTime')
                    if not eta:
                        continue
                    ts = datetime.fromisoformat(str(eta).replace('Z', '+00:00')).timestamp()
                    mins = int((ts - now) / 60)
                    if 0 <= mins < 60:
                        found.append({'minutes': mins})
            found.sort(key=lambda x: x['minutes'])
            with self.lock:
                self.buses = found[:3]
                self.live = True
                self.last_ok_ts = time.time()
                self.last_error = ''
            return True
        except Exception as e:
            with self.lock:
                self.last_error = str(e)[:120]
            print(f'Bus ERROR: {e}')
            return False

    def render(self, cfg):
        self.display.clear()
        label = str(cfg.get('label') or 'M15').upper()[:6]
        subtitle = str(cfg.get('subtitle') or 'WALL ST').upper()[:10]
        self.display.draw_text(label, 0, 1, 255, 150, 0)
        self.display.draw_text(subtitle, 0, 8, 200, 200, 220, font=FONT_3X5)
        with self.lock:
            live = self.live
            buses = list(self.buses)
            last_err = self.last_error
        if not live and not last_err:
            self.display.draw_text('SET MTA KEY', 0, 18, 150, 160, 180, font=FONT_3X5)
            self.display.draw_text('ON SITE', 0, 25, 150, 160, 180, font=FONT_3X5)
            self.display.show()
            return
        if not buses:
            msg = 'OFFLINE' if last_err else 'NO BUSES'
            self.display.draw_text(msg, 0, 19, 200, 180, 120)
            self.display.draw_status_dot(error=bool(last_err))
            self.display.show()
            return
        for idx, bus in enumerate(buses[:3]):
            y = 15 + (idx * 6)
            m = bus['minutes']
            color = (255, 50, 50) if m <= 2 else (255, 200, 0) if m <= 5 else (100, 255, 100)
            self.display.draw_text('NOW' if m <= 0 else f'{m} MIN', 0, y, *color, font=FONT_3X5)
        self.display.draw_status_dot(error=bool(last_err))
        self.display.show()


def render_clock(display, now_dt=None):
    display.clear()
    dt = now_dt or datetime.now(TIMEZONE)
    hour12 = dt.strftime('%I').lstrip('0') or '12'
    sep = ':' if (dt.second % 2 == 0) else ' '
    time_str = f'{hour12}{sep}{dt.strftime("%M")}'
    ampm = dt.strftime('%p')
    tw = text_width(time_str, FONT)
    aw = text_width(ampm, FONT_3X5)
    total = tw + 2 + aw
    start_x = max(0, (MATRIX_WIDTH - total) // 2)
    display.draw_text(time_str, start_x, 7, 100, 220, 255, font=FONT)
    display.draw_text(ampm, start_x + tw + 2, 7, 180, 200, 220, font=FONT_3X5)
    date_str = dt.strftime('%a %b %d').upper()
    dx = max(0, (MATRIX_WIDTH - text_width(date_str, FONT_3X5)) // 2)
    display.draw_text(date_str, dx, 19, 255, 210, 90, font=FONT_3X5)
    display.show()


def render_message(display, msg_cfg, scroll_tick=0):
    display.clear()
    text = str(msg_cfg.get('text') or 'HELLO')
    color = parse_hex_color(msg_cfg.get('color'), (0, 255, 120))
    use_scroll = bool(msg_cfg.get('scroll'))
    font = FONT_3X5 if msg_cfg.get('compact') else FONT
    if use_scroll:
        flat = ' '.join(line.strip() for line in text.replace('\r\n', '\n').split('\n') if line.strip()) or 'HELLO'
        w = text_width(flat, font)
        span = w + MATRIX_WIDTH + 6
        x = MATRIX_WIDTH - (scroll_tick % max(1, span))
        display.draw_text(flat, x, 13, *color, font=font)
        display.show()
        return
    # Auto-fallback to 3x5 font if 5-wide wraps past 4 lines.
    lines = wrap_lines(text, MATRIX_WIDTH, font, max_lines=4)
    if font is FONT and len(text.replace('\r\n', '\n').split('\n')) <= 4:
        full_lines = wrap_lines(text, MATRIX_WIDTH, FONT, max_lines=10)
        if len(full_lines) > 4:
            font = FONT_3X5
            lines = wrap_lines(text, MATRIX_WIDTH, FONT_3X5, max_lines=5)
    line_h = 6 if font is FONT_3X5 else 7
    total_h = len(lines) * line_h - 1
    start_y = max(1, (MATRIX_HEIGHT - total_h) // 2)
    for idx, line in enumerate(lines):
        lw = text_width(line, font)
        lx = max(0, (MATRIX_WIDTH - lw) // 2)
        display.draw_text(line, lx, start_y + idx * line_h, *color, font=font)
    display.show()


def render_pixel_art(display, art_cfg):
    display.clear()
    pixels = (art_cfg or {}).get('pixels') or {}
    if isinstance(pixels, dict):
        for key, hex_val in pixels.items():
            try:
                xs, ys = str(key).split(',', 1)
                x, y = int(xs), int(ys)
            except Exception:
                continue
            r, g, b = parse_hex_color(hex_val, (0, 0, 0))
            display.set_pixel(x, y, r, g, b)
    display.show()


class DisplayController:
    def __init__(self, display):
        self.display = display
        self.lock = threading.Lock()
        self.state = default_state()
        self.local_screen_override = None
        self.local_override_at = 0.0
        self.last_state_mtime = 0.0
        self.last_rotation_ts = time.time()
        self.last_refresh_trigger_mtime = 0.0
        self.started_at = time.time()
        self.subway_home = SubwayDisplay(display, 'home')
        self.subway_fulton = SubwayDisplay(display, 'fulton')
        self.weather = WeatherDisplay(display)
        self.mlb = MLBDisplay(display)
        self.bus = BusDisplay(display)
        self._last_fetch = {'subway': 0.0, 'weather': 0.0, 'mlb': 0.0, 'bus': 0.0}
        self._scroll_tick = 0
        self._last_runtime_write = 0.0
        self._last_screen_rendered = 'subway'

    def reload_state_file(self):
        try:
            st = os.stat(STATE_PATH)
        except OSError:
            return False
        if st.st_mtime <= self.last_state_mtime:
            return False
        try:
            with open(STATE_PATH, 'r', encoding='utf-8') as fp:
                raw = json.load(fp)
            merged = merge_state(default_state(), raw)
            with self.lock:
                prev = self.state
                self.state = merged
                self.last_state_mtime = st.st_mtime
                # Cloud change clears any prior local USB clicker override.
                self.local_screen_override = None
                self.last_rotation_ts = time.time()
                self._scroll_tick = 0
                if prev.get('subwayPages') != merged.get('subwayPages'):
                    self._last_fetch['subway'] = 0.0
                if prev.get('weather') != merged.get('weather'):
                    self._last_fetch['weather'] = 0.0
                if prev.get('mlb') != merged.get('mlb'):
                    self._last_fetch['mlb'] = 0.0
                if prev.get('bus') != merged.get('bus'):
                    self._last_fetch['bus'] = 0.0
            self.display.set_brightness(merged['brightness'])
            return True
        except Exception as e:
            print(f'State file reload error: {e}')
            return False

    def cycle_clicker(self):
        with self.lock:
            rot = list(self.state.get('rotateScreens') or DEFAULT_ROTATE_SCREENS)
            for s in ('subway', 'subway_fulton', 'bus', 'weather', 'mlb', 'clock'):
                if s not in rot:
                    rot.append(s)
            cur = self.local_screen_override or self.state.get('screen', 'subway')
            idx = rot.index(cur) if cur in rot else -1
            nxt = rot[(idx + 1) % len(rot)]
            self.local_screen_override = nxt
            self.local_override_at = time.time()
            self.last_rotation_ts = time.time()
            print(f'Clicker -> {nxt}')
            return nxt

    def effective_screen(self, now_ts=None, now_dt=None):
        now = time.time() if now_ts is None else now_ts
        with self.lock:
            st = json.loads(json.dumps(self.state))
            override = self.local_screen_override
        if is_quiet_hours(st.get('quietHours'), now_dt=now_dt) and override is None:
            return 'off', st
        screen = override or st.get('screen', 'subway')
        if screen == 'message':
            exp_ms = int(st.get('message', {}).get('expiresAtMs') or 0)
            if exp_ms > 0 and (now * 1000) >= exp_ms:
                fallback = st.get('previousScreen') or 'subway'
                if fallback not in VALID_SCREENS or fallback == 'message':
                    fallback = 'subway'
                with self.lock:
                    self.state['screen'] = fallback
                    if self.local_screen_override == 'message':
                        self.local_screen_override = None
                return fallback, st
        if st.get('autoRotate') and screen not in ('off', 'message'):
            interval = st.get('rotateSeconds', 15)
            rot = st.get('rotateScreens') or DEFAULT_ROTATE_SCREENS
            if (now - self.last_rotation_ts) >= interval:
                idx = rot.index(screen) if screen in rot else -1
                nxt = rot[(idx + 1) % len(rot)]
                with self.lock:
                    self.local_screen_override = nxt
                    self.last_rotation_ts = now
                return nxt, st
        return screen, st

    def render_once(self):
        self.reload_state_file()
        screen, st = self.effective_screen()
        self.display.set_brightness(st.get('brightness', 60))
        if screen == 'off':
            self.display.clear()
            self.display.show()
        elif screen == 'subway':
            self.subway_home.render(st['subwayPages'].get('home', {}))
        elif screen == 'subway_fulton':
            self.subway_fulton.render(st['subwayPages'].get('fulton', {}))
        elif screen == 'weather':
            self.weather.render(st.get('weather', {}))
        elif screen == 'mlb':
            self.mlb.render(st.get('mlb', {}))
        elif screen == 'bus':
            self.bus.render(st.get('bus', {}))
        elif screen == 'clock':
            render_clock(self.display)
        elif screen == 'message':
            render_message(self.display, st.get('message', {}), scroll_tick=self._scroll_tick)
            self._scroll_tick += 1
        elif screen == 'pixel_art':
            render_pixel_art(self.display, st.get('pixelArt', {}))
        self._last_screen_rendered = screen
        self._maybe_write_runtime(st)

    def _maybe_write_runtime(self, st, force=False):
        now = time.time()
        if not force and (now - self._last_runtime_write) < 5:
            return
        self._last_runtime_write = now
        errors = [
            e for e in (
                self.subway_home.last_error,
                self.subway_fulton.last_error,
                self.weather.last_error,
                self.mlb.last_error,
                self.bus.last_error,
            ) if e
        ]
        payload = {
            'currentScreen': self._last_screen_rendered,
            'brightness': st.get('brightness', 60),
            'autoRotate': bool(st.get('autoRotate')),
            'feedsOnline': bool(self.subway_home.last_ok_ts and (now - self.subway_home.last_ok_ts) < STALE_SUBWAY_SEC),
            'subwayHomeCount': len(self.subway_home.trains),
            'subwayFultonCount': len(self.subway_fulton.trains),
            'weatherTemp': (self.weather.weather or {}).get('temp'),
            'lastError': errors[0] if errors else '',
            'displayPid': os.getpid(),
            'uptimeSec': int(now - self.started_at),
            'updatedAtMs': int(now * 1000),
        }
        try:
            atomic_write_json(RUNTIME_PATH, payload, mode=0o644)
        except Exception:
            pass

    def _check_refresh_trigger(self):
        try:
            st = os.stat(REFRESH_TRIGGER_PATH)
            if st.st_mtime > self.last_refresh_trigger_mtime:
                self.last_refresh_trigger_mtime = st.st_mtime
                return True
        except OSError:
            pass
        return False

    def fetch_loop(self):
        while True:
            try:
                now = time.time()
                force = self._check_refresh_trigger()
                with self.lock:
                    st = json.loads(json.dumps(self.state))
                if force or (now - self._last_fetch['subway']) >= SUBWAY_REFRESH_SEC:
                    self.subway_home.fetch_trains(st['subwayPages'].get('home', {}))
                    self.subway_fulton.fetch_trains(st['subwayPages'].get('fulton', {}))
                    self._last_fetch['subway'] = time.time()
                if force or (now - self._last_fetch['weather']) >= WEATHER_REFRESH_SEC:
                    self.weather.fetch_weather(st.get('weather', {}))
                    self._last_fetch['weather'] = time.time()
                if force or (now - self._last_fetch['mlb']) >= MLB_REFRESH_SEC:
                    self.mlb.fetch_standings(st.get('mlb', {}))
                    self._last_fetch['mlb'] = time.time()
                if force or (now - self._last_fetch['bus']) >= BUS_REFRESH_SEC:
                    self.bus.fetch_buses(st.get('bus', {}))
                    self._last_fetch['bus'] = time.time()
                self._maybe_write_runtime(st, force=force)
            except Exception as e:
                print(f'Fetch loop error: {e}')
            time.sleep(2)

    def render_loop(self):
        while True:
            try:
                self.render_once()
            except Exception as e:
                print(f'Render loop error: {e}')
            with self.lock:
                scrolling = (
                    (self.local_screen_override or self.state.get('screen')) == 'message'
                    and bool(self.state.get('message', {}).get('scroll'))
                )
            time.sleep(0.06 if scrolling else 0.25)


def clicker_listener(controller):
    try:
        from evdev import InputDevice, categorize, ecodes, list_devices
    except Exception as e:
        print(f'Clicker evdev unavailable: {e}')
        return
    while True:
        try:
            dev_path = '/dev/input/event3' if os.path.exists('/dev/input/event3') else None
            if not dev_path:
                for path in sorted(list_devices()):
                    d = InputDevice(path)
                    caps = d.capabilities().get(ecodes.EV_KEY, [])
                    if ecodes.KEY_PAGEDOWN in caps or ecodes.KEY_RIGHT in caps or ecodes.KEY_ENTER in caps:
                        if 'logitech' not in d.name.lower():
                            dev_path = path
                            break
            if not dev_path:
                time.sleep(10)
                continue
            device = InputDevice(dev_path)
            print(f'Clicker ready: {device.name} ({dev_path})')
            for event in device.read_loop():
                if event.type == ecodes.EV_KEY and categorize(event).keystate == 1:
                    controller.cycle_clicker()
        except Exception as e:
            print(f'Clicker listener retry: {e}')
            time.sleep(10)


app = Flask(__name__)
CORS(app)
controller = None


@app.route('/api/status', methods=['GET'])
def api_status():
    if controller is None:
        return jsonify({'ok': False, 'error': 'initializing'}), 503
    with controller.lock:
        return jsonify({
            'ok': True,
            'screen': controller._last_screen_rendered,
            'configuredScreen': controller.state.get('screen'),
            'auto_rotate': bool(controller.state.get('autoRotate')),
            'brightness': controller.state.get('brightness', 60),
            'available_screens': list(VALID_SCREENS),
        })


@app.route('/api/screen', methods=['POST'])
def api_screen():
    if controller is None:
        return jsonify({'ok': False, 'error': 'initializing'}), 503
    data = request.get_json(silent=True) or {}
    with controller.lock:
        screen = data.get('screen')
        if screen in VALID_SCREENS:
            controller.state['screen'] = screen
            controller.local_screen_override = None
            controller.last_rotation_ts = time.time()
        if 'auto_rotate' in data:
            controller.state['autoRotate'] = bool(data['auto_rotate'])
        if 'brightness' in data:
            controller.state['brightness'] = max(5, min(100, int(data['brightness'])))
        cur = controller.state['screen']
    return jsonify({'success': True, 'current': cur})


@app.route('/api/message', methods=['POST'])
def api_message():
    if controller is None:
        return jsonify({'ok': False, 'error': 'initializing'}), 503
    data = request.get_json(silent=True) or {}
    text = str(data.get('text') or '').strip()
    if not text:
        return jsonify({'ok': False, 'error': 'text is required'}), 400
    duration_sec = int(data.get('duration_sec') or 0)
    with controller.lock:
        prev = controller.state.get('screen', 'subway')
        if prev != 'message':
            controller.state['previousScreen'] = prev
        controller.state['message'] = {
            'text': text[:200],
            'color': str(data.get('color') or '#00ff78'),
            'scroll': bool(data.get('scroll', False)),
            'compact': bool(data.get('compact', False)),
            'expiresAtMs': int((time.time() + duration_sec) * 1000) if duration_sec > 0 else 0,
        }
        controller.state['screen'] = 'message'
        controller.local_screen_override = None
        controller._scroll_tick = 0
    return jsonify({'success': True, 'screen': 'message'})


def main():
    global controller
    print('RGB Matrix Display starting (non-blocking fetches, state file IPC)...')
    matrix = configure_matrix(60)
    display = MatrixDisplay(matrix)
    controller = DisplayController(display)
    controller.reload_state_file()

    threading.Thread(target=controller.fetch_loop, daemon=True, name='fetch').start()
    threading.Thread(target=controller.render_loop, daemon=True, name='render').start()
    threading.Thread(target=clicker_listener, args=(controller,), daemon=True, name='clicker').start()

    app.run(host='0.0.0.0', port=5000, debug=False)


if __name__ == '__main__':
    main()
