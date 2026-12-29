"""Chinese Tk desktop client. Run with python -m glymorph.desktop."""

from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont
import webbrowser

from . import __version__
from .desktop_model import (PRESETS, RANGES, Worker, defaults, describe_error, generate, inspect_font,
                            make_request, preset_name, read_settings, save_settings, settings_path)
from .preview_panel import PreviewPanel


CHOICES = {
    'distribution': {'uniform': '均匀分布', 'normal': '截断正态（偏向中间）'},
    'length_extension': {'straight': '沿切线直线延长', 'curve': '曲率延续'},
    'scale_sampling': {'adaptive': '自适应', 'fixed': '固定间隔'},
    'length_ends': {'both': '两端', 'start': '起点', 'end': '终点'},
    'scale_mode': {'local': '局部缩放', 'global': '整字缩放'},
    'scale_center': {'random': '随机中心', 'center': '字形框中心'},
}


class App:
    def __init__(self, root, *, settings=None):
        self.root = root
        self.worker = Worker()
        self.settings = settings
        self.snapshot = None
        self.cancel = threading.Event()
        self.warnings = []
        self.preset = tk.StringVar(root, '标准')
        self.number_example = tk.StringVar(root, '')
        self.loaded_path = None
        self.output_path = None
        self.last_failure = None
        self.task_kind = None
        self.controls = []
        self.variables = {}
        self.inputs = {}
        self.input_path = tk.StringVar(root)
        self.output_parent = tk.StringVar(root)
        self.font_info = tk.StringVar(root, '尚未选择字体')
        self.status = tk.StringVar(root, '请选择字体，然后至少启用一种变形。')
        root.title(f'Glymorph {__version__} · 字体变体生成')
        root.geometry(f'{min(1140, root.winfo_screenwidth()-40)}x{min(835, root.winfo_screenheight()-100)}')
        root.minsize(960, 620)
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont'):
            face = tkfont.nametofont(name, root=root)
            face.configure(size=10)
            if sys.platform == 'win32':
                face.configure(family='Microsoft YaHei UI')
        style = ttk.Style(root)
        if 'vista' in style.theme_names():
            style.theme_use('vista')
        style.configure('Title.TLabel', font=('Microsoft YaHei UI' if sys.platform == 'win32' else 'sans-serif', 17, 'bold'))
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.report_callback_exception = self.callback_error
        self._build()
        self.set_values(read_settings(settings) if settings else defaults())
        for variable in self.variables.values():
            variable.trace_add('write', self.changed)
        self.changed()
        self.poll_id = root.after(80, self.poll)

    def _build(self):
        outer = ttk.Frame(self.root, padding=(16, 10))
        outer.pack(fill='both', expand=True)
        heading = ttk.Frame(outer)
        heading.pack(fill='x', pady=(0, 6))
        ttk.Label(heading, text='Glymorph', style='Title.TLabel').pack(side='left')
        ttk.Label(heading, text='选择字体  →  设置变形  →  预览  →  生成字体', foreground='#455c72').pack(side='left', padx=18)
        ttk.Label(heading, text='本地处理 · 原文件只读', foreground='#455c72').pack(side='right')

        files = ttk.LabelFrame(outer, text='字体与输出位置', padding=(10, 6))
        files.pack(fill='x')
        files.columnconfigure(1, weight=1, uniform='paths')
        files.columnconfigure(4, weight=1, uniform='paths')
        for col, label, variable, command in (
            (0, '输入字体', self.input_path, self.choose_font),
            (3, '输出位置', self.output_parent, self.choose_output),
        ):
            ttk.Label(files, text=label).grid(row=0, column=col, padx=(0, 8))
            entry = ttk.Entry(files, textvariable=variable, state='readonly')
            entry.grid(row=0, column=col+1, sticky='ew')
            button = ttk.Button(files, text='选择…', command=command, width=8)
            button.grid(row=0, column=col+2, padx=(6, 14 if not col else 0))
            self.controls.append((button, None, 'normal'))
        ttk.Label(files, textvariable=self.font_info, foreground='#115e93', width=1).grid(
            row=1, column=0, columnspan=5, sticky='ew', pady=(6, 0))
        self.info_button = ttk.Button(files, text='字体信息', width=8, command=self.show_font_info, state='disabled')
        self.info_button.grid(row=1, column=5, pady=(6, 0))

        area = ttk.Frame(outer)
        area.pack(fill='both', expand=True, pady=(8, 0))
        area.columnconfigure(0, weight=1, uniform='panels')
        area.columnconfigure(1, weight=1, uniform='panels')
        area.rowconfigure(0, weight=1)
        self.live = PreviewPanel(area, self)
        self.live.grid(row=0, column=1, sticky='nsew', padx=(8, 0))
        scroll = ttk.Frame(area)
        scroll.grid(row=0, column=0, sticky='nsew')
        canvas = tk.Canvas(scroll, highlightthickness=0, width=1, yscrollincrement=18)
        scrollbar = ttk.Scrollbar(scroll, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        body = ttk.Frame(canvas, padding=(0, 0, 8, 0))
        window = canvas.create_window((0, 0), window=body, anchor='nw')
        body.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(window, width=e.width))

        def wheel(event):
            if str(event.widget).startswith(str(scroll)) and event.widget is not self.log:
                if canvas.bbox('all')[3] > canvas.winfo_height():
                    canvas.yview_scroll(-2 if event.delta > 0 else 2, 'units')
        self.root.bind('<MouseWheel>', wheel)
        common = ttk.LabelFrame(body, text='变形设置', padding=10)
        common.pack(fill='x')
        common.columnconfigure(0, weight=1)
        bar = ttk.Frame(common)
        bar.grid(row=0, column=0, columnspan=5, sticky='ew', pady=(0, 8))
        ttk.Label(bar, text='幅度预设').pack(side='left')
        selector = ttk.Combobox(bar, textvariable=self.preset, values=(*PRESETS, '自定义'), width=10, state='readonly')
        selector.pack(side='left', padx=8)
        selector.bind('<<ComboboxSelected>>', self.apply_preset)
        self.controls.append((selector, None, 'readonly'))
        self.reset_button = ttk.Button(bar, text='恢复默认设置', command=self.reset_defaults)
        self.reset_button.pack(side='right')
        self.controls.append((self.reset_button, None, 'normal'))
        for row, name, title, help_text in (
            (1, 'length', '笔画延长 / 缩短', '每条落笔轨迹（path）独立抽样，交接保护会限制变化。'),
            (3, 'scale', '缩放', '每个字共用一个中心与倍数，局部模式离中心越远影响越弱。'),
        ):
            self.variables[name] = tk.BooleanVar(self.root, False)
            check = ttk.Checkbutton(common, text=title, variable=self.variables[name])
            check.grid(row=row, column=0, sticky='w', pady=4)
            self.controls.append((check, None, 'normal'))
            self.field(common, name+'_min', '下限', row, 1, name, width=6)
            self.field(common, name+'_max', '上限', row, 3, name, width=6)
            ttk.Label(common, text=help_text, foreground='#465970', wraplength=392).grid(
                row=row+1, column=0, columnspan=5, sticky='w', pady=(0, 6))
        ttk.Label(common, text='1 表示不变，0.85 表示缩短或收缩 15%，1.15 表示延长或扩张 15%。局部倍数描述中心附近的强度。',
                  wraplength=392).grid(row=5, column=0, columnspan=5, sticky='w', pady=(0, 6))
        self.field(common, 'count', '生成套数', 6, 0, width=6)

        names = ttk.LabelFrame(body, text='输出命名', padding=(10, 6))
        names.pack(fill='x', pady=(8, 0))
        names.columnconfigure(1, weight=1)
        self.field(names, 'name_prefix', '名称前缀', 0, 0, width=12)
        self.field(names, 'number_start', '起始编号', 0, 2, 'prefix', width=6)
        self.field(names, 'number_digits', '最少位数', 1, 2, 'prefix', width=6)
        ttk.Label(names, textvariable=self.number_example, width=1, foreground='#465970').grid(
            row=1, column=0, columnspan=2, sticky='ew')

        self.advanced_button = ttk.Button(body, text='展开高级设置 ▸', command=self.toggle_advanced)
        self.advanced_button.pack(anchor='w', pady=7)
        self.advanced = ttk.LabelFrame(body, text='高级设置', padding=10)
        self.advanced.columnconfigure(1, weight=1)
        for row, (key, label, dependency) in enumerate([
            ('seed', '随机种子（空白自动选取）', None),
            ('distribution', '倍数分布', None),
            ('length_ends', '允许调整的笔端', 'length'),
            ('length_extension', '延长方式', 'length'),
            ('junction_tolerance', '交接保护距离占比', 'length'),
            ('scale_mode', '缩放模式', 'scale'),
            ('scale_center', '缩放中心', 'scale'),
            ('scale_radius', '局部影响半径占比', 'local'),
            ('scale_sampling', '局部采样方式', 'local'),
            ('scale_step', '局部采样间隔占比', 'local'),
            ('preview_chars', '导出预览字符（空白自动）', None),
            ('preview_count', '导出预览套数（0 仅原字）', None),
        ]):
            self.field(self.advanced, key, label, row, 0, dependency, width=18)
        ttk.Label(self.advanced, text='占比相对于字形最大边长。自适应采样只在弯曲处加密，间隔控制最细采样。导出预览不影响字库范围。',
                  wraplength=385).grid(row=12, column=0, columnspan=2, sticky='w', pady=5)
        self.advanced_visible = False
        self.log_frame = ttk.LabelFrame(body, text='处理日志与错误详情', padding=6)
        self.log_frame.pack(fill='x', pady=(0, 5))
        self.log = tk.Text(self.log_frame, height=5, width=1, wrap='word', state='disabled', font='TkTextFont')
        log_scroll = ttk.Scrollbar(self.log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        log_scroll.pack(side='right', fill='y')
        self.log.pack(fill='both', expand=True)

        self.status_label = ttk.Label(outer, textvariable=self.status, wraplength=890)
        self.status_label.pack(fill='x', pady=(8, 0))
        self.progress = ttk.Progressbar(outer, mode='determinate')
        self.progress.pack(fill='x', pady=7)
        actions = ttk.Frame(outer)
        actions.pack(fill='x')
        self.generate_button = ttk.Button(actions, text='生成字体', command=self.start_generation)
        self.generate_button.pack(side='left')
        self.cancel_button = ttk.Button(actions, text='取消生成', command=self.cancel_generation, state='disabled')
        self.cancel_button.pack(side='left', padx=8)
        self.folder_button = ttk.Button(actions, text='打开输出文件夹', command=self.open_output, state='disabled')
        self.folder_button.pack(side='left')
        self.preview_button = ttk.Button(actions, text='查看对比预览', command=self.open_preview, state='disabled')
        self.preview_button.pack(side='left', padx=8)
        ttk.Button(actions, text='复制日志与错误详情', command=self.copy_log).pack(side='right')

    def show_font_info(self):
        if not self.snapshot:
            return
        font = self.snapshot.font
        dialog = tk.Toplevel(self.root)
        dialog.title('字体信息')
        dialog.transient(self.root)
        details = tk.Text(dialog, width=60, height=14, padx=12, pady=12, wrap='word', font='TkTextFont')
        bar = ttk.Scrollbar(dialog, command=details.yview)
        details.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        details.pack(fill='both', expand=True)
        for label, value in [('原字体名称', font.name), ('作者或标识', font.author), ('说明', font.description),
                             ('字符数量', len(font.glyphs)), ('文件大小', f'{self.snapshot.size:,} 字节'),
                             ('格式版本', f'.gfont v{font.version}'),
                             ('元数据编码', '明文' if font.metadata_encoding == 'plain' else 'TEA'),
                             ('来源标记', font.creator)]:
            details.insert('end', f'{label}    {value if value != "" else "未填写"}\n\n')
        details.configure(state='disabled')

    def apply_preset(self, event=None):
        preset = self.preset.get()
        if preset in PRESETS:
            self.set_values({**dict(zip(RANGES, PRESETS[preset])), 'scale_mode': 'local'})

    def changed(self, *_):
        values = self.values()
        self.preset.set(preset_name(values))
        self.number_example.set('留空使用自动命名')
        if values['name_prefix'].strip():
            self.number_example.set('请填写有效编号')
            try:
                index, width = int(values['number_start']), int(values['number_digits'])
                if 1 <= width <= 9 and 0 <= index <= 999999999:
                    self.number_example.set(f"{values['name_prefix'].strip()}_{index:0{width}d}.gfont")
            except ValueError:
                pass
        self.update_states()
        self.live.schedule()

    def field(self, frame, key, label, row, column, dependency=None, width=12):
        ttk.Label(frame, text=label).grid(row=row, column=column, sticky='w', padx=(0, 8), pady=4)
        variable = tk.StringVar(self.root)
        self.variables[key] = variable
        if key in CHOICES:
            widget = ttk.Combobox(frame, textvariable=variable, values=list(CHOICES[key].values()), width=width, state='readonly')
            widget.bind('<<ComboboxSelected>>', lambda event: self.update_states())
            state = 'readonly'
        else:
            widget = ttk.Entry(frame, textvariable=variable, width=width)
            state = 'normal'
        widget.grid(row=row, column=column+1, sticky='ew', padx=(0, 12), pady=4)
        self.inputs[key] = widget
        self.controls.append((widget, dependency, state))

    def set_values(self, values):
        for key, value in values.items():
            self.variables[key].set(CHOICES.get(key, {}).get(value, value))
        self.update_states()

    def values(self):
        values = {key: variable.get() for key, variable in self.variables.items()}
        for key, choices in CHOICES.items():
            values[key] = {label: value for value, label in choices.items()}.get(values[key], values[key])
        return values

    def reset_defaults(self):
        if not self.worker.busy:
            self.set_values(defaults())
            self.remember(defaults())

    def remember(self, values):
        if self.settings:
            try:
                save_settings(self.settings, values)
            except OSError as exc:
                self.append_log(f'未能保存本机设置，结果不受影响。{exc}')

    def update_states(self):
        values = self.values()
        for widget, dependency, state in self.controls:
            enabled = not self.worker.busy
            if dependency == 'local':
                enabled &= values['scale'] and values['scale_mode'] == 'local'
            elif dependency == 'prefix':
                enabled &= bool(values['name_prefix'].strip())
            elif dependency:
                enabled &= values[dependency]
            widget.configure(state=state if enabled else 'disabled')
        self.info_button.configure(state='normal' if self.snapshot else 'disabled')
        can_cancel = self.worker.busy and self.task_kind == 'generate' and not self.cancel.is_set()
        self.cancel_button.configure(state='normal' if can_cancel else 'disabled')
        self.generate_button.configure(state='normal' if self.loaded_path and not self.worker.busy else 'disabled')
        result_state = 'normal' if self.output_path and not self.worker.busy else 'disabled'
        self.folder_button.configure(state=result_state)
        self.preview_button.configure(state=result_state)

    def toggle_advanced(self):
        self.advanced_visible = not self.advanced_visible
        if self.advanced_visible:
            self.advanced.pack(fill='x', before=self.log_frame, pady=5)
        else:
            self.advanced.pack_forget()
        self.advanced_button.configure(text='收起高级设置 ▾' if self.advanced_visible else '展开高级设置 ▸')

    def append_log(self, message):
        self.log.configure(state='normal')
        self.log.insert('end', f'[{datetime.now():%H:%M:%S}] {message}\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    def show_error(self, failure):
        self.last_failure = failure
        self.status.set(failure.summary)
        self.status_label.configure(foreground='#a32222')
        self.append_log(failure.summary + '\n' + failure.details)

    def callback_error(self, kind, value, trace):
        self.show_error(describe_error(value.with_traceback(trace)))

    def begin(self, kind, task):
        if self.worker.busy:
            return False
        self.cancel.clear()
        self.warnings.clear()
        self.task_kind = kind
        self.last_failure = None
        self.output_path = None
        self.status_label.configure(foreground='')
        self.status.set('正在读取字体……' if kind == 'inspect' else '正在准备生成……')
        self.progress.configure(mode='indeterminate', value=0)
        self.progress.start(15)
        try:
            self.worker.start(task)
        except Exception as error:
            self.progress.stop()
            self.show_error(describe_error(error))
            self.update_states()
            return False
        self.update_states()
        return True

    def choose_font(self):
        filename = filedialog.askopenfilename(parent=self.root, title='选择 .gfont 字体', filetypes=[('轨迹字体', '*.gfont'), ('所有文件', '*.*')])
        if filename:
            self.load_font(filename)

    def load_font(self, filename):
        if self.worker.busy:
            return False
        self.loaded_path = None
        self.snapshot = None
        self.live.load(None)
        self.input_path.set(str(filename))
        self.font_info.set('正在读取……')
        return self.begin('inspect', lambda report: inspect_font(filename, report))

    def choose_output(self):
        directory = filedialog.askdirectory(parent=self.root, title='选择输出位置（每次自动新建结果目录）', mustexist=True)
        if directory:
            self.output_parent.set(directory)

    def start_generation(self):
        if self.worker.busy:
            return False
        try:
            values = self.values()
            request = make_request(values, self.loaded_path, self.output_parent.get(), auto_seed=self.live.seed)
        except Exception as error:
            self.show_error(describe_error(error))
            return False
        self.append_log(f'本次输出  {request.output_dir}')
        snapshot = self.snapshot

        def run(report):
            return generate(request, report, snapshot=snapshot, cancelled=self.cancel.is_set,
                            on_progress=lambda state: self.worker.messages.put(('state', state)))
        return self.begin('generate', run)

    def cancel_generation(self):
        if self.worker.busy and self.task_kind == 'generate':
            self.cancel.set()
            self.status.set('正在取消，清理临时输出…')
            self.update_states()

    def show_progress(self, state):
        if self.cancel.is_set():
            return
        self.progress.stop()
        self.progress.configure(mode='determinate', maximum=1000, value=state.fraction*1000)
        eta = '估算剩余时间中'
        if state.remaining_seconds is not None:
            seconds = round(state.remaining_seconds)
            eta = f'预计剩余 {seconds//60} 分 {seconds%60} 秒'
        variant = f'第 {state.variant}/{state.count} 套 · ' if state.variant else ''
        char = state.char if state.char.isprintable() else f'U+{ord(state.char):04X}'
        self.status.set(f'{state.stage} · {variant}{state.current}/{state.total} 字  {char} · {eta}')

    def poll(self):
        self.live.poll()
        for event, result in self.worker.poll():
            if event == 'progress':
                if not self.cancel.is_set():
                    self.status.set(result)
                if result.startswith('提醒 · '):
                    self.warnings.append(result)
                self.append_log(result)
            elif event == 'state':
                self.show_progress(result)
            else:
                self.progress.stop()
                if event == 'cancelled':
                    self.status.set(result)
                    self.append_log(result)
                    self.progress.configure(mode='determinate', value=0)
                elif event == 'error':
                    if self.task_kind == 'inspect':
                        self.font_info.set('读取失败，请重新选择字体')
                    self.show_error(result)
                elif self.task_kind == 'inspect':
                    self.loaded_path = result['path']
                    self.snapshot = result['snapshot']
                    self.font_info.set(f'{result["name"]} · {result["count"]} 个字符 · v{result["version"]} · '
                                       f'{result["bytes"]/1048576:.2f} MiB · 作者或标识  {result["author"] or "未填写"}')
                    if not self.output_parent.get():
                        self.output_parent.set(str(self.loaded_path.parent))
                    self.status.set('字体已读取。每次生成会在输出位置新建一个文件夹。')
                    self.append_log(self.font_info.get())
                    self.live.load(self.snapshot)
                else:
                    self.output_path = result
                    self.remember(self.values())
                    if self.warnings:
                        self.status.set('已生成。' + ' '.join(self.warnings))
                        self.status_label.configure(foreground='#895600')
                    else:
                        self.status.set('生成完成，读回校验通过。可打开输出文件夹或查看对比预览。')
                    self.progress.configure(mode='determinate', maximum=1, value=1)
                self.update_states()
        self.poll_id = self.root.after(70, self.poll)

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log.get('1.0', 'end-1c'))

    def open_output(self):
        if not self.output_path:
            return
        try:
            if sys.platform == 'win32':
                os.startfile(self.output_path)
            else:
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(self.output_path)])
        except OSError as error:
            self.show_error(describe_error(error))

    def open_preview(self):
        if self.output_path:
            try:
                if not webbrowser.open((self.output_path/'preview.html').resolve().as_uri()):
                    raise OSError('无法启动浏览器；请从输出文件夹打开 preview.html')
            except OSError as error:
                self.show_error(describe_error(error))

    def close(self):
        if self.worker.busy:
            messagebox.showinfo('任务正在进行', '请等待当前任务结束后再关闭窗口，以便完成文件校验与清理。', parent=self.root)
            return
        self.live.stop_work()
        self.root.after_cancel(self.poll_id)
        self.root.destroy()


def main():
    root = tk.Tk()
    app = App(root, settings=settings_path() if len(sys.argv) == 1 else None)
    if len(sys.argv) > 1:
        if len(sys.argv) == 3 and sys.argv[1] == '--smoke-test':
            from ._desktop_smoke import schedule
            schedule(app, Path(sys.argv[2]))
        else:
            messagebox.showerror('启动参数不支持', '请直接启动 Glymorph，不需要填写命令行参数。', parent=root)
            root.destroy()
            return 2
    root.mainloop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
