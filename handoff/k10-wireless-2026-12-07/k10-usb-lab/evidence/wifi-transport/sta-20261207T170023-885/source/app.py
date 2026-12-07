import time

def start(device):
    global web, connected_at, disconnected_at, outage_observed, recovered_at
    web = device._camera_web
    connected_at = disconnected_at = recovered_at = None
    outage_observed = False

def tick(board, now):
    global connected_at, disconnected_at, outage_observed, recovered_at
    if disconnected_at is not None:
        if recovered_at is None:
            if not web.wlan.isconnected():
                outage_observed = True
            elif outage_observed and web.ip:
                recovered_at = now
        return
    if web.ip and connected_at is None:
        connected_at = now
    if connected_at is not None and time.ticks_diff(now, connected_at) >= 25000:
        web.wlan.disconnect()
        disconnected_at = now

def status():
    return {'scenario': 'sta-reconnect', 'disconnected_at_ms': disconnected_at,
            'outage_observed': outage_observed,
            'recovery_ms': time.ticks_diff(recovered_at, disconnected_at) if recovered_at is not None else None}
