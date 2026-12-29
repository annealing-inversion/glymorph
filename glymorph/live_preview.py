"""Sentence preview and sample-based size estimates, independent of Tk."""

from dataclasses import dataclass
import random
import zlib

from .desktop_model import form_options, integer
from .font import Cursor, Glyph
from .pipeline import select_preview_chars
from .transforms import transform_glyph

DEFAULT_SENTENCE = '今天的天气很好，明天的天气也很好。'
MAX_CHARS = 96


@dataclass(frozen=True)
class Sample:
    char: str
    original: Glyph | None
    variant: Glyph | None
    number: int


@dataclass(frozen=True)
class Preview:
    samples: tuple[Sample, ...]
    seed: int
    missing: str
    estimated_bytes: int
    note: str


def initial_sentence(font):
    if sum(ch in font.glyphs for ch in DEFAULT_SENTENCE) >= len(DEFAULT_SENTENCE)//2:
        return DEFAULT_SENTENCE
    return select_preview_chars(font, None)[:5]*2


def _estimate(snapshot, options, seed, count, values, stopped):
    """Approximate growth on a deterministic spread of entries, independent of typed text."""
    font = snapshot.font
    keys = font.entry_chars
    n = min(24, len(keys))
    before = after = 0
    for i in range(n):
        if stopped():
            return 0
        char = keys[i*len(keys)//n]
        glyph = font.glyphs[char]
        result, _ = transform_glyph(glyph, options, seed, i % count)
        # Approximate central directory + local header with 80 bytes.
        before += 80 + len(zlib.compress(glyph.encode()))
        after += 80 + len(zlib.compress(result.encode()))
    fonts = count * snapshot.size * (after / before if before else 1.)
    rows = len(set(values['preview_chars'])) if values['preview_chars'] else min(8, len(keys))
    variants = min(count, integer(values['preview_count'], '预览套数', 0))
    return int(fonts + 8192 + count*1024 + rows*(variants+1)*8192)


def sentence_preview(snapshot, values, sentence, auto_seed, stopped=lambda: False):
    """Same deterministic renderer and float32 encoding as the eventual ZIP records."""
    options = form_options(values) if values['length'] or values['scale'] else None
    count = integer(values['count'], '生成数量', 1)
    seed = integer(values['seed'], '随机种子') if str(values['seed']).strip() else auto_seed
    font = snapshot.font
    # Keep the selector separate from both transformation streams. Draw without
    # replacement for repeated occurrences of each character until its pool cycles.
    selector = random.Random(f'{seed}|sentence')
    pools, cache, missing, samples = {}, {}, {}, []
    for char in sentence[:MAX_CHARS]:
        if stopped():
            return None
        glyph = font.glyphs.get(char)
        if glyph is None:
            if not char.isspace():
                missing[char] = None
            samples.append(Sample(char, None, None, 0))
            continue
        if options is None:
            samples.append(Sample(char, glyph, glyph, 0))
            continue
        if not pools.get(char):
            pools[char] = selector.sample(range(count), min(count, MAX_CHARS))
        index = pools[char].pop()
        if (char, index) not in cache:
            result, _ = transform_glyph(glyph, options, seed, index)
            cache[char, index] = Glyph.read(Cursor(result.encode()), allow_extended=font.version >= 7)
        samples.append(Sample(char, glyph, cache[char, index], index+1))
    estimate = _estimate(snapshot, options, seed, count, values, stopped) if options else 0
    notes = []
    if not options:
        notes.append('勾选变形后可对比效果')
    if len(sentence) > MAX_CHARS:
        notes.append(f'仅显示前 {MAX_CHARS} 字')
    if missing:
        notes.append('缺字 '+''.join(missing)[:16])
    if options and count > 1:
        length_fixed = not options.length or options.length_min == options.length_max
        scale_fixed = not options.scale or (options.scale_min == options.scale_max and
                                            (options.scale_min == 1 or options.scale_center == 'center'))
        if length_fixed and scale_fixed:
            notes.append('当前参数固定，各套轨迹将相同')
    return Preview(tuple(samples), seed, ''.join(missing), estimate, ' · '.join(notes))
