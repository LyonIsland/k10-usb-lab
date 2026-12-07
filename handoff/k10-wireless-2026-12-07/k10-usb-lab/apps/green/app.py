"""OTA demo v2: quiet green pulse, driven by nonblocking ticks."""
import time
VERSION = 'green-v2'
last_change = None
on = False
transitions = 0

def start(board):
    board.rgb({'color': '#00cc66', 'brightness': 2})
    board.text({'text': 'OTA green-v2\nWi-Fi update is running', 'font_size': 24})

def tick(board, now):
    global last_change, on, transitions
    if last_change is None or time.ticks_diff(now, last_change) >= 1000:
        last_change = now
        on = not on
        transitions += 1
        board.rgb({'color': '#00cc66' if on else '#000000', 'brightness': 2})

def status():
    return {'version': VERSION, 'behavior': 'green pulse every 1s', 'on': on, 'transitions': transitions, 'audio': 'disabled'}
