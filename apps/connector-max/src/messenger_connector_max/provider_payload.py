"""Shared bounded MAX response reader and strict JSON parser; no provider I/O."""

import json
import math

import httpx

MAX_RESPONSE_BYTES = 128 * 1024
MAX_JSON_DEPTH = 64
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1


class MaxContractError(ValueError):
    """Only a stable code is exposed, never provider bodies or submitted values."""


def object_value(value) -> dict:
    if type(value) is not dict:
        raise MaxContractError("invalid_provider_payload")
    return value


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise MaxContractError("invalid_provider_payload")
        value[key] = item
    return value


def _json_integer(value):
    if len(value) > 20:
        raise MaxContractError("invalid_provider_payload")
    number = int(value)
    if not INT64_MIN <= number <= INT64_MAX:
        raise MaxContractError("invalid_provider_payload")
    return number


def _nonfinite_number(_value):
    raise MaxContractError("invalid_provider_payload")


def _json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise MaxContractError("invalid_provider_payload")
    return number


def _validate_json_tree(value):
    # Inspect even ignored extension fields. Escaped lone surrogates are accepted
    # by json.loads, and overflowing exponents otherwise become Python infinity.
    # An iterative walk does not consume the process recursion budget.
    pending = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if type(item) in (dict, list):
            if depth > MAX_JSON_DEPTH:
                raise MaxContractError("invalid_provider_payload")
            if type(item) is dict:
                for key, child in item.items():
                    key.encode("utf-8")
                    pending.append((child, depth + 1))
            else:
                pending.extend((child, depth + 1) for child in item)
        elif type(item) is str:
            item.encode("utf-8")


def parse_payload(raw: bytes) -> dict:
    if type(raw) is not bytes or not raw or len(raw) > MAX_RESPONSE_BYTES:
        raise MaxContractError("invalid_provider_payload")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_int=_json_integer, parse_float=_json_float, parse_constant=_nonfinite_number)
        _validate_json_tree(value)
    except (ValueError, UnicodeError, RecursionError):
        raise MaxContractError("invalid_provider_payload") from None
    return object_value(value)


async def read_payload(response: httpx.Response) -> dict:
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise MaxContractError("provider_response_invalid")
    raw = bytearray()
    # With identity encoding these are the exact body bytes. aiter_bytes also
    # supports already-buffered synthetic responses from the injected test transport.
    async for chunk in response.aiter_bytes(chunk_size=4096):
        if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
            raise MaxContractError("provider_response_invalid")
        raw.extend(chunk)
    return parse_payload(bytes(raw))
