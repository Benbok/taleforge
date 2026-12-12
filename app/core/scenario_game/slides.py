"""Стабильные страницы журнала для интерфейса и озвучки."""

import hashlib
import re
from collections.abc import Iterator

_SLIDE_LENGTH = 300
_WORDS = re.compile(r"\[\[[^\]]+\]\]|[^\s\[]+|\[")
_LEGACY_SENTENCE_END = re.compile(r"[.!?…][»”\"]?$")
_SENTENCE_END = re.compile(r"[.!?…][»”\"’)\]]*$")
_PARAGRAPHS = re.compile(r"\r?\n[ \t]*\r?\n+")
_ABBREVIATIONS = {"г.", "д.", "др.", "им.", "напр.", "пер.", "пр.", "рис.", "см.", "стр.", "т.", "ул."}


def _legacy_pages(text: str) -> Iterator[str]:
    """Прежние границы нужны только для поиска записей, сохранённых по номеру."""
    words = list(_WORDS.finditer(text))
    start = 0
    while start < len(words):
        end = start + 1
        sentence_end = None
        while end < len(words) and words[end].end() - words[start].start() <= _SLIDE_LENGTH:
            end += 1
            if _LEGACY_SENTENCE_END.search(words[end - 1].group()):
                sentence_end = end
        if end < len(words) and sentence_end is not None:
            end = sentence_end
        yield text[words[start].start():words[end - 1].end()]
        start = end


def _sentences(paragraph: str) -> Iterator[tuple[int, int]]:
    start = 0
    for word in _WORDS.finditer(paragraph):
        token = word.group()
        if (
            _SENTENCE_END.search(token)
            and token.lower() not in _ABBREVIATIONS
            and not (len(token) == 2 and token[0].isalpha() and token[1] == ".")
        ):
            yield start, word.end()
            start = word.end()
    if paragraph[start:].strip():
        yield start, len(paragraph)


def _pages(text: str) -> Iterator[str]:
    for paragraph in _PARAGRAPHS.split(text):
        paragraph = paragraph.strip()
        start = end = 0
        for left, right in _sentences(paragraph):
            if end and right - start > _SLIDE_LENGTH:
                yield paragraph[start:end].strip()
                start = left
            end = right
        if end:
            yield paragraph[start:end].strip()


def _journal_pages(data: dict | None, *, legacy: bool = False) -> list[dict]:
    pages = _legacy_pages if legacy else _pages
    return [
        {**block, "text": page}
        for block in (data or {}).get("journal") or []
        for page in pages(block["text"])
    ]


def journal_slides(data: dict | None) -> list[dict]:
    """Собирает страницы из целых предложений, сохраняя порядок и границы абзацев."""
    return _journal_pages(data)


def slide_voice_key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def journal_audio_for(data: dict, slides: list[dict]) -> dict:
    """Публичные индексы слайдов и записи, чей текст совпадает с текущей разбивкой."""
    recordings = data.get("journal_audio") or {}
    if not recordings:
        return {}
    previous = {}
    if any(key.isdecimal() for key in recordings):
        previous = {
            page["text"]: recordings[str(index)]
            for index, page in enumerate(_journal_pages(data, legacy=True))
            if str(index) in recordings
        }
    result = {}
    for index, page in enumerate(slides):
        text = page["text"]
        recording = recordings.get(slide_voice_key(text), previous.get(text))
        if recording:
            result[str(index)] = recording
    return result
