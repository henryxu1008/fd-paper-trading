"""Read-only TRON Nile receipt verification for an explicitly configured test token."""

import asyncio
import json
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Mapping

import httpx

from ..errors import APIError

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
SOLIDITY_RECEIPT = "https://nile.trongrid.io/walletsolidity/gettransactioninfobyid"
TRANSFER = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
HEX_32 = re.compile(r"[a-fA-F0-9]{64}", re.ASCII)
HEX_20 = re.compile(r"[a-fA-F0-9]{40}", re.ASCII)
MAX_RECEIPT = 256 * 1024


def address_hex(address: str) -> str:
    """Convert a canonical TRON Base58Check address to its 20-byte TVM form."""
    if len(address) != 34 or not address.startswith("T"):
        raise ValueError("Invalid TRON address")
    value = 0
    for letter in address:
        value = value * 58 + ALPHABET.index(letter)
    raw = value.to_bytes(25, "big")
    payload, checksum = raw[:21], raw[21:]
    if payload[0] != 0x41 or sha256(sha256(payload).digest()).digest()[:4] != checksum:
        raise ValueError("Invalid TRON address checksum")
    return payload[1:].hex()


@dataclass(frozen=True)
class NileSettings:
    contract: str
    addresses: tuple[str, ...]
    payout_address: str | None = None

    @classmethod
    def read(cls, env: Mapping[str, str]) -> "NileSettings | None":
        if env.get("FD_TRON_NILE_ENABLED") != "1":
            return None
        contract = env.get("FD_TRON_NILE_TEST_TOKEN", "").strip()
        addresses = tuple(item.strip() for item in env.get("FD_TRON_NILE_ADDRESSES", "").split(",") if item.strip())
        payout = env.get("FD_TRON_NILE_PAYOUT_ADDRESS", "").strip() or None
        try:
            address_hex(contract)
            if not 1 <= len(addresses) <= 500 or len(set(addresses)) != len(addresses) or contract in addresses:
                raise ValueError
            for address in addresses:
                address_hex(address)
            if payout:
                if payout == contract or payout in addresses:
                    raise ValueError
                address_hex(payout)
        except (ValueError, OverflowError):
            raise ValueError("Configure a valid Nile test contract and distinct receiving and payout addresses") from None
        return cls(contract, addresses, payout)


@dataclass(frozen=True)
class Transfer:
    log_index: int
    amount_atomic: int


@dataclass(frozen=True)
class Verification:
    state: str
    block: int | None = None
    transfers: tuple[Transfer, ...] = ()
    timestamp_ms: int | None = None


def parse_receipt(payload: dict, tx_id: str, contract: str, address: str, *, source: str | None = None) -> Verification:
    if not payload:
        return Verification("pending")
    if str(payload.get("id", "")).lower() != tx_id:
        raise APIError("tron_unavailable", "Nile returned an unexpected transaction", 503)
    receipt, height = payload.get("receipt"), payload.get("blockNumber")
    if not isinstance(receipt, dict) or type(height) is not int or not 0 < height < 2**63:
        raise APIError("tron_unavailable", "Nile returned an incomplete receipt", 503)
    timestamp = payload.get("blockTimeStamp")
    if source is not None and (type(timestamp) is not int or not 0 < timestamp < 2**63):
        raise APIError("tron_unavailable", "Nile returned an incomplete payout timestamp", 503)
    if payload.get("result") == "FAILED" or receipt.get("result") != "SUCCESS":
        if payload.get("result") != "FAILED" and not receipt.get("result"):
            return Verification("unmatched", height, timestamp_ms=timestamp)
        return Verification("failed", height, timestamp_ms=timestamp)

    transfers = []
    logs = payload.get("log", [])
    if not isinstance(logs, list):
        raise APIError("tron_unavailable", "Nile returned incomplete transfer logs", 503)
    for index, event in enumerate(logs):
        if not isinstance(event, dict) or str(event.get("address", "")).lower() != contract:
            continue
        topics, data = event.get("topics"), event.get("data")
        if not isinstance(topics, list) or len(topics) != 3:
            continue
        signature, sender, recipient = topics
        if not isinstance(signature, str) or signature.lower() != TRANSFER:
            continue
        if (not isinstance(recipient, str) or not HEX_32.fullmatch(recipient)
                or not recipient.startswith("0" * 24) or recipient[24:].lower() != address):
            continue
        if (not isinstance(sender, str) or not HEX_32.fullmatch(sender) or not sender.startswith("0" * 24)
                or not isinstance(data, str) or not HEX_32.fullmatch(data)):
            raise APIError("tron_unavailable", "Nile returned an invalid transfer event", 503)
        if sender[24:].lower() in (address, "0" * 40):
            continue
        if source is not None and sender[24:].lower() != source:
            continue
        amount = int(data, 16)
        if amount:
            transfers.append(Transfer(index, amount))
    return Verification("credited" if transfers else "unmatched", height, tuple(transfers), timestamp)


async def verify(settings: NileSettings, tx_id: str, address: str, *, source: str | None = None) -> Verification:
    try:
        async with asyncio.timeout(8), httpx.AsyncClient(timeout=httpx.Timeout(7, connect=3), trust_env=False) as client:
            async with client.stream("POST", SOLIDITY_RECEIPT, json={"value": tx_id, "visible": False}) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_RECEIPT:
                        raise ValueError("Unexpected receipt size")
                    data.extend(chunk)
        payload = json.loads(data)
        if not isinstance(payload, dict):
            raise ValueError("Unexpected receipt body")
    except (ValueError, TimeoutError, httpx.HTTPError):
        raise APIError("tron_unavailable", "Nile receipt service is temporarily unavailable", 503) from None
    return parse_receipt(payload, tx_id, address_hex(settings.contract), address_hex(address),
                         source=address_hex(source) if source else None)
