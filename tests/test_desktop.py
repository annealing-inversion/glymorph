from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from glymorph.desktop_model import defaults, generate, inspect_font, make_request, Worker
from glymorph.font import Font
from tests.test_variants import font_bytes, glyph


class DesktopModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)/'中文 路径'
        self.root.mkdir()
        self.source = self.root/'用户 字体.gfont'
        self.raw = font_bytes([glyph('木'), glyph('一')])
        self.source.write_bytes(self.raw)

    def test_all_parameters_are_forwarded_and_unicode_paths_roundtrip(self):
        values = {**defaults(), 'length': True, 'scale': True, 'length_min': '.8', 'length_max': '1.2',
                  'scale_min': '.7', 'scale_max': '1.3', 'length_ends': 'start', 'junction_tolerance': '.003',
                  'scale_center': 'center', 'scale_radius': '.4', 'scale_step': '.02', 'seed': '-12',
                  'count': '2', 'preview_chars': '木', 'preview_count': '1'}
        request = make_request(values, self.source, self.root)
        with patch('glymorph.desktop_model.generate_variants', wraps=__import__('glymorph').generate_variants) as call:
            output = generate(request, lambda _: None)
        self.assertEqual(call.call_args.kwargs['options'], request.options)
        import json
        manifest = json.loads((output/'manifest.json').read_text())
        self.assertEqual(manifest['seed'], -12)
        self.assertEqual(manifest['preview_chars'], '木')
        for key in ('length_min', 'length_max', 'scale_min', 'scale_max', 'junction_tolerance', 'scale_radius', 'scale_step'):
            self.assertEqual(manifest['options'][key], float(values[key]))
        self.assertEqual(manifest['options']['length_ends'], 'start')
        self.assertEqual(manifest['options']['scale_center'], 'center')
        self.assertEqual(set(Font.load(output/'variant_001.gfont').glyphs), {'木', '一'})
        self.assertEqual(self.source.read_bytes(), self.raw)
        self.assertNotEqual(make_request(values, self.source, self.root).output_dir, output)

    def test_invalid_fields_disabled_controls_and_mode_dependencies(self):
        values = {**defaults(), 'length': True}
        for changes in ({'length': False}, {'length_min': 'abc'}, {'length_min': 'nan'},
                        {'length_min': '2'}, {'count': '0'}, {'count': '1.5'},
                        {'seed': 'x'}, {'preview_count': '-1'}, {'junction_tolerance': '-1'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                make_request({**values, **changes}, self.source, self.root)
        request = make_request({**values, 'scale_min': 'invalid'}, self.source, self.root)
        self.assertFalse(request.options.scale)
        request = make_request({**values, 'scale': True, 'scale_mode': 'global',
                                'scale_radius': 'invalid', 'scale_step': 'invalid'}, self.source, self.root)
        self.assertEqual(request.options.scale_mode, 'global')

    def test_corrupt_font_conflict_and_generation_failure_cleanup(self):
        broken = self.root/'损坏.gfont'
        broken.write_bytes(b'not a font')
        with self.assertRaises(ValueError):
            inspect_font(broken, lambda _: None)
        with self.assertRaises(FileExistsError):
            make_request({**defaults(), 'length': True}, self.source, self.root, destination=self.root)
        request = make_request({**defaults(), 'length': True, 'count': '2'}, self.source, self.root)
        with patch('glymorph.pipeline.validate_export', side_effect=OSError('模拟磁盘错误')):
            with self.assertRaises(OSError):
                generate(request, lambda _: None)
        self.assertFalse(request.output_dir.exists())
        self.assertEqual(list(self.root.glob('.glymorph-*')), [])
        self.assertEqual(self.source.read_bytes(), self.raw)
        bad_preview = make_request({**defaults(), 'length': True, 'preview_chars': '缺'}, self.source, self.root)
        with self.assertRaises(ValueError):
            generate(bad_preview, lambda _: None)
        self.assertFalse(bad_preview.output_dir.exists())

    def test_worker_delivers_progress_and_errors_without_calling_ui(self):
        worker, release = Worker(), threading.Event()
        self.addCleanup(release.set)
        main_thread = threading.get_ident()
        def task(report):
            self.assertNotEqual(threading.get_ident(), main_thread)
            report('测试阶段')
            release.wait(5)
            raise PermissionError('拒绝写入')
        worker.start(task)
        with self.assertRaises(RuntimeError):
            worker.start(task)
        release.set()
        worker.thread.join(5)
        events = list(worker.poll())
        self.assertEqual(events[0], ('progress', '测试阶段'))
        self.assertEqual(events[1][0], 'error')
        self.assertIn('权限', events[1][1].summary)
        self.assertIn('PermissionError', events[1][1].details)
        self.assertFalse(worker.busy)


class DesktopWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import tkinter as tk
            cls.root = tk.Tk()
            cls.root.withdraw()
        except Exception as error:
            raise unittest.SkipTest(f'Tk display unavailable: {error}')

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def test_window_defaults_dependencies_reset_and_worker_generation(self):
        from glymorph.desktop import App
        app = App(self.root)
        self.addCleanup(lambda: self.root.after_cancel(app.poll_id))
        self.assertFalse(app.values()['length'])
        self.assertEqual(str(app.inputs['length_min']['state']), 'disabled')
        app.set_values({'length': True, 'scale': True, 'scale_mode': 'global'})
        self.assertEqual(str(app.inputs['scale_radius']['state']), 'disabled')
        app.reset_defaults()
        self.assertFalse(app.values()['length'])
        self.assertFalse(app.values()['scale'])
        self.assertEqual(app.values()['scale_mode'], 'local')
        app.toggle_advanced()
        self.root.update()
        self.assertTrue(app.advanced_visible)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'GUI 字体.gfont'
            source.write_bytes(font_bytes([glyph('木')]))
            app.load_font(source)
            self.assertFalse(app.load_font(source))
            self.pump(app)
            self.assertEqual(app.loaded_path, source)
            app.generate_button.invoke()  # No operation: show a readable validation error.
            self.assertIn('至少启用', app.status.get())
            with patch.object(self.root, 'clipboard_clear'), patch.object(self.root, 'clipboard_append') as clipboard:
                app.copy_log()
                self.assertIn('至少启用', clipboard.call_args.args[0])
            app.set_values({'length': True, 'count': '1'})
            app.generate_button.invoke()
            self.assertFalse(app.start_generation())
            self.pump(app)
            self.assertIsNone(app.last_failure)
            self.assertTrue((app.output_path/'preview.html').is_file())
            with patch('glymorph.desktop.webbrowser.open', return_value=True) as browser:
                app.preview_button.invoke()
                self.assertEqual(browser.call_args.args[0], (app.output_path/'preview.html').as_uri())
            broken = Path(directory)/'损坏.gfont'
            broken.write_bytes(b'broken')
            app.load_font(broken)
            self.pump(app)
            self.assertIsNone(app.loaded_path)
            self.assertIn('无法读取', app.status.get())
            self.assertEqual(str(app.generate_button['state']), 'disabled')

    def pump(self, app):
        deadline = time.monotonic()+15
        while app.worker.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertFalse(app.worker.busy, 'GUI worker timed out')
