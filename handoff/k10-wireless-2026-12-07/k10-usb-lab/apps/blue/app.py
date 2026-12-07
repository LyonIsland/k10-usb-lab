"""OTA demo v1: steady low-brightness blue light; no audio."""
VERSION = 'blue-v1'

def start(board):
    board.rgb({'color': '#2040ff', 'brightness': 2})
    board.text({'text': 'OTA blue-v1\nWi-Fi program installed', 'font_size': 24})

def tick(board, now):
    pass

def status():
    return {'version': VERSION, 'behavior': 'steady blue', 'color': '#2040ff', 'audio': 'disabled'}
