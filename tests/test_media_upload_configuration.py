"""Pure parser checks with synthetic key material; no media or SQL readiness claim."""
import base64
import builtins
from dataclasses import FrozenInstanceError
import io
import json
import os
from pathlib import Path
import socket

import pytest

from messenger_platform_api.media_blob_crypto import MediaKeyRing
from messenger_platform_api import media_upload_configuration as configuration


SYNTHETIC_KEY = b"K"*32  # Deliberately synthetic; never environment or file material.
KEY_VALUE = base64.urlsafe_b64encode(SYNTHETIC_KEY).decode("ascii")


def config(*, active="media1", keys=None, **extra):
    return json.dumps({"active_key_id": active, "keys": {"media1": KEY_VALUE} if keys is None else keys,
        **extra})


def reject(value):
    with pytest.raises(ValueError) as error:
        configuration.parse_media_keyring(value)
    assert type(error.value) is ValueError
    assert error.value.args == ("media_upload_configuration_invalid",)
    assert str(error.value) == "media_upload_configuration_invalid"
    assert error.value.__cause__ is None and error.value.__suppress_context__
    return error.value


def test_exact_synthetic_key_decoding_and_private_immutable_keyring():
    parsed = configuration.parse_media_keyring(config())
    assert type(parsed) is MediaKeyRing and parsed.active_key_id == "media1"
    assert parsed._key("media1") == SYNTHETIC_KEY
    assert repr(parsed) == "MediaKeyRing()" and KEY_VALUE not in repr(parsed)
    with pytest.raises(TypeError):
        parsed._keys["media1"] = b"B"*32
    with pytest.raises(FrozenInstanceError):
        parsed.active_key_id = "other"
    with pytest.raises(FrozenInstanceError):
        parsed._keys = {}
    assert configuration.parse_media_keyring(config())._keys is not parsed._keys


def test_configuration_whitespace_order_and_standard_json_escapes_are_ergonomic():
    values = [config(), json.dumps({"keys": {"media1": KEY_VALUE}, "active_key_id": "media1"}, indent=2),
        "\n\t"+config()+"\r\n ",
        '{"active_\\u006bey_id":"media1","keys":{"media1":"'+KEY_VALUE+'"}}',
        '{"active_key_id":"\\u006dedia1","keys":{"\\u006dedia1":"'+KEY_VALUE+'"}}',
        config().replace("=", "\\u003d"),
    ]
    for value in values:
        parsed = configuration.parse_media_keyring(value)
        assert parsed.active_key_id == "media1" and parsed._key("media1") == SYNTHETIC_KEY


def test_eight_distinct_key_ids_and_rotation_preserve_exact_material():
    raw_keys = {f"media{i}": bytes([i])*32 for i in range(8)}
    encoded_keys = {name: base64.urlsafe_b64encode(key).decode("ascii") for name, key in raw_keys.items()}
    parsed = configuration.parse_media_keyring(config(active="media7", keys=encoded_keys))
    assert parsed.active_key_id == "media7" and len(parsed._keys) == 8
    assert all(parsed._key(name) == key for name, key in raw_keys.items())
    encoded_keys["media7"] = KEY_VALUE
    assert parsed._key("media7") == b"\x07"*32
    # Distinct configured IDs may deliberately refer to identical material.
    aliases = configuration.parse_media_keyring(config(active="alias", keys={"media1": KEY_VALUE, "alias": KEY_VALUE}))
    assert aliases._key("alias") == aliases._key("media1") == SYNTHETIC_KEY


@pytest.mark.parametrize("value", [None, True, False, 1, 1.0, b"PRIVATE_KEY", {}, [], "", " ",
    "null", "true", "false", "1", "1.0", "[]", '"PRIVATE_KEY"', "{}", "NaN", "Infinity"])
def test_configuration_requires_a_json_string_with_exact_object_root(value):
    reject(value)


def test_string_subclasses_and_bom_are_not_implicitly_normalized():
    class ConfigurationString(str):
        pass

    reject(ConfigurationString(config()))
    reject("\ufeff"+config())


@pytest.mark.parametrize("root", [
    {"keys": {"media1": KEY_VALUE}}, {"active_key_id": "media1"},
    {"active_key_id": "media1", "keys": {"media1": KEY_VALUE}, "version": 1},
    {"active_key_id": "media1", "keys": {"media1": KEY_VALUE}, "filename": "PRIVATE_KEY_FILE"},
    {"Active_key_id": "media1", "keys": {"media1": KEY_VALUE}},
])
def test_missing_unknown_or_versioned_root_shapes_are_not_configuration(root):
    reject(json.dumps(root))


@pytest.mark.parametrize("active", [None, True, False, 1, 1.0, [], {}, "", "MEDIA1", "-media1",
    "_media1", "media 1", "media1\n", "médiá", "a"*33, "missing", "media1.key"])
def test_active_key_id_is_strict_canonical_and_present(active):
    reject(config(active=active))


@pytest.mark.parametrize("keys", [None, True, False, 1, 1.0, "PRIVATE_KEY", [], {},
    {f"media{i}": KEY_VALUE for i in range(9)}])
def test_keys_are_one_through_eight_entries_in_an_object(keys):
    # config's None means its default; explicitly encode null here.
    reject(json.dumps({"active_key_id": "media1", "keys": keys}))


@pytest.mark.parametrize("name", ["", "UPPER", "-start", "_start", "bad key", "a"*33, "x\n", "é", "a.b"])
def test_each_key_id_uses_the_same_canonical_crypto_rules(name):
    reject(config(keys={"media1": KEY_VALUE, name: KEY_VALUE}))


def test_short_and_long_canonical_key_ids_are_valid():
    for key_id in ("a", "0", "a"*32, "z9-key_with_underscore"):
        parsed = configuration.parse_media_keyring(config(active=key_id, keys={key_id: KEY_VALUE}))
        assert parsed.active_key_id == key_id and parsed._key(key_id) == SYNTHETIC_KEY


@pytest.mark.parametrize("value", [None, True, False, 1, 1.0, [], {}, "", "PRIVATE_KEY", "a"*43,
    "a"*45, " "*43+"=", "a"*42+"\n=", "a"*42+"\0=", "a"*42+"é=", "a"*42+"==",
    base64.urlsafe_b64encode(b"A"*31).decode(), base64.urlsafe_b64encode(b"A"*33).decode(),
    KEY_VALUE.rstrip("="), KEY_VALUE+"=", KEY_VALUE+"\n"])
def test_key_values_require_exact_32_bytes_and_canonical_padded_base64url(value):
    reject(config(keys={"media1": value}))


def test_url_alphabet_and_unused_padding_bits_are_canonical():
    raw = b"\xfb"*32
    canonical = base64.urlsafe_b64encode(raw).decode("ascii")
    assert "-" in canonical and "_" in canonical and canonical.endswith("=")
    parsed = configuration.parse_media_keyring(config(keys={"media1": canonical}))
    assert parsed._key("media1") == raw
    reject(config(keys={"media1": canonical.replace("-", "+")}))
    reject(config(keys={"media1": canonical.replace("_", "/")}))
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    alternate = canonical[:-2] + alphabet[alphabet.index(canonical[-2]) | 1] + "="
    assert alternate != canonical and base64.urlsafe_b64decode(alternate) == raw
    reject(config(keys={"media1": alternate}))


def test_duplicate_keys_rejected_including_escaped_aliases_and_unreachable_objects():
    duplicate_root = '{"active_key_id":"media1","active_key_id":"media1","keys":{"media1":"'+KEY_VALUE+'"}}'
    duplicate_keys = '{"active_key_id":"media1","keys":{"media1":"'+KEY_VALUE+'","media1":"'+KEY_VALUE+'"}}'
    duplicate_escaped = '{"active_key_id":"media1","keys":{"media1":"'+KEY_VALUE+'","\\u006dedia1":"'+KEY_VALUE+'"}}'
    duplicate_escaped_root = '{"active_key_id":"media1","active_\\u006bey_id":"media1","keys":{"media1":"'+KEY_VALUE+'"}}'
    repeated_keys_object = '{"active_key_id":"media1","keys":{"media1":"'+KEY_VALUE+'"},"keys":{"media1":"'+KEY_VALUE+'"}}'
    unreachable = '{"active_key_id":"media1","keys":{"media1":"'+KEY_VALUE+'"},"unknown":{"x":1,"x":2}}'
    for value in (duplicate_root, duplicate_keys, duplicate_escaped, duplicate_escaped_root,
            repeated_keys_object, unreachable):
        reject(value)


def test_2048_byte_valid_configuration_and_early_character_utf8_bounds(monkeypatch):
    value = config()
    boundary = " "*(2048-len(value.encode("utf-8")))+value
    assert len(boundary.encode("utf-8")) == 2048
    assert configuration.parse_media_keyring(boundary)._key("media1") == SYNTHETIC_KEY
    oversized_utf8 = config(extra="é"*1100)
    # json.dumps normally escapes Unicode; use raw UTF8 to separate the two bounds.
    oversized_utf8 = json.dumps(json.loads(oversized_utf8), ensure_ascii=False)
    assert len(oversized_utf8) <= 2048 < len(oversized_utf8.encode("utf-8"))

    def forbidden_parse(*args, **kwargs):
        pytest.fail("oversized_configuration_reached_json_parser")

    monkeypatch.setattr(configuration.json, "loads", forbidden_parse)
    for invalid in (boundary+" ", "x"*100_000, oversized_utf8, "\ud800"):
        reject(invalid)


def test_deep_malformed_constants_and_trailing_documents_have_fixed_errors():
    values = ["["*1000+"0"+"]"*1000, '{"x":'*300+"0"+"}"*300,
        config()+"{}", config()+"PRIVATE_SUFFIX", '{"active_key_id":"PRIVATE_KEY",',
        config().replace('"'+KEY_VALUE+'"', "NaN"),
        config().replace('"'+KEY_VALUE+'"', "Infinity"),
        config().replace('"'+KEY_VALUE+'"', "1e999"),
    ]
    for value in values:
        assert len(value.encode("utf-8")) <= 2048
        reject(value)


def test_parser_performs_no_implicit_environment_file_or_network_io(monkeypatch):
    value = config()

    def forbidden(*args, **kwargs):
        pytest.fail("pure_configuration_parser_performed_implicit_io")

    with monkeypatch.context() as context:
        context.setattr(builtins, "open", forbidden)
        context.setattr(io, "open", forbidden)
        context.setattr(Path, "read_text", forbidden)
        context.setattr(Path, "read_bytes", forbidden)
        context.setattr(os, "getenv", forbidden)
        context.setattr(type(os.environ), "__getitem__", forbidden)
        context.setattr(socket, "socket", forbidden)
        parsed = configuration.parse_media_keyring(value)
    assert parsed._key("media1") == SYNTHETIC_KEY


def test_bad_configuration_is_never_printed_or_reflected(capsys):
    sensitive = "PRIVATE_KEY_COOKIE_AND_CONFIGURATION"
    for value in (sensitive, config(keys={"media1": sensitive}),
            '{"active_key_id":"media1","keys":{"media1":"'+sensitive+'"}', config(filename=sensitive)):
        error = reject(value)
        assert sensitive not in repr(error) and sensitive not in str(error)
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""
