"""Non-blocking Tk sentence comparison. Only the main thread touches widgets."""

import tkinter as tk
from tkinter import ttk
import secrets
import threading

from .desktop_model import Worker
from .live_preview import DEFAULT_SENTENCE, initial_sentence, sentence_preview


class PreviewPanel(ttk.LabelFrame):
    def __init__(self, parent, app):
        super().__init__(parent, text='即时预览', padding=10)
        self.app = app
        self.worker = Worker()
        self.seed = secrets.randbits(64)
        self.result = None
        self.delay = None
        self.pending = False
        self.stop = threading.Event()
        self.sentence = tk.StringVar(self, DEFAULT_SENTENCE)
        self.overlay = tk.BooleanVar(self, True)
        self.size = tk.StringVar(self, '72')
        self.width = tk.StringVar(self, '2')
        self.message = tk.StringVar(self, '选择字体后，可在这里输入一句话。')
        self.estimate = tk.StringVar(self, '预计占用空间待计算')
        self.seed_text = tk.StringVar(self)
        entry = ttk.Entry(self, textvariable=self.sentence)
        entry.pack(fill='x', pady=(2, 8))
        app.controls.append((entry, None, 'normal'))
        bar = ttk.Frame(self)
        bar.pack(fill='x')
        ttk.Checkbutton(bar, text='叠加原字', variable=self.overlay, command=self.draw).pack(side='left')
        for title, variable, choices in [('字号', self.size, (48, 60, 72, 88, 104, 128)),
                                          ('笔宽', self.width, (1, 2, 3, 4, 5, 6))]:
            ttk.Label(bar, text=title).pack(side='left', padx=(12, 5))
            widget = ttk.Combobox(bar, textvariable=variable, values=choices, width=4, state='readonly')
            widget.pack(side='left')
            widget.bind('<<ComboboxSelected>>', lambda event: self.draw())
        refresh = ttk.Button(bar, text='换一组', command=self.reroll, width=9)
        refresh.pack(side='right')
        app.controls.append((refresh, None, 'normal'))
        area = ttk.Frame(self)
        area.pack(fill='both', expand=True, pady=(10, 6))
        self.canvas = tk.Canvas(area, background='#fbfcfe', height=250, highlightthickness=1,
                                highlightbackground='#d8e0ea', yscrollincrement=18)
        scrollbar = ttk.Scrollbar(area, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda event: self.draw())
        self.canvas.bind('<MouseWheel>', lambda e: self.canvas.yview_scroll(-2 if e.delta > 0 else 2, 'units'))
        ttk.Label(self, textvariable=self.message, wraplength=425, foreground='#775016').pack(anchor='w')
        ttk.Label(self, textvariable=self.seed_text, foreground='#425669').pack(anchor='w', pady=(4, 0))
        ttk.Label(self, textvariable=self.estimate).pack(anchor='w')
        self.sentence.trace_add('write', self.schedule)

    def load(self, snapshot):
        self.result = None
        self.seed = secrets.randbits(64)
        self.canvas.yview_moveto(0)
        if snapshot:
            self.sentence.set(initial_sentence(snapshot.font))
        else:
            self.schedule()

    def reroll(self):
        self.seed = secrets.randbits(64)
        # A manually specified seed remains explicit and copyable.
        seed = self.app.variables['seed']
        if seed.get().strip():
            seed.set(str(self.seed))
        else:
            self.schedule()

    def stop_work(self):
        self.stop.set()
        self.pending = False
        if self.delay is not None:
            self.after_cancel(self.delay)
            self.delay = None

    def schedule(self, *_):
        self.stop_work()
        self.result = None
        self.estimate.set('预计占用空间待计算')
        self.seed_text.set('')
        if not self.app.snapshot:
            self.message.set('选择字体后，可在这里输入一句话。')
        else:
            self.message.set('正在更新预览…')
            self.delay = self.after(220, self.submit)
        self.draw()

    def submit(self):
        self.delay = None
        if self.worker.busy:
            self.pending = True
            return
        self.pending = False
        self.stop = stop = threading.Event()
        snapshot, values = self.app.snapshot, self.app.values()
        text, seed = self.sentence.get(), self.seed
        self.worker.start(lambda _: sentence_preview(snapshot, values, text, seed, stop.is_set))

    def poll(self):
        for event, value in self.worker.poll():
            if self.stop.is_set():
                continue
            if event == 'done' and value:
                self.result = value
                self.message.set(value.note or '蓝色为变体，字下方数字表示来自第几套。')
                self.seed_text.set(f'本组种子  {value.seed}')
                if value.estimated_bytes:
                    self.estimate.set(f'预计占用约 {value.estimated_bytes/1048576:.2f} MiB（按字形抽样）')
                self.draw()
            elif event == 'error':
                self.message.set(value.summary)
        if self.pending and not self.worker.busy:
            self.submit()

    def draw(self):
        canvas = self.canvas
        canvas.delete('all')
        width = canvas.winfo_width()
        if not self.result or not self.result.samples:
            if not self.result and not self.app.snapshot:
                canvas.create_text(max(60, width/2), canvas.winfo_height()/2, text='等待选择 .gfont 字体',
                                   fill='#61748b')
            canvas.configure(scrollregion=(0, 0, width, 1))
            return
        samples = self.result.samples
        size, pen = int(self.size.get()), int(self.width.get())
        columns = max(1, (width-16)//size)
        show_variant = any(s.number for s in samples)
        bounds = [g.bounds() for s in samples for g in (s.original, s.variant) if g and g.strokes]
        if bounds:
            x0, y0 = min(b[0] for b in bounds), min(b[1] for b in bounds)
            x1, y1 = max(b[2] for b in bounds), max(b[3] for b in bounds)
            scale = .92*size/max(x1-x0, y1-y0, 1.)
            cx, cy = (x1+x0)/2, (y1+y0)/2
        else:
            scale, cx, cy = 1., 0., 0.

        def write(glyph, x, y, color, dashed=False):
            if not glyph:
                return
            for stroke in glyph.strokes:
                coords = [(x+(px-cx)*scale, y+(py-cy)*scale) for px, py in stroke]
                if len(coords) == 1:
                    u, v = coords[0]
                    canvas.create_oval(u-pen/2, v-pen/2, u+pen/2, v+pen/2, fill=color, outline='')
                else:
                    canvas.create_line(*coords, fill=color, width=pen, capstyle='round', joinstyle='round',
                                       dash=(3, 3) if dashed else ())

        y = 8
        for row in range(0, len(samples), columns):
            for variant in range(2 if show_variant else 1):
                color = '#1167b8' if variant else '#25354a'
                canvas.create_text(10, y+10, anchor='w', fill=color, text='混合变体' if variant else '原字体')
                y += 22
                for col, sample in enumerate(samples[row:row+columns]):
                    x, mid = 8+(col+.5)*size, y+size/2
                    if not sample.original and not sample.char.isspace():
                        canvas.create_text(x, mid, fill='#98602c', text=sample.char+'\n缺字', justify='center')
                    if variant and self.overlay.get():
                        write(sample.original, x, mid, '#aebaca', True)
                    write(sample.variant if variant else sample.original, x, mid, color)
                    if variant and sample.number:
                        canvas.create_text(x, y+size+8, fill='#506983', text=f'{sample.number:02}')
                y += size + (22 if variant else 0)
            canvas.create_line(10, y+4, width-10, y+4, fill='#d8e0ea')
            y += 12
        canvas.configure(scrollregion=(0, 0, width, y))
