"""Reduce a log message to its template by masking the values that vary between events."""

import re

# HTTP 4xx/5xx codes and versions such as v2.14.0 carry meaning, so they are left alone.
_RULES = (
    (re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"), "<time>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<ip>"),
    (re.compile(r"\b[A-Z]{2,}-\d+\b"), "<id>"),
    (re.compile(r"(?<=\?q=)\w+"), "<term>"),
    (re.compile(r"(?<![\w.])(?![45]\d\d(?: |$))\d+(?:\.\d+)?"), "<n>"),
)


def to_template(message: str) -> str:
    for pattern, replacement in _RULES:
        message = pattern.sub(replacement, message)
    return message
