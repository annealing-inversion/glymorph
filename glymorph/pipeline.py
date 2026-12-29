"""Reusable file-to-variants pipeline shared by the CLI and Python callers."""

from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import time
from typing import Callable

from . import __version__
from .font import Font
from .preview import comparison_html, comparison_svg, glyph_difference
from .transforms import Options, plan_length, transform_glyph


def select_preview_chars(font: Font, requested: str | None) -> str:
    if requested is not None:
        missing = ''.join(dict.fromkeys(ch for ch in requested if ch not in font.glyphs))
        if missing:
            raise ValueError(f'输入字体缺少指定预览字符：{missing}；省略预览字符参数可自动选择')
        return ''.join(dict.fromkeys(requested))
    available = sorted(ch for ch, glyph in font.glyphs.items()
                       if ch.isprintable() and not ch.isspace() and glyph.points)
    count = min(8, len(available))
    if count < 2:
        return ''.join(available)
    return ''.join(available[i*(len(available)-1)//(count-1)] for i in range(count))


class GenerationCancelled(Exception):
    """Raised after temporary output has been removed."""


@dataclass(frozen=True)
class FontSnapshot:
    font: Font
    sha256: str
    size: int

    @classmethod
    def load(cls, path):
        raw = Path(path).read_bytes()
        return cls(Font.decode(raw), hashlib.sha256(raw).hexdigest(), len(raw))


@dataclass(frozen=True)
class Progress:
    stage: str
    variant: int
    count: int
    current: int
    total: int
    char: str
    fraction: float
    remaining_seconds: float | None


class _Monitor:
    def __init__(self, count, total, planning, callback, cancelled):
        self.count = count
        self.total = total
        self.planning = int(planning)
        self.callback = callback
        self.cancelled = cancelled
        self.start = time.monotonic()
        self.last = 0.

    def check(self):
        if self.cancelled and self.cancelled():
            raise GenerationCancelled('已取消生成，临时输出已清理。')

    def tick(self, stage, variant, current, char):
        self.check()
        if not self.callback:
            return
        now = time.monotonic()
        if current not in (1, self.total) and now-self.last < .1:
            return
        self.last = now
        # Give preparation and each export/readback phase one unit of work.
        done = (self.planning + 2*(variant-1) + int(stage == '读回校验')) if variant else 0
        fraction = (done + current/self.total) / (self.planning + 2*self.count)
        elapsed = now-self.start
        eta = elapsed*(1-fraction)/fraction if elapsed >= .5 else None
        self.callback(Progress(stage, variant, self.count, current, self.total, char, fraction, eta))
        self.check()


def check_naming(prefix, start, digits, count):
    if type(start) is not int or not 0 <= start <= 999999999:
        raise ValueError('起始编号必须是 0 到 999999999 的整数')
    if type(digits) is not int or not 1 <= digits <= 9:
        raise ValueError('编号位数必须为 1 到 9')
    if prefix is None:
        if start != 1 or digits != 2:
            raise ValueError('请先填写字体名前缀，再指定编号')
        return
    if (not isinstance(prefix, str) or not prefix or prefix.strip() != prefix
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', prefix) or prefix.endswith('.')
            or re.match(r'^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *\.', prefix, re.I)):
        raise ValueError('字体名前缀含无效字符、路径或保留名称，请使用普通文字')
    last = f'{prefix}_{start+count-1:0{digits}d}.gfont'
    if len(last.encode('utf-8')) > 255:
        raise ValueError('字体名前缀过长')


def validate_export(source, expected, path, name, selected, monitor, number):
    """Check the actual file after closing it. Retain only requested preview glyphs."""
    checked = 0

    def verify(glyph, raw):
        nonlocal checked
        char = glyph.char
        checked += 1
        monitor.tick('读回校验', number, checked, char)
        if hashlib.sha256(raw).digest() != expected.get(char):
            raise ValueError(f'导出坐标不一致：{char}')
        if len(glyph.strokes) != len(source.glyphs[char].strokes):
            raise ValueError(f'导出改变了落笔段数量：{char}')
        return char in selected

    blob = path.read_bytes()
    loaded = Font.decode(blob, visit=verify)
    if loaded.entry_chars != source.entry_chars or loaded.previews != source.previews:
        raise ValueError('导出丢失了字符或预览字形')
    if (loaded.version != source.version or loaded.metadata_encoding != source.metadata_encoding
            or [e.filename for e in loaded.entries] != [e.filename for e in source.entries]):
        raise ValueError('导出改变了字体格式布局')
    if (loaded.name != name or loaded.author != source.author or loaded.description != source.description
            or loaded.creator != source.creator or loaded.units != source.units):
        raise ValueError('导出的字体名称或字体信息不一致')
    return loaded.glyphs, len(blob), hashlib.sha256(blob).hexdigest()


def generate_variants(
    input_font: str | Path,
    output_dir: str | Path,
    *,
    options: Options,
    count: int = 16,
    seed: int | None = None,
    preview_chars: str | None = None,
    preview_count: int = 4,
    progress: Callable[[str], None] | None = None,
    name_prefix: str | None = None,
    number_start: int = 1,
    number_digits: int = 2,
    cancelled: Callable[[], bool] | None = None,
    on_progress: Callable[[Progress], None] | None = None,
    snapshot: FontSnapshot | None = None,
) -> Path:
    """Generate a batch in a new directory. Input and output paths never overlap."""
    options.validate()
    if type(count) is not int or count < 1:
        raise ValueError('count 必须为正整数')
    if type(preview_count) is not int or preview_count < 0:
        raise ValueError('preview_count 必须为非负整数')
    if seed is not None and type(seed) is not int:
        raise ValueError('seed 必须为整数或 None')
    check_naming(name_prefix, number_start, number_digits, count)
    source_path, destination = Path(input_font), Path(output_dir).resolve()
    if destination.exists():
        raise ValueError(f'输出目录已存在，请换一个目录：{destination}')
    if snapshot is None:
        snapshot = FontSnapshot.load(source_path)
    elif hashlib.sha256(source_path.read_bytes()).hexdigest() != snapshot.sha256:
        raise ValueError('所选字体文件已发生变化，请重新选择字体后再生成')
    source, source_hash = snapshot.font, snapshot.sha256
    monitor = _Monitor(count, len(source.glyphs), options.length, on_progress, cancelled)
    monitor.check()
    preview_chars = select_preview_chars(source, preview_chars)
    seed = secrets.randbits(64) if seed is None else seed
    recipe = json.dumps({'source': source_hash, 'seed': seed, 'options': asdict(options),
                         'version': __version__}, sort_keys=True).encode()
    batch_id = hashlib.sha256(recipe).hexdigest()[:10]
    report = progress if progress is not None else lambda message: None
    report(f'输入 {len(source.glyphs)} 个字形，种子 {seed}，启用'
           + ' + '.join(name for enabled, name in [(options.length, '长短'), (options.scale, '缩放')] if enabled))
    plans, original = {}, {}
    if options.length:
        report('计算交接保护与笔端可调整范围……')
    for index, (ch, glyph) in enumerate(source.glyphs.items(), 1):
        monitor.check()
        original[ch] = hashlib.sha256(glyph.encode()).digest()
        if options.length:
            plans[ch] = plan_length(glyph, options)
            monitor.tick('计算交接保护', 0, index, ch)
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.glymorph-', dir=destination.parent))
    records, previews, warnings = [], [], []
    first_seen, first_glyphs, varied = {}, {}, set()
    try:
        for variant in range(count):
            monitor.check()
            number = variant+1
            expected, stats = {}, Counter()

            def render(ch):
                monitor.tick('生成字体', number, len(expected)+1, ch)
                glyph, current = transform_glyph(source.glyphs[ch], options, seed, variant, plans.get(ch))
                stats.update(current)
                raw = glyph.encode()
                expected[ch] = hashlib.sha256(raw).digest()
                return raw

            name = f'{source.name}_v{number:03}_{batch_id}'
            filename = f'variant_{number:03}.gfont'
            if name_prefix is not None:
                name = f'{name_prefix}_{number_start+variant:0{number_digits}d}'
                filename = name+'.gfont'
            path = stage/filename
            with path.open('xb') as stream:
                source.write(stream, render, name)
            monitor.check()
            selected = set(preview_chars) if variant < preview_count else set()
            subset, size, file_hash = validate_export(source, expected, path, name, selected, monitor, number)
            if variant < preview_count:
                previews.append(subset)
            changed = sum(expected[ch] != original[ch] for ch in original)
            if variant == 0:
                first_glyphs = expected
            else:
                varied.update(ch for ch in expected if expected[ch] != first_glyphs[ch])
            # Glyph records contain their own character. Sorting keeps fingerprints
            # independent of the container order, names, timestamps and ZIP headers.
            digest = hashlib.sha256()
            for ch in sorted(expected):
                digest.update(expected[ch])
            fingerprint = digest.hexdigest()
            duplicate = first_seen.get(fingerprint)
            first_seen.setdefault(fingerprint, number)
            records.append({'file': filename, 'font_name': name, 'bytes': size,
                            'sha256': file_hash, 'trajectory_sha256': fingerprint,
                            'duplicate_of': duplicate, 'changed_glyphs': changed,
                            'length_statistics': dict(stats)})
            report(f'[{number}/{count}] {filename}，{changed} 个字形记录变化，读回校验通过'
                   + (f'，轨迹与第 {duplicate} 套完全相同' if duplicate else ''))
        monitor.check()
        if len(first_seen) < count:
            warnings.append(f'{count} 套中只有 {len(first_seen)} 套不同轨迹。可拉开上下限或选择随机中心。')
        if all(not record['changed_glyphs'] for record in records):
            warnings.append('所有导出轨迹与原字体完全相同。请检查倍数和笔端保护。')
        for warning in warnings:
            report('提醒 · '+warning)
        manifest = {
            'tool_version': __version__, 'format': 'gfont', 'batch_id': batch_id,
            'format_version': source.version, 'metadata_encoding': source.metadata_encoding,
            'source_file': source_path.name, 'source_sha256': source_hash,
            'source_font_name': source.name, 'glyph_count': len(source.glyphs),
            'seed': seed, 'count': count, 'options': asdict(options),
            'name_prefix': name_prefix, 'number_start': number_start, 'number_digits': number_digits,
            'distinct_variants': len(first_seen), 'varied_glyphs': len(varied), 'warnings': warnings,
            'preview_chars': preview_chars, 'preview_count': min(preview_count, count),
            'operation_order': [key for key in ('length', 'scale') if getattr(options, key)],
            'validation': 'All glyphs and inline previews reread; CRC, finite float32 coordinates, charset and path counts checked.',
            'changed_glyphs_definition': 'Different serialized glyph records, including added sampling points; not a measure of visible shape difference.',
            'preview_differences': [
                {ch: glyph_difference(source.glyphs[ch], variant[ch]) for ch in preview_chars}
                for variant in previews
            ],
            'kenjoy_import_tested': False, 'hardware_tested': False,
            'files': records,
        }
        monitor.check()
        (stage/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        svg = comparison_svg(source.glyphs, previews, preview_chars)
        (stage/'preview.svg').write_text(svg, encoding='utf-8')
        (stage/'preview.html').write_text(comparison_html(svg, asdict(options)), encoding='utf-8')
        monitor.check()
        if destination.exists():
            raise ValueError('生成期间输出目录已被创建，未覆盖该目录')
        stage.rename(destination)
    except BaseException:
        shutil.rmtree(stage)
        raise
    report(f'完成，{count} 套中有 {len(first_seen)} 套不同轨迹。结果保存在 {destination}')
    return destination
