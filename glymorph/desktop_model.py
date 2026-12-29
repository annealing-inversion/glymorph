"""Desktop form adapter and worker queue; no Tk calls or geometry implementation."""

from argparse import Namespace
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import os
from pathlib import Path
from queue import Empty, Queue
import threading
import traceback
import uuid

from .cli import options_from_args
from .font import FontError
from .pipeline import FontSnapshot, GenerationCancelled, check_naming, generate_variants
from .transforms import Options


PRESETS = {'轻微': (.95, 1.05, .90, 1.10), '柔和': (.90, 1.10, .80, 1.20),
           '标准': (.85, 1.15, .75, 1.25), '明显': (.80, 1.20, .70, 1.30)}
RANGES = ('length_min', 'length_max', 'scale_min', 'scale_max')


def preset_name(values):
    if values['scale_mode'] == 'local':
        try:
            ranges = tuple(float(values[key]) for key in RANGES)
            return next((name for name, bounds in PRESETS.items() if ranges == bounds), '自定义')
        except ValueError:
            pass
    return '自定义'


def defaults():
    return {**asdict(Options()), 'count': '16', 'seed': '', 'preview_chars': '', 'preview_count': '4',
            'name_prefix': '', 'number_start': '1', 'number_digits': '2'}


def settings_path():
    base = Path(os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')
    return base/'Glymorph'/'settings.json'


def read_settings(path):
    values = defaults()
    try:
        saved = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return values
    if isinstance(saved, dict):
        for key, default in values.items():
            value = saved.get(key)
            if type(value) is type(default) or (type(default) is float and isinstance(value, str)):
                values[key] = value
    return values


def save_settings(path, values):
    # Never save input/output paths, font metadata or the live preview sentence.
    saved = {key: values[key] for key in defaults()}
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    try:
        temp.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def integer(value, label, minimum=None):
    try:
        result = int(str(value).strip())
    except ValueError:
        raise ValueError(f'{label}必须填写整数') from None
    if minimum is not None and result < minimum:
        raise ValueError(f'{label}不能小于 {minimum}')
    return result


@dataclass(frozen=True)
class Request:
    input_font: Path
    output_dir: Path
    options: Options
    count: int
    seed: int | None
    preview_chars: str | None
    preview_count: int
    name_prefix: str | None
    number_start: int
    number_digits: int


def form_options(values):
    """Disabled controls are omitted, exactly as omitted CLI arguments are."""
    params = {}
    initial = defaults()
    labels = {'length_min': '长短下限', 'length_max': '长短上限',
              'scale_min': '缩放下限', 'scale_max': '缩放上限',
              'junction_tolerance': '交接保护', 'scale_radius': '影响半径', 'scale_step': '采样间隔'}
    for name in asdict(Options()):
        if name in ('length', 'scale'):
            params[name] = bool(values[name])
            continue
        if name == 'distribution':
            params[name] = values[name]
            continue
        enabled = values['length'] if name.startswith('length_') or name == 'junction_tolerance' else values['scale']
        if name in ('scale_radius', 'scale_step', 'scale_sampling') and values['scale_mode'] != 'local':
            enabled = False
        if not enabled:
            params[name] = None
        elif isinstance(initial[name], float):
            try:
                params[name] = float(str(values[name]).strip())
            except ValueError:
                raise ValueError(f'{labels[name]}必须填写小数，例如 0.85') from None
        else:
            params[name] = values[name]
    # Shares the CLI's dependencies, mode restrictions, and Options validation.
    return options_from_args(Namespace(**params))


def make_request(values, input_font, output_parent, *, destination=None, auto_seed=None):
    if not input_font:
        raise ValueError('请先选择并读取一个 .gfont 字体')
    if not output_parent:
        raise ValueError('请选择输出位置')
    source, parent = Path(input_font), Path(output_parent)
    if not source.is_file():
        raise FileNotFoundError('输入字体已不存在，请重新选择')
    if not parent.is_dir():
        raise ValueError('输出位置必须是已存在的文件夹，请重新选择')
    options = form_options(values)
    count = integer(values['count'], '生成数量', 1)
    preview_count = integer(values['preview_count'], '预览套数', 0)
    seed = integer(values['seed'], '随机种子') if str(values['seed']).strip() else auto_seed
    preview_chars = str(values['preview_chars']) or None
    prefix = values['name_prefix'].strip() or None
    start = integer(values['number_start'], '起始编号') if prefix else 1
    digits = integer(values['number_digits'], '编号位数') if prefix else 2
    check_naming(prefix, start, digits, count)
    output = Path(destination) if destination is not None else parent / (
        'Glymorph_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8])
    if output.exists():
        raise FileExistsError('结果目录已存在，请使用新目录')
    return Request(source, output, options, count, seed, preview_chars, preview_count, prefix, start, digits)


def generate(request, report, *, snapshot=None, cancelled=None, on_progress=None):
    report('正在读取字体并校验参数……')
    return generate_variants(request.input_font, request.output_dir, options=request.options,
                             count=request.count, seed=request.seed, preview_chars=request.preview_chars,
                             preview_count=request.preview_count, progress=report,
                             name_prefix=request.name_prefix, number_start=request.number_start,
                             number_digits=request.number_digits, snapshot=snapshot,
                             cancelled=cancelled, on_progress=on_progress)


def inspect_font(path, report):
    report('正在读取字体，检查格式和字形数据……')
    snapshot = FontSnapshot.load(path)
    font = snapshot.font
    return {'path': Path(path), 'name': font.name, 'count': len(font.glyphs),
            'author': font.author, 'description': font.description, 'version': font.version,
            'encoding': font.metadata_encoding, 'bytes': snapshot.size, 'snapshot': snapshot}


@dataclass(frozen=True)
class Failure:
    summary: str
    details: str


def describe_error(error):
    if isinstance(error, FontError):
        summary = '无法读取此字体：文件可能损坏，或使用了尚未支持的 .gfont 格式。'
    elif isinstance(error, PermissionError):
        summary = '没有文件读写权限。请关闭占用文件的程序，或选择其他输出位置。'
    elif isinstance(error, FileNotFoundError):
        summary = '找不到所选文件或文件夹，请重新选择。'
    elif isinstance(error, FileExistsError):
        summary = '结果目录已存在，本次未覆盖已有结果。请重试以生成新目录。'
    elif isinstance(error, ValueError):
        summary = f'请检查设置：{error}'
    elif isinstance(error, OSError):
        summary = '文件操作失败，请检查磁盘空间、路径及文件访问权限。'
    else:
        summary = '处理未完成。请复制下面的错误详情，便于排查。'
    return Failure(summary, ''.join(traceback.format_exception(type(error), error, error.__traceback__)))


class Worker:
    """Only queue messages cross the thread boundary; the UI consumes them."""

    def __init__(self):
        self.messages = Queue()
        self.busy = False
        self.thread = None

    def start(self, task):
        if self.busy:
            raise RuntimeError('已有任务正在进行')
        self.busy = True

        def run():
            try:
                result = task(lambda text: self.messages.put(('progress', text)))
                self.messages.put(('done', result))
            except GenerationCancelled as error:
                self.messages.put(('cancelled', str(error)))
            except Exception as error:
                self.messages.put(('error', describe_error(error)))

        self.thread = threading.Thread(target=run, name='Glymorph-worker', daemon=False)
        try:
            self.thread.start()
        except Exception:
            self.busy = False
            raise

    def poll(self):
        while True:
            try:
                event = self.messages.get_nowait()
            except Empty:
                return
            if event[0] in ('done', 'error', 'cancelled'):
                self.busy = False
            yield event
