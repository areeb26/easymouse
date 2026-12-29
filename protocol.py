"""Wire format shared by the server and the clients: one JSON object per line."""
import hashlib
import hmac
import json

PORT = 24850
MAX_LINE = 4096


def encode(msg):
    return (json.dumps(msg, separators=(",", ":")) + "\n").encode()


def decode(line):
    msg = json.loads(line)
    if not isinstance(msg, dict):
        raise ValueError("message is not an object")
    return msg


def sign(token, *parts):
    """Both sides prove they know the token without ever sending it."""
    return hmac.new(token.encode(), "|".join(parts).encode(), hashlib.sha256).hexdigest()
