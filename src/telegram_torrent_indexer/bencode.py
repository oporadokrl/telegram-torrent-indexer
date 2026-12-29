"""Pure-Python Bencode encoder/decoder with raw info-dict slice extraction."""

from __future__ import annotations

from typing import Any


class BencodeError(ValueError):
    """Raised when bencoded data is malformed."""


def _decode_at(data: bytes, index: int) -> tuple[Any, int]:
    if index >= len(data):
        raise BencodeError("Fim inesperado dos dados bencode.")

    token = data[index : index + 1]

    if token == b"i":
        end = data.find(b"e", index + 1)
        if end == -1:
            raise BencodeError("Inteiro bencode sem terminador 'e'.")
        num_bytes = data[index + 1 : end]
        if not num_bytes:
            raise BencodeError("Inteiro bencode vazio.")
        if num_bytes == b"-0" or (len(num_bytes) > 1 and num_bytes.startswith(b"0")) or (
            len(num_bytes) > 2 and num_bytes.startswith(b"-0")
        ):
            raise BencodeError(f"Inteiro bencode inválido: {num_bytes!r}")
        try:
            return int(num_bytes), end + 1
        except ValueError as exc:
            raise BencodeError(f"Inteiro bencode inválido: {num_bytes!r}") from exc

    if token == b"l":
        items: list[Any] = []
        cursor = index + 1
        while cursor < len(data) and data[cursor : cursor + 1] != b"e":
            item, cursor = _decode_at(data, cursor)
            items.append(item)
        if cursor >= len(data):
            raise BencodeError("Lista bencode sem terminador 'e'.")
        return items, cursor + 1

    if token == b"d":
        mapping: dict[bytes, Any] = {}
        cursor = index + 1
        while cursor < len(data) and data[cursor : cursor + 1] != b"e":
            key, cursor = _decode_at(data, cursor)
            if not isinstance(key, bytes):
                raise BencodeError("Chave de dicionário bencode deve ser bytes.")
            val, cursor = _decode_at(data, cursor)
            mapping[key] = val
        if cursor >= len(data):
            raise BencodeError("Dicionário bencode sem terminador 'e'.")
        return mapping, cursor + 1

    if token.isdigit():
        colon = data.find(b":", index)
        if colon == -1:
            raise BencodeError("String bencode sem separador ':'.")
        try:
            length = int(data[index:colon])
        except ValueError as exc:
            raise BencodeError("Comprimento de string bencode inválido.") from exc
        if length < 0:
            raise BencodeError("Comprimento de string bencode negativo.")
        start = colon + 1
        end = start + length
        if end > len(data):
            raise BencodeError("String bencode truncada.")
        return data[start:end], end

    raise BencodeError(f"Token bencode inesperado na posição {index}: {token!r}")


def bdecode(data: bytes) -> Any:
    """Decode bencoded bytes into Python objects (dict keys and strings remain bytes)."""
    value, next_index = _decode_at(data, 0)
    if next_index != len(data):
        raise BencodeError("Dados extras após o término do objeto bencode.")
    return value


def bencode(value: Any) -> bytes:
    """Encode a Python object into bencoded bytes."""
    if isinstance(value, bool):
        return bencode(int(value))
    if isinstance(value, int):
        return b"i" + str(value).encode("ascii") + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode("ascii") + b":" + value
    if isinstance(value, str):
        encoded = value.encode("utf-8")
        return str(len(encoded)).encode("ascii") + b":" + encoded
    if isinstance(value, (list, tuple)):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        parts = [b"d"]
        encoded_items = []
        for k, v in value.items():
            key_bytes = k if isinstance(k, bytes) else str(k).encode("utf-8")
            encoded_items.append((key_bytes, v))
        encoded_items.sort(key=lambda pair: pair[0])
        for key_bytes, v in encoded_items:
            parts.append(bencode(key_bytes))
            parts.append(bencode(v))
        parts.append(b"e")
        return b"".join(parts)
    raise TypeError(f"Tipo não suportado para bencode: {type(value).__name__}")


def extract_info_raw(data: bytes) -> bytes | None:
    """Extract the exact raw bencoded bytes of the top-level 'info' dictionary."""
    if not data or data[0:1] != b"d":
        return None
    cursor = 1
    while cursor < len(data) and data[cursor : cursor + 1] != b"e":
        key, cursor = _decode_at(data, cursor)
        val_start = cursor
        _, cursor = _decode_at(data, cursor)
        if key == b"info":
            return data[val_start:cursor]
    return None
