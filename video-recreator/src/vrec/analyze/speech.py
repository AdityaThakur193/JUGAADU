"""Speech: faster-whisper word timestamps + caption line grouping."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from vrec import config
from vrec.models import CaptionLine, Speech, Word


def transcribe(wav: Path, model_size: str = config.WHISPER_MODEL,
               language: str | None = None) -> Speech:
    """Word-level transcription. Language is auto-detected unless given (e.g. 'hi', 'en').
    The model downloads once (to the Hugging Face cache) on first use."""
    import librosa
    import numpy as np
    from faster_whisper import WhisperModel

    # Decode ourselves (16 kHz mono float32): faster-whisper's own PyAV loader breaks on
    # newer PyAV releases, and we already have librosa.
    samples, _ = librosa.load(str(wav), sr=16000, mono=True)
    model = WhisperModel(model_size, device=config.WHISPER_DEVICE,
                         compute_type=config.WHISPER_COMPUTE_TYPE)
    segments, info = model.transcribe(
        np.asarray(samples, dtype=np.float32), language=language, word_timestamps=True,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    words: list[Word] = []
    for seg in segments:
        for w in seg.words or []:
            text = w.word.strip()
            if text:
                words.append(Word(text=text, start_s=round(w.start, 3), end_s=round(w.end, 3),
                                  probability=round(w.probability, 3)))
    return Speech(model=model_size, language=info.language,
                  language_probability=round(info.language_probability, 3), words=words)


def speech_share(words: Sequence[Word], duration_s: float) -> float:
    if duration_s <= 0:
        return 0.0
    spoken = sum(max(0.0, w.end_s - w.start_s) for w in words)
    return round(min(1.0, spoken / duration_s), 4)


def _lines_of_words(words: Sequence[Word], wide: bool) -> list[list[Word]]:
    """Split words into short lines: max words, max duration, break on pauses."""
    max_words = config.CAPTION_MAX_WORDS_WIDE if wide else config.CAPTION_MAX_WORDS
    max_s = config.CAPTION_MAX_S_WIDE if wide else config.CAPTION_MAX_S
    pause_s = config.CAPTION_PAUSE_MS / 1000.0
    lines: list[list[Word]] = []
    for word in words:
        if lines:
            last = lines[-1]
            if word.start_s - last[-1].end_s <= pause_s and len(last) < max_words and \
                    word.end_s - last[0].start_s <= max_s:
                last.append(word)
                continue
        lines.append([word])
    return lines


def group_caption_lines(words: Sequence[Word], wide: bool = False) -> list[CaptionLine]:
    """Words -> short caption lines."""
    return [CaptionLine(text=" ".join(w.text for w in line), start_s=line[0].start_s,
                        end_s=line[-1].end_s) for line in _lines_of_words(words, wide)]


def _confidence(words: Sequence[Word]) -> float:
    known = [w.probability for w in words if w.probability is not None]
    return sum(known) / len(known) if known else 1.0


def drop_unsure(speech: Speech, wide: bool = False) -> tuple[Speech, str | None]:
    """Remove words Whisper was only guessing at. Returns (speech, note for the user)."""
    if not speech.words:
        return speech, None
    if _confidence(speech.words) < config.CAPTION_MIN_CONFIDENCE:
        return speech.model_copy(update={"words": []}), (
            "no captions: the words couldn't be made out clearly (if you know the language, "
            "pick it and run again)")
    kept = [w for line in _lines_of_words(speech.words, wide)
            if _confidence(line) >= config.CAPTION_MIN_LINE_CONFIDENCE for w in line]
    dropped = len(speech.words) - len(kept)
    return speech.model_copy(update={"words": kept}), (
        f"left out {dropped} unclear word(s) from the captions" if dropped else None)
