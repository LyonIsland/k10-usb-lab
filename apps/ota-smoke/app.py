"""Heartbeat for verifying wireless deployment without enabling peripherals."""

ticks = 0


def start(board):
    global ticks
    ticks = 0


def tick(board, now_ms):
    global ticks
    ticks += 1


def status():
    return {'scenario': 'ota-smoke', 'ticks': ticks}
