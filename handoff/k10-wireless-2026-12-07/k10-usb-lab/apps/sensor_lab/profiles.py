"""Profiles matrix. Copy one name into settings.py before packing."""

PROFILES = {
    'controls': (False, False, 150, 1100, 0),
    'microphone': (False, True, 150, 1100, 0),
    'camera_stress': (True, False, 120, 500, 420),
    'audio_camera': (True, True, 175, 1100, 1150),
    'audio_camera_inputs': (True, True, 175, 1100, 1150),
    'camera': (True, False, 250, 1000, 125),
    'video': (True, False, 0, 0, 50),
    'climate': (False, False, 160, 1100, 0),
    'light': (False, False, 160, 1100, 0),
    'accelerometer': (False, False, 160, 1100, 0),
    'buttons': (False, False, 130, 1100, 0),
}

INPUT_GROUPS = {
    'climate': ('climate',),
    'light': ('light',),
    'accelerometer': ('acceleration',),
    'buttons': ('buttons',),
    'microphone': (),
    'video': (),
    'audio_camera': (),
}
DEFAULT_INPUTS = ('climate', 'light', 'acceleration', 'buttons')
STREAM_PROFILES = ('camera', 'video')
