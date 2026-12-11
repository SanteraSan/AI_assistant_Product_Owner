"""Маска уже урезанного чанка. Вопрос человека сюда не передаётся."""

from __future__ import annotations

import re

# Верхняя граница перед регулярным выражением: раздел требует обрезку,
# длину не называет. Хвост за границей в ответ не попадает.
_MAX_MASK_INPUT = 65536

_EMAIL = re.compile(
    r"(?<![\w.+-])"
    r"[A-Za-z0-9._%+-]{1,64}"
    r"@"
    r"[A-Za-z0-9-]{1,63}"
    r"(?:\.[A-Za-z0-9-]{1,63}){0,4}"
    r"\.[A-Za-z]{2,24}"
    r"(?![\w-])"
)
_PHONE = re.compile(
    r"(?<!\d)(?:"
    r"\+(?:[\s\-()]{0,3}\d){11,15}"
    r"|8(?:[\s\-()]{0,3}\d){10}"
    r")(?!\d)"
)
_NUMBER = re.compile(r"(?<!\d)\d{12,200}(?!\d)")


def mask_chunk(text: str) -> str:
    clipped = text[:_MAX_MASK_INPUT]
    clipped = _EMAIL.sub("[EMAIL]", clipped)
    clipped = _PHONE.sub("[PHONE]", clipped)
    return _NUMBER.sub("[NUMBER]", clipped)
