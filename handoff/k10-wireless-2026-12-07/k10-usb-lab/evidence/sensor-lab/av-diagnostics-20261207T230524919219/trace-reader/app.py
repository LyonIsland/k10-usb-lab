def start(board):
    global trace
    try:
        with open('user_apps/media-startup.trace') as stream:
            trace = stream.read(450)
    except OSError:
        trace = ''

def status():
    return {'media_trace': trace}
