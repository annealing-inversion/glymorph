"""Regression checks for streaming output, tip geometry and live previews."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import random
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from glymorph import Options, generate_variants
from glymorph.cli import main
from glymorph.desktop_model import (PRESETS, RANGES, defaults, generate, inspect_font, make_request,
                                    preset_name, read_settings, save_settings)
from glymorph.font import Cursor, Font, FontError, Glyph
from glymorph.geometry import contact_interval, extension, length
from glymorph.live_preview import sentence_preview
from glymorph.pipeline import FontSnapshot, GenerationCancelled
from glymorph.preview import glyph_difference
from glymorph.transforms import sample_factor, transform_glyph
from tests.test_variants import font_bytes, glyph


class TransformTests(unittest.TestCase):
    def test_same_path_extensions_must_not_intersect_after_float32_rounding(self):
        g = glyph('口', (((90., 0.), (0., 0.), (0., 100.), (100., 100.), (100., 10.)),))
        for mode in ('straight', 'curve'):
            for tolerance in (0., .002):
                settings = Options(length=True, length_extension=mode, junction_tolerance=tolerance)
                out, stats = transform_glyph(g, settings, 42, 4)
                points = Glyph.read(Cursor(out.encode())).strokes[0]
                self.assertGreater(len(points), len(g.strokes[0]))
                self.assertIsNone(contact_interval(*points[:2], *points[-2:], 0))
                self.assertLess(points[0][0], 100)
                self.assertGreater(points[-1][1], 0)
                self.assertEqual(stats['paths_limited'], 1)

    def test_curved_tip_sign_length_reverse_and_safe_fallback(self):
        stroke = ((0., 0.), (10., 0.), (20., 5.))
        g = glyph('弯', (stroke,))
        settings = Options(length=True, length_ends='end', length_extension='curve',
                           length_min=1.4, length_max=1.4)
        out, _ = transform_glyph(g, settings, 0, 0)
        result = out.strokes[0]
        self.assertEqual(result[:3], stroke)
        self.assertGreater(len(result), 4)
        self.assertAlmostEqual(length(result), 1.4*length(stroke))
        self.assertGreater(result[-1][1]-5, .5*(result[-1][0]-20))
        self.assertEqual(extension(stroke, False, 10, True), extension(stroke[::-1], True, 10, True))
        for path in (stroke[:2], ((0., 0.), (1., 0.), (1., 1.)), ((0., 0.), (1., 0.), (1., 0.))):
            self.assertEqual(extension(path, False, 5, True), extension(path, False, 5, False))

    def test_curved_extension_cannot_hit_a_point_outside_the_tangent(self):
        path = ((0., 0.), (10., 0.), (20., 5.))
        target = extension(path, False, length(path)*.5, True)[-2]
        g = glyph('弯', (path, (target,)))
        settings = Options(length=True, length_ends='end', length_extension='curve',
                           length_min=1.5, length_max=1.5)
        out, stats = transform_glyph(g, settings, 42, 0)
        self.assertEqual(stats['paths_limited'], 1)
        self.assertLess(length(out.strokes[0]), length(path)*1.5)
        self.assertTrue(all(contact_interval(a, b, target, target, 0) is None
                            for a, b in zip(out.strokes[0], out.strokes[0][1:])))

    def test_normal_is_bounded_concentrated_and_deterministic(self):
        rng = random.Random(42)
        values = [sample_factor(rng, .8, 1.1, 'normal') for _ in range(8000)]
        self.assertTrue(all(.8 < v < 1.1 for v in values))
        self.assertAlmostEqual(sum(values)/len(values), .95, delta=.003)
        self.assertGreater(sum(.875 < v < 1.025 for v in values), .72*len(values))
        self.assertEqual(sample_factor(rng, 1.2, 1.2, 'normal'), 1.2)
        options = Options(length=True, scale=True, distribution='normal')
        g = glyph('二', (((0., 0.), (100., 0.)), ((0., 80.), (100., 80.))))
        first, _ = transform_glyph(g, replace(options, scale=False), 4, 2)
        second, _ = transform_glyph(first, replace(options, length=False), 4, 2)
        self.assertNotEqual(length(first.strokes[0]), length(first.strokes[1]))
        self.assertEqual(transform_glyph(g, options, 4, 2)[0], second)

    def test_adaptive_preserves_vertices_and_agrees_with_fine_reference(self):
        g = glyph('二', (((0., 0.), (50., 0.), (100., 0.)), ((0., 18.), (100., 18.))))
        for radius in (.35, .08):
            options = Options(scale=True, scale_center='center', scale_radius=radius,
                              scale_min=1.25, scale_max=1.25)
            adaptive, _ = transform_glyph(g, options, 1, 0)
            fixed, _ = transform_glyph(g, replace(options, scale_sampling='fixed'), 1, 0)
            reference, _ = transform_glyph(g, replace(options, scale_sampling='fixed', scale_step=.0002), 1, 0)
            self.assertLess(len(adaptive.points), len(fixed.points))
            self.assertLess(glyph_difference(adaptive, reference)['max_sampled_displacement_percent'], .05)
            for s, t in zip(adaptive.strokes, reference.strokes):
                self.assertEqual((s[0], s[-1]), (t[0], t[-1]))
            self.assertTrue(any(x == 50. for x, y in adaptive.strokes[0]))

    def test_invalid_options(self):
        for values in [dict(distribution='oops'), dict(scale_sampling='oops'), dict(length_extension='oops')]:
            with self.assertRaises(ValueError):
                Options(length=True, scale=True, **values).validate()


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root/'测试 字体.gfont'
        self.out = self.root/'结果'
        self.src.write_bytes(font_bytes([glyph('木'), glyph('一'), glyph('二')], preview_count=1))

    def test_windows_literal_slash_and_backslash_survive_streaming_zip(self):
        chars = ('/', '\\')
        raw = font_bytes([glyph('1'), glyph('2')], preview_count=0)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as z:
            for ch in chars:
                entry = zipfile.ZipInfo(ch)
                entry.filename = ch  # Bypass Windows path rewriting in the fixture writer too.
                z.writestr(entry, glyph(ch).encode())
        self.src.write_bytes(Font.decode(raw).header + archive.getvalue())
        generate_variants(self.src, self.out, options=Options(length=True), count=1)
        result = Font.load(self.out/'variant_001.gfont')
        self.assertEqual(result.entry_chars, chars)
        self.assertEqual(tuple(e.orig_filename for e in result.entries), chars)

    def test_streaming_verifier_retains_only_requested_glyphs(self):
        source = Font.load(self.src)
        calls = []
        def render(ch):
            calls.append(ch)
            return source.glyphs[ch].encode()
        output = io.BytesIO()
        source.write(output, render)
        self.assertCountEqual(calls, source.glyphs.keys())
        partial = Font.decode(output.getvalue(), visit=lambda g, _: g.char == '二')
        self.assertEqual(list(partial.glyphs), ['二'])
        self.assertEqual(partial.entry_chars, source.entry_chars)

    def test_duplicate_reports_ignore_different_names_and_container_hashes(self):
        messages = []
        for options in [Options(length=True, length_min=1.05, length_max=1.05),
                        Options(scale=True, scale_center='center', scale_min=.9, scale_max=.9)]:
            path = self.root/('length' if options.length else 'scale')
            generate_variants(self.src, path, options=options, count=3, progress=messages.append)
            report = json.loads((path/'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(report['distinct_variants'], 1)
            self.assertEqual(report['varied_glyphs'], 0)
            self.assertEqual([r['duplicate_of'] for r in report['files']], [None, 1, 1])
            self.assertEqual(len({r['sha256'] for r in report['files']}), 3)
            self.assertEqual(len({r['trajectory_sha256'] for r in report['files']}), 1)
            self.assertTrue(report['warnings'])
            self.assertTrue(any('提醒' in message for message in messages))

    def test_cancel_during_each_phase_removes_stage_and_preserves_input(self):
        raw = self.src.read_bytes()
        for phase in ('计算交接保护', '生成字体', '读回校验'):
            cancel = threading.Event()
            def on_progress(state):
                if state.stage == phase and (not state.variant or state.variant == 2):
                    cancel.set()
            with self.assertRaises(GenerationCancelled):
                generate_variants(self.src, self.out, count=2, options=Options(length=True),
                                  cancelled=cancel.is_set, on_progress=on_progress)
            self.assertEqual(list(self.root.iterdir()), [self.src])
            self.assertEqual(raw, self.src.read_bytes())

    def test_real_disk_truncation_is_detected_before_publishing(self):
        write = Font.write
        def truncated(font, stream, render, name):
            write(font, stream, render, name)
            stream.truncate(stream.tell()-8)
        with patch.object(Font, 'write', truncated), self.assertRaises(FontError):
            generate_variants(self.src, self.out, count=1, options=Options(scale=True))
        self.assertEqual(list(self.root.iterdir()), [self.src])

    def test_changed_input_rejected_after_inspection(self):
        initial = FontSnapshot.load(self.src)
        self.src.write_bytes(font_bytes([glyph('新')]))
        with self.assertRaisesRegex(ValueError, '已发生变化'):
            generate_variants(self.src, self.out, count=1, options=Options(scale=True), snapshot=initial)
        self.assertFalse(self.out.exists())

    def test_prefix_safety_and_new_cli_dependencies(self):
        for prefix in ('', '../', 'bad\\name', 'name:', 'NUL.ext', '末尾.', '很长'*55):
            with self.assertRaises(ValueError):
                generate_variants(self.src, self.out, count=1, options=Options(scale=True), name_prefix=prefix)
        base = ['generate', str(self.src), '--output', str(self.out), '--count', '2']
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            for args in (['--length', '--number-start', '3'], ['--scale', '--length-extension', 'curve'],
                         ['--scale', '--scale-mode', 'global', '--scale-sampling', 'fixed']):
                self.assertEqual(main(base+args), 2)
            self.assertEqual(main(base+['--scale', '--length', '--length-extension', 'curve',
                                        '--distribution', 'normal', '--name-prefix', '习字', '--number-start', '8',
                                        '--number-digits', '3', '--scale-sampling', 'fixed']), 0)
        result = Font.load(self.out/'习字_009.gfont')
        self.assertEqual(result.name, '习字_009')
        self.assertEqual((result.author, result.description), ('作者', '说明'))

    def test_live_preview_mixed_sentence_matches_exact_exported_float32(self):
        info = inspect_font(self.src, lambda _: None)
        self.assertEqual((info['author'], info['description']), ('作者', '说明'))
        values = {**defaults(), 'length': True, 'scale': True, 'distribution': 'normal',
                  'length_extension': 'curve', 'count': '3', 'name_prefix': '我的 行书', 'number_start': '9'}
        preview = sentence_preview(info['snapshot'], values, '木木木缺一', 2121)
        self.assertEqual(preview.missing, '缺')
        self.assertEqual({s.number for s in preview.samples[:3]}, {1, 2, 3})
        self.assertGreater(preview.estimated_bytes, 0)
        self.assertEqual(list(self.root.iterdir()), [self.src])
        request = make_request(values, self.src, self.root, destination=self.out, auto_seed=2121)
        progress = []
        generate(request, lambda _: None, snapshot=info['snapshot'], on_progress=progress.append)
        self.assertEqual(progress[-1].fraction, 1.)
        self.assertEqual([p.fraction for p in progress], sorted(p.fraction for p in progress))
        for sample in preview.samples:
            if sample.number:
                result = Font.load(self.out/f'我的 行书_{8+sample.number:02}.gfont')
                self.assertEqual(sample.variant, result.glyphs[sample.char])
                self.assertEqual(len(result.glyphs), 3)
        self.assertEqual(sentence_preview(info['snapshot'], values, '木木木缺一', 2121), preview)
        other = sentence_preview(info['snapshot'], values, '木木木缺一', 2122)
        self.assertNotEqual(other.samples, preview.samples)

    def test_presets_and_local_preferences(self):
        for name, bounds in PRESETS.items():
            self.assertEqual(preset_name({**defaults(), **dict(zip(RANGES, bounds))}), name)
        self.assertEqual(preset_name({**defaults(), 'scale_min': '.65'}), '自定义')
        path = self.root/'本机 设置'/'settings.json'
        settings = {**defaults(), 'length': True, 'distribution': 'normal', 'scale_min': '.65'}
        save_settings(path, {**settings, 'input_path': str(self.src), 'sentence': '私密内容'})
        self.assertEqual(read_settings(path), settings)
        self.assertNotIn('私密内容', path.read_text(encoding='utf-8'))
        self.assertNotIn('input_path', path.read_text(encoding='utf-8'))
        path.write_text('broken')
        self.assertEqual(read_settings(path), defaults())
