"""dictionary.py — Tra từ online (dictionaryapi.dev) + cache RAM.

Không dùng dependency ngoài (chỉ stdlib: urllib, json, lru_cache).

- lookup("hello", "en")  → WordEntry(word, phonetic, definitions)
- lookup("你好", "zh")   → None (chưa hỗ trợ; dialog vẫn cho nghe qua TTS)

Lỗi mạng / từ không tồn tại / JSON hỏng → trả None, KHÔNG ném exception.
Kết quả None cũng được cache → gõ sai liên tục không spam API.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional


@dataclass
class WordEntry:
    word: str
    phonetic: Optional[str] = None
    definitions: list[tuple[str, str]] = field(default_factory=list)  # (pos, text)


@lru_cache(maxsize=256)
def _lookup_en(word: str) -> Optional[WordEntry]:
    url = "https://api.dictionaryapi.dev/api/v2/entries/en/" + urllib.parse.quote(word)
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "EnglishPractice/1.0"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    if not isinstance(data, list) or not data:
        return None

    entry = data[0]
    defs: list[tuple[str, str]] = []
    for m in entry.get("meanings", []):
        pos = m.get("partOfSpeech", "")
        for d in m.get("definitions", [])[:2]:
            text = (d.get("definition") or "").strip()
            if text:
                defs.append((pos, text))
    return WordEntry(entry.get("word", word), entry.get("phonetic"), defs)


def lookup(word: str, lang: str) -> Optional[WordEntry]:
    """Điểm vào duy nhất. Gọi từ worker thread, không gọi từ GUI thread."""
    word = word.strip()
    if not word:
        return None
    if lang == "en":
        return _lookup_en(word.lower())
    return None