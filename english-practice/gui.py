"""gui.py — Giao diện Tkinter cho English & Chinese Practice.

Chạy:  python gui.py

7 dạng bài: Nghe hiểu, Điền từ, Chọn đáp án, Viết từ vựng, Nối từ, Flashcard,
Luyện dịch (translation_practice — có self-check).

MỚI:
    - Sidebar "📋 Danh mục" bên trái ExerciseFrame: liệt kê tất cả bài tập,
      hiển thị trạng thái (○ ✓ ◐ ✗ 📖), click để nhảy đến bài bất kỳ.
    - Ctrl+F mở popup tra từ online (dictionaryapi.dev) + nghe phát âm.
    - Nút "🔍 Tra từ" ở Home VÀ ExerciseFrame.
    - Chuột phải vào label/entry/button → menu "📋 Copy". Ctrl+C cũng chạy.
    - Multiple choice & Fill blank hiển thị "Nghĩa: …" từ field translation.
    - Translation practice: gợi ý ẩn, self-check, không audio.
"""

from __future__ import annotations

import random
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk
from typing import Callable, Optional, Sequence

from core import (
    AudioService,
    DataError,
    Exercise,
    FillInTheBlankExercise,
    FlashcardExercise,
    IncompleteAnswerError,
    ListeningExercise,
    MatchingExercise,
    MultipleChoiceExercise,
    Session,
    TranslationPracticeExercise,
    UnitResult,
    VocabularyExercise,
    load_exercise_file,
    make_tts_engine,
    option_label,
)
from dictionary import WordEntry, lookup

BG = "#f5f7fb"
TEXT = "#1e293b"
MUTED = "#64748b"
PRIMARY = "#2563eb"
PRIMARY_DARK = "#1d4ed8"
OK = "#15803d"
BAD = "#b91c1c"
SAMPLE_FILE = Path(__file__).resolve().with_name("sample_data.json")

MATCH_DEFAULT = "#ffffff"
MATCH_SELECTED = "#bfdbfe"
MATCH_CORRECT = "#bbf7d0"
MATCH_WRONG = "#fecaca"

CARD_FRONT_BG = "#ffffff"
CARD_BACK_BG = "#f0f9ff"

# Sidebar
SIDEBAR_BG = "#ffffff"
SIDEBAR_CURRENT_BG = "#dbeafe"
SIDEBAR_HOVER_BG = "#eff6ff"
SIDEBAR_BORDER = "#e2e8f0"
SIDEBAR_WIDTH = 210


# --------------------------------------------------------------------------- #
# Copy to clipboard (right-click menu)
# --------------------------------------------------------------------------- #
def _copy_to_clipboard(widget: tk.Misc, text: str) -> None:
    if not text or not text.strip():
        return
    try:
        widget.clipboard_clear()
        widget.clipboard_append(text)
        widget.update()
    except tk.TclError:
        pass


def enable_copy(
    widget: tk.Misc,
    text_getter: Optional[Callable[[], str]] = None,
) -> None:
    """Gắn menu chuột phải '📋 Copy' + Ctrl+C cho widget text bất kỳ."""
    menu = tk.Menu(widget, tearoff=0)

    def get_text() -> str:
        if text_getter is not None:
            return text_getter()
        if isinstance(widget, (tk.Entry, ttk.Entry)):
            return widget.get()
        if isinstance(widget, tk.Text):
            try:
                return widget.get("sel.first", "sel.last")
            except tk.TclError:
                return widget.get("1.0", "end-1c")
        try:
            return str(widget.cget("text"))
        except Exception:
            return ""

    def do_copy() -> None:
        _copy_to_clipboard(widget, get_text())

    menu.add_command(label="📋  Copy", command=do_copy)

    def show(event: tk.Event) -> None:
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    widget.bind("<Button-3>", show, add="+")
    if not isinstance(widget, tk.Text):
        widget.bind("<Control-c>", lambda e: do_copy(), add="+")


# --------------------------------------------------------------------------- #
# Widget dùng chung
# --------------------------------------------------------------------------- #
class WrapLabel(ttk.Label):
    def __init__(self, master: tk.Misc, **kwargs) -> None:
        super().__init__(master, **kwargs)
        self.bind("<Configure>",
                  lambda e: self.configure(wraplength=max(e.width - 4, 120)))
        enable_copy(self)


class ScrollableFrame(ttk.Frame):
    def __init__(self, master: tk.Misc, bg: str = BG) -> None:
        super().__init__(master)
        self.canvas = tk.Canvas(self, highlightthickness=0, background=bg)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.inner = tk.Frame(self.canvas, bg=bg)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>",
                        lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self._window, width=e.width))
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(sequence, self._on_wheel, add="+")

    def scroll_to_top(self) -> None:
        self.canvas.yview_moveto(0)

    def _on_wheel(self, event: tk.Event) -> None:
        try:
            under = self.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            return
        if under is None:
            return
        w: Optional[tk.Misc] = under
        while w is not None and w is not self:
            try:
                w = w.master
            except Exception:
                w = None
        if w is not self:
            return
        if self.inner.winfo_reqheight() <= self.canvas.winfo_height():
            return
        if event.num == 4:
            step = -1
        elif event.num == 5:
            step = 1
        else:
            step = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(step, "units")


def build_audio_bar(parent, audio: AudioService, text_provider, play_label: str) -> ttk.Frame:
    bar = ttk.Frame(parent)
    ttk.Button(bar, text=f"▶  {play_label}", style="Accent.TButton",
               command=lambda: audio.speak(text_provider())).pack(side="left")
    ttk.Button(bar, text="■  Dừng", command=audio.stop).pack(side="left", padx=(8, 0))
    return bar


def show_feedback(label: ttk.Label, result: UnitResult,
                  wrong_prefix: str = "Đáp án đúng: ") -> None:
    if result.is_correct:
        label.configure(text="✔ Chính xác!", style="Ok.TLabel")
    else:
        label.configure(text=f"✘ Chưa đúng. {wrong_prefix}{result.correct_answer}",
                        style="Bad.TLabel")


def build_word_bank_buttons(
    parent, words: Sequence[str], on_pick: Callable[[str], None]
) -> tuple[ttk.Frame, list[ttk.Button]]:
    frame = ttk.LabelFrame(parent, text="Chọn từ", padding=8)
    row = ttk.Frame(frame)
    row.pack(fill="x")
    display_words = list(words)
    random.shuffle(display_words)
    buttons: list[ttk.Button] = []
    for w in display_words:
        btn = ttk.Button(row, text=w, width=max(len(w) + 4, 6),
                         command=lambda w=w: on_pick(w))
        btn.pack(side="left", padx=3, pady=2)
        buttons.append(btn)
    return frame, buttons


# --------------------------------------------------------------------------- #
# Sidebar — Danh mục bài tập
# --------------------------------------------------------------------------- #
class SessionSidebar(tk.Frame):
    """Danh mục bài tập: liệt kê tất cả exercise, click để nhảy đến."""

    def __init__(self, master: tk.Misc, on_jump: Callable[[int], None]) -> None:
        super().__init__(master, bg=SIDEBAR_BG,
                         highlightbackground=SIDEBAR_BORDER, highlightthickness=1,
                         width=SIDEBAR_WIDTH)
        self.pack_propagate(False)  # giữ width cố định
        self.on_jump = on_jump
        self._buttons: list[tk.Button] = []
        self._session: Optional[Session] = None

        # Title
        tk.Label(
            self, text="📋 Danh mục",
            bg=SIDEBAR_BG, fg=TEXT,
            font=("Segoe UI", 12, "bold"),
            anchor="w", padx=10, pady=8,
        ).pack(fill="x")

        # Legend
        tk.Label(
            self,
            text="○ chưa  ✓ đúng  ◐ một phần\n✗ sai  📖 thẻ",
            bg=SIDEBAR_BG, fg=MUTED,
            font=("Segoe UI", 8), anchor="w", justify="left", padx=10,
        ).pack(fill="x", pady=(0, 6))

        # Divider
        tk.Frame(self, bg=SIDEBAR_BORDER, height=1).pack(fill="x", padx=8)

        self._scroll = ScrollableFrame(self, bg=SIDEBAR_BG)
        self._scroll.pack(fill="both", expand=True, pady=(4, 0))

    def set_session(self, session: Session) -> None:
        self._session = session
        for btn in self._buttons:
            btn.destroy()
        self._buttons.clear()
        for i, ex in enumerate(session.exercises):
            btn = tk.Button(
                self._scroll.inner,
                text=self._make_text(i, ex, None),
                anchor="w", justify="left",
                relief="flat", borderwidth=0,
                padx=8, pady=6,
                font=("Segoe UI", 10),
                bg=SIDEBAR_BG,
                fg=TEXT,
                activebackground=SIDEBAR_HOVER_BG,
                cursor="hand2",
                command=lambda i=i: self.on_jump(i),
            )
            btn.pack(fill="x", padx=6, pady=1)
            self._buttons.append(btn)

    def _make_text(self, i: int, ex: Exercise,
                   results: Optional[list[UnitResult]]) -> str:
        icon = self._status_icon(results)
        label = ex.label
        if len(label) > 18:
            label = label[:17] + "…"
        return f"{icon}  {i + 1}. {label}"

    def _status_icon(self, results: Optional[list[UnitResult]]) -> str:
        if results is None:
            return "○"
        if not results:
            return "📖"
        if all(r.is_correct for r in results):
            return "✓"
        if any(r.is_correct for r in results):
            return "◐"
        return "✗"

    def refresh(self, current: int) -> None:
        if self._session is None:
            return
        for i, btn in enumerate(self._buttons):
            ex = self._session.exercises[i]
            results = self._session.get_results(i)
            btn.configure(text=self._make_text(i, ex, results))
            if i == current:
                btn.configure(bg=SIDEBAR_CURRENT_BG,
                              font=("Segoe UI", 10, "bold"),
                              fg=PRIMARY_DARK)
            else:
                btn.configure(bg=SIDEBAR_BG,
                              font=("Segoe UI", 10),
                              fg=TEXT)


# --------------------------------------------------------------------------- #
# View base
# --------------------------------------------------------------------------- #
class ExerciseView(ttk.Frame):
    def __init__(self, master: tk.Misc, exercise: Exercise, audio: AudioService,
                 on_enter: Callable[[], None], app: "App",
                 index: int = 0) -> None:
        super().__init__(master)
        self.exercise = exercise
        self.audio = audio
        self.on_enter = on_enter
        self.app = app
        self.index = index
        self.on_refresh: Optional[Callable[[], None]] = None

    def get_answers(self) -> list: raise NotImplementedError
    def show_results(self, results: Sequence[UnitResult]) -> None: raise NotImplementedError
    def focus_first(self) -> None: pass
    def apply_pinyin_visibility(self) -> None: pass


# --------------------------------------------------------------------------- #
# ListeningView
# --------------------------------------------------------------------------- #
class ListeningView(ExerciseView):
    exercise: ListeningExercise

    def __init__(self, master, exercise, audio, on_enter, app, **kwargs) -> None:
        super().__init__(master, exercise, audio, on_enter, app, **kwargs)
        WrapLabel(self, text="Nghe đoạn hội thoại (có thể nghe lại nhiều lần) rồi chọn đáp án đúng.",
                  style="Sub.TLabel").pack(fill="x")
        build_audio_bar(self, audio, lambda: exercise.conversation_text,
                        "Nghe hội thoại").pack(anchor="w", pady=10)

        self.transcript_button = ttk.Button(self, text="Xem nội dung hội thoại",
                                            state="disabled", command=self._toggle_transcript)
        self.transcript_button.pack(anchor="w")
        self.transcript_box = ttk.LabelFrame(self, text="Nội dung hội thoại", padding=10)
        WrapLabel(self.transcript_box, text=exercise.conversation_text).pack(fill="x")
        self._transcript_visible = False

        self.variables: list[tk.IntVar] = []
        self.radios: list[ttk.Radiobutton] = []
        self.feedback: list[ttk.Label] = []
        for number, question in enumerate(exercise.questions, start=1):
            box = ttk.Frame(self)
            box.pack(fill="x", pady=(14, 0))
            WrapLabel(box, text=f"Câu {number}. {question.question}",
                      style="Heading.TLabel").pack(fill="x", pady=(0, 4))
            variable = tk.IntVar(value=-1)
            self.variables.append(variable)
            for index, option in enumerate(question.options):
                radio = ttk.Radiobutton(box, text=option_label(index, option),
                                        variable=variable, value=index)
                radio.pack(anchor="w", padx=12, pady=1)
                self.radios.append(radio)
            label = WrapLabel(box, text="")
            label.pack(fill="x", padx=12, pady=(4, 0))
            self.feedback.append(label)

    def _toggle_transcript(self) -> None:
        self._transcript_visible = not self._transcript_visible
        if self._transcript_visible:
            self.transcript_box.pack(fill="x", pady=(8, 0), after=self.transcript_button)
            self.transcript_button.configure(text="Ẩn nội dung hội thoại")
        else:
            self.transcript_box.pack_forget()
            self.transcript_button.configure(text="Xem nội dung hội thoại")

    def get_answers(self) -> list:
        return [v.get() if v.get() >= 0 else None for v in self.variables]

    def show_results(self, results: Sequence[UnitResult]) -> None:
        for label, result in zip(self.feedback, results):
            show_feedback(label, result)
        for radio in self.radios:
            radio.configure(state="disabled")
        self.transcript_button.configure(state="normal")


# --------------------------------------------------------------------------- #
# FillBlankView
# --------------------------------------------------------------------------- #
class FillBlankView(ExerciseView):
    exercise: FillInTheBlankExercise

    def __init__(self, master, exercise, audio, on_enter, app, **kwargs) -> None:
        super().__init__(master, exercise, audio, on_enter, app, **kwargs)

        self.is_full_sentence = exercise.is_full_sentence
        self.text: Optional[tk.Text] = None

        if self.is_full_sentence:
            WrapLabel(self, text="Nghe câu rồi viết lại toàn bộ câu vào ô bên dưới.",
                      style="Sub.TLabel").pack(fill="x")
        else:
            WrapLabel(self, text="Nghe câu rồi điền từ còn thiếu vào ô trống.",
                      style="Sub.TLabel").pack(fill="x")

        build_audio_bar(self, audio, lambda: exercise.full_text_to_speak,
                        "Nghe câu").pack(anchor="w", pady=10)

        self.var = tk.StringVar()

        if self.is_full_sentence:
            self.entry = ttk.Entry(self, textvariable=self.var,
                                   font=("Segoe UI", 15))
            self.entry.pack(fill="x", pady=6)
            self.entry.bind("<Return>", lambda e: self.on_enter())
            enable_copy(self.entry)
        else:
            self.text = tk.Text(self, wrap="word", height=3, relief="flat", borderwidth=0,
                                highlightthickness=0, background=BG, foreground=TEXT,
                                font=("Segoe UI", 16), cursor="arrow")
            self.text.insert("1.0", exercise.text_before)
            self.entry = ttk.Entry(self.text, textvariable=self.var, width=16,
                                   font=("Segoe UI", 15))
            self.text.window_create("end", window=self.entry)
            self.text.insert("end", exercise.text_after)
            self.text.configure(state="disabled")
            self.text.pack(fill="x", pady=6)
            self.text.bind("<Configure>", self._fit_height)
            self.entry.bind("<Return>", lambda e: self.on_enter())
            enable_copy(self.text)
            enable_copy(self.entry)

        self._word_buttons: list[ttk.Button] = []
        if exercise.word_bank and self.app.current_lang == "zh":
            frame, buttons = build_word_bank_buttons(self, exercise.word_bank, self._pick_word)
            frame.pack(fill="x", pady=(10, 0))
            self._word_buttons = buttons

        self.feedback = WrapLabel(self, text="")
        self.feedback.pack(fill="x", pady=(8, 0))
        self.full_sentence = WrapLabel(self, text="", style="Sub.TLabel")
        self.full_sentence.pack(fill="x")
        self.translation_label = WrapLabel(self, text="", style="Sub.TLabel")
        self.translation_label.pack(fill="x")

    def _pick_word(self, word: str) -> None:
        self.var.set(word)
        self.entry.focus_set()
        self.entry.icursor("end")

    def _fit_height(self, _event=None) -> None:
        if self.text is None:
            return
        try:
            counted = self.text.count("1.0", "end", "displaylines")
        except tk.TclError:
            return
        lines = counted[0] if counted else 1
        self.text.configure(height=max(2, min(lines + 1, 8)))

    def focus_first(self) -> None:
        self.entry.focus_set()

    def get_answers(self) -> list:
        return [self.var.get()]

    def show_results(self, results: Sequence[UnitResult]) -> None:
        self.entry.configure(state="disabled")
        for btn in self._word_buttons:
            btn.configure(state="disabled")
        if self.is_full_sentence:
            show_feedback(self.feedback, results[0], wrong_prefix="Câu đúng là: ")
        else:
            show_feedback(self.feedback, results[0], wrong_prefix="Từ đúng là: ")
            self.full_sentence.configure(
                text=f"Câu hoàn chỉnh: {self.exercise.full_text_to_speak}")
        if self.exercise.translation:
            self.translation_label.configure(
                text=f"Nghĩa: {self.exercise.translation}")


# --------------------------------------------------------------------------- #
# MultipleChoiceView
# --------------------------------------------------------------------------- #
class MultipleChoiceView(ExerciseView):
    exercise: MultipleChoiceExercise

    def __init__(self, master, exercise, audio, on_enter, app, **kwargs) -> None:
        super().__init__(master, exercise, audio, on_enter, app, **kwargs)

        WrapLabel(self, text="Chọn đáp án đúng để điền vào chỗ trống.",
                  style="Sub.TLabel").pack(fill="x", pady=(0, 10))

        WrapLabel(self, text=exercise.question_display,
                  style="Big.TLabel").pack(fill="x", pady=(8, 14))

        self.var = tk.IntVar(value=-1)
        self.radios: list[ttk.Radiobutton] = []
        for i, opt in enumerate(exercise.options):
            radio = ttk.Radiobutton(
                self,
                text=f"{chr(ord('A') + i)}. {opt}",
                variable=self.var,
                value=i,
            )
            radio.pack(anchor="w", padx=20, pady=4)
            self.radios.append(radio)

        self.feedback = WrapLabel(self, text="")
        self.feedback.pack(fill="x", pady=(12, 0))

        self.full_sentence = WrapLabel(self, text="", style="Sub.TLabel")
        self.full_sentence.pack(fill="x")

        self.translation_label = WrapLabel(self, text="", style="Sub.TLabel")
        self.translation_label.pack(fill="x")

        self.explanation = WrapLabel(self, text="", style="Sub.TLabel")
        self.explanation.pack(fill="x")

    def focus_first(self) -> None:
        if self.radios:
            self.radios[0].focus_set()

    def get_answers(self) -> list:
        v = self.var.get()
        return [v if v >= 0 else None]

    def show_results(self, results: Sequence[UnitResult]) -> None:
        r = results[0]
        for radio in self.radios:
            radio.configure(state="disabled")
        if r.is_correct:
            self.feedback.configure(text="✔ Chính xác!", style="Ok.TLabel")
        else:
            self.feedback.configure(
                text=f"✘ Chưa đúng. Đáp án đúng: {r.correct_answer}",
                style="Bad.TLabel",
            )
        self.full_sentence.configure(
            text=f"Câu hoàn chỉnh: {self.exercise.question_filled}")
        if self.exercise.translation:
            self.translation_label.configure(
                text=f"Nghĩa: {self.exercise.translation}")
        if self.exercise.explanation:
            self.explanation.configure(text=f"💡 {self.exercise.explanation}")


# --------------------------------------------------------------------------- #
# VocabularyView
# --------------------------------------------------------------------------- #
class VocabularyView(ExerciseView):
    exercise: VocabularyExercise

    def __init__(self, master, exercise, audio, on_enter, app, **kwargs) -> None:
        super().__init__(master, exercise, audio, on_enter, app, **kwargs)
        WrapLabel(self, text="Viết từ có nghĩa sau:",
                  style="Sub.TLabel").pack(fill="x")
        WrapLabel(self, text=exercise.vietnamese_meaning,
                  style="Big.TLabel").pack(fill="x", pady=(8, 4))

        self._pinyin_label: Optional[ttk.Label] = None
        if exercise.pinyin:
            self._pinyin_label = ttk.Label(self, text="", style="Sub.TLabel")
            self._pinyin_label.pack(fill="x", pady=(0, 4))
            enable_copy(self._pinyin_label)

        build_audio_bar(self, audio, lambda: exercise.vocabulary_word,
                        "Nghe phát âm").pack(anchor="w", pady=10)

        self.var = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.var, width=28,
                               font=("Segoe UI", 15))
        self.entry.pack(anchor="w", pady=6)
        self.entry.bind("<Return>", lambda e: self.on_enter())
        enable_copy(self.entry)

        self._word_buttons: list[ttk.Button] = []
        if exercise.word_bank and self.app.current_lang == "zh":
            frame, buttons = build_word_bank_buttons(self, exercise.word_bank, self._pick_word)
            frame.pack(fill="x", pady=(10, 0))
            self._word_buttons = buttons

        self.feedback = WrapLabel(self, text="")
        self.feedback.pack(fill="x", pady=(8, 0))

        self.apply_pinyin_visibility()

    def _pick_word(self, word: str) -> None:
        self.var.set(word)
        self.entry.focus_set()
        self.entry.icursor("end")

    def apply_pinyin_visibility(self) -> None:
        if self._pinyin_label is None:
            return
        if self.app.show_pinyin and self.exercise.pinyin:
            self._pinyin_label.configure(text=f"Gợi ý phiên âm: {self.exercise.pinyin}")
        else:
            self._pinyin_label.configure(text="")

    def focus_first(self) -> None:
        self.entry.focus_set()

    def get_answers(self) -> list:
        return [self.var.get()]

    def show_results(self, results: Sequence[UnitResult]) -> None:
        self.entry.configure(state="disabled")
        for btn in self._word_buttons:
            btn.configure(state="disabled")
        show_feedback(self.feedback, results[0], wrong_prefix="Từ đúng là: ")


# --------------------------------------------------------------------------- #
# MatchingView
# --------------------------------------------------------------------------- #
class MatchingView(ExerciseView):
    exercise: MatchingExercise

    def __init__(self, master, exercise, audio, on_enter, app, **kwargs) -> None:
        super().__init__(master, exercise, audio, on_enter, app, **kwargs)
        self._submitted = False

        WrapLabel(self, text=exercise.instruction, style="Sub.TLabel").pack(fill="x")
        build_audio_bar(self, audio,
                        lambda: ", ".join(p.left for p in exercise.pairs),
                        "Nghe tất cả các từ").pack(anchor="w", pady=10)

        n = len(exercise.pairs)
        self.display_to_orig: list[int] = list(range(n))
        random.shuffle(self.display_to_orig)

        self.selected_left: Optional[int] = None
        self.matches: dict[int, int] = {}

        cols = ttk.Frame(self)
        cols.pack(fill="both", expand=True, pady=6)
        cols.columnconfigure(0, weight=1, uniform="col")
        cols.columnconfigure(1, weight=1, uniform="col")

        left_col = ttk.Frame(cols)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right_col = ttk.Frame(cols)
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        self.left_buttons: list[tk.Button] = []
        self.right_buttons: list[tk.Button] = []

        for i, pair in enumerate(exercise.pairs):
            btn = tk.Button(left_col, text=pair.left, anchor="w", justify="left",
                            relief="solid", borderwidth=1, padx=10, pady=8,
                            font=("Segoe UI", 13), cursor="hand2",
                            command=lambda i=i: self._pick_left(i))
            btn.pack(fill="x", pady=4)
            self.left_buttons.append(btn)
            enable_copy(btn)

        for d, orig in enumerate(self.display_to_orig):
            pair = exercise.pairs[orig]
            btn = tk.Button(right_col, text=pair.right, anchor="w", justify="left",
                            relief="solid", borderwidth=1, padx=10, pady=8,
                            font=("Segoe UI", 13), cursor="hand2",
                            command=lambda d=d: self._pick_right(d))
            btn.pack(fill="x", pady=4)
            self.right_buttons.append(btn)
            enable_copy(btn)

        self.feedback = WrapLabel(self, text="")
        self.feedback.pack(fill="x", pady=(10, 0))

        self._paint()

    def _pick_left(self, i: int) -> None:
        if self._submitted:
            return
        if i in self.matches:
            del self.matches[i]
            self.selected_left = None
        else:
            self.selected_left = i if self.selected_left != i else None
        self._paint()

    def _pick_right(self, d: int) -> None:
        if self._submitted:
            return
        for k, v in list(self.matches.items()):
            if v == d:
                del self.matches[k]
                self._paint()
                return
        if self.selected_left is None:
            return
        self.matches[self.selected_left] = d
        self.selected_left = None
        self._paint()

    def _left_text(self, i: int) -> str:
        pair = self.exercise.pairs[i]
        text = pair.left
        if pair.pinyin and self.app.show_pinyin:
            text += f"\n{pair.pinyin}"
        return text

    def _paint(self) -> None:
        matched_rights = set(self.matches.values())
        for i, btn in enumerate(self.left_buttons):
            if i in self.matches:
                color = MATCH_CORRECT
            elif i == self.selected_left:
                color = MATCH_SELECTED
            else:
                color = MATCH_DEFAULT
            btn.configure(text=self._left_text(i), bg=color)

        for d, btn in enumerate(self.right_buttons):
            orig = self.display_to_orig[d]
            color = MATCH_CORRECT if d in matched_rights else MATCH_DEFAULT
            btn.configure(text=self.exercise.pairs[orig].right, bg=color)

    def apply_pinyin_visibility(self) -> None:
        self._paint()

    def focus_first(self) -> None:
        pass

    def get_answers(self) -> list:
        result = []
        for i in range(len(self.exercise.pairs)):
            if i in self.matches:
                result.append(self.display_to_orig[self.matches[i]])
            else:
                result.append(None)
        return result

    def show_results(self, results: Sequence[UnitResult]) -> None:
        self._submitted = True
        for i, r in enumerate(results):
            d = self.matches.get(i)
            if d is None:
                self.left_buttons[i].configure(state="disabled", cursor="")
                continue
            color = MATCH_CORRECT if r.is_correct else MATCH_WRONG
            self.left_buttons[i].configure(bg=color, state="disabled", cursor="")
            self.right_buttons[d].configure(bg=color, state="disabled", cursor="")

        correct = sum(1 for r in results if r.is_correct)
        total = len(results)
        if correct == total:
            self.feedback.configure(text=f"✔ Chính xác tất cả {total} cặp!",
                                    style="Ok.TLabel")
        else:
            wrong_lines = [f"  • {r.correct_answer}"
                           for r in results if not r.is_correct]
            self.feedback.configure(
                text=f"✘ Đúng {correct}/{total}. Các cặp đúng là:\n" + "\n".join(wrong_lines),
                style="Bad.TLabel",
            )


# --------------------------------------------------------------------------- #
# FlashcardView
# --------------------------------------------------------------------------- #
class FlashcardView(ExerciseView):
    exercise: FlashcardExercise

    def __init__(self, master, exercise, audio, on_enter, app, **kwargs) -> None:
        super().__init__(master, exercise, audio, on_enter, app, **kwargs)
        self.current_idx = 0
        self.flipped = False

        if exercise.title:
            WrapLabel(self, text=exercise.title,
                      style="Heading.TLabel").pack(fill="x", pady=(0, 4))
        WrapLabel(self,
                  text="Nhấn 'Lật thẻ' hoặc phím Space để xem phiên âm + nghĩa. "
                       "Đây là chế độ học — không chấm điểm.",
                  style="Sub.TLabel").pack(fill="x", pady=(0, 10))

        self.counter_label = ttk.Label(self, text="", style="Sub.TLabel")
        self.counter_label.pack()
        enable_copy(self.counter_label)

        build_audio_bar(self, audio,
                        lambda: self.exercise.cards[self.current_idx].front,
                        "Nghe phát âm").pack(pady=8)

        self.card_frame = tk.Frame(self, bg=CARD_FRONT_BG, relief="solid",
                                   borderwidth=2, highlightthickness=0)
        self.card_frame.pack(fill="both", expand=True, pady=10, ipady=50, ipadx=20)

        self.front_label = tk.Label(self.card_frame, text="", font=("Segoe UI", 42, "bold"),
                                    bg=CARD_FRONT_BG, fg=TEXT, wraplength=700)
        self.front_label.pack(expand=True, pady=(20, 4))

        self.hint_label = tk.Label(self.card_frame, text="", font=("Segoe UI", 12),
                                   bg=CARD_FRONT_BG, fg=MUTED)
        self.hint_label.pack(pady=(0, 6))

        self.back_frame = tk.Frame(self.card_frame, bg=CARD_BACK_BG)

        self.pron_label = tk.Label(self.back_frame, text="", font=("Segoe UI", 22),
                                   bg=CARD_BACK_BG, fg=MUTED)
        self.meaning_label = tk.Label(self.back_frame, text="", font=("Segoe UI", 26, "bold"),
                                      bg=CARD_BACK_BG, fg=OK, wraplength=700)

        for lbl in (self.front_label, self.hint_label,
                    self.pron_label, self.meaning_label):
            enable_copy(lbl)

        nav = ttk.Frame(self)
        nav.pack(pady=10)
        self.prev_btn = ttk.Button(nav, text="◀ Trước", command=self._prev)
        self.prev_btn.pack(side="left", padx=4)
        ttk.Button(nav, text="🔄 Lật thẻ (Space)",
                   command=self._flip).pack(side="left", padx=4)
        self.next_btn = ttk.Button(nav, text="Tiếp ▶", command=self._next)
        self.next_btn.pack(side="left", padx=4)

        self.bind("<space>", lambda e: self._flip())

        self._render()

    def _render(self) -> None:
        n = len(self.exercise.cards)
        card = self.exercise.cards[self.current_idx]

        self.counter_label.configure(text=f"Thẻ {self.current_idx + 1}/{n}")

        self.front_label.configure(text=card.front)

        if not self.flipped:
            self.card_frame.configure(bg=CARD_FRONT_BG)
            self.front_label.configure(bg=CARD_FRONT_BG)
            self.hint_label.configure(bg=CARD_FRONT_BG,
                                      text="(bấm 'Lật thẻ' hoặc Space để xem đáp án)")
            self.back_frame.pack_forget()
        else:
            self.card_frame.configure(bg=CARD_BACK_BG)
            self.front_label.configure(bg=CARD_BACK_BG)
            self.hint_label.configure(bg=CARD_BACK_BG, text="")
            self.back_frame.pack(expand=True, fill="x", pady=(8, 8))
            if card.pronunciation:
                self.pron_label.configure(text=card.pronunciation)
                self.pron_label.pack()
            else:
                self.pron_label.pack_forget()
            self.meaning_label.configure(text=card.meaning)
            self.meaning_label.pack(pady=(4, 0))

        self.prev_btn.configure(state="normal" if self.current_idx > 0 else "disabled")
        if self.current_idx < n - 1:
            self.next_btn.configure(state="normal", text="Tiếp ▶")
        else:
            self.next_btn.configure(state="disabled", text="✓ Hết thẻ")
        self.focus_set()

    def _flip(self) -> None:
        self.flipped = not self.flipped
        self._render()

    def _prev(self) -> None:
        if self.current_idx > 0:
            self.current_idx -= 1
            self.flipped = False
            self._render()

    def _next(self) -> None:
        n = len(self.exercise.cards)
        if self.current_idx < n - 1:
            self.current_idx += 1
            self.flipped = False
            self._render()

    def focus_first(self) -> None:
        self.focus_set()

    def get_answers(self) -> list:
        return []

    def show_results(self, results: Sequence[UnitResult]) -> None:
        pass


# --------------------------------------------------------------------------- #
# TranslationView
# --------------------------------------------------------------------------- #
class TranslationView(ExerciseView):
    exercise: TranslationPracticeExercise

    def __init__(self, master, exercise, audio, on_enter, app, **kwargs) -> None:
        super().__init__(master, exercise, audio, on_enter, app, **kwargs)

        if exercise.mode == "paragraph":
            if exercise.context:
                WrapLabel(self, text=exercise.context,
                          style="Heading.TLabel").pack(fill="x", pady=(0, 4))
            WrapLabel(self,
                      text="Đọc đoạn văn gốc rồi dịch từng câu sang tiếng Anh:",
                      style="Sub.TLabel").pack(fill="x", pady=(0, 6))
            src_box = ttk.LabelFrame(self, text="Đoạn văn gốc", padding=10)
            src_box.pack(fill="x", pady=(0, 10))
            WrapLabel(src_box, text=exercise.source_text).pack(fill="x")
        else:
            WrapLabel(self, text="Dịch câu sau sang tiếng Anh:",
                      style="Sub.TLabel").pack(fill="x", pady=(0, 6))
            src_box = ttk.LabelFrame(self, text="Câu gốc", padding=10)
            src_box.pack(fill="x", pady=(0, 10))
            WrapLabel(src_box, text=exercise.source_text,
                      style="Big.TLabel").pack(fill="x")

        self._data = self._sentence_data()

        self.vars: list[tk.StringVar] = []
        self.entries: list[ttk.Entry] = []
        self.hint_labels: list[ttk.Label] = []
        self.answer_labels: list[ttk.Label] = []
        self.self_check_frames: list[ttk.Frame] = []

        for i, item in enumerate(self._data):
            box = ttk.Frame(self)
            box.pack(fill="x", pady=(10, 0))

            if exercise.mode == "paragraph":
                WrapLabel(box, text=f"Câu {i + 1}. {item['source']}",
                          style="Heading.TLabel").pack(fill="x", pady=(0, 4))

            var = tk.StringVar()
            entry = ttk.Entry(box, textvariable=var, font=("Segoe UI", 14))
            entry.pack(fill="x", pady=2)
            entry.bind("<Return>", lambda e: self.on_enter())
            enable_copy(entry)
            self.vars.append(var)
            self.entries.append(entry)

            hint = WrapLabel(box, text="", style="Sub.TLabel")
            hint.pack(fill="x", pady=(2, 0))
            self.hint_labels.append(hint)

            ans = WrapLabel(box, text="")
            ans.pack(fill="x")
            self.answer_labels.append(ans)

            sc = ttk.Frame(box)
            self.self_check_frames.append(sc)

        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=(12, 0))
        self.hint_btn = ttk.Button(btns, text="💡 Gợi ý", command=self._show_hints)
        self.hint_btn.pack(side="left")

    def _sentence_data(self) -> list[dict]:
        ex = self.exercise
        if ex.mode == "sentence":
            return [{
                "source": ex.source_text,
                "reference_answer": ex.reference_answer or "",
                "accepted_answers": ex.accepted_answers,
                "explanation": ex.explanation or "",
            }]
        return [{
            "source": s.source,
            "reference_answer": s.reference_answer,
            "accepted_answers": s.accepted_answers,
            "explanation": s.explanation,
        } for s in ex.sentences]

    def _show_hints(self) -> None:
        for i, item in enumerate(self._data):
            if item["explanation"]:
                self.hint_labels[i].configure(text=f"💡 {item['explanation']}")
        self.hint_btn.configure(state="disabled")

    def focus_first(self) -> None:
        if self.entries:
            self.entries[0].focus_set()

    def get_answers(self) -> list:
        return [v.get() for v in self.vars]

    def show_results(self, results: Sequence[UnitResult]) -> None:
        for i, (entry, result, item, hint, ans, sc) in enumerate(zip(
            self.entries, results, self._data,
            self.hint_labels, self.answer_labels, self.self_check_frames
        )):
            entry.configure(state="disabled")
            if item["explanation"]:
                hint.configure(text=f"💡 {item['explanation']}")
            if result.is_correct:
                ans.configure(
                    text=f"✔ Chính xác! Đáp án mẫu: {item['reference_answer']}",
                    style="Ok.TLabel")
            elif result.needs_review:
                ans.configure(
                    text=f"Đáp án mẫu: {item['reference_answer']}",
                    style="Sub.TLabel")
                self._build_self_check(i, item, ans, sc)
            else:
                ans.configure(
                    text=f"✘ Chưa đúng. Đáp án mẫu: {item['reference_answer']}",
                    style="Bad.TLabel")
        self.hint_btn.configure(state="disabled")

    def _build_self_check(self, i: int, item: dict,
                          ans_label: ttk.Label, sc_frame: ttk.Frame) -> None:
        for w in sc_frame.winfo_children():
            w.destroy()
        WrapLabel(sc_frame,
                  text="Câu của bạn có diễn đạt đúng ý câu gốc không?",
                  style="Sub.TLabel").pack(fill="x", pady=(6, 2))
        row = ttk.Frame(sc_frame)
        row.pack(fill="x")
        ttk.Button(row, text="✔ Tôi đúng",
                   command=lambda: self._on_self_check(i, item, ans_label, sc_frame, True)
                   ).pack(side="left", padx=2)
        ttk.Button(row, text="✘ Tôi sai",
                   command=lambda: self._on_self_check(i, item, ans_label, sc_frame, False)
                   ).pack(side="left", padx=2)
        sc_frame.pack(fill="x", pady=(4, 0))

    def _on_self_check(self, i: int, item: dict, ans_label: ttk.Label,
                       sc_frame: ttk.Frame, is_correct: bool) -> None:
        if self.app.session is not None:
            self.app.session.override_result(self.index, i, is_correct)
        if is_correct:
            ans_label.configure(
                text=f"✔ Đã ghi nhận đúng. Đáp án mẫu: {item['reference_answer']}",
                style="Ok.TLabel")
        else:
            ans_label.configure(
                text=f"✘ Chưa đúng. Đáp án mẫu: {item['reference_answer']}",
                style="Bad.TLabel")
        sc_frame.pack_forget()
        if self.on_refresh:
            self.on_refresh()

    def apply_pinyin_visibility(self) -> None:
        pass


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #
VIEW_REGISTRY: dict[str, type[ExerciseView]] = {
    ListeningExercise.type_name: ListeningView,
    FillInTheBlankExercise.type_name: FillBlankView,
    MultipleChoiceExercise.type_name: MultipleChoiceView,
    VocabularyExercise.type_name: VocabularyView,
    MatchingExercise.type_name: MatchingView,
    FlashcardExercise.type_name: FlashcardView,
    TranslationPracticeExercise.type_name: TranslationView,
}


# --------------------------------------------------------------------------- #
# SearchDialog
# --------------------------------------------------------------------------- #
class SearchDialog(tk.Toplevel):
    def __init__(self, app: "App", prefill: Optional[str] = None) -> None:
        super().__init__(app)
        self.app = app
        self.title("🔍 Tra từ (Ctrl+F)")
        self.geometry("560x440")
        self.minsize(420, 300)
        self.transient(app)

        self._speak_text: Optional[str] = None

        top = ttk.Frame(self, padding=12)
        top.pack(fill="x")
        self.var = tk.StringVar()
        entry = ttk.Entry(top, textvariable=self.var, font=("Segoe UI", 13))
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda e: self._search())
        entry.bind("<Escape>", lambda e: self.destroy())
        enable_copy(entry)
        ttk.Button(top, text="Tìm", style="Accent.TButton",
                   command=self._search).pack(side="left", padx=(8, 0))
        self.audio_btn = ttk.Button(top, text="▶ Nghe", state="disabled",
                                    command=self._speak)
        self.audio_btn.pack(side="left", padx=(8, 0))

        self.status = ttk.Label(self, text="Nhập từ rồi nhấn Enter.",
                                style="Sub.TLabel", padding=(12, 0))
        self.status.pack(fill="x")
        enable_copy(self.status)

        body = ttk.Frame(self, padding=(12, 8, 12, 12))
        body.pack(fill="both", expand=True)
        self.result = tk.Text(body, wrap="word", relief="solid", borderwidth=1,
                              font=("Segoe UI", 11), background="#ffffff",
                              state="disabled")
        self.result.pack(fill="both", expand=True)
        enable_copy(self.result)

        if prefill:
            self.var.set(prefill)
            self.after(50, self._search)
        entry.focus_set()
        entry.select_range(0, "end")

    def _search(self) -> None:
        word = self.var.get().strip()
        if not word:
            return
        self.status.configure(text=f"Đang tra '{word}'…")
        self.audio_btn.configure(state="disabled")
        self._set_text("")

        def worker() -> None:
            entry = lookup(word, self.app.current_lang)
            self.after(0, lambda: self._show(entry, word))

        threading.Thread(target=worker, daemon=True).start()

    def _show(self, entry: Optional[WordEntry], word: str) -> None:
        if not self.winfo_exists():
            return
        self._speak_text = word
        self.audio_btn.configure(state="normal")

        if entry is None:
            self.status.configure(
                text="Không có định nghĩa online — nhưng vẫn có thể nghe phát âm.")
            return

        self.status.configure(text="Đã tìm thấy.")
        lines = [entry.word]
        if entry.phonetic:
            lines.append(entry.phonetic)
        lines.append("")
        for pos, definition in entry.definitions:
            tag = f"[{pos}] " if pos else ""
            lines.append(f"{tag}{definition}")
        self._set_text("\n".join(lines))

    def _set_text(self, text: str) -> None:
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text)
        self.result.configure(state="disabled")

    def _speak(self) -> None:
        if self._speak_text:
            self.app.audio.speak(self._speak_text)


# --------------------------------------------------------------------------- #
# Home
# --------------------------------------------------------------------------- #
class HomeFrame(ttk.Frame):
    def __init__(self, master: tk.Misc, app: "App") -> None:
        super().__init__(master)
        self.app = app
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        center = ttk.Frame(self)
        center.grid(row=0, column=0)

        ttk.Label(center, text="English & Chinese Practice",
                  style="Title.TLabel").pack(pady=(0, 6))
        ttk.Label(center,
                  text="Flashcard · Nghe hiểu · Điền từ · Chọn đáp án · Viết từ vựng · Nối từ · Luyện dịch",
                  style="Sub.TLabel").pack(pady=(0, 28))
        ttk.Button(center, text="📂  Chọn file JSON…", style="Accent.TButton",
                   command=app.choose_file).pack(fill="x", ipady=6)
        ttk.Button(center, text="Dùng dữ liệu mẫu (nếu có)",
                   command=app.open_sample).pack(fill="x", pady=(10, 0), ipady=4)
        ttk.Button(center, text="🔍  Tra từ (Ctrl+F)",
                   command=app.open_search).pack(fill="x", pady=(10, 0), ipady=4)
        self.status = WrapLabel(center, text="", style="Sub.TLabel", justify="center")
        self.status.pack(fill="x", pady=(18, 0))
        ttk.Label(center,
                  text='App tự chọn giọng theo trường "lang" trong file JSON (en/zh).',
                  style="Sub.TLabel").pack(pady=(30, 0))

    def set_status(self, text: str) -> None:
        self.status.configure(text=text)


# --------------------------------------------------------------------------- #
# Exercise frame — có Sidebar
# --------------------------------------------------------------------------- #
class ExerciseFrame(ttk.Frame):
    def __init__(self, master: tk.Misc, app: "App") -> None:
        super().__init__(master)
        self.app = app
        self.session: Optional[Session] = None
        self.index = 0
        self.views: dict[int, ExerciseView] = {}
        self.current_view: Optional[ExerciseView] = None
        self.columnconfigure(0, weight=0)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)

        # Header (span 2 cols)
        header = ttk.Frame(self, padding=(20, 14, 20, 6))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.columnconfigure(1, weight=1)
        ttk.Button(header, text="⌂ Trang chủ",
                   command=self._go_home).grid(row=0, column=0, sticky="w")
        self.title_label = ttk.Label(header, text="", style="Heading.TLabel")
        self.title_label.grid(row=0, column=1)
        enable_copy(self.title_label)
        self.pinyin_btn = ttk.Button(header, text="👁 Ẩn pinyin",
                                     command=self._toggle_pinyin)
        self.pinyin_btn.grid(row=0, column=2, sticky="e", padx=(8, 8))
        self.search_btn = ttk.Button(header, text="🔍 Tra từ",
                                     command=self._open_search)
        self.search_btn.grid(row=0, column=3, sticky="e", padx=(0, 8))
        self.score_label = ttk.Label(header, text="", style="Sub.TLabel")
        self.score_label.grid(row=0, column=4, sticky="e")
        enable_copy(self.score_label)
        self.progress = ttk.Progressbar(header, orient="horizontal", mode="determinate")
        self.progress.grid(row=1, column=0, columnspan=5, sticky="ew", pady=(10, 0))

        # Sidebar (row 1, col 0)
        self.sidebar = SessionSidebar(self, on_jump=self._on_jump)
        self.sidebar.grid(row=1, column=0, sticky="ns", padx=(20, 6), pady=6)

        # Content (row 1, col 1)
        self.scroll = ScrollableFrame(self)
        self.scroll.grid(row=1, column=1, sticky="nsew", padx=(6, 20), pady=6)

        # Footer (span 2 cols)
        footer = ttk.Frame(self, padding=(20, 6, 20, 16))
        footer.grid(row=2, column=0, columnspan=2, sticky="ew")
        footer.columnconfigure(0, weight=1)

        self.prev_button = ttk.Button(footer, text="← Trước", command=self._on_prev)
        self.prev_button.grid(row=0, column=0, sticky="w")

        right_cluster = ttk.Frame(footer)
        right_cluster.grid(row=0, column=1, sticky="e")

        self.submit_button = ttk.Button(right_cluster, text="Kiểm tra",
                                        style="Accent.TButton", command=self.on_submit)
        self.submit_button.pack(side="left", padx=4)

        self.submit_all_button = ttk.Button(right_cluster, text="Nộp bài",
                                            command=self._on_submit_all)
        self.submit_all_button.pack(side="left", padx=4)

        self.next_button = ttk.Button(right_cluster, text="Tiếp →",
                                      command=self._on_next)
        self.next_button.pack(side="left", padx=(4, 0))

    def load(self, session: Session) -> None:
        for view in self.views.values():
            view.destroy()
        self.views.clear()
        self.current_view = None
        self.session = session
        self.sidebar.set_session(session)
        self.show(0)

    def show(self, index: int) -> None:
        assert self.session is not None
        self.app.audio.stop()
        if self.current_view is not None:
            self.current_view.pack_forget()
        self.index = index
        exercise = self.session.exercises[index]

        if isinstance(exercise, FlashcardExercise) and not self.session.is_submitted(index):
            self.session.submit(index, [])

        view = self.views.get(index)
        if view is None:
            view_cls = VIEW_REGISTRY[exercise.type_name]
            view = view_cls(self.scroll.inner, exercise, self.app.audio,
                            self.on_submit, self.app, index=index)
            view.on_refresh = self._refresh
            self.views[index] = view
            results = self.session.get_results(index)
            if results is not None:
                view.show_results(results)
        view.pack(fill="x", padx=8, pady=8)
        self.current_view = view
        view.apply_pinyin_visibility()
        self.scroll.scroll_to_top()
        view.focus_first()
        self._refresh()

    def _on_jump(self, index: int) -> None:
        """Click sidebar — nhảy đến exercise bất kỳ (không mất dữ liệu đang gõ)."""
        if self.session is None or index == self.index:
            return
        if 0 <= index < len(self.session):
            self.show(index)

    def _current_has_pinyin(self) -> bool:
        if self.session is None:
            return False
        ex = self.session.exercises[self.index]
        if isinstance(ex, VocabularyExercise):
            return bool(ex.pinyin)
        if isinstance(ex, MatchingExercise):
            return any(p.pinyin for p in ex.pairs)
        return False

    def _refresh(self) -> None:
        if self.session is None:
            return
        session, index = self.session, self.index
        submitted = session.is_submitted(index)
        summary = session.summary()
        is_last = index == len(session) - 1
        is_flashcard = isinstance(session.exercises[index], FlashcardExercise)

        self.title_label.configure(
            text=f"Bài {index + 1}/{len(session)} · {session.exercises[index].label}")

        if is_flashcard:
            self.score_label.configure(text="📖 Chế độ học")
        else:
            self.score_label.configure(
                text=f"Đã làm {summary.answered}/{summary.total} · Đúng {summary.correct}")

        self.progress.configure(maximum=max(summary.total, 1), value=summary.answered)

        self.prev_button.configure(state="normal" if index > 0 else "disabled")

        if is_flashcard:
            self.submit_button.configure(state="disabled", text="(Không chấm)")
        else:
            self.submit_button.configure(
                state="disabled" if submitted else "normal", text="Kiểm tra")

        self.submit_all_button.configure(
            state="disabled" if session.all_submitted else "normal")

        if self._current_has_pinyin():
            self.pinyin_btn.configure(
                state="normal",
                text="👁 Ẩn pinyin" if self.app.show_pinyin else "👁 Hiện pinyin",
            )
        else:
            self.pinyin_btn.configure(
                state="disabled",
                text="👁 Ẩn pinyin" if self.app.show_pinyin else "👁 Hiện pinyin",
            )

        if is_last:
            self.next_button.configure(state="normal", text="Xem kết quả")
        elif submitted or is_flashcard:
            self.next_button.configure(state="normal", text="Tiếp →")
        else:
            self.next_button.configure(state="normal", text="Bỏ qua →")

        # Cập nhật sidebar (highlight + trạng thái)
        self.sidebar.refresh(index)

    def _toggle_pinyin(self) -> None:
        self.app.show_pinyin = not self.app.show_pinyin
        for view in self.views.values():
            view.apply_pinyin_visibility()
        self._refresh()

    def _open_search(self) -> None:
        self.app.open_search(prefill=self._get_prefill())

    def _get_prefill(self) -> Optional[str]:
        if self.session is None or self.current_view is None:
            return None
        ex = self.session.exercises[self.index]
        if isinstance(ex, FlashcardExercise) and isinstance(self.current_view, FlashcardView):
            view = self.current_view
            return view.exercise.cards[view.current_idx].front
        return None

    def on_submit(self) -> None:
        if (self.session is None or self.current_view is None
                or self.session.is_submitted(self.index)):
            return
        try:
            results = self.session.submit(self.index, self.current_view.get_answers())
        except IncompleteAnswerError as exc:
            messagebox.showwarning("Chưa hoàn thành", str(exc), parent=self)
            return
        self.current_view.show_results(results)
        self._refresh()

    def _on_submit_all(self) -> None:
        if self.session is None:
            return
        unsubmitted = [i for i in range(len(self.session))
                       if not self.session.is_submitted(i)]
        if not unsubmitted:
            if not self._confirm_pending_reviews():
                return
            self.app.show_results()
            return

        answers_map: dict[int, list] = {}
        pending: list[int] = []
        for i in unsubmitted:
            ex = self.session.exercises[i]
            if isinstance(ex, FlashcardExercise):
                answers_map[i] = []
                continue
            view = self.views.get(i)
            if view is None:
                pending.append(i)
                continue
            answers = view.get_answers()
            try:
                self.session.exercises[i].check_complete(answers)
                answers_map[i] = answers
            except IncompleteAnswerError:
                pending.append(i)

        if pending:
            preview = ", ".join(f"#{i + 1}" for i in pending[:10])
            if len(pending) > 10:
                preview += "…"
            if not messagebox.askyesno(
                    "Nộp bài",
                    f"Còn {len(pending)} bài chưa trả lời đủ ({preview}).\n"
                    f"Những bài này sẽ tính 0 điểm.\n\nVẫn nộp bài?",
                    parent=self):
                return

        self.app.audio.stop()
        for i, answers in answers_map.items():
            try:
                results = self.session.submit(i, answers)
                view = self.views.get(i)
                if view is not None:
                    view.show_results(results)
            except IncompleteAnswerError:
                pass

        if not self._confirm_pending_reviews():
            return
        self.app.show_results()

    def _confirm_pending_reviews(self) -> bool:
        if self.session is None or not self.session.has_pending_reviews():
            return True
        return messagebox.askyesno(
            "Còn câu chưa tự đánh giá",
            "Có câu dịch chưa được bạn tự đánh giá đúng/sai.\n"
            "Những câu này hiện tính là SAI.\n\nVẫn xem kết quả?",
            parent=self)

    def _on_prev(self) -> None:
        if self.index > 0:
            self.show(self.index - 1)

    def _on_next(self) -> None:
        assert self.session is not None
        self.app.audio.stop()
        if self.index >= len(self.session) - 1:
            if not self._confirm_pending_reviews():
                return
            self.app.show_results()
        else:
            self.show(self.index + 1)

    def _go_home(self) -> None:
        in_progress = (self.session is not None
                       and self.session.summary().answered > 0
                       and not self.session.all_submitted)
        if in_progress and not messagebox.askyesno(
                "Thoát bài làm",
                "Bạn chưa làm xong. Thoát về trang chủ và bỏ kết quả hiện tại?",
                parent=self):
            return
        self.app.show_home()


# --------------------------------------------------------------------------- #
# Result frame
# --------------------------------------------------------------------------- #
class ResultFrame(ttk.Frame):
    def __init__(self, master: tk.Misc, app: "App") -> None:
        super().__init__(master)
        self.app = app
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        ttk.Label(self, text="Kết quả",
                  style="Title.TLabel").grid(row=0, column=0, pady=(24, 4))
        self.score_label = ttk.Label(self, text="", style="Big.TLabel")
        self.score_label.grid(row=1, column=0)
        enable_copy(self.score_label)
        self.message_label = ttk.Label(self, text="", style="Sub.TLabel")
        self.message_label.grid(row=2, column=0, pady=(2, 12))
        enable_copy(self.message_label)

        table_frame = ttk.Frame(self)
        table_frame.grid(row=3, column=0, sticky="nsew", padx=24)
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        self.table = ttk.Treeview(table_frame, columns=("no", "type", "score"),
                                  show="headings", height=8)
        for column, heading, width, anchor in (
                ("no", "Bài", 60, "center"),
                ("type", "Dạng bài", 260, "w"),
                ("score", "Kết quả", 140, "center")):
            self.table.heading(column, text=heading)
            self.table.column(column, width=width, anchor=anchor,
                              stretch=(column == "type"))
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical",
                                  command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        buttons = ttk.Frame(self, padding=(24, 14, 24, 20))
        buttons.grid(row=4, column=0)
        ttk.Button(buttons, text="Làm lại từ đầu", style="Accent.TButton",
                   command=app.restart_all).pack(side="left", padx=4)
        self.retry_button = ttk.Button(buttons, text="Làm lại câu sai",
                                       command=app.retry_wrong)
        self.retry_button.pack(side="left", padx=4)
        ttk.Button(buttons, text="Chọn file khác",
                   command=app.show_home).pack(side="left", padx=4)

    def show(self, session: Session) -> None:
        summary = session.summary()

        if summary.total == 0:
            self.score_label.configure(text="📖 Chỉ có Flashcard — không chấm điểm")
        else:
            self.score_label.configure(
                text=f"{summary.correct}/{summary.total} câu đúng ({summary.percent:.0f}%)")

        if summary.total == 0:
            message = "Bạn đã xem hết các thẻ. Mở lại để ôn tập bất cứ lúc nào."
        elif summary.percent == 100:
            message = "Xuất sắc! Bạn làm đúng tất cả."
        elif summary.percent >= 70:
            message = "Tốt lắm! Hãy xem lại những câu sai."
        else:
            message = "Cố gắng thêm nhé — hãy luyện lại các câu sai."
        self.message_label.configure(text=message)

        self.table.delete(*self.table.get_children())
        for index, exercise in enumerate(session.exercises):
            if isinstance(exercise, FlashcardExercise):
                score_text = f"📖 {len(exercise.cards)} thẻ"
            else:
                part = session.exercise_summary(index)
                score_text = f"{part.correct}/{part.total}"
            self.table.insert("", "end",
                              values=(index + 1, exercise.label, score_text))

        self.retry_button.configure(
            state="normal" if summary.total > 0 and summary.correct < summary.total
            else "disabled")


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #
class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("English & Chinese Practice")
        self.geometry("1000x720")
        self.minsize(820, 560)
        self._setup_style()

        self.show_pinyin: bool = True
        self._current_lang = "en"
        self.audio = AudioService(engine_factory=lambda: make_tts_engine("en"))

        self.loaded: list[Exercise] = []
        self.session: Optional[Session] = None
        self._search_dialog: Optional[SearchDialog] = None

        container = ttk.Frame(self)
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=1)
        container.rowconfigure(0, weight=1)
        self.home = HomeFrame(container, self)
        self.exercise_frame = ExerciseFrame(container, self)
        self.result_frame = ResultFrame(container, self)
        for frame in (self.home, self.exercise_frame, self.result_frame):
            frame.grid(row=0, column=0, sticky="nsew")
        self.home.tkraise()

        self.bind_all("<Control-f>", lambda e: self.open_search())
        self.bind_all("<Control-F>", lambda e: self.open_search())

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(300, self._poll_audio_errors)

    @property
    def current_lang(self) -> str:
        return self._current_lang

    def _ensure_audio(self, lang: str) -> None:
        if lang == self._current_lang:
            return
        self.audio.shutdown()
        self.audio = AudioService(engine_factory=lambda: make_tts_engine(lang))
        self._current_lang = lang

    def _setup_style(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        available = set(tkfont.families(self))
        self.ui_font = "Segoe UI"
        for name in ("Microsoft YaHei UI", "Microsoft YaHei",
                     "PingFang SC", "Noto Sans CJK SC", "SimHei"):
            if name in available:
                self.ui_font = name
                break

        self.configure(background=BG)
        tkfont.nametofont("TkDefaultFont").configure(size=11, family=self.ui_font)
        style.configure(".", background=BG, foreground=TEXT, font="TkDefaultFont")
        style.configure("TFrame", background=BG)
        style.configure("TLabelframe", background=BG)
        style.configure("TLabelframe.Label", background=BG, foreground=MUTED)
        style.configure("TLabel", background=BG)
        style.configure("Title.TLabel", font=(self.ui_font, 24, "bold"),
                        foreground=PRIMARY)
        style.configure("Big.TLabel", font=(self.ui_font, 22, "bold"))
        style.configure("Heading.TLabel", font=(self.ui_font, 12, "bold"))
        style.configure("Sub.TLabel", foreground=MUTED)
        style.configure("Ok.TLabel", foreground=OK,
                        font=(self.ui_font, 11, "bold"))
        style.configure("Bad.TLabel", foreground=BAD,
                        font=(self.ui_font, 11, "bold"))
        style.configure("TButton", padding=(12, 6))
        style.configure("Accent.TButton", background=PRIMARY,
                        foreground="white", padding=(12, 6))
        style.map("Accent.TButton",
                  background=[("disabled", "#cbd5e1"), ("active", PRIMARY_DARK)],
                  foreground=[("disabled", "#64748b")])
        style.configure("TRadiobutton", background=BG, padding=2)
        style.map("TRadiobutton", background=[("active", BG)])
        style.configure("Horizontal.TProgressbar",
                        troughcolor="#e2e8f0", background=PRIMARY)

    def open_search(self, prefill: Optional[str] = None) -> None:
        if self._search_dialog is not None and self._search_dialog.winfo_exists():
            if prefill:
                self._search_dialog.var.set(prefill)
                self._search_dialog._search()
            self._search_dialog.deiconify()
            self._search_dialog.lift()
            self._search_dialog.focus_force()
            return
        self._search_dialog = SearchDialog(self, prefill=prefill)
        self._search_dialog.bind(
            "<Destroy>",
            lambda e: setattr(self, "_search_dialog", None)
            if e.widget is self._search_dialog else None,
        )

    def show_home(self) -> None:
        self.audio.stop()
        self.home.tkraise()

    def show_results(self) -> None:
        if self.session is not None:
            self.audio.stop()
            self.result_frame.show(self.session)
            self.result_frame.tkraise()

    def start_session(self, session: Session) -> None:
        missing = {ex.type_name for ex in session.exercises} - VIEW_REGISTRY.keys()
        if missing:
            messagebox.showerror(
                "Thiếu giao diện",
                f"Chưa có giao diện cho dạng bài: {', '.join(sorted(missing))}.")
            return
        self.session = session
        self.exercise_frame.load(session)
        self.exercise_frame.tkraise()

    def choose_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Chọn file bài tập JSON",
            filetypes=[("JSON", "*.json"), ("Tất cả file", "*.*")])
        if path:
            self.open_file(path)

    def open_sample(self) -> None:
        if not SAMPLE_FILE.is_file():
            messagebox.showinfo(
                "Không có mẫu",
                f"Chưa có file mẫu tại:\n{SAMPLE_FILE}\n\nHãy chọn file JSON của bạn.",
                parent=self)
            return
        self.open_file(SAMPLE_FILE)

    def open_file(self, path: str | Path) -> None:
        try:
            exercises, lang = load_exercise_file(path)
        except DataError as exc:
            self._show_data_errors(Path(path).name, exc.errors)
            self.home.set_status("Không nạp được file. Hãy sửa lỗi và thử lại.")
            return
        self._ensure_audio(lang)
        self.loaded = exercises
        lang_label = {"en": "tiếng Anh", "zh": "tiếng Trung"}.get(lang, lang)
        self.home.set_status(
            f"Đã nạp: {Path(path).name} — {len(exercises)} bài tập ({lang_label})")
        self.start_session(Session(exercises))

    def _show_data_errors(self, filename: str, errors: Sequence[str]) -> None:
        limit = 12
        lines = list(errors[:limit])
        if len(errors) > limit:
            lines.append(f"… và {len(errors) - limit} lỗi khác.")
        messagebox.showerror(f"File '{filename}' không hợp lệ", "\n\n".join(lines))

    def restart_all(self) -> None:
        if self.loaded:
            self.start_session(Session(self.loaded))

    def retry_wrong(self) -> None:
        retry = self.session.retry_wrong() if self.session else None
        if retry is None:
            messagebox.showinfo("Làm lại câu sai", "Bạn đã làm đúng tất cả các câu.")
            return
        self.start_session(retry)

    def _poll_audio_errors(self) -> None:
        message = self.audio.poll_error()
        if message:
            messagebox.showwarning("Âm thanh không khả dụng", message)
        self.after(300, self._poll_audio_errors)

    def _on_close(self) -> None:
        self.audio.shutdown()
        self.destroy()


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()