"""Serve the phone preview through its authenticated Cloudflare relay."""

import base64
import os
from pathlib import Path
from time import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from starlette.responses import PlainTextResponse

PREVIEW_DIR = Path(__file__).resolve().parent / "data" / "phone-preview"
VERIFY_KEY = serialization.load_pem_public_key((PREVIEW_DIR / "origin-public.pem").read_bytes())
SIGNATURE_LIFETIME = 30
seen = {}

os.environ["COZMO_EVIDENCE_DIR"] = str(PREVIEW_DIR / "sweeps")
from app import EVIDENCE, app as claim_app  # Import after choosing where new claims are saved.

if EVIDENCE != PREVIEW_DIR / "sweeps":
    raise RuntimeError("The phone preview requires a separate evidence directory.")


def authorized(scope) -> bool:
    header = dict(scope["headers"]).get(b"x-cozmo-proof", b"")
    try:
        stamp, nonce, encoded = header.split(b".")
        now = int(time())
        expires = int(stamp) + SIGNATURE_LIFETIME
        if int(stamp) > now + 5 or now > expires or nonce in seen:
            return False
        path = scope["raw_path"]
        if scope["query_string"]:
            path += b"?" + scope["query_string"]
        data = b"\n".join((stamp, nonce, scope.get("method", "GET").encode(), path))
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) != 64:
            return False
        signature = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        VERIFY_KEY.verify(signature, data, ec.ECDSA(hashes.SHA256()))
    except (ValueError, InvalidSignature):
        return False
    for old in [value for value, expiry in seen.items() if expiry < now]:
        del seen[old]
    seen[nonce] = expires
    return True


async def app(scope, receive, send):
    if scope["type"] in ("http", "websocket") and not authorized(scope):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = PlainTextResponse("Not found", status_code=404, headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)
        return

    async def private_response(message):
        if message["type"] == "http.response.start":
            headers = [(name, value) for name, value in message["headers"] if name != b"cache-control"]
            message = {**message, "headers": [*headers, (b"cache-control", b"private, no-store")]}
        await send(message)

    await claim_app(scope, receive, private_response)
