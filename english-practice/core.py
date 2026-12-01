"""core.py — Toàn bộ logic backend: base classes, exercises, Session, TTS, loader.

Gồm LANG_CONFIG — nơi khai báo voice/rate cho từng ngôn ngữ.
Thêm ngôn ngữ mới = thêm 1 dòng vào LANG_CONFIG, không cần tạo file mới.

7 dạng bài:
    listening_comprehension, fill_in_the_blank, vocabulary_practice,
    matching, flashcard (không chấm điểm),
    multiple_choice (trắc nghiệm chọn đáp án, KHÔNG có audio),
    translation_practice (luyện dịch VN→EN/ZH, không audio, self-check).

FillInTheBlankExercise hỗ trợ 3 chế độ:
    1. Blank giữa câu: "I [blank] a student." → điền 1 từ hoặc cụm từ.
    2. Blank giữa câu + word_bank (chỉ tiếng Trung) → có nút chọn từ.
    3. Viết cả câu: display_text = "[blank]" → hiển thị ô trống, HS gõ cả câu.

MultipleChoiceExercise:
    - Có [blank] nhưng KHÔNG có audio.
    - Chọn A/B/C/D thay vì gõ.
    - explanation (giải thích ngữ pháp) + translation (nghĩa câu) hiện sau chấm.

TranslationPracticeExercise:
    - 2 mode: "sentence" (1 câu/1 bài) và "paragraph" (N câu/1 bài).
    - Chấm hybrid: khớp reference/accepted → đúng tự động; không khớp →
      needs_review=True → user tự đánh giá qua Session.override_result().
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import queue
import shutil
import tempfile
import threading
import time
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ClassVar, Optional, Sequence

try:
    import edge_tts
except ImportError:
    edge_tts = None

BLANK_MARKER = "[blank]"

_PUNCT_EQUIV = str.maketrans({
    "。": ".", "，": ",", "！": "!", "？": "?", "：": ":",
    "；": ";", "（": "(", "）": ")", "【": "[", "】": "]",
    "“": '"', "”": '"', "‘": "'", "’": "'", "、": ",",
})


def _for_compare(text: str) -> str:
    """Chuẩn hóa CHỈ ĐỂ SO SÁNH: bỏ mọi khoảng trắng + quy đổi dấu câu
    Trung ↔ Anh + casefold."""
    text = text.translate(_PUNCT_EQUIV)
    return "".join(text.split()).casefold()


# --------------------------------------------------------------------------- #
# Cấu hình ngôn ngữ
# --------------------------------------------------------------------------- #
LANG_CONFIG: dict[str, dict[str, str]] = {
    "en": {"voice": "en-US-AriaNeural",     "rate": "-10%"},
    "zh": {"voice": "zh-CN-XiaoxiaoNeural", "rate": "-5%"},
}


# --------------------------------------------------------------------------- #
# Lỗi
# --------------------------------------------------------------------------- #
class DataError(Exception):
    def __init__(self, errors: Sequence[str]) -> None:
        self.errors: list[str] = list(errors)
        super().__init__("\n".join(self.errors))


class IncompleteAnswerError(Exception):
    pass


class TTSUnavailableError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Tiện ích
# --------------------------------------------------------------------------- #
def is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text.strip())
    text = "".join(
        chr(ord(c) - 0xFEE0) if 0xFF01 <= ord(c) <= 0xFF5E else c
        for c in text
    )
    return text.casefold()


def normalize_loose(text: str) -> str:
    """Chuẩn hóa để CHẤM ĐIỂM: bỏ dấu câu (Anh + Trung), khoảng trắng,
    phân biệt hoa/thường."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(
        c for c in text
        if not c.isspace() and not unicodedata.category(c).startswith("P")
    )


def _vn_type(value: Any) -> str:
    return type(value).__name__


def require_text(data: dict, name: str, errors: list[str], where: str) -> Optional[str]:
    if name not in data:
        errors.append(f"{where}: thiếu trường '{name}'.")
        return None
    value = data[name]
    if not isinstance(value, str):
        errors.append(f"{where}: trường '{name}' phải là chuỗi (hiện là {_vn_type(value)}).")
        return None
    if not value.strip():
        errors.append(f"{where}: trường '{name}' không được để trống.")
        return None
    return value


def _validate_word_bank(
    data: dict, errors: list[str], where: str, correct_field_name: str,
    correct_value: Optional[str],
) -> None:
    wb = data.get("word_bank")
    if wb is None:
        return
    if not isinstance(wb, list):
        errors.append(f"{where}: 'word_bank' nếu có phải là danh sách.")
        return
    if not 2 <= len(wb) <= 8:
        errors.append(f"{where}: 'word_bank' phải có 2–8 phần tử (hiện {len(wb)}).")
        return
    seen: set[str] = set()
    for i, w in enumerate(wb):
        if not isinstance(w, str) or not w.strip():
            errors.append(f"{where}: word_bank[{i}] phải là chuỗi không rỗng.")
            continue
        norm = normalize(w)
        if norm in seen:
            errors.append(f"{where}: word_bank bị trùng: {w!r}.")
        seen.add(norm)
    if correct_value is not None and correct_value.strip() and normalize(correct_value) not in seen:
        errors.append(
            f"{where}: '{correct_field_name}' ({correct_value!r}) phải có trong 'word_bank'."
        )


# --------------------------------------------------------------------------- #
# Kết quả
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class UnitResult:
    is_correct: bool
    user_answer: str
    correct_answer: str
    needs_review: bool = False  # True = câu dịch chưa tự đánh giá (chỉ translation)


@dataclass(frozen=True)
class ScoreSummary:
    answered: int
    correct: int
    total: int

    @property
    def percent(self) -> float:
        return 100.0 * self.correct / self.total if self.total else 0.0


# --------------------------------------------------------------------------- #
# Exercise base + registry
# --------------------------------------------------------------------------- #
class Exercise(ABC):
    type_name: ClassVar[str] = ""
    label: ClassVar[str] = ""

    @classmethod
    @abstractmethod
    def validate(cls, data: dict, where: str) -> list[str]: ...

    @classmethod
    @abstractmethod
    def from_dict(cls, data: dict) -> "Exercise": ...

    @property
    @abstractmethod
    def question_count(self) -> int: ...

    @abstractmethod
    def check_complete(self, answers: Sequence[Any]) -> None: ...

    @abstractmethod
    def grade(self, answers: Sequence[Any]) -> list[UnitResult]: ...

    @abstractmethod
    def subset(self, indices: Sequence[int]) -> "Exercise": ...


EXERCISE_TYPES: dict[str, type[Exercise]] = {}


def register_exercise(cls: type[Exercise]) -> type[Exercise]:
    EXERCISE_TYPES[cls.type_name] = cls
    return cls


# --------------------------------------------------------------------------- #
# Listening comprehension
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ListeningQuestion:
    question: str
    options: tuple[str, ...]
    correct_answer: int


def option_label(index: int, text: str) -> str:
    return f"{chr(ord('A') + index)}. {text}"


@register_exercise
@dataclass(frozen=True)
class ListeningExercise(Exercise):
    type_name: ClassVar[str] = "listening_comprehension"
    label: ClassVar[str] = "Nghe hiểu"

    conversation_text: str
    questions: tuple[ListeningQuestion, ...]

    @classmethod
    def validate(cls, data: dict, where: str) -> list[str]:
        errors: list[str] = []
        require_text(data, "conversation_text", errors, where)

        if "questions" not in data:
            errors.append(f"{where}: thiếu trường 'questions'.")
            return errors
        questions = data["questions"]
        if not isinstance(questions, list) or not questions:
            errors.append(f"{where}: trường 'questions' phải là danh sách không rỗng.")
            return errors

        for number, item in enumerate(questions, start=1):
            qwhere = f"{where}, câu hỏi #{number}"
            if not isinstance(item, dict):
                errors.append(f"{qwhere}: phải là một đối tượng JSON.")
                continue
            require_text(item, "question", errors, qwhere)

            if "options" not in item:
                errors.append(f"{qwhere}: thiếu trường 'options'.")
            else:
                options = item["options"]
                if not isinstance(options, list) or len(options) != 4:
                    errors.append(f"{qwhere}: 'options' phải là danh sách đúng 4 phần tử.")
                else:
                    for i, option in enumerate(options):
                        if not isinstance(option, str) or not option.strip():
                            errors.append(f"{qwhere}: options[{i}] phải là chuỗi không rỗng.")

            if "correct_answer" not in item:
                errors.append(f"{qwhere}: thiếu trường 'correct_answer'.")
            else:
                answer = item["correct_answer"]
                if not is_plain_int(answer) or not 0 <= answer <= 3:
                    errors.append(
                        f"{qwhere}: 'correct_answer' phải là số nguyên từ 0 đến 3 (hiện là {answer!r})."
                    )
        return errors

    @classmethod
    def from_dict(cls, data: dict) -> "ListeningExercise":
        questions = tuple(
            ListeningQuestion(q["question"], tuple(q["options"]), q["correct_answer"])
            for q in data["questions"]
        )
        return cls(data["conversation_text"], questions)

    @property
    def question_count(self) -> int:
        return len(self.questions)

    def check_complete(self, answers: Sequence[Any]) -> None:
        missing = [
            str(i + 1)
            for i in range(self.question_count)
            if i >= len(answers) or not is_plain_int(answers[i]) or not 0 <= answers[i] <= 3
        ]
        if missing:
            raise IncompleteAnswerError(
                f"Hãy trả lời tất cả {self.question_count} câu hỏi (còn thiếu câu: {', '.join(missing)})."
            )

    def grade(self, answers: Sequence[Any]) -> list[UnitResult]:
        self.check_complete(answers)
        results = []
        for question, chosen in zip(self.questions, answers):
            results.append(
                UnitResult(
                    is_correct=chosen == question.correct_answer,
                    user_answer=option_label(chosen, question.options[chosen]),
                    correct_answer=option_label(
                        question.correct_answer, question.options[question.correct_answer]
                    ),
                )
            )
        return results

    def subset(self, indices: Sequence[int]) -> "ListeningExercise":
        return ListeningExercise(self.conversation_text, tuple(self.questions[i] for i in indices))


# --------------------------------------------------------------------------- #
# Fill in the blank
# --------------------------------------------------------------------------- #
@register_exercise
@dataclass(frozen=True)
class FillInTheBlankExercise(Exercise):
    type_name: ClassVar[str] = "fill_in_the_blank"
    label: ClassVar[str] = "Điền từ"

    display_text: str
    full_text_to_speak: str
    correct_word: str
    word_bank: Optional[tuple[str, ...]] = None
    translation: Optional[str] = None

    @property
    def is_full_sentence(self) -> bool:
        if BLANK_MARKER not in self.display_text:
            return False
        before, _, after = self.display_text.partition(BLANK_MARKER)
        return not before and not after

    @classmethod
    def validate(cls, data: dict, where: str) -> list[str]:
        errors: list[str] = []
        display = require_text(data, "display_text", errors, where)
        full = require_text(data, "full_text_to_speak", errors, where)
        word = require_text(data, "correct_word", errors, where)

        if display is not None and display.count(BLANK_MARKER) != 1:
            errors.append(
                f"{where}: 'display_text' phải chứa đúng một {BLANK_MARKER} "
                f"(hiện có {display.count(BLANK_MARKER)})."
            )

        if (display is not None and full is not None and word is not None
                and display.count(BLANK_MARKER) == 1):
            expected = display.replace(BLANK_MARKER, word.strip())
            if _for_compare(expected) != _for_compare(full):
                errors.append(
                    f"{where}: 'full_text_to_speak' không khớp với 'display_text' khi điền "
                    f"'{word.strip()}' vào {BLANK_MARKER} (kỳ vọng: \"{expected}\")."
                )

        translation = data.get("translation")
        if translation is not None and (not isinstance(translation, str)
                                        or not translation.strip()):
            errors.append(f"{where}: 'translation' nếu có phải là chuỗi không rỗng.")

        _validate_word_bank(data, errors, where, "correct_word", word)
        return errors

    @classmethod
    def from_dict(cls, data: dict) -> "FillInTheBlankExercise":
        wb = data.get("word_bank")
        word_bank = tuple(w.strip() for w in wb) if wb else None
        translation = (data.get("translation") or "").strip() or None
        return cls(
            data["display_text"],
            data["full_text_to_speak"],
            data["correct_word"],
            word_bank,
            translation,
        )

    @property
    def text_before(self) -> str:
        return self.display_text.partition(BLANK_MARKER)[0]

    @property
    def text_after(self) -> str:
        return self.display_text.partition(BLANK_MARKER)[2]

    @property
    def question_count(self) -> int:
        return 1

    def check_complete(self, answers: Sequence[Any]) -> None:
        if len(answers) != 1 or not isinstance(answers[0], str) or not answers[0].strip():
            raise IncompleteAnswerError("Hãy nhập câu trả lời vào ô trống.")

    def grade(self, answers: Sequence[Any]) -> list[UnitResult]:
        self.check_complete(answers)
        given = answers[0]
        given_loose = normalize_loose(given)
        return [UnitResult(
            is_correct=bool(given_loose) and given_loose == normalize_loose(self.correct_word),
            user_answer=given.strip(),
            correct_answer=self.correct_word.strip(),
        )]

    def subset(self, indices: Sequence[int]) -> "FillInTheBlankExercise":
        return self


# --------------------------------------------------------------------------- #
# Multiple choice
# --------------------------------------------------------------------------- #
@register_exercise
@dataclass(frozen=True)
class MultipleChoiceExercise(Exercise):
    type_name: ClassVar[str] = "multiple_choice"
    label: ClassVar[str] = "Chọn đáp án"

    question: str
    options: tuple[str, ...]
    correct_answer: int
    explanation: Optional[str] = None
    translation: Optional[str] = None

    @property
    def question_display(self) -> str:
        return self.question.replace(BLANK_MARKER, "________")

    @property
    def question_filled(self) -> str:
        return self.question.replace(
            BLANK_MARKER, self.options[self.correct_answer]
        )

    @classmethod
    def validate(cls, data: dict, where: str) -> list[str]:
        errors: list[str] = []
        q = require_text(data, "question", errors, where)
        if q is not None and q.count(BLANK_MARKER) != 1:
            errors.append(
                f"{where}: 'question' phải chứa đúng một {BLANK_MARKER} "
                f"(hiện có {q.count(BLANK_MARKER)})."
            )

        opts = data.get("options")
        if not isinstance(opts, list) or len(opts) != 4:
            errors.append(f"{where}: 'options' phải là danh sách đúng 4 phần tử.")
        else:
            seen: set[str] = set()
            for i, o in enumerate(opts):
                if not isinstance(o, str) or not o.strip():
                    errors.append(f"{where}: options[{i}] phải là chuỗi không rỗng.")
                    continue
                norm = normalize(o)
                if norm in seen:
                    errors.append(f"{where}: options bị trùng: {o!r}.")
                seen.add(norm)

        if "correct_answer" not in data:
            errors.append(f"{where}: thiếu trường 'correct_answer'.")
        else:
            ans = data["correct_answer"]
            if not is_plain_int(ans) or not 0 <= ans <= 3:
                errors.append(
                    f"{where}: 'correct_answer' phải là số nguyên 0-3 (hiện là {ans!r})."
                )

        expl = data.get("explanation")
        if expl is not None and (not isinstance(expl, str) or not expl.strip()):
            errors.append(f"{where}: 'explanation' nếu có phải là chuỗi không rỗng.")

        translation = data.get("translation")
        if translation is not None and (not isinstance(translation, str)
                                        or not translation.strip()):
            errors.append(f"{where}: 'translation' nếu có phải là chuỗi không rỗng.")
        return errors

    @classmethod
    def from_dict(cls, data: dict) -> "MultipleChoiceExercise":
        expl = (data.get("explanation") or "").strip() or None
        trans = (data.get("translation") or "").strip() or None

        # Backward compat: file cũ dùng dạng "... /n Nghĩa: ..."
        if expl and trans is None and "/n Nghĩa:" in expl:
            grammar, translation = expl.split("/n Nghĩa:", 1)
            expl = grammar.strip() or None
            trans = translation.strip() or None

        return cls(
            data["question"],
            tuple(o.strip() for o in data["options"]),
            data["correct_answer"],
            expl,
            trans,
        )

    @property
    def question_count(self) -> int:
        return 1

    def check_complete(self, answers: Sequence[Any]) -> None:
        if (len(answers) != 1 or not is_plain_int(answers[0])
                or not 0 <= answers[0] <= 3):
            raise IncompleteAnswerError("Hãy chọn một đáp án.")

    def grade(self, answers: Sequence[Any]) -> list[UnitResult]:
        self.check_complete(answers)
        chosen = answers[0]
        return [UnitResult(
            is_correct=chosen == self.correct_answer,
            user_answer=f"{chr(ord('A') + chosen)}. {self.options[chosen]}",
            correct_answer=f"{chr(ord('A') + self.correct_answer)}. "
                           f"{self.options[self.correct_answer]}",
        )]

    def subset(self, indices: Sequence[int]) -> "MultipleChoiceExercise":
        return self


# --------------------------------------------------------------------------- #
# Vocabulary
# --------------------------------------------------------------------------- #
@register_exercise
@dataclass(frozen=True)
class VocabularyExercise(Exercise):
    type_name: ClassVar[str] = "vocabulary_practice"
    label: ClassVar[str] = "Viết từ vựng"

    vocabulary_word: str
    vietnamese_meaning: str
    pinyin: Optional[str] = None
    word_bank: Optional[tuple[str, ...]] = None

    @classmethod
    def validate(cls, data: dict, where: str) -> list[str]:
        errors: list[str] = []
        word = require_text(data, "vocabulary_word", errors, where)
        require_text(data, "vietnamese_meaning", errors, where)

        pinyin = data.get("pinyin")
        if pinyin is not None and (not isinstance(pinyin, str) or not pinyin.strip()):
            errors.append(f"{where}: 'pinyin' nếu có phải là chuỗi không rỗng.")

        _validate_word_bank(data, errors, where, "vocabulary_word", word)
        return errors

    @classmethod
    def from_dict(cls, data: dict) -> "VocabularyExercise":
        pinyin = (data.get("pinyin") or "").strip() or None
        wb = data.get("word_bank")
        word_bank = tuple(w.strip() for w in wb) if wb else None
        return cls(data["vocabulary_word"], data["vietnamese_meaning"], pinyin, word_bank)

    @property
    def question_count(self) -> int:
        return 1

    def check_complete(self, answers: Sequence[Any]) -> None:
        if len(answers) != 1 or not isinstance(answers[0], str) or not answers[0].strip():
            raise IncompleteAnswerError("Hãy nhập từ trước khi kiểm tra.")

    def grade(self, answers: Sequence[Any]) -> list[UnitResult]:
        self.check_complete(answers)
        given = answers[0]
        return [UnitResult(
            is_correct=normalize(given) == normalize(self.vocabulary_word),
            user_answer=given.strip(),
            correct_answer=self.vocabulary_word.strip(),
        )]

    def subset(self, indices: Sequence[int]) -> "VocabularyExercise":
        return self


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class MatchPair:
    left: str
    right: str
    pinyin: Optional[str] = None


@register_exercise
@dataclass(frozen=True)
class MatchingExercise(Exercise):
    type_name: ClassVar[str] = "matching"
    label: ClassVar[str] = "Nối từ với nghĩa"

    pairs: tuple[MatchPair, ...]
    instruction: str = "Nối từ với nghĩa đúng"

    @classmethod
    def validate(cls, data: dict, where: str) -> list[str]:
        errors: list[str] = []
        pairs = data.get("pairs")
        if not isinstance(pairs, list):
            errors.append(f"{where}: 'pairs' phải là danh sách.")
            return errors
        if not 3 <= len(pairs) <= 8:
            errors.append(f"{where}: 'pairs' phải có từ 3 đến 8 cặp (hiện có {len(pairs)}).")

        lefts: set[str] = set()
        rights: set[str] = set()
        for n, p in enumerate(pairs, 1):
            pwhere = f"{where}, cặp #{n}"
            if not isinstance(p, dict):
                errors.append(f"{pwhere}: phải là object.")
                continue
            left = p.get("left")
            right = p.get("right")
            if not isinstance(left, str) or not left.strip():
                errors.append(f"{pwhere}: 'left' phải là chuỗi không rỗng.")
            elif left.strip() in lefts:
                errors.append(f"{pwhere}: 'left' trùng lặp: {left!r}.")
            else:
                lefts.add(left.strip())

            if not isinstance(right, str) or not right.strip():
                errors.append(f"{pwhere}: 'right' phải là chuỗi không rỗng.")
            elif right.strip() in rights:
                errors.append(f"{pwhere}: 'right' trùng lặp: {right!r}.")
            else:
                rights.add(right.strip())

            pinyin = p.get("pinyin")
            if pinyin is not None and (not isinstance(pinyin, str) or not pinyin.strip()):
                errors.append(f"{pwhere}: 'pinyin' nếu có phải là chuỗi không rỗng.")

        instruction = data.get("instruction")
        if instruction is not None and (not isinstance(instruction, str) or not instruction.strip()):
            errors.append(f"{where}: 'instruction' nếu có phải là chuỗi không rỗng.")
        return errors

    @classmethod
    def from_dict(cls, data: dict) -> "MatchingExercise":
        pairs = tuple(
            MatchPair(p["left"].strip(), p["right"].strip(),
                      (p.get("pinyin") or "").strip() or None)
            for p in data["pairs"]
        )
        instruction = (data.get("instruction") or "Nối từ với nghĩa đúng").strip()
        return cls(pairs, instruction)

    @property
    def question_count(self) -> int:
        return len(self.pairs)

    def check_complete(self, answers: Sequence[Any]) -> None:
        missing = []
        for i in range(self.question_count):
            a = answers[i] if i < len(answers) else None
            if not is_plain_int(a) or not 0 <= a < self.question_count:
                missing.append(str(i + 1))
        if missing:
            raise IncompleteAnswerError(
                f"Hãy nối tất cả các cặp trước khi kiểm tra (còn thiếu cặp: {', '.join(missing)})."
            )

    def grade(self, answers: Sequence[Any]) -> list[UnitResult]:
        self.check_complete(answers)
        results = []
        for i, pair in enumerate(self.pairs):
            chosen = answers[i]
            is_correct = chosen == i
            user_ans = f"{pair.left} → {self.pairs[chosen].right}"
            results.append(UnitResult(
                is_correct=is_correct,
                user_answer=user_ans,
                correct_answer=f"{pair.left} → {pair.right}",
            ))
        return results

    def subset(self, indices: Sequence[int]) -> "MatchingExercise":
        return MatchingExercise(tuple(self.pairs[i] for i in indices), self.instruction)


# --------------------------------------------------------------------------- #
# Flashcard
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FlashcardItem:
    front: str
    meaning: str
    pronunciation: Optional[str] = None


@register_exercise
@dataclass(frozen=True)
class FlashcardExercise(Exercise):
    type_name: ClassVar[str] = "flashcard"
    label: ClassVar[str] = "Flashcard"

    title: str = "Flashcard"
    cards: tuple[FlashcardItem, ...] = ()

    @classmethod
    def validate(cls, data: dict, where: str) -> list[str]:
        errors: list[str] = []
        cards = data.get("cards")
        if not isinstance(cards, list) or not cards:
            errors.append(f"{where}: 'cards' phải là danh sách không rỗng.")
            return errors
        for n, c in enumerate(cards, 1):
            cwhere = f"{where}, thẻ #{n}"
            if not isinstance(c, dict):
                errors.append(f"{cwhere}: phải là object.")
                continue
            require_text(c, "front", errors, cwhere)
            require_text(c, "meaning", errors, cwhere)
            p = c.get("pronunciation")
            if p is not None and (not isinstance(p, str) or not p.strip()):
                errors.append(f"{cwhere}: 'pronunciation' nếu có phải là chuỗi không rỗng.")
        title = data.get("title")
        if title is not None and (not isinstance(title, str) or not title.strip()):
            errors.append(f"{where}: 'title' nếu có phải là chuỗi không rỗng.")
        return errors

    @classmethod
    def from_dict(cls, data: dict) -> "FlashcardExercise":
        cards = tuple(
            FlashcardItem(
                c["front"].strip(),
                c["meaning"].strip(),
                (c.get("pronunciation") or "").strip() or None,
            )
            for c in data["cards"]
        )
        title = (data.get("title") or "Flashcard").strip()
        return cls(title, cards)

    @property
    def question_count(self) -> int:
        return 0

    def check_complete(self, answers: Sequence[Any]) -> None:
        pass

    def grade(self, answers: Sequence[Any]) -> list[UnitResult]:
        return []

    def subset(self, indices: Sequence[int]) -> "FlashcardExercise":
        return self


# --------------------------------------------------------------------------- #
# Translation practice — luyện dịch VN→EN/ZH
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class TranslationSentence:
    source: str
    reference_answer: str
    accepted_answers: tuple[str, ...] = ()
    explanation: str = ""


@register_exercise
@dataclass(frozen=True)
class TranslationPracticeExercise(Exercise):
    """Luyện dịch chủ động (VN → EN hoặc VN → ZH).

    2 mode:
      - "sentence": 1 câu = 1 unit.
      - "paragraph": N câu = N unit (chấm từng câu).

    Chấm:
      - Nếu input khớp normalize_loose với reference_answer hoặc bất kỳ
        accepted_answer → is_correct=True, needs_review=False.
      - Nếu không khớp → is_correct=False, needs_review=True. View hiển thị
        self-check (✔ Tôi đúng / ✘ Tôi sai) → gọi Session.override_result().
      - Không có audio.
    """
    type_name: ClassVar[str] = "translation_practice"
    label: ClassVar[str] = "Luyện dịch"

    mode: str
    source_text: str
    reference_answer: Optional[str] = None
    accepted_answers: tuple[str, ...] = ()
    explanation: Optional[str] = None
    context: Optional[str] = None
    sentences: tuple[TranslationSentence, ...] = ()

    @classmethod
    def validate(cls, data: dict, where: str) -> list[str]:
        errors: list[str] = []
        mode = data.get("mode")
        if mode not in ("sentence", "paragraph"):
            errors.append(
                f"{where}: 'mode' phải là 'sentence' hoặc 'paragraph' (hiện là {mode!r})."
            )
            return errors
        require_text(data, "source_text", errors, where)

        if mode == "sentence":
            require_text(data, "reference_answer", errors, where)
            require_text(data, "explanation", errors, where)
            cls._validate_accepted(data.get("accepted_answers"), errors, where)
        else:
            context = data.get("context")
            if context is not None and (not isinstance(context, str) or not context.strip()):
                errors.append(f"{where}: 'context' nếu có phải là chuỗi không rỗng.")
            sents = data.get("sentences")
            if not isinstance(sents, list) or not sents:
                errors.append(f"{where}: 'sentences' phải là danh sách không rỗng.")
                return errors
            for n, s in enumerate(sents, 1):
                swhere = f"{where}, câu #{n}"
                if not isinstance(s, dict):
                    errors.append(f"{swhere}: phải là object.")
                    continue
                require_text(s, "source", errors, swhere)
                require_text(s, "reference_answer", errors, swhere)
                require_text(s, "explanation", errors, swhere)
                cls._validate_accepted(s.get("accepted_answers"), errors, swhere)
        return errors

    @staticmethod
    def _validate_accepted(value, errors: list[str], where: str) -> None:
        if value is None:
            return
        if not isinstance(value, list):
            errors.append(f"{where}: 'accepted_answers' nếu có phải là danh sách.")
            return
        seen: set[str] = set()
        for i, s in enumerate(value):
            if not isinstance(s, str) or not s.strip():
                errors.append(f"{where}: accepted_answers[{i}] phải là chuỗi không rỗng.")
                continue
            norm = normalize_loose(s)
            if norm in seen:
                errors.append(f"{where}: accepted_answers[{i}] bị trùng nội dung.")
            seen.add(norm)

    @classmethod
    def from_dict(cls, data: dict) -> "TranslationPracticeExercise":
        mode = data["mode"]
        if mode == "sentence":
            return cls(
                mode=mode,
                source_text=data["source_text"],
                reference_answer=data["reference_answer"],
                accepted_answers=tuple(data.get("accepted_answers") or []),
                explanation=data["explanation"],
            )
        sentences = tuple(
            TranslationSentence(
                source=s["source"].strip(),
                reference_answer=s["reference_answer"].strip(),
                accepted_answers=tuple(s.get("accepted_answers") or []),
                explanation=s["explanation"],
            )
            for s in data["sentences"]
        )
        return cls(
            mode=mode,
            source_text=data["source_text"],
            context=(data.get("context") or "").strip() or None,
            sentences=sentences,
        )

    @property
    def question_count(self) -> int:
        return 1 if self.mode == "sentence" else len(self.sentences)

    def _units(self) -> list[tuple[str, tuple[str, ...], str]]:
        """(reference_answer, accepted_answers, explanation) cho từng unit."""
        if self.mode == "sentence":
            return [(self.reference_answer or "",
                     self.accepted_answers,
                     self.explanation or "")]
        return [(s.reference_answer, s.accepted_answers, s.explanation)
                for s in self.sentences]

    def check_complete(self, answers: Sequence[Any]) -> None:
        n = self.question_count
        if len(answers) != n:
            raise IncompleteAnswerError(
                f"Hãy dịch đủ {n} câu (hiện có {len(answers)})."
            )
        for i, a in enumerate(answers):
            if not isinstance(a, str) or not a.strip():
                if n == 1:
                    raise IncompleteAnswerError("Hãy nhập câu dịch trước khi kiểm tra.")
                raise IncompleteAnswerError(f"Hãy nhập câu dịch cho câu {i + 1}.")

    def grade(self, answers: Sequence[Any]) -> list[UnitResult]:
        self.check_complete(answers)
        units = self._units()
        results: list[UnitResult] = []
        for i, given in enumerate(answers):
            ref, accepted, _ = units[i]
            given_norm = normalize_loose(given)
            matched = (given_norm == normalize_loose(ref)) or any(
                given_norm == normalize_loose(a) for a in accepted
            )
            results.append(UnitResult(
                is_correct=matched,
                user_answer=given.strip(),
                correct_answer=ref.strip(),
                needs_review=not matched,
            ))
        return results

    def subset(self, indices: Sequence[int]) -> "TranslationPracticeExercise":
        if self.mode == "sentence":
            return self
        if len(indices) == len(self.sentences):
            return self
        return TranslationPracticeExercise(
            mode="paragraph",
            source_text=self.source_text,
            context=self.context,
            sentences=tuple(self.sentences[i] for i in indices),
        )


# --------------------------------------------------------------------------- #
# Loader
# --------------------------------------------------------------------------- #
def parse_exercises(root: Any) -> list[Exercise]:
    if not isinstance(root, dict):
        raise DataError(["Nội dung gốc của file phải là một đối tượng JSON dạng { ... }."])
    if "exercises" not in root:
        raise DataError(["Thiếu trường 'exercises' ở đối tượng gốc."])
    items = root["exercises"]
    if not isinstance(items, list) or not items:
        raise DataError(["Trường 'exercises' phải là danh sách không rỗng."])

    errors: list[str] = []
    exercises: list[Exercise] = []
    for number, item in enumerate(items, start=1):
        where = f"Bài tập #{number}"
        if not isinstance(item, dict):
            errors.append(f"{where}: phải là một đối tượng JSON.")
            continue
        type_name = item.get("type")
        if not isinstance(type_name, str) or not type_name.strip():
            errors.append(f"{where}: thiếu hoặc sai trường 'type' (phải là chuỗi).")
            continue
        exercise_cls = EXERCISE_TYPES.get(type_name)
        if exercise_cls is None:
            supported = ", ".join(sorted(EXERCISE_TYPES))
            errors.append(f"{where}: loại bài '{type_name}' chưa được hỗ trợ (đang hỗ trợ: {supported}).")
            continue
        problems = exercise_cls.validate(item, f"{where} (type={type_name})")
        if problems:
            errors.extend(problems)
            continue
        exercises.append(exercise_cls.from_dict(item))

    if errors:
        raise DataError(errors)
    return exercises


def load_exercise_file(path: str | Path) -> tuple[list[Exercise], str]:
    file_path = Path(path)
    if not file_path.is_file():
        raise DataError([f"Không tìm thấy file: {file_path}"])
    try:
        text = file_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DataError(["File không ở dạng mã hóa UTF-8. Hãy lưu lại file với UTF-8."]) from exc
    except OSError as exc:
        raise DataError([f"Không thể đọc file: {exc}"]) from exc
    try:
        root = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DataError([f"JSON sai cú pháp tại dòng {exc.lineno}, cột {exc.colno}: {exc.msg}."]) from exc
    except RecursionError as exc:
        raise DataError(["JSON lồng nhau quá sâu."]) from exc

    exercises = parse_exercises(root)
    lang = "en"
    if isinstance(root, dict):
        raw = root.get("lang", "en")
        if isinstance(raw, str) and raw.strip():
            lang = raw.strip().lower()
    if lang not in LANG_CONFIG:
        print(f"[warning] lang={lang!r} chưa có trong LANG_CONFIG, sẽ dùng giọng 'en'.")
    return exercises, lang


# --------------------------------------------------------------------------- #
# Session
# --------------------------------------------------------------------------- #
class Session:
    def __init__(self, exercises: Sequence[Exercise]) -> None:
        if not exercises:
            raise ValueError("Phiên làm bài cần ít nhất một bài tập.")
        self.exercises: list[Exercise] = list(exercises)
        self._results: dict[int, list[UnitResult]] = {}

    def __len__(self) -> int:
        return len(self.exercises)

    @property
    def total_units(self) -> int:
        return sum(ex.question_count for ex in self.exercises)

    def is_submitted(self, index: int) -> bool:
        return index in self._results

    def get_results(self, index: int) -> Optional[list[UnitResult]]:
        return self._results.get(index)

    @property
    def all_submitted(self) -> bool:
        return len(self._results) == len(self.exercises)

    def has_pending_reviews(self) -> bool:
        """Có câu translation nào needs_review=True (chưa tự đánh giá) không."""
        return any(
            r.needs_review
            for results in self._results.values()
            for r in results
        )

    def submit(self, index: int, answers: Sequence[Any]) -> list[UnitResult]:
        if index in self._results:
            return self._results[index]
        exercise = self.exercises[index]
        exercise.check_complete(answers)
        self._results[index] = exercise.grade(list(answers))
        return self._results[index]

    def override_result(self, index: int, unit_index: int, is_correct: bool) -> None:
        """Cập nhật is_correct cho 1 unit (dùng cho self-check của translation)."""
        results = self._results.get(index)
        if results is None or not 0 <= unit_index < len(results):
            return
        old = results[unit_index]
        results[unit_index] = UnitResult(
            is_correct=is_correct,
            user_answer=old.user_answer,
            correct_answer=old.correct_answer,
            needs_review=False,
        )

    def exercise_summary(self, index: int) -> ScoreSummary:
        total = self.exercises[index].question_count
        results = self._results.get(index)
        if results is None:
            return ScoreSummary(answered=0, correct=0, total=total)
        return ScoreSummary(len(results), sum(r.is_correct for r in results), total)

    def summary(self) -> ScoreSummary:
        results = [r for rs in self._results.values() for r in rs]
        return ScoreSummary(len(results), sum(r.is_correct for r in results), self.total_units)

    def reset(self) -> None:
        self._results.clear()

    def retry_wrong(self) -> Optional["Session"]:
        retry: list[Exercise] = []
        for index, exercise in enumerate(self.exercises):
            results = self._results.get(index)
            if results is None:
                wrong = list(range(exercise.question_count))
            else:
                wrong = [i for i, r in enumerate(results) if not r.is_correct]
            if wrong:
                retry.append(exercise.subset(wrong))
        return Session(retry) if retry else None


# --------------------------------------------------------------------------- #
# TTS
# --------------------------------------------------------------------------- #
class EdgeTTSEngine:
    MAX_RETRIES = 3
    RETRY_BACKOFF = 0.5

    def __init__(self, voice: str = "en-US-AriaNeural", rate: str = "-10%") -> None:
        if edge_tts is None:
            raise TTSUnavailableError("Chưa cài edge-tts. Hãy chạy: pip install edge-tts pygame")
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        try:
            import pygame
        except ImportError as exc:
            raise TTSUnavailableError("Chưa cài pygame. Hãy chạy: pip install pygame") from exc
        try:
            pygame.mixer.init()
        except pygame.error as exc:
            raise TTSUnavailableError(f"Không mở được thiết bị phát âm thanh: {exc}") from exc

        self._pygame = pygame
        self._voice = voice
        self._rate = rate
        self._cache_dir = tempfile.mkdtemp(prefix="english_tts_")
        self._stop_event = threading.Event()

    def _synthesize_to_file(self, text: str, out_path: str) -> None:
        async def _run() -> None:
            communicate = edge_tts.Communicate(text, self._voice, rate=self._rate)
            with open(out_path, "wb") as f:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        f.write(chunk["data"])
        asyncio.run(_run())

    def _audio_path(self, text: str) -> str:
        key = f"{self._voice}:{self._rate}:{text}"
        path = os.path.join(
            self._cache_dir, hashlib.sha1(key.encode("utf-8")).hexdigest() + ".mp3"
        )
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path

        partial = path + ".part"
        last_exc: Optional[Exception] = None

        for attempt in range(1, self.MAX_RETRIES + 1):
            if self._stop_event.is_set():
                raise TTSUnavailableError("Đã dừng theo yêu cầu.")
            try:
                if os.path.exists(partial):
                    try:
                        os.remove(partial)
                    except OSError:
                        pass
                self._synthesize_to_file(text, partial)
                if not os.path.exists(partial) or os.path.getsize(partial) == 0:
                    raise RuntimeError("File audio rỗng (0 byte).")
                os.replace(partial, path)
                return path
            except TTSUnavailableError:
                raise
            except Exception as exc:
                last_exc = exc
                print(f"[TTS] Lần thử {attempt}/{self.MAX_RETRIES} thất bại: "
                      f"{type(exc).__name__}: {exc}")
                if attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_BACKOFF * attempt)

        try:
            if os.path.exists(partial):
                os.remove(partial)
        except OSError:
            pass

        raise TTSUnavailableError(
            f"Không tạo được giọng đọc sau {self.MAX_RETRIES} lần thử.\n"
            f"Loại lỗi: {type(last_exc).__name__}\nChi tiết: {last_exc}\n\n"
            f"Gợi ý:\n"
            f"  - 403 Forbidden          -> pip install -U edge-tts\n"
            f"  - SSL CERTIFICATE_VERIFY -> pip install -U certifi\n"
            f"  - Cannot connect         -> tắt VPN/antivirus\n"
            f"  - 429 Too Many Requests  -> thử lại sau vài giây"
        ) from last_exc

    def speak(self, text: str) -> None:
        self._stop_event.clear()
        path = self._audio_path(text)
        if self._stop_event.is_set():
            return
        music = self._pygame.mixer.music
        try:
            music.load(path)
            music.play()
            while music.get_busy() and not self._stop_event.is_set():
                time.sleep(0.05)
        finally:
            try:
                music.stop()
            except Exception:
                pass

    def stop(self) -> None:
        self._stop_event.set()

    def shutdown(self) -> None:
        self._stop_event.set()
        try:
            music = self._pygame.mixer.music
            music.stop()
            unload = getattr(music, "unload", None)
            if unload is not None:
                unload()
            self._pygame.mixer.quit()
        except Exception:
            pass
        shutil.rmtree(self._cache_dir, ignore_errors=True)


def make_tts_engine(lang: str) -> EdgeTTSEngine:
    cfg = LANG_CONFIG.get(lang, LANG_CONFIG["en"])
    return EdgeTTSEngine(voice=cfg["voice"], rate=cfg["rate"])


class AudioService:
    def __init__(self, engine_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = engine_factory or EdgeTTSEngine
        self._queue: "queue.Queue[Optional[tuple[int, str]]]" = queue.Queue()
        self._errors: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.Lock()
        self._generation = 0
        self._speaking = False
        self._engine: Any = None
        self._thread: Optional[threading.Thread] = None
        self._closed = False

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def poll_error(self) -> Optional[str]:
        try:
            return self._errors.get_nowait()
        except queue.Empty:
            return None

    def speak(self, text: str) -> None:
        text = text.strip()
        if not text or self._closed:
            return
        with self._lock:
            self._generation += 1
            generation = self._generation
            if self._thread is None or not self._thread.is_alive():
                self._engine = None
                self._thread = threading.Thread(target=self._run, name="tts-worker", daemon=True)
                self._thread.start()
        self._drain()
        self._interrupt()
        self._queue.put((generation, text))

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
        self._drain()
        self._interrupt()

    def shutdown(self) -> None:
        self._closed = True
        self.stop()
        self._queue.put(None)
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def _drain(self) -> None:
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass

    def _interrupt(self) -> None:
        with self._lock:
            engine, speaking = self._engine, self._speaking
        if engine is not None and speaking:
            try:
                engine.stop()
            except Exception:
                pass

    def _run(self) -> None:
        try:
            engine = self._factory()
        except TTSUnavailableError as exc:
            self._errors.put(str(exc))
            self._drain()
            return
        except Exception as exc:
            self._errors.put(f"Không khởi tạo được TTS: {exc}")
            self._drain()
            return

        with self._lock:
            self._engine = engine
        while True:
            item = self._queue.get()
            if item is None:
                break
            generation, text = item
            with self._lock:
                if generation != self._generation:
                    continue
                self._speaking = True
            try:
                engine.speak(text)
            except TTSUnavailableError as exc:
                if "Đã dừng theo yêu cầu" not in str(exc):
                    self._errors.put(str(exc))
            except Exception as exc:
                self._errors.put(f"Lỗi khi phát âm: {exc}")
            finally:
                with self._lock:
                    self._speaking = False
        try:
            engine.shutdown()
        except Exception:
            pass