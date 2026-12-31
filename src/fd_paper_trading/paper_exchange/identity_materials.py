"""Bounded, separately encrypted evidence for manual identity review."""

import base64
import binascii
import json
import re

from cryptography.fernet import Fernet, InvalidToken

from ..errors import APIError

PHOTO_BYTES = 650 * 1024
PHOTO_CHARS = 4 * ((PHOTO_BYTES + 2) // 3)
BODY_BYTES = 2 * PHOTO_CHARS + 1024
RETENTION_SECONDS = 30 * 86400


def cpf_digits(raw: str) -> str:
    if not re.fullmatch(r"(?:[0-9]{11}|[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2})", raw):
        raise APIError("invalid_cpf", "Enter a valid CPF", 422)
    cpf = raw.replace(".", "").replace("-", "")
    digits = [int(ch) for ch in cpf]
    if len(set(digits)) == 1 or any(
        (sum(n * weight for n, weight in zip(digits[:length], range(length + 1, 1, -1))) * 10)
        % 11 % 10 != digits[length] for length in (9, 10)
    ):
        raise APIError("invalid_cpf", "Enter a valid CPF", 422)
    return cpf


def photo(value: str) -> str:
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raw = b""
    if (not 4 < len(raw) <= PHOTO_BYTES or not raw.startswith(b"\xff\xd8\xff")
            or not raw.endswith(b"\xff\xd9") or not valid_jpeg_frame(raw)):
        raise APIError("invalid_identity_photo", "Upload a JPEG within the allowed size", 422)
    return base64.b64encode(raw).decode("ascii")


def valid_jpeg_frame(raw: bytes) -> bool:
    offset = 2
    while offset < len(raw) and raw[offset] == 0xff:
        while offset < len(raw) and raw[offset] == 0xff:
            offset += 1
        if offset + 2 >= len(raw):
            break
        marker = raw[offset]
        offset += 1
        length = int.from_bytes(raw[offset:offset + 2], "big")
        if marker in (0xda, 0xd9) or length < 2 or offset + length > len(raw):
            break
        if marker in (0xc0, 0xc1, 0xc2) and length >= 8:
            height = int.from_bytes(raw[offset + 3:offset + 5], "big")
            width = int.from_bytes(raw[offset + 5:offset + 7], "big")
            return 0 < width <= 1800 and 0 < height <= 1800
        offset += length
    return False


def seal(key: str, user_id, cpf: str | None, front: str, back: str | None, *,
         legal_name: str | None = None, document_type: str | None = None,
         document_number: str | None = None, selfie: str | None = None) -> bytes:
    payload = {"front": photo(front), "back": photo(back) if back is not None else None}
    if cpf is not None:
        payload["cpf"] = cpf_digits(cpf)
    if legal_name is not None:
        payload.update(legal_name=legal_name, document_type=document_type, document_number=document_number,
                       selfie=photo(selfie) if selfie is not None else None)
    return Fernet(key).encrypt(user_id.bytes + json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())


def unseal(key: str, user_id, sealed: bytes) -> dict:
    try:
        data = Fernet(key).decrypt(sealed)
        if data[:16] == user_id.bytes:
            return json.loads(data[16:])
    except (InvalidToken, ValueError):
        pass
    raise APIError("identity_materials_unavailable", "Identity materials could not be opened", 503)
