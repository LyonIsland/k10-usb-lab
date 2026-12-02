"""Small authenticated RPC envelope shared by MicroPython and the Mac."""
import binascii
import hashlib


METHODS = (
    "probe", "status", "rgb", "text", "sensors", "sd",
    "camera_preview", "camera_stop", "asr_start", "asr_stop", "tts",
    "audio_record", "audio_play", "ai_mode", "ai_read",
    "car_status", "car_pulse", "car_stop",
)


def tag(key, prefix, nonce, body):
    block = key + bytes(64 - len(key))
    inner = bytes(bytearray([value ^ 0x36 for value in block]))
    outer = bytes(bytearray([value ^ 0x5c for value in block]))
    message = (prefix + ":" + nonce + ":" + body).encode()
    digest = hashlib.sha256(outer + hashlib.sha256(inner + message).digest()).digest()
    return binascii.hexlify(digest).decode()


def equal(first, second):
    if not isinstance(second, str) or len(first) != len(second):
        return False
    difference = 0
    for left, right in zip(first, second):
        difference |= ord(left) ^ ord(right)
    return difference == 0
