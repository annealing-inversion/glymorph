"""Opt-in build verification. Generates synthetic fonts, never reads user fonts."""

import hashlib
import io
import json
import platform
import struct
import sys
import time
import traceback
import zipfile

from .font import Font, Glyph, encode_string


def fixture_bytes():
    glyphs = [Glyph('木', (((0., 30.), (100., 30.)), ((50., 0.), (50., 100.)),
                          ((50., 30.), (32., 67.), (5., 100.)), ((50., 30.), (70., 70.), (95., 100.)))),
              Glyph('一', (((0., 52.), (50., 50.), (100., 48.)),))]
    metadata = (struct.pack('>I', 6) + encode_string('xiongzai') + struct.pack('>I', 2)
                + encode_string('桌面验证字体') + encode_string('Glymorph') + encode_string('Synthetic fixture')
                + struct.pack('>III', 600, len(glyphs), len(glyphs)))
    archive_bytes = io.BytesIO()
    with zipfile.ZipFile(archive_bytes, 'w', zipfile.ZIP_DEFLATED) as archive:
        for glyph in glyphs:
            archive.writestr(glyph.char, glyph.encode())
    return metadata + b''.join(g.encode() for g in glyphs) + archive_bytes.getvalue()


def schedule(app, destination):
    """Drive the real Tk event loop and buttons inside the frozen executable."""
    destination.mkdir(parents=True, exist_ok=False)
    report_path = destination/'smoke-result.json'
    raw = fixture_bytes()
    source = destination/'中文 测试字体.gfont'
    source.write_bytes(raw)
    target = destination/'中文 输出位置'
    target.mkdir()
    state = {'stage': 'start', 'ticks': 0, 'deadline': time.monotonic()+90}

    def finish(error=None):
        report = {'passed': error is None, 'platform': platform.platform(), 'python': platform.python_version(),
                  'frozen': bool(getattr(sys, 'frozen', False)), 'tk': app.root.tk.call('info', 'patchlevel'),
                  'event_loop_ticks': state['ticks'], 'source_unchanged': source.read_bytes() == raw,
                  'live_preview_matches': state.get('preview_matches', False),
                  'cancellation_cleaned': state.get('cancelled', False),
                  'output': str(app.output_path) if app.output_path else None}
        if error:
            report['error'] = ''.join(traceback.format_exception(type(error), error, error.__traceback__))
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        # Wait for the worker on failure; do not abandon pipeline cleanup.
        def close_when_idle():
            if app.worker.busy:
                app.root.after(100, close_when_idle)
            else:
                app.close()
        close_when_idle()

    def tick():
        try:
            state['ticks'] += 1
            if time.monotonic() > state['deadline']:
                raise TimeoutError('Desktop smoke test exceeded 90 seconds')
            if app.last_failure:
                raise RuntimeError(app.last_failure.summary + '\n' + app.last_failure.details)
            if state['stage'] == 'start':
                assert not app.values()['length'] and not app.values()['scale']
                app.output_parent.set(str(target))
                app.load_font(source)
                assert not app.load_font(source), 'Duplicate inspection accepted'
                state['stage'] = 'reading'
            elif state['stage'] == 'reading' and not app.worker.busy:
                assert app.loaded_path == source
                assert '2 个字符' in app.font_info.get()
                app.set_values({'length': True, 'scale': True, 'count': '1000', 'seed': '42'})
                app.generate_button.invoke()
                app.cancel_button.invoke()
                state['stage'] = 'cancelling'
            elif state['stage'] == 'cancelling' and not app.worker.busy:
                assert app.output_path is None and not list(target.iterdir())
                assert '已取消' in app.status.get()
                state['cancelled'] = True
                app.set_values({'count': '2', 'length_extension': 'curve', 'distribution': 'normal',
                                'preview_chars': '木一', 'preview_count': '2', 'name_prefix': '验证 字体'})
                app.live.sentence.set('木木一一')
                state['stage'] = 'preview'
            elif state['stage'] == 'preview' and app.live.result is not None:
                assert app.live.result.seed == 42
                assert app.live.result.estimated_bytes > 0
                assert len(app.live.canvas.find_all()) > 4
                assert {sample.number for sample in app.live.result.samples[:2]} == {1, 2}
                app.generate_button.invoke()
                assert app.worker.busy
                assert not app.start_generation(), 'Duplicate generation accepted'
                state['stage'] = 'generating'
            elif state['stage'] == 'generating' and not app.worker.busy:
                output = app.output_path
                assert output is not None
                manifest = json.loads((output/'manifest.json').read_text(encoding='utf-8'))
                assert manifest['source_sha256'] == hashlib.sha256(raw).hexdigest()
                assert manifest['count'] == 2 and manifest['seed'] == 42
                assert manifest['distinct_variants'] == 2
                assert manifest['options']['distribution'] == 'normal'
                assert manifest['options']['length_extension'] == 'curve'
                for number, entry in enumerate(manifest['files'], 1):
                    font = Font.load(output/entry['file'])
                    assert font.name == f'验证 字体_{number:02}'
                    assert font.author == 'Glymorph'
                    for sample in app.live.result.samples:
                        if sample.number == number:
                            assert font.glyphs[sample.char] == sample.variant
                    assert set(font.glyphs) == {'木', '一'}
                    assert len(font.glyphs['木'].strokes) == 4
                state['preview_matches'] = True
                assert source.read_bytes() == raw
                assert (output/'preview.html').is_file()
                assert not list(target.glob('.glymorph-*'))
                assert str(app.folder_button['state']) == 'normal'
                assert str(app.preview_button['state']) == 'normal'
                finish()
                return
        except Exception as error:
            finish(error)
            return
        app.root.after(40, tick)

    app.root.after(150, tick)
