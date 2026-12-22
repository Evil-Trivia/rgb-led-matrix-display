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

from datetime import datetime, timedelta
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
    import animations as anim_mod
except ImportError:
    anim_mod = None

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
CALENDAR_PATH = os.environ.get('SUBWAY_CLOCK_CALENDAR_PATH', '/tmp/subway_clock_calendar.json')

VALID_SCREENS = (
    'subway',
    'subway_fulton',
    'weather',
    'mlb',
    'nfl',
    'calendar',
    'timer',
    'desk_status',
    'animation',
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
MLB_REFRESH_SEC = 300
NFL_REFRESH_SEC = 600
NFL_LIVE_REFRESH_SEC = 90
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
    '@': [[0,1,1,1,0],[1,0,1,1,1],[1,0,1,0,1],[1,0,0,0,0],[0,1,1,1,0]],
    '#': [[0,1,0,1,0],[1,1,1,1,1],[0,1,0,1,0],[1,1,1,1,1],[0,1,0,1,0]],
    '=': [[0,0,0],[1,1,1],[0,0,0],[1,1,1],[0,0,0]],
    '_': [[0,0,0],[0,0,0],[0,0,0],[0,0,0],[1,1,1]],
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
    '@': [[1,1,1],[1,0,1],[1,1,1],[1,0,0],[1,1,1]],
    '#': [[1,0,1],[1,1,1],[1,0,1],[1,1,1],[1,0,1]],
    '(': [[0,1],[1,0],[1,0],[1,0],[0,1]],
    ')': [[1,0],[0,1],[0,1],[0,1],[1,0]],
    '_': [[0,0,0],[0,0,0],[0,0,0],[0,0,0],[1,1,1]],
    '*': [[1,0,1],[0,1,0],[1,1,1],[0,1,0],[1,0,1]],
    '=': [[0,0,0],[1,1,1],[0,0,0],[1,1,1],[0,0,0]],
    '$': [[1,1,1],[1,0,0],[1,1,1],[0,0,1],[1,1,1]],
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

# Canonical MLB team IDs (statsapi.mlb.com/api/v1/teams?sportId=1) -> (abbr, LED-bright RGB)
MLB_TEAMS_BY_ID = {
    108: ('LAA', (220, 40, 60)),  109: ('AZ', (200, 45, 75)),   110: ('BAL', (255, 105, 20)),
    111: ('BOS', (220, 40, 50)),  112: ('CHC', (35, 105, 235)), 113: ('CIN', (220, 35, 45)),
    114: ('CLE', (225, 45, 65)),  115: ('COL', (155, 95, 225)), 116: ('DET', (255, 120, 30)),
    117: ('HOU', (255, 125, 25)), 118: ('KC', (45, 125, 240)),  119: ('LAD', (30, 120, 255)),
    120: ('WSH', (215, 35, 50)),  121: ('NYM', (255, 115, 25)), 133: ('ATH', (45, 175, 85)),
    134: ('PIT', (255, 200, 25)), 135: ('SD', (255, 195, 45)),  136: ('SEA', (25, 185, 180)),
    137: ('SF', (255, 105, 30)),  138: ('STL', (225, 35, 55)),  139: ('TB', (95, 165, 255)),
    140: ('TEX', (40, 100, 235)), 141: ('TOR', (40, 130, 245)), 142: ('MIN', (215, 50, 75)),
    143: ('PHI', (235, 35, 55)),  144: ('ATL', (220, 35, 65)),  145: ('CWS', (185, 195, 205)),
    146: ('MIA', (25, 185, 235)), 147: ('NYY', (155, 175, 215)),158: ('MIL', (255, 195, 35)),
}
MLB_ABBR_TO_ID = {abbr: tid for tid, (abbr, _) in MLB_TEAMS_BY_ID.items()}
MLB_SHORT_ABBR = {
    'Angels': 'LAA', 'D-backs': 'AZ', 'Diamondbacks': 'AZ', 'Orioles': 'BAL', 'Red Sox': 'BOS',
    'Cubs': 'CHC', 'Reds': 'CIN', 'Guardians': 'CLE', 'Rockies': 'COL', 'Tigers': 'DET',
    'Astros': 'HOU', 'Royals': 'KC', 'Dodgers': 'LAD', 'Nationals': 'WSH', 'Mets': 'NYM',
    'Athletics': 'ATH', 'Pirates': 'PIT', 'Padres': 'SD', 'Mariners': 'SEA', 'Giants': 'SF',
    'Cardinals': 'STL', 'Rays': 'TB', 'Rangers': 'TEX', 'Blue Jays': 'TOR', 'Twins': 'MIN',
    'Phillies': 'PHI', 'Braves': 'ATL', 'White Sox': 'CWS', 'Marlins': 'MIA', 'Yankees': 'NYY',
    'Brewers': 'MIL',
}
MLB_ABBR = {
    'Arizona Diamondbacks': 'AZ', 'Atlanta Braves': 'ATL', 'Baltimore Orioles': 'BAL',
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

# LED-readable accent colors for all 32 NFL teams (ESPN abbreviations)
NFL_COLORS = {
    'ARI': (210, 40, 65),  'ATL': (225, 35, 55),  'BAL': (135, 75, 225), 'BUF': (35, 110, 240),
    'CAR': (20, 165, 245), 'CHI': (255, 105, 30), 'CIN': (255, 95, 25),  'CLE': (255, 100, 20),
    'DAL': (110, 160, 235),'DEN': (255, 100, 25), 'DET': (20, 150, 245), 'GB': (50, 180, 75),
    'HOU': (220, 40, 60),  'IND': (40, 105, 235), 'JAX': (20, 175, 185), 'KC': (235, 35, 45),
    'LV': (185, 190, 200), 'LAC': (30, 165, 255), 'LAR': (40, 110, 255), 'MIA': (20, 195, 195),
    'MIN': (155, 70, 235), 'NE': (215, 40, 55),   'NO': (225, 190, 95),  'NYG': (40, 95, 235),
    'NYJ': (35, 180, 95),  'PHI': (25, 175, 130), 'PIT': (255, 200, 20), 'SF': (220, 40, 45),
    'SEA': (105, 215, 45), 'TB': (230, 40, 45),   'TEN': (75, 165, 240), 'WSH': (195, 55, 70),
    'WAS': (195, 55, 70),
}

NOTIF_ICONS = {
    'bell': [[0,0,1,0,0],[0,1,1,1,0],[0,1,1,1,0],[1,1,1,1,1],[0,0,1,0,0]],
    'calendar': [[0,1,0,1,0],[1,1,1,1,1],[1,0,0,0,1],[1,0,1,0,1],[1,1,1,1,1]],
    'trivia': [[0,1,1,1,0],[1,1,1,1,1],[1,0,1,0,1],[1,1,0,1,1],[0,1,1,1,0]],
    'chat': [[1,1,1,1,1],[1,0,0,0,1],[1,1,1,1,1],[0,1,0,0,0],[1,0,0,0,0]],
    'alert': [[0,0,1,0,0],[0,1,1,1,0],[0,1,0,1,0],[1,1,1,1,1],[0,0,0,0,0]],
    'trophy': [[1,1,1,1,1],[0,1,1,1,0],[0,0,1,0,0],[0,0,1,0,0],[0,1,1,1,0]],
    'coffee': [[0,1,0,1,0],[1,1,1,1,0],[1,1,1,1,1],[1,1,1,1,0],[0,1,1,0,0]],
    'mail': [[1,1,1,1,1],[1,1,0,1,1],[1,0,1,0,1],[1,0,0,0,1],[1,1,1,1,1]],
    'check': [[0,0,0,0,1],[0,0,0,1,0],[1,0,1,0,0],[0,1,0,0,0],[0,0,0,0,0]],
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
            'favoriteTeam': '',
            'showExtras': True,
            'showFavGame': True,
        },
        'nfl': {
            'favoriteTeam': '',
            'mode': 'all',
            'slideSeconds': 6,
        },
        'calendar': {
            'privacyMode': False,
            'remindMinutes': 5,
            'version': 0,
        },
        'timer': {
            'mode': 'duration',
            'label': 'FOCUS',
            'color': '#4f9cff',
            'totalSec': 1500,
            'endAtMs': 0,
            'paused': False,
            'remainingSec': 1500,
        },
        'deskStatus': {
            'preset': 'on_air',
            'title': 'ON AIR',
            'subtitle': 'IN A CALL',
            'color': '#ff3b30',
            'pulse': True,
        },
        'animation': {
            'scene': 'ny_skyline',
            'speed': 'normal',
            'color': '#00ff78',
            'line': 'A',
            'showClock': True,
        },
        'notification': {
            'id': '',
            'icon': 'bell',
            'title': '',
            'body': '',
            'color': '#4f9cff',
            'durationSec': 30,
            'createdAtMs': 0,
            'dismissed': False,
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
        elif k == 'notification' and isinstance(v, dict):
            out[k] = merge_state(default_state()['notification'], v)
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

    def fill_rect(self, x, y, w, h, r, g, b):
        for py in range(int(y), int(y) + int(h)):
            for px in range(int(x), int(x) + int(w)):
                self.set_pixel(px, py, r, g, b)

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


def _boost_hex_color(raw_hex, fallback=(140, 175, 225)):
    r, g, b = parse_hex_color(raw_hex, fallback)
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    if lum < 75 and (r or g or b):
        scale = 115.0 / max(18.0, lum)
        return (min(255, int(r * scale)), min(255, int(g * scale)), min(255, int(b * scale)))
    return (r, g, b)


def _fmt_gb(raw):
    s = str(raw if raw is not None else '-').strip()
    if not s or s == '-':
        return '-'
    if s.endswith('.0'):
        return s[:-2]
    return s


def _mlb_team_info(team_obj):
    tid = (team_obj or {}).get('id')
    if tid in MLB_TEAMS_BY_ID:
        return MLB_TEAMS_BY_ID[tid]
    name = str((team_obj or {}).get('name') or '').strip()
    abbr = MLB_ABBR.get(name) or MLB_SHORT_ABBR.get(name) or name[:3].upper()
    if abbr in MLB_ABBR_TO_ID:
        return MLB_TEAMS_BY_ID[MLB_ABBR_TO_ID[abbr]]
    return (abbr, (140, 180, 225))


def _fmt_short_time(dt):
    h = dt.hour % 12 or 12
    ap = 'A' if dt.hour < 12 else 'P'
    return f'{h}:{dt.minute:02d}{ap}'


class MLBDisplay:
    def __init__(self, display):
        self.display = display
        self.standings = None
        self.fav_game = None
        self.season = datetime.now(TIMEZONE).year
        self.last_ok_ts = 0.0
        self.last_error = ''
        self.lock = threading.Lock()

    def _fetch_fav_game(self, fav_abbr, now_dt):
        tid = MLB_ABBR_TO_ID.get(str(fav_abbr or '').upper())
        if not tid:
            return None
        try:
            start = (now_dt - timedelta(hours=4)).strftime('%Y-%m-%d')
            end = (now_dt + timedelta(days=3)).strftime('%Y-%m-%d')
            url = (
                f'https://statsapi.mlb.com/api/v1/schedule?sportId=1&teamId={tid}'
                f'&startDate={start}&endDate={end}&hydrate=linescore'
            )
            r = requests.get(url, timeout=10)
            r.raise_for_status()
            for day in r.json().get('dates') or []:
                for g in day.get('games') or []:
                    st = g.get('status') or {}
                    abstract = str(st.get('abstractGameState') or '')
                    teams = g.get('teams') or {}
                    aw = teams.get('away') or {}
                    hm = teams.get('home') or {}
                    a_abbr, a_col = _mlb_team_info(aw.get('team'))
                    h_abbr, h_col = _mlb_team_info(hm.get('team'))
                    ls = g.get('linescore') or {}
                    inning = ''
                    if abstract == 'Live':
                        half = 'T' if str(ls.get('inningHalf') or '').lower().startswith('t') else 'B'
                        inning = f'{half}{ls.get("currentInning", "")}'
                    elif abstract == 'Final':
                        inning = 'FINAL'
                    else:
                        gd = g.get('gameDate')
                        if gd:
                            dt = datetime.fromisoformat(str(gd).replace('Z', '+00:00')).astimezone(TIMEZONE)
                            inning = f'{dt.strftime("%a").upper()[:3]} {_fmt_short_time(dt)}'
                    return {
                        'state': 'in' if abstract == 'Live' else 'post' if abstract == 'Final' else 'pre',
                        'away': a_abbr, 'awayColor': a_col, 'awayScore': aw.get('score'),
                        'home': h_abbr, 'homeColor': h_col, 'homeScore': hm.get('score'),
                        'detail': inning,
                    }
        except Exception as e:
            print(f'MLB fav game error: {e}')
        return None

    def fetch_standings(self, cfg):
        try:
            div_id = int(cfg.get('divisionId', 204))
        except Exception:
            div_id = 204
        _, league_id = MLB_DIVISIONS.get(div_id, ('NL EAST', 104))
        now_dt = datetime.now(TIMEZONE)
        fav = str(cfg.get('favoriteTeam') or '').upper().strip()
        fav_game = self._fetch_fav_game(fav, now_dt) if (fav and cfg.get('showFavGame', True)) else None
        for season in (now_dt.year, now_dt.year - 1):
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
                    for idx, team in enumerate(div['teamRecords'][:5]):
                        abbr, col = _mlb_team_info(team.get('team'))
                        splits = (team.get('records') or {}).get('splitRecords') or []
                        l10_rec = next((s for s in splits if s.get('type') == 'lastTen'), None)
                        l10 = f'{l10_rec["wins"]}-{l10_rec["losses"]}' if l10_rec else '-'
                        rows.append({
                            'rank': idx + 1,
                            'name': abbr,
                            'color': col,
                            'wins': int(team.get('wins', 0)),
                            'losses': int(team.get('losses', 0)),
                            'gb': _fmt_gb(team.get('divisionGamesBack')),
                            'l10': l10,
                            'streak': str((team.get('streak') or {}).get('streakCode') or '-').upper()[:3],
                            'clinch': str(team.get('clinchIndicator') or '').upper()[:1],
                        })
                    with self.lock:
                        self.standings = rows
                        self.fav_game = fav_game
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

    def render(self, cfg, now_ts=None):
        self.display.clear()
        now = time.time() if now_ts is None else float(now_ts)
        try:
            div_id = int(cfg.get('divisionId', 204))
        except Exception:
            div_id = 204
        title, _ = MLB_DIVISIONS.get(div_id, ('NL EAST', 104))
        fav = str(cfg.get('favoriteTeam') or '').upper().strip()
        show_extras = bool(cfg.get('showExtras', True))
        with self.lock:
            rows = list(self.standings) if self.standings else None
            fav_game = dict(self.fav_game) if self.fav_game else None
            season = self.season
            last_err = self.last_error

        if not rows:
            self.display.draw_text(title, 1, 1, 255, 110, 110, font=FONT_3X5)
            msg = 'OFFLINE' if last_err else 'LOAD...'
            self.display.draw_text(msg, 8, 14, 255, 200, 60)
            self.display.draw_status_dot(error=bool(last_err))
            self.display.show()
            return

        # Build slide sequence: W-L/GB (1-4), W-L/GB (2-5), optional L10/STRK, optional fav game
        slides = [('gb', 0)]
        if len(rows) > 4:
            slides.append(('gb', 1))
        if show_extras:
            slides.append(('l10', 0))
            if len(rows) > 4:
                slides.append(('l10', 1))
        if fav_game and cfg.get('showFavGame', True):
            slides.append(('game', 0))
        slide_idx = int(now // 5) % len(slides)
        kind, offset = slides[slide_idx]

        if kind == 'game' and fav_game:
            _render_featured_game(self.display, 'MLB', fav_game, now)
            self.display.draw_status_dot(error=bool(last_err))
            self.display.show()
            return

        self.display.draw_text(title, 0, 0, 255, 105, 105, font=FONT_3X5)
        tag = 'L10/ST' if kind == 'l10' else f"'{str(season)[-2:]} GB"
        tw = text_width(tag, FONT_3X5)
        self.display.draw_text(tag, max(0, MATRIX_WIDTH - tw - 1), 0, 130, 165, 200, font=FONT_3X5)
        self.display.fill_rect(0, 6, MATRIX_WIDTH, 1, 32, 42, 58)

        visible = rows[offset:offset + 4]
        for idx, team in enumerate(visible):
            y = 8 + idx * 6
            is_fav = bool(fav and team['name'] == fav)
            if is_fav:
                self.display.fill_rect(0, y - 1, MATRIX_WIDTH, 6, 36, 30, 10)
            tc = team.get('color') or (120, 170, 220)
            self.display.fill_rect(0, y, 2, 5, *tc)
            name_col = (255, 225, 95) if is_fav else ((120, 245, 155) if team['rank'] == 1 else (215, 222, 232))
            self.display.draw_text(team['name'], 3, y, *name_col, font=FONT_3X5)
            if kind == 'l10':
                l10 = team['l10']
                self.display.draw_text(l10, 20, y, 160, 200, 240, font=FONT_3X5)
                sk = team['streak']
                sc = (95, 240, 120) if sk.startswith('W') else ((255, 95, 85) if sk.startswith('L') else (160, 165, 175))
                sw = text_width(sk, FONT_3X5)
                self.display.draw_text(sk, max(0, MATRIX_WIDTH - sw - 1), y, *sc, font=FONT_3X5)
            else:
                rec = f"{team['wins']}-{team['losses']}"
                self.display.draw_text(rec, 18, y, 165, 210, 250, font=FONT_3X5)
                gb = team['gb']
                gc = (110, 245, 145) if gb == '-' else (175, 182, 195)
                gw = text_width(gb, FONT_3X5)
                self.display.draw_text(gb, max(0, MATRIX_WIDTH - gw - 1), y, *gc, font=FONT_3X5)

        self.display.draw_status_dot(error=bool(last_err))
        self.display.show()


def _render_featured_game(display, league_tag, g, now):
    state = g.get('state', 'pre')
    display.draw_text(league_tag, 1, 1, 140, 190, 255, font=FONT_3X5)
    badge = 'LIVE' if state == 'in' else ('FINAL' if state == 'post' else 'NEXT')
    bc = (255, 75, 65) if state == 'in' else ((165, 175, 190) if state == 'post' else (90, 230, 150))
    bw = text_width(badge, FONT_3X5)
    display.draw_text(badge, MATRIX_WIDTH - bw - 1, 1, *bc, font=FONT_3X5)
    if state == 'in' and int(now * 2) % 2 == 0:
        display.set_pixel(MATRIX_WIDTH - bw - 3, 3, 255, 60, 50)
    display.fill_rect(0, 7, MATRIX_WIDTH, 1, 36, 46, 64)

    a_col = g.get('awayColor') or (120, 170, 230)
    h_col = g.get('homeColor') or (120, 170, 230)
    a_sc = g.get('awayScore')
    h_sc = g.get('homeScore')
    # Away row
    display.fill_rect(1, 10, 3, 5, *a_col)
    display.draw_text(g['away'], 6, 10, 235, 240, 248)
    if state != 'pre' and a_sc is not None:
        win = h_sc is not None and int(a_sc) > int(h_sc)
        sc_col = (255, 235, 110) if win else (175, 185, 200)
        s = str(a_sc)
        display.draw_text(s, MATRIX_WIDTH - text_width(s) - 2, 10, *sc_col)
    # Home row
    display.fill_rect(1, 18, 3, 5, *h_col)
    display.draw_text(g['home'], 6, 18, 235, 240, 248)
    if state != 'pre' and h_sc is not None:
        win = a_sc is not None and int(h_sc) > int(a_sc)
        sc_col = (255, 235, 110) if win else (175, 185, 200)
        s = str(h_sc)
        display.draw_text(s, MATRIX_WIDTH - text_width(s) - 2, 18, *sc_col)
    # Bottom detail (kickoff / quarter & clock)
    detail = str(g.get('detail') or '').upper()[:16]
    dw = text_width(detail, FONT_3X5)
    dc = (255, 145, 70) if g.get('isRedZone') else (155, 210, 255)
    display.draw_text(detail, max(0, (MATRIX_WIDTH - dw) // 2), 26, *dc, font=FONT_3X5)


def parse_espn_nfl_scoreboard(data):
    season = (data or {}).get('season') or {}
    stype = int(season.get('type') or 2)
    week_num = int(((data or {}).get('week') or {}).get('number') or 0)
    games = []
    for ev in (data or {}).get('events') or []:
        comps = ev.get('competitions') or []
        if not comps:
            continue
        comp = comps[0]
        competitors = comp.get('competitors') or []
        away = next((c for c in competitors if c.get('homeAway') == 'away'), None)
        home = next((c for c in competitors if c.get('homeAway') == 'home'), None)
        if not away or not home:
            continue
        a_team = away.get('team') or {}
        h_team = home.get('team') or {}
        a_abbr = str(a_team.get('abbreviation') or 'AWY').upper()[:3]
        h_abbr = str(h_team.get('abbreviation') or 'HME').upper()[:3]
        a_col = NFL_COLORS.get(a_abbr) or _boost_hex_color(a_team.get('color'))
        h_col = NFL_COLORS.get(h_abbr) or _boost_hex_color(h_team.get('color'))
        st = comp.get('status') or {}
        st_type = st.get('type') or {}
        state = str(st_type.get('state') or 'pre').lower()
        if state not in ('pre', 'in', 'post'):
            state = 'pre'
        kick_ts = 0.0
        day_lbl = 'TBD'
        time_lbl = ''
        raw_date = ev.get('date')
        if raw_date:
            try:
                dt = datetime.fromisoformat(str(raw_date).replace('Z', '+00:00')).astimezone(TIMEZONE)
                kick_ts = dt.timestamp()
                day_lbl = dt.strftime('%a').upper()[:3]
                time_lbl = _fmt_short_time(dt)
            except Exception:
                pass
        period = int(st.get('period') or 0)
        clock = str(st.get('displayClock') or '')
        short_detail = str(st_type.get('shortDetail') or '')
        if state == 'in':
            if 'half' in short_detail.lower():
                top_lbl, bot_lbl = 'HALF', ''
            elif period > 4:
                top_lbl, bot_lbl = 'OT', clock
            else:
                top_lbl, bot_lbl = f'Q{period or 1}', clock
            detail = f'{top_lbl} {bot_lbl}'.strip()
        elif state == 'post':
            top_lbl = 'FINAL'
            bot_lbl = 'OT' if 'ot' in short_detail.lower() else ''
            detail = f'{top_lbl} {bot_lbl}'.strip()
        else:
            top_lbl, bot_lbl = day_lbl, time_lbl
            detail = f'{day_lbl} {time_lbl}'.strip()
        sit = comp.get('situation') or {}
        is_rz = bool(state == 'in' and sit.get('isRedZone'))
        try:
            a_score = int(away.get('score')) if state != 'pre' else None
        except Exception:
            a_score = None
        try:
            h_score = int(home.get('score')) if state != 'pre' else None
        except Exception:
            h_score = None
        games.append({
            'id': str(ev.get('id') or f'{a_abbr}_{h_abbr}'),
            'away': a_abbr, 'awayColor': a_col, 'awayScore': a_score,
            'home': h_abbr, 'homeColor': h_col, 'homeScore': h_score,
            'state': state, 'kickTs': kick_ts,
            'topLabel': top_lbl, 'botLabel': bot_lbl, 'detail': detail,
            'isRedZone': is_rz,
        })
    return stype, week_num, games


def sort_nfl_games(games, favorite_team=''):
    fav = str(favorite_team or '').upper().strip()
    rank_state = {'in': 0, 'pre': 1, 'post': 2}
    return sorted(
        games,
        key=lambda g: (
            0 if (fav and (g['away'] == fav or g['home'] == fav)) else 1,
            rank_state.get(g['state'], 3),
            g.get('kickTs') or 0.0,
        ),
    )


class NFLDisplay:
    BASE_URL = 'https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard'

    def __init__(self, display):
        self.display = display
        self.games = []
        self.week_label = 'NFL'
        self.has_live = False
        self.last_ok_ts = 0.0
        self.last_error = ''
        self.lock = threading.Lock()

    def fetch_games(self):
        try:
            r = requests.get(self.BASE_URL, timeout=10)
            r.raise_for_status()
            stype, week_num, games = parse_espn_nfl_scoreboard(r.json())
            # If every game in the current week is already final, peek at the next week
            # so upcoming kickoff times appear right away on Tue/Wed.
            if games and all(g['state'] == 'post' for g in games):
                nxt_params = None
                if stype == 2 and 1 <= week_num < 18:
                    nxt_params = f'?seasontype=2&week={week_num + 1}'
                elif stype == 2 and week_num == 18:
                    nxt_params = '?seasontype=3&week=1'
                elif stype == 3 and 1 <= week_num < 5:
                    nxt_params = f'?seasontype=3&week={week_num + 1}'
                if nxt_params:
                    try:
                        r2 = requests.get(self.BASE_URL + nxt_params, timeout=10)
                        if r2.ok:
                            st2, wk2, g2 = parse_espn_nfl_scoreboard(r2.json())
                            if g2:
                                stype, week_num, games = st2, wk2, g2
                    except Exception:
                        pass
            if stype == 3:
                lbl = 'NFL SB' if week_num == 5 else f'NFL P{week_num}'
            elif stype == 1:
                lbl = f'NFL PR{week_num}'
            else:
                lbl = f'NFL W{week_num}' if week_num else 'NFL'
            with self.lock:
                self.games = games
                self.week_label = lbl
                self.has_live = any(g['state'] == 'in' for g in games)
                self.last_ok_ts = time.time()
                self.last_error = ''
            print(f'{lbl}: {len(games)} games (live={self.has_live})')
            return True
        except Exception as e:
            err = str(e)[:120]
            with self.lock:
                self.last_error = err
            print(f'NFL ERROR: {err}')
            return False

    def render(self, cfg, now_ts=None):
        self.display.clear()
        now = time.time() if now_ts is None else float(now_ts)
        fav = str(cfg.get('favoriteTeam') or '').upper().strip()
        mode = str(cfg.get('mode') or 'all').lower().strip()
        try:
            slide_sec = max(3, min(30, int(cfg.get('slideSeconds') or 6)))
        except Exception:
            slide_sec = 6

        with self.lock:
            raw_games = list(self.games)
            week_lbl = self.week_label
            last_err = self.last_error

        if not raw_games:
            self.display.draw_text('NFL', 1, 1, 120, 190, 255, font=FONT_3X5)
            msg = 'OFFLINE' if last_err else 'NO GAMES'
            x = max(0, (MATRIX_WIDTH - text_width(msg, FONT_3X5)) // 2)
            self.display.draw_text(msg, x, 14, 255, 200, 80, font=FONT_3X5)
            self.display.draw_status_dot(error=bool(last_err))
            self.display.show()
            return

        ordered = sort_nfl_games(raw_games, fav)
        if mode == 'favorite' and fav:
            match = next((g for g in ordered if g['away'] == fav or g['home'] == fav), None)
            if match:
                _render_featured_game(self.display, week_lbl, match, now)
                self.display.draw_status_dot(error=bool(last_err))
                self.display.show()
                return
        if mode == 'upcoming':
            up = [g for g in ordered if g['state'] in ('in', 'pre')]
            if up:
                ordered = up

        pages = [ordered[i:i + 2] for i in range(0, len(ordered), 2)]
        page_idx = int(now // slide_sec) % len(pages)
        pair = pages[page_idx]

        self.display.draw_text(week_lbl, 0, 0, 100, 205, 255, font=FONT_3X5)
        pg_str = f'{page_idx + 1}/{len(pages)}'
        self.display.draw_text(pg_str, MATRIX_WIDTH - text_width(pg_str, FONT_3X5) - 1, 0, 140, 155, 175, font=FONT_3X5)
        self.display.fill_rect(0, 6, MATRIX_WIDTH, 1, 32, 42, 58)

        for gi, g in enumerate(pair):
            base_y = 8 if gi == 0 else 21
            if gi == 1:
                self.display.fill_rect(0, 19, MATRIX_WIDTH, 1, 24, 30, 42)
            is_fav_g = bool(fav and (g['away'] == fav or g['home'] == fav))
            if is_fav_g:
                self.display.fill_rect(0, base_y - 1, MATRIX_WIDTH, 12, 24, 24, 12)
            state = g['state']
            a_sc, h_sc = g['awayScore'], g['homeScore']
            a_win = state != 'pre' and a_sc is not None and h_sc is not None and a_sc > h_sc
            h_win = state != 'pre' and a_sc is not None and h_sc is not None and h_sc > a_sc

            # Away
            self.display.fill_rect(0, base_y, 2, 5, *g['awayColor'])
            a_tc = (255, 230, 105) if (fav and g['away'] == fav) else (220, 226, 236)
            self.display.draw_text(g['away'], 3, base_y, *a_tc, font=FONT_3X5)
            if state != 'pre' and a_sc is not None:
                self.display.draw_text(str(a_sc), 18, base_y, *( (255, 240, 130) if a_win else (165, 175, 190) ), font=FONT_3X5)
            # Home
            hy = base_y + 6
            self.display.fill_rect(0, hy, 2, 5, *g['homeColor'])
            h_tc = (255, 230, 105) if (fav and g['home'] == fav) else (220, 226, 236)
            self.display.draw_text(g['home'], 3, hy, *h_tc, font=FONT_3X5)
            if state != 'pre' and h_sc is not None:
                self.display.draw_text(str(h_sc), 18, hy, *( (255, 240, 130) if h_win else (165, 175, 190) ), font=FONT_3X5)

            # Right-aligned kickoff / live / final status
            top_l = g['topLabel']
            bot_l = g['botLabel']
            top_c = (255, 95, 70) if g['isRedZone'] else ((90, 240, 145) if state == 'in' else ((155, 165, 180) if state == 'post' else (255, 210, 95)))
            bot_c = (200, 225, 255) if state != 'post' else (140, 150, 165)
            tw1 = text_width(top_l, FONT_3X5)
            self.display.draw_text(top_l, MATRIX_WIDTH - tw1 - 1, base_y, *top_c, font=FONT_3X5)
            if state == 'in' and int(now * 2) % 2 == 0:
                self.display.set_pixel(MATRIX_WIDTH - tw1 - 3, base_y + 2, 255, 70, 55)
            if bot_l:
                tw2 = text_width(bot_l, FONT_3X5)
                self.display.draw_text(bot_l, MATRIX_WIDTH - tw2 - 1, hy, *bot_c, font=FONT_3X5)

        self.display.draw_status_dot(error=bool(last_err))
        self.display.show()


class CalendarDisplay:
    def __init__(self, display):
        self.display = display
        self.events = []
        self.configured = False
        self.last_mtime = 0.0
        self.last_error = ''
        self.reminded_ids = set()
        self.lock = threading.Lock()

    def reload_file(self):
        try:
            st = os.stat(CALENDAR_PATH)
        except OSError:
            return False
        if st.st_mtime <= self.last_mtime:
            return False
        try:
            with open(CALENDAR_PATH, 'r', encoding='utf-8') as fp:
                raw = json.load(fp)
            with self.lock:
                self.events = raw.get('events') if isinstance(raw.get('events'), list) else []
                self.configured = bool(raw.get('configured'))
                self.last_error = str(raw.get('lastError') or '')
                self.last_mtime = st.st_mtime
            return True
        except Exception as e:
            print(f'Calendar file reload error: {e}')
            return False

    def upcoming(self, now_ms):
        with self.lock:
            evs = list(self.events)
        active = [e for e in evs if int(e.get('endMs') or 0) > now_ms]
        active.sort(key=lambda e: int(e.get('startMs') or 0))
        return active

    def check_reminder(self, cfg, now_ms):
        try:
            rem_min = int((cfg or {}).get('remindMinutes') or 0)
        except Exception:
            rem_min = 0
        if rem_min <= 0:
            return None
        window_ms = rem_min * 60 * 1000
        privacy = bool((cfg or {}).get('privacyMode'))
        for ev in self.upcoming(now_ms):
            if ev.get('allDay'):
                continue
            eid = str(ev.get('id') or '')
            start_ms = int(ev.get('startMs') or 0)
            delta = start_ms - now_ms
            if eid and eid not in self.reminded_ids and 0 <= delta <= window_ms:
                self.reminded_ids.add(eid)
                if len(self.reminded_ids) > 200:
                    self.reminded_ids = set(list(self.reminded_ids)[-100:])
                mins_left = max(1, int(round(delta / 60000)))
                title = 'BUSY' if privacy else str(ev.get('title') or 'EVENT')
                return {
                    'id': f'calrem_{eid}',
                    'icon': 'calendar',
                    'title': f'IN {mins_left}M',
                    'body': title[:60],
                    'color': str(ev.get('color') or '#4f9cff'),
                    'durationSec': 25,
                    'createdAtMs': now_ms,
                }
        return None

    def render(self, cfg, scroll_tick=0, now_ts=None):
        self.reload_file()
        self.display.clear()
        now = time.time() if now_ts is None else float(now_ts)
        now_ms = int(now * 1000)
        now_dt = datetime.fromtimestamp(now, tz=TIMEZONE)
        privacy = bool((cfg or {}).get('privacyMode'))
        active = self.upcoming(now_ms)
        with self.lock:
            configured = self.configured
            last_err = self.last_error

        if not active:
            self.display.draw_icon(NOTIF_ICONS['calendar'], 1, 1, 100, 185, 255)
            self.display.draw_text('CALENDAR', 8, 1, 165, 200, 240, font=FONT_3X5)
            if not configured:
                self.display.draw_text('ADD FEED ON', 4, 13, 160, 170, 185, font=FONT_3X5)
                self.display.draw_text('EVILTRIVIA', 6, 20, 160, 170, 185, font=FONT_3X5)
            else:
                self.display.draw_text('ALL CLEAR', 10, 14, 95, 235, 145, font=FONT_3X5)
            self.display.draw_status_dot(error=bool(last_err))
            self.display.show()
            return

        cur = next((e for e in active if int(e.get('startMs') or 0) <= now_ms), None)
        primary = cur or active[0]
        rest = [e for e in active if e is not primary]
        p_start = int(primary.get('startMs') or 0)
        p_end = int(primary.get('endMs') or 0)
        p_col = parse_hex_color(primary.get('color'), (79, 156, 255))
        p_title = ('BUSY' if privacy else str(primary.get('title') or 'EVENT')).strip() or 'EVENT'

        if cur is not None:
            left_m = max(1, int((p_end - now_ms) / 60000))
            hdr = 'ALL DAY' if primary.get('allDay') else f'NOW {left_m}M'
            hdr_col = (255, 120, 90)
            dot_col = (255, 70, 60)
        else:
            in_m = max(0, int((p_start - now_ms) / 60000))
            sdt = datetime.fromtimestamp(p_start / 1000.0, tz=TIMEZONE)
            if in_m < 60:
                hdr = 'STARTING' if in_m <= 0 else f'IN {in_m}M'
                hdr_col = (255, 215, 85) if in_m <= 15 else (100, 240, 155)
            elif sdt.date() == now_dt.date():
                hdr = f'AT {_fmt_short_time(sdt)}'
                hdr_col = (120, 200, 255)
            else:
                hdr = f'{sdt.strftime("%a").upper()[:3]} {_fmt_short_time(sdt)}'
                hdr_col = (145, 195, 245)
            dot_col = hdr_col

        self.display.fill_rect(1, 2, 2, 3, *dot_col)
        self.display.draw_text(hdr, 5, 1, *hdr_col, font=FONT_3X5)
        self.display.fill_rect(0, 7, MATRIX_WIDTH, 1, 30, 40, 56)

        # Title with 2px left calendar color bar
        self.display.fill_rect(0, 9, 2, 12, *p_col)
        lines = wrap_lines(p_title, MATRIX_WIDTH - 4, FONT_3X5, max_lines=2)
        if len(wrap_lines(p_title, MATRIX_WIDTH - 4, FONT_3X5, max_lines=4)) > 2:
            span = text_width(p_title, FONT_3X5) + MATRIX_WIDTH
            sx = MATRIX_WIDTH - (scroll_tick % max(1, span))
            self.display.draw_text(p_title, sx, 12, 240, 245, 252, font=FONT_3X5)
            self.display.fill_rect(0, 9, 3, 12, 0, 0, 0)
            self.display.fill_rect(0, 9, 2, 12, *p_col)
        else:
            for i, line in enumerate(lines):
                self.display.draw_text(line, 4, 10 + i * 6, 240, 245, 252, font=FONT_3X5)

        if rest:
            nxt = rest[0]
            ndt = datetime.fromtimestamp(int(nxt.get('startMs') or 0) / 1000.0, tz=TIMEZONE)
            ntitle = 'BUSY' if privacy else str(nxt.get('title') or 'EVENT')
            peek = f'{_fmt_short_time(ndt)} {ntitle}'[:16]
            self.display.draw_text(peek, 1, 25, 125, 140, 160, font=FONT_3X5)

        self.display.draw_status_dot(error=bool(last_err))
        self.display.show()


def render_timer(display, cfg, now_ts=None):
    display.clear()
    cfg = cfg or {}
    now = time.time() if now_ts is None else float(now_ts)
    label = str(cfg.get('label') or 'TIMER').upper()[:14]
    color = parse_hex_color(cfg.get('color'), (79, 156, 255))
    total = max(1, int(cfg.get('totalSec') or 1500))
    paused = bool(cfg.get('paused'))
    end_ms = int(cfg.get('endAtMs') or 0)
    if paused:
        rem = max(0, int(cfg.get('remainingSec') or 0))
    elif end_ms > 0:
        rem = max(0, int(round((end_ms - now * 1000) / 1000)))
    else:
        rem = max(0, int(cfg.get('remainingSec') or total))

    lx = max(0, (MATRIX_WIDTH - text_width(label, FONT_3X5)) // 2)
    display.draw_text(label, lx, 2, *color, font=FONT_3X5)

    done = (not paused) and end_ms > 0 and rem == 0
    if done and (now * 1000 - end_ms) < 5 * 60 * 1000:
        blink = int(now * 2) % 2 == 0
        txt = 'DONE!'
        tc = (95, 255, 140) if blink else (255, 220, 75)
        display.draw_text(txt, max(0, (MATRIX_WIDTH - text_width(txt, FONT)) // 2), 12, *tc, font=FONT)
    else:
        if rem >= 86400:
            days = rem // 86400
            hrs = (rem % 86400) // 3600
            txt = f'{days}D {hrs:02d}H'
        elif rem >= 3600:
            hrs = rem // 3600
            mins = (rem % 3600) // 60
            secs = rem % 60
            txt = f'{hrs}:{mins:02d}:{secs:02d}'
        else:
            mins = rem // 60
            secs = rem % 60
            txt = f'{mins:02d}:{secs:02d}'
        font = FONT if text_width(txt, FONT) <= MATRIX_WIDTH - 4 else FONT_3X5
        tc = (255, 195, 75) if paused else ((255, 85, 70) if (end_ms > 0 and 0 < rem <= 10) else (240, 245, 252))
        display.draw_text(txt, max(0, (MATRIX_WIDTH - text_width(txt, font)) // 2), 12, *tc, font=font)
        if paused:
            px = max(0, (MATRIX_WIDTH - text_width('PAUSED', FONT_3X5)) // 2)
            display.draw_text('PAUSED', px, 21, 255, 195, 75, font=FONT_3X5)

    # Progress bar along bottom
    bar_w = MATRIX_WIDTH - 4
    display.fill_rect(2, 29, bar_w, 2, 28, 36, 48)
    frac = 1.0 if done else max(0.0, min(1.0, 1.0 - (rem / total)))
    fill_w = int(round(bar_w * frac))
    if fill_w > 0:
        display.fill_rect(2, 29, fill_w, 2, *((95, 240, 140) if done else color))
    display.show()


def render_desk_status(display, cfg, now_ts=None):
    display.clear()
    cfg = cfg or {}
    now = time.time() if now_ts is None else float(now_ts)
    title = str(cfg.get('title') or 'ON AIR').upper()[:14]
    sub = str(cfg.get('subtitle') or '').upper()[:15]
    color = parse_hex_color(cfg.get('color'), (255, 59, 48))
    pulse = bool(cfg.get('pulse', True))
    scale = (0.55 + 0.45 * (1.0 if int(now * 2) % 2 == 0 else 0.0)) if pulse else 0.8
    fc = (int(color[0] * scale), int(color[1] * scale), int(color[2] * scale))

    # Crisp 1px rounded frame
    display.fill_rect(1, 0, MATRIX_WIDTH - 2, 1, *fc)
    display.fill_rect(1, MATRIX_HEIGHT - 1, MATRIX_WIDTH - 2, 1, *fc)
    display.fill_rect(0, 1, 1, MATRIX_HEIGHT - 2, *fc)
    display.fill_rect(MATRIX_WIDTH - 1, 1, 1, MATRIX_HEIGHT - 2, *fc)

    if pulse and int(now * 2) % 2 == 0:
        display.fill_rect(4, 4, 2, 2, *color)
        display.fill_rect(MATRIX_WIDTH - 6, 4, 2, 2, *color)

    font = FONT if text_width(title, FONT) <= MATRIX_WIDTH - 8 else FONT_3X5
    ty = 9 if sub else 13
    tx = max(2, (MATRIX_WIDTH - text_width(title, font)) // 2)
    display.draw_text(title, tx, ty, *color, font=font)
    if sub:
        sx = max(2, (MATRIX_WIDTH - text_width(sub, FONT_3X5)) // 2)
        display.draw_text(sub, sx, 19, 215, 222, 232, font=FONT_3X5)
    display.show()


def draw_clock_corner_overlay(display, now_dt=None):
    dt = now_dt or datetime.now(TIMEZONE)
    h = dt.hour % 12 or 12
    sep = ':' if dt.second % 2 == 0 else ' '
    txt = f'{h}{sep}{dt.minute:02d}'
    tw = text_width(txt, FONT_3X5)
    x0 = MATRIX_WIDTH - tw - 2
    display.fill_rect(x0 - 1, 0, tw + 3, 7, 4, 6, 10)
    display.draw_text(txt, x0, 1, 235, 240, 250, font=FONT_3X5)


def render_notification_overlay(display, notif, scroll_tick=0, now_ms=None):
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    created = int(notif.get('createdAtMs') or 0)
    dur_ms = max(1000, int(notif.get('durationSec') or 30) * 1000)
    elapsed = max(0, now - created)
    rem_frac = max(0.0, min(1.0, 1.0 - elapsed / dur_ms))
    color = parse_hex_color(notif.get('color'), (79, 156, 255))
    icon = NOTIF_ICONS.get(str(notif.get('icon') or 'bell').lower(), NOTIF_ICONS['bell'])
    title = str(notif.get('title') or 'ALERT').upper()[:12]
    body = str(notif.get('body') or '').strip()

    display.clear()
    # Bright pulsing border for first 3 seconds, then subtle border
    flash = elapsed < 3000 and ((elapsed // 250) % 2 == 0)
    bc = color if flash else (color[0] // 2, color[1] // 2, color[2] // 2)
    display.fill_rect(0, 0, MATRIX_WIDTH, 1, *bc)
    display.fill_rect(0, 0, 1, MATRIX_HEIGHT - 1, *bc)
    display.fill_rect(MATRIX_WIDTH - 1, 0, 1, MATRIX_HEIGHT - 1, *bc)

    display.draw_icon(icon, 3, 3, *color)
    display.draw_text(title, 10, 3, *color, font=FONT_3X5)
    display.fill_rect(2, 10, MATRIX_WIDTH - 4, 1, 35, 45, 62)

    if body:
        lines = wrap_lines(body, MATRIX_WIDTH - 6, FONT_3X5, max_lines=2)
        if len(wrap_lines(body, MATRIX_WIDTH - 6, FONT_3X5, max_lines=5)) > 2:
            span = text_width(body, FONT_3X5) + MATRIX_WIDTH
            sx = MATRIX_WIDTH - (scroll_tick % max(1, span))
            display.draw_text(body, sx, 16, 240, 245, 252, font=FONT_3X5)
            display.fill_rect(0, 11, 2, 18, 0, 0, 0)
            display.fill_rect(MATRIX_WIDTH - 2, 11, 2, 18, 0, 0, 0)
            display.fill_rect(0, 0, 1, MATRIX_HEIGHT - 1, *bc)
            display.fill_rect(MATRIX_WIDTH - 1, 0, 1, MATRIX_HEIGHT - 1, *bc)
        else:
            sy = 16 if len(lines) == 1 else 13
            for i, line in enumerate(lines):
                lx = max(3, (MATRIX_WIDTH - text_width(line, FONT_3X5)) // 2)
                display.draw_text(line, lx, sy + i * 7, 240, 245, 252, font=FONT_3X5)

    # Draining progress line at y=31
    fill_w = int(round(MATRIX_WIDTH * rem_frac))
    if fill_w > 0:
        display.fill_rect(0, MATRIX_HEIGHT - 1, fill_w, 1, *color)
    display.show()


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
        self.nfl = NFLDisplay(display)
        self.calendar = CalendarDisplay(display)
        self.bus = BusDisplay(display)
        self.anim = anim_mod.AnimationEngine() if anim_mod else None
        self._local_notif = None
        self._active_overlay = False
        self._last_fetch = {'subway': 0.0, 'weather': 0.0, 'mlb': 0.0, 'nfl': 0.0, 'bus': 0.0}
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
                if prev.get('nfl') != merged.get('nfl'):
                    self._last_fetch['nfl'] = 0.0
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
            for s in ('subway', 'subway_fulton', 'nfl', 'mlb', 'weather', 'calendar', 'clock', 'animation', 'bus'):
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

    def _pick_active_notification(self, st, now_ms):
        n = st.get('notification') or {}
        if n.get('id') and not n.get('dismissed'):
            created = int(n.get('createdAtMs') or 0)
            dur_ms = max(1000, min(600000, int(n.get('durationSec') or 30) * 1000))
            if created - 60000 <= now_ms < created + dur_ms:
                return n
        if self._local_notif:
            created = int(self._local_notif.get('createdAtMs') or 0)
            dur_ms = max(1000, int(self._local_notif.get('durationSec') or 25) * 1000)
            if created <= now_ms < created + dur_ms:
                return self._local_notif
            self._local_notif = None
        rem = self.calendar.check_reminder(st.get('calendar'), now_ms)
        if rem:
            self._local_notif = rem
            return rem
        return None

    def render_once(self):
        self.reload_state_file()
        screen, st = self.effective_screen()
        self.display.set_brightness(st.get('brightness', 60))
        now_ms = int(time.time() * 1000)
        if screen != 'off':
            self.calendar.reload_file()
            notif = self._pick_active_notification(st, now_ms)
            if notif is not None:
                self._active_overlay = True
                render_notification_overlay(self.display, notif, scroll_tick=self._scroll_tick, now_ms=now_ms)
                self._scroll_tick += 1
                self._last_screen_rendered = screen
                self._maybe_write_runtime(st)
                return
        self._active_overlay = False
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
        elif screen == 'nfl':
            self.nfl.render(st.get('nfl', {}))
        elif screen == 'calendar':
            self.calendar.render(st.get('calendar', {}), scroll_tick=self._scroll_tick)
            self._scroll_tick += 1
        elif screen == 'timer':
            render_timer(self.display, st.get('timer', {}))
        elif screen == 'desk_status':
            render_desk_status(self.display, st.get('deskStatus', {}))
        elif screen == 'animation':
            if self.anim is not None:
                self.anim.render(self.display, st.get('animation', {}), line_colors=LINE_COLORS, draw_clock_overlay=draw_clock_corner_overlay)
            else:
                render_clock(self.display)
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
                self.nfl.last_error,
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
            'nflCount': len(self.nfl.games),
            'calendarCount': len(self.calendar.events),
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
                nfl_ttl = NFL_LIVE_REFRESH_SEC if self.nfl.has_live else NFL_REFRESH_SEC
                if force or (now - self._last_fetch['nfl']) >= nfl_ttl:
                    self.nfl.fetch_games()
                    self._last_fetch['nfl'] = time.time()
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
                cur_scr = self.local_screen_override or self.state.get('screen')
                scrolling = (
                    self._active_overlay
                    or cur_scr == 'calendar'
                    or (cur_scr == 'message' and bool(self.state.get('message', {}).get('scroll')))
                )
                anim_cfg = self.state.get('animation', {})
            if cur_scr == 'animation' and anim_mod is not None and not self._active_overlay:
                time.sleep(anim_mod.AnimationEngine.frame_interval(anim_cfg))
            else:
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
