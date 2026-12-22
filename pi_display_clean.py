#!/usr/bin/env python3
"""
RGB Matrix Display for Raspberry Pi with USB Clicker Control
Clean, working version with 2-column subway display
"""
import time
import requests
from rgbmatrix import RGBMatrix, RGBMatrixOptions
import json
from flask import Flask, jsonify, request
from flask_cors import CORS
import threading
import os
os.environ['FLASK_SKIP_DOTENV'] = '1'
def configure_matrix():
    options = RGBMatrixOptions()
    options.led_rgb_sequence = "RBG"  # Fix blue/green swap
    options.rows = 32
    options.cols = 64
    options.hardware_mapping = 'regular'
    options.brightness = 60
    options.disable_hardware_pulsing = True
    return RGBMatrix(options=options)
# 5-wide font for better readability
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
    ' ': [[0,0,0,0,0],[0,0,0,0,0],[0,0,0,0,0],[0,0,0,0,0],[0,0,0,0,0]],
    '-': [[0,0,0,0,0],[0,0,0,0,0],[1,1,1,1,1],[0,0,0,0,0],[0,0,0,0,0]],
    '%': [[1,1,0,0,1],[1,1,0,1,0],[0,0,1,0,0],[0,1,0,1,1],[1,0,0,1,1]],
}
# MTA Official Line Colors
LINE_COLORS = {
    'A': (0, 90, 255), 'C': (0, 90, 255), 'E': (0, 90, 255),  # Blue
    '1': (255, 40, 40), '2': (255, 40, 40), '3': (255, 40, 40),  # Red
    '4': (100, 200, 100), '5': (100, 200, 100), '6': (100, 200, 100),  # Green
    'J': (180, 100, 50), 'Z': (180, 100, 50),  # Brown
    'R': (255, 200, 0), 'W': (255, 200, 0), 'N': (255, 200, 0), 'Q': (255, 200, 0),  # Yellow
    'L': (160, 160, 170), 'G': (74, 167, 71), 'B': (255, 80, 0), 'D': (255, 80, 0), 'F': (255, 80, 0), 'M': (255, 80, 0),
}
# Icons
UP_ARROW = [[0,0,1,0,0],[0,1,1,1,0],[1,0,1,0,1],[0,0,1,0,0],[0,0,1,0,0]]
DOWN_ARROW = [[0,0,1,0,0],[0,0,1,0,0],[1,0,1,0,1],[0,1,1,1,0],[0,0,1,0,0]]
TRAIN_ICON = [[1,1,1,1,1,1],[1,0,1,1,0,1],[1,1,1,1,1,1],[1,1,1,1,1,1],[0,1,0,0,1,0]]
# Subway pages — Transiter stop IDs (https://demo.transiter.dev). Edit freely.
# routes_filter: None = show all lines; or e.g. frozenset({'N','Q','R','4','5','6'})
# trip_matcher: optional (route, headsign) -> bool. If set, routes_filter is ignored.
# Home: A/C/E at 14 St-8 Av (A31) + L at 6 Av (L02); L has no platform at 8 Av.
def _match_home_14_8_av(route, headsign):
    h = headsign or ''
    if route == 'A':
        return 'Downtown' in h
    if route == 'L':
        return 'Brooklyn' in h
    return False
SUBWAY_PAGES = {
    'home': {
        'stop_ids': ['A31', 'L02'],
        'label': '14-8AV',
        'routes_filter': None,
        'trip_matcher': _match_home_14_8_av,
    },
    'fulton': {
        'stop_ids': ['A38', '418'],
        'label': 'FULTON',
        'routes_filter': None,
    },
}
def _fetch_transiter_stop(stop_id):
    """Direct GET first (reliable on Pi); fall back to CORS proxy if needed."""
    url = f'https://demo.transiter.dev/systems/us-ny-subway/stops/{stop_id}'
    try:
        r = requests.get(url, timeout=18)
        r.raise_for_status()
        return r.json()
    except Exception as e1:
        try:
            proxied = f'https://api.allorigins.win/get?url={requests.utils.quote(url)}'
            r = requests.get(proxied, timeout=22)
            return json.loads(r.json()['contents'])
        except Exception as e2:
            raise RuntimeError(f'transiter {stop_id}: {e1!r}; proxy: {e2!r}') from e2
class MatrixDisplay:
    def __init__(self, matrix):
        self.matrix = matrix
        self.canvas = matrix.CreateFrameCanvas()
        
    def clear(self):
        self.canvas.Clear()
        
    def set_pixel(self, x, y, r, g, b):
        if 0 <= x < 64 and 0 <= y < 32:
            self.canvas.SetPixel(x, y, r, g, b)
            
    def draw_text(self, text, x, y, r, g, b):
        current_x = x
        for char in text.upper():
            if char in FONT:
                char_data = FONT[char]
                for row in range(len(char_data)):
                    for col in range(len(char_data[row])):
                        if char_data[row][col] == 1:
                            self.set_pixel(current_x + col, y + row, r, g, b)
                current_x += len(char_data[0]) + 1
                
    def draw_icon(self, icon_data, x, y, r, g, b):
        for row in range(len(icon_data)):
            for col in range(len(icon_data[row])):
                if icon_data[row][col] == 1:
                    self.set_pixel(x + col, y + row, r, g, b)
                    
    def draw_circle(self, x, y, letter, r, g, b):
        """Draw filled circle with letter in center"""
        # 7x7 circle
        for py in range(7):
            for px in range(7):
                # Simple circle shape
                if (px == 0 or px == 6) and (py == 0 or py == 6):
                    continue  # Skip corners
                self.set_pixel(x + px, y + py, r, g, b)
        
        # Draw letter in black (negative space) - center it
        if letter in FONT:
            char_data = FONT[letter]
            ox = 1  # offset to center 5-wide in 7-wide circle
            oy = 1
            for row in range(len(char_data)):
                for col in range(len(char_data[row])):
                    if char_data[row][col] == 1:
                        self.set_pixel(x + ox + col, y + oy + row, 0, 0, 0)
                        
    def show(self):
        self.canvas = self.matrix.SwapOnVSync(self.canvas)
class SubwayDisplay:
    def __init__(self, display, page_key='home'):
        self.display = display
        self.trains = []
        if page_key not in SUBWAY_PAGES:
            raise ValueError(f'Unknown subway page {page_key!r}')
        self.page_key = page_key
        self._page = SUBWAY_PAGES[page_key]
    def fetch_trains(self):
        try:
            all_trains = []
            filt = self._page['routes_filter']
            matcher = self._page.get('trip_matcher')
            for stop_id in self._page['stop_ids']:
                try:
                    data = _fetch_transiter_stop(stop_id)
                except Exception as e:
                    print(f'  Stop {stop_id}: {e}')
                    continue
                if 'stopTimes' not in data:
                    continue
                for st in data['stopTimes']:
                    route = st.get('trip', {}).get('route', {}).get('id', '')
                    headsign = st.get('headsign', '') or ''
                    if matcher is not None:
                        if not matcher(route, headsign):
                            continue
                    elif filt is not None and route not in filt:
                        continue
                    if route and 'departure' in st and st['departure'].get('time'):
                        dep_time = st['departure']['time']
                        if isinstance(dep_time, str):
                            try:
                                dep_time = int(dep_time)
                            except Exception:
                                continue
                        minutes = int((dep_time - time.time()) / 60)
                        if 0 <= minutes < 60:
                            direction = 'U' if 'Uptown' in headsign else 'D'
                            all_trains.append({
                                'line': route,
                                'minutes': minutes,
                                'direction': direction
                            })
            self.trains = sorted(all_trains, key=lambda x: x['minutes'])[:6]
            if not self.trains:
                if self.page_key == 'fulton':
                    self.trains = [
                        {'line': 'A', 'minutes': 2, 'direction': 'U'},
                        {'line': 'C', 'minutes': 5, 'direction': 'U'},
                        {'line': '4', 'minutes': 10, 'direction': 'U'},
                        {'line': '5', 'minutes': 14, 'direction': 'U'},
                    ]
                else:
                    self.trains = [
                        {'line': 'A', 'minutes': 3, 'direction': 'D'},
                        {'line': 'L', 'minutes': 6, 'direction': 'D'},
                        {'line': 'A', 'minutes': 10, 'direction': 'D'},
                        {'line': 'L', 'minutes': 14, 'direction': 'D'},
                    ]
                print(f'⚠️  Sample: {len(self.trains)} trains ({self._page["label"]})')
            else:
                print(f'✅ Subway [{self._page["label"]}]: {len(self.trains)} trains at {time.strftime("%H:%M:%S")}')
            return True
        except Exception as e:
            print(f'❌ Subway [{self._page.get("label", "?")}]: {e}')
            self.trains = [
                {'line': 'A', 'minutes': 3, 'direction': 'D'},
                {'line': 'L', 'minutes': 8, 'direction': 'D'},
            ]
            return True
    def render(self):
        self.display.clear()
        label = self._page['label'][:6]
        # Header: Train icon + station label
        self.display.draw_icon(TRAIN_ICON, 0, 0, 100, 150, 255)
        self.display.draw_text(label, 8, 1, 200, 200, 220)
        
        # Two columns of 3 trains each
        # Left column: x=0, Right column: x=32
        for idx, train in enumerate(self.trains[:6]):
            col_x = 0 if idx < 3 else 32
            row_idx = idx % 3
            y = 9 + (row_idx * 7)
            
            line = train['line']
            minutes = train['minutes']
            direction = train['direction']
            
            # Get colors
            line_color = LINE_COLORS.get(line, (180, 180, 200))
            time_color = (255, 50, 50) if minutes <= 1 else (255, 200, 0) if minutes <= 5 else (100, 255, 100)
            
            # Draw line circle (7px wide)
            self.display.draw_circle(col_x, y, line, *line_color)
            
            # Draw arrow (5px wide, starts at x+8)
            arrow = UP_ARROW if direction == 'U' else DOWN_ARROW
            arrow_color = (100, 255, 100) if direction == 'U' else (255, 150, 100)
            self.display.draw_icon(arrow, col_x + 8, y + 1, *arrow_color)
            
            # Draw time (starts at x+14)
            time_str = str(minutes) + 'M' if minutes > 0 else 'NOW'
            self.display.draw_text(time_str, col_x + 14, y + 1, *time_color)
        
        self.display.show()
class WeatherDisplay:
    def __init__(self, display):
        self.display = display
        self.weather = None
        
    def fetch_weather(self):
        try:
            r = requests.get('https://wttr.in/10038?format=j1', timeout=10)
            data = r.json()
            self.weather = {
                'temp': round(float(data['current_condition'][0]['temp_F'])),
                'condition': data['current_condition'][0]['weatherDesc'][0]['value'],
            }
            print(f'✅ Weather: {self.weather["temp"]}°F')
            return True
        except Exception as e:
            print(f'❌ Weather: {e}')
            return False
            
    def render(self):
        self.display.clear()
        if not self.weather:
            self.display.draw_text('LOAD', 25, 12, 255, 255, 0)
            self.display.show()
            return
            
        # Simple weather display
        self.display.draw_text('NYC', 0, 2, 100, 180, 255)
        self.display.draw_text(f"{self.weather['temp']}F", 0, 10, 255, 200, 100)
        
        # Condition
        cond = self.weather['condition'][:8].upper()
        self.display.draw_text(cond, 0, 18, 200, 200, 255)
        
        self.display.show()
class MLBDisplay:
    def __init__(self, display):
        self.display = display
        self.standings = None
        
    def fetch_standings(self):
        try:
            r = requests.get('https://statsapi.mlb.com/api/v1/standings?leagueId=104&season=2024&standingsTypes=regularSeason', timeout=10)
            data = r.json()
            nl_east = next((r for r in data['records'] if r['division']['id'] == 204), None)
            if nl_east:
                abbr = {'Atlanta Braves':'ATL', 'New York Mets':'NYM', 'Philadelphia Phillies':'PHI'}
                self.standings = []
                for team in nl_east['teamRecords'][:3]:
                    self.standings.append({
                        'name': abbr.get(team['team']['name'], team['team']['name'][:3]),
                        'wins': team['wins'],
                        'losses': team['losses']
                    })
                print(f'✅ MLB: {len(self.standings)} teams')
                return True
        except Exception as e:
            print(f'❌ MLB: {e}')
        return False
            
    def render(self):
        self.display.clear()
        if not self.standings:
            self.display.draw_text('LOAD', 25, 12, 255, 255, 0)
            self.display.show()
            return
            
        self.display.draw_text('NL EAST', 8, 0, 255, 100, 100)
        
        for idx, team in enumerate(self.standings[:3]):
            y = 9 + (idx * 7)
            color = (100, 255, 100) if idx == 0 else (180, 180, 200)
            self.display.draw_text(team['name'], 0, y, *color)
            self.display.draw_text(str(team['wins']), 20, y, 100, 200, 255)
            self.display.draw_text(str(team['losses']), 32, y, 255, 150, 100)
        
        self.display.show()
class BusDisplay:
    def __init__(self, display):
        self.display = display
        self.buses = [{'minutes': 5}, {'minutes': 12}, {'minutes': 20}]
        
    def fetch_buses(self):
        # Sample M15 bus data
        print('⚠️  Sample bus data')
        return True
            
    def render(self):
        self.display.clear()
        self.display.draw_text('M15', 0, 2, 255, 150, 0)
        self.display.draw_text('WALL ST', 0, 10, 200, 200, 220)
        
        for idx, bus in enumerate(self.buses[:3]):
            y = 18 + (idx * 4)
            m = bus['minutes']
            color = (255, 50, 50) if m <= 2 else (255, 200, 0) if m <= 5 else (100, 255, 100)
            time_str = f'{m}M'
            self.display.draw_text(time_str, 0, y, *color)
        
        self.display.show()
# Global state
current_screen = 'subway'
auto_rotate = False
matrix = None
display = None
weather = None
mlb = None
subway_home = None
subway_fulton = None
bus = None
app = Flask(__name__)
CORS(app)
@app.route('/api/screen', methods=['POST'])
def set_screen():
    global current_screen, auto_rotate
    data = request.json
    if 'screen' in data and data['screen'] in ['weather', 'mlb', 'subway', 'subway_fulton', 'bus', 'off']:
        current_screen = data['screen']
        print(f'📺 API: {current_screen}')
    if 'auto_rotate' in data:
        auto_rotate = data['auto_rotate']
    return jsonify({'success': True, 'current': current_screen})
@app.route('/api/status', methods=['GET'])
def get_status():
    return jsonify({'screen': current_screen, 'auto_rotate': auto_rotate})
def clicker_listener():
    """Listen for USB clicker button presses"""
    global current_screen
    screens = ['subway', 'subway_fulton', 'bus', 'weather', 'mlb']
    
    try:
        from evdev import InputDevice, categorize, ecodes
        device = InputDevice('/dev/input/event3')
        print(f'🎮 Clicker ready: {device.name}')
        
        for event in device.read_loop():
            if event.type == ecodes.EV_KEY:
                key_event = categorize(event)
                if key_event.keystate == 1:  # Key press
                    current_idx = screens.index(current_screen) if current_screen in screens else 0
                    current_screen = screens[(current_idx + 1) % len(screens)]
                    print(f'🎮 Clicked! → {current_screen}')
    except Exception as e:
        print(f'⚠️  Clicker unavailable: {e}')
def display_loop():
    global current_screen
    last_update = 0
    
    while True:
        now = time.time()
        
        # Refresh every 10 seconds
        if (now - last_update) >= 10:
            print(f'🔄 Refreshing at {time.strftime("%H:%M:%S")}...')
            weather.fetch_weather()
            mlb.fetch_standings()
            subway_home.fetch_trains()
            subway_fulton.fetch_trains()
            bus.fetch_buses()
            last_update = now
        
        # Render
        if current_screen == 'off':
            display.clear()
            display.show()
        elif current_screen == 'weather':
            weather.render()
        elif current_screen == 'mlb':
            mlb.render()
        elif current_screen == 'subway':
            subway_home.render()
        elif current_screen == 'subway_fulton':
            subway_fulton.render()
        elif current_screen == 'bus':
            bus.render()
            
        time.sleep(1)
def main():
    global matrix, display, weather, mlb, subway_home, subway_fulton, bus
    
    print('🎨 RGB Matrix Display')
    print('🌐 API: http://192.168.1.123:5000')
    print('🎮 Press USB clicker to change screens!')
    print('🔄 Data refreshes every 10 seconds')
    
    matrix = configure_matrix()
    display = MatrixDisplay(matrix)
    weather = WeatherDisplay(display)
    mlb = MLBDisplay(display)
    subway_home = SubwayDisplay(display, 'home')
    subway_fulton = SubwayDisplay(display, 'fulton')
    bus = BusDisplay(display)
    
    # Initial fetch
    print('📥 Loading initial data...')
    weather.fetch_weather()
    mlb.fetch_standings()
    subway_home.fetch_trains()
    subway_fulton.fetch_trains()
    bus.fetch_buses()
    
    # Start clicker listener thread
    clicker_thread = threading.Thread(target=clicker_listener, daemon=True)
    clicker_thread.start()
    
    # Start display loop
    display_thread = threading.Thread(target=display_loop, daemon=True)
    display_thread.start()
    
    # Run Flask
    app.run(host='0.0.0.0', port=5000, debug=False)
if __name__ == '__main__':
    main()
