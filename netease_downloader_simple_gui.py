#!/usr/bin/env python3
"""
网易云音乐下载工具 - 简易交互版GUI（数据源：祈杰 Meting-API，支持网易云VIP歌曲）
功能：
  - 搜索歌名 / 手动粘贴链接 添加歌曲
  - 多线程批量下载，一键开始/停止
  - 每首歌独立文件夹，音乐/封面/歌词统一文件名
  - 可选写入音频元数据（封面、歌词、标题、歌手、专辑）
  - 可选音质（128k / 192k / 320k / FLAC无损）
 - MV 下载：可搜索 MV、粘贴 MV 链接只下 MV（MP4）+封面；歌曲可选同时下载官方关联 MV，
   也可搜索歌曲后「只下载它的 MV」（不下载音乐）；MV 与音乐同文件夹，
   文件名默认带 _mv 后缀（可关），避免 MV 和歌曲/歌词混淆
  - 试听：搜索结果 / 下载列表一键试听（本地文件优先，在线取回次之），暂停/停止/音量
  - 内容校验 + 一键清理坏文件
  - 右下角作者署名：头像（点击打开 B 站主页）+ By Vcode + GitHub 链接
  - 自动更新：启动时静默检查 GitHub 新版本，一键下载并原地替换重启
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import threading
import queue
import os
import sys
import json
import time
import shutil
import hashlib
import tempfile
import urllib.request
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor

from netease_downloader import NeteaseDownloader
from avatar_data import AVATAR_PNG_B64
import updater

try:
    import miniaudio
    _HAS_MINIAUDIO = True
except Exception:
    miniaudio = None
    _HAS_MINIAUDIO = False

try:
    from mutagen import File as _MutagenFile
except Exception:
    _MutagenFile = None

QUALITY_LABELS = [
    ("128k（标准）", "128k"),
    ("192k（较高）", "192k"),
    ("320k（高品质）", "320k"),
    ("无损（FLAC）", "flac"),
]

# MV 清晰度偏好（实际不可用时由核心模块自动降级到最接近的可用档位）
MV_QUALITY_LABELS = [
    ("最高可用", "best"),
    ("1080P", "1080"),
    ("720P", "720"),
    ("480P", "480"),
    ("240P", "240"),
]

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
      'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36')

# 右下角署名
APP_AUTHOR = 'Vcode'
BILIBILI_URL = 'https://space.bilibili.com/398211438'
GITHUB_URL = 'https://github.com/vcode114-ux/netease-music-downloader'
APP_VERSION = updater.APP_VERSION


# =========================================================
# 主题（浅色 / 深色）
# =========================================================
APP_NAME = 'NeteaseMusicDownloader'

PALETTES = {
    'light': {
        'bg': '#f3f4f6', 'panel': '#ffffff', 'head': '#e8eaee', 'field': '#ffffff',
        'fg': '#1f2328', 'muted': '#6b7280', 'accent': '#0a6b3d',
        'border': '#c6cbd4', 'btn': '#e9ebef', 'btn_hover': '#dde1e7',
        'btn_press': '#cfd4dc', 'btn_dis': '#f0f1f3', 'tab': '#e4e7ec',
        'trough': '#e2e5ea', 'bar': '#2f9e63', 'select': '#2f6fd0',
        'selectfg': '#ffffff', 'status_bg': '#e9ebef',
        'menu_bg': '#ffffff', 'menu_active': '#2f6fd0',
    },
    'dark': {
        'bg': '#1c1d22', 'panel': '#25262d', 'head': '#2b2d35', 'field': '#2a2b33',
        'fg': '#e7e9ef', 'muted': '#98a0b0', 'accent': '#5ce49a',
        'border': '#3a3d49', 'btn': '#2e303a', 'btn_hover': '#3a3d49',
        'btn_press': '#24262e', 'btn_dis': '#26272e', 'tab': '#24262d',
        'trough': '#2a2c34', 'bar': '#3fbf7f', 'select': '#3b6fd4',
        'selectfg': '#ffffff', 'status_bg': '#24262d',
        'menu_bg': '#25262d', 'menu_active': '#3b6fd4',
    },
}


def config_path():
    base = os.environ.get('APPDATA') or os.path.expanduser('~')
    return os.path.join(base, APP_NAME, 'config.json')


def load_config():
    try:
        with open(config_path(), 'r', encoding='utf-8') as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_config(**kw):
    d = load_config()
    d.update(kw)
    try:
        os.makedirs(os.path.dirname(config_path()), exist_ok=True)
        with open(config_path(), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def system_prefers_dark():
    """跟随 Windows「应用」主题；读不到就按浅色处理"""
    if sys.platform != 'win32':
        return False
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize')
        val, _ = winreg.QueryValueEx(key, 'AppsUseLightTheme')
        winreg.CloseKey(key)
        return int(val) == 0
    except Exception:
        return False


def _sc(style, name, **kw):
    """设置 ttk 样式；个别 ttk 版本不认识的选项直接跳过"""
    try:
        style.configure(name, **kw)
    except Exception:
        pass


def _sm(style, name, **kw):
    try:
        style.map(name, **kw)
    except Exception:
        pass


def apply_theme(root, style, dark, menus=()):
    """把 clam 主题染成浅色 / 深色；ttk 控件自动生效，tk.Menu 要逐个改"""
    c = PALETTES['dark' if dark else 'light']
    try:
        style.theme_use('clam')
    except Exception:
        pass

    root.configure(bg=c['bg'])
    root.option_add('*TCombobox*Listbox.background', c['field'])
    root.option_add('*TCombobox*Listbox.foreground', c['fg'])
    root.option_add('*TCombobox*Listbox.selectBackground', c['select'])
    root.option_add('*TCombobox*Listbox.selectForeground', c['selectfg'])

    _sc(style, '.', background=c['bg'], foreground=c['fg'],
        fieldbackground=c['field'], bordercolor=c['border'],
        lightcolor=c['bg'], darkcolor=c['bg'], troughcolor=c['trough'],
        focuscolor=c['accent'], selectbackground=c['select'],
        selectforeground=c['selectfg'], insertcolor=c['fg'])

    _sc(style, 'TFrame', background=c['bg'])
    _sc(style, 'TLabelframe', background=c['bg'], bordercolor=c['border'])
    _sc(style, 'TLabelframe.Label', background=c['bg'], foreground=c['fg'])
    _sc(style, 'TLabel', background=c['bg'], foreground=c['fg'])
    _sc(style, 'Muted.TLabel', background=c['bg'], foreground=c['muted'])
    _sc(style, 'Accent.TLabel', background=c['bg'], foreground=c['accent'])
    _sc(style, 'Status.TLabel', background=c['status_bg'], foreground=c['fg'])
    _sc(style, 'Status.TFrame', background=c['status_bg'])
    _sc(style, 'Author.TLabel', background=c['status_bg'], foreground=c['accent'])
    _sc(style, 'MutedStatus.TLabel', background=c['status_bg'], foreground=c['muted'])
    _sc(style, 'Link.TLabel', background=c['status_bg'], foreground=c['select'])

    _sc(style, 'TButton', background=c['btn'], foreground=c['fg'],
        bordercolor=c['border'], focuscolor=c['btn'], padding=(8, 4))
    _sm(style, 'TButton',
        background=[('disabled', c['btn_dis']), ('pressed', c['btn_press']),
                    ('active', c['btn_hover'])],
        foreground=[('disabled', c['muted'])])

    _sc(style, 'TCheckbutton', background=c['bg'], foreground=c['fg'],
        indicatorbackground=c['field'], indicatorforeground=c['accent'])
    _sm(style, 'TCheckbutton',
        background=[('active', c['bg'])],
        indicatorbackground=[('selected', c['accent']), ('!selected', c['field'])])
    _sc(style, 'TRadiobutton', background=c['bg'], foreground=c['fg'],
        indicatorbackground=c['field'], indicatorforeground=c['accent'])
    _sm(style, 'TRadiobutton',
        background=[('active', c['bg'])],
        indicatorbackground=[('selected', c['accent']), ('!selected', c['field'])])

    _sc(style, 'TEntry', fieldbackground=c['field'], foreground=c['fg'],
        bordercolor=c['border'], lightcolor=c['field'], darkcolor=c['field'])
    _sm(style, 'TEntry', fieldbackground=[('readonly', c['field'])])

    _sc(style, 'TCombobox', fieldbackground=c['field'], background=c['btn'],
        foreground=c['fg'], arrowcolor=c['fg'], bordercolor=c['border'],
        lightcolor=c['field'], darkcolor=c['field'])
    _sm(style, 'TCombobox',
        fieldbackground=[('readonly', c['field'])],
        foreground=[('readonly', c['fg'])],
        background=[('readonly', c['btn'])],
        selectbackground=[('readonly', c['field'])],
        selectforeground=[('readonly', c['fg'])])

    _sc(style, 'TSpinbox', fieldbackground=c['field'], background=c['btn'],
        foreground=c['fg'], arrowcolor=c['fg'], bordercolor=c['border'])

    _sc(style, 'TNotebook', background=c['bg'], bordercolor=c['border'])
    _sc(style, 'TNotebook.Tab', background=c['tab'], foreground=c['muted'],
        bordercolor=c['border'], padding=(14, 6))
    _sm(style, 'TNotebook.Tab',
        background=[('selected', c['panel']), ('active', c['btn_hover'])],
        foreground=[('selected', c['fg'])])

    _sc(style, 'Treeview', background=c['panel'], fieldbackground=c['panel'],
        foreground=c['fg'], bordercolor=c['border'], rowheight=24)
    _sm(style, 'Treeview', background=[('selected', c['select'])],
        foreground=[('selected', c['selectfg'])])
    _sc(style, 'Treeview.Heading', background=c['head'], foreground=c['fg'],
        bordercolor=c['border'], relief='flat')
    _sm(style, 'Treeview.Heading', background=[('active', c['btn_hover'])])

    _sc(style, 'Vertical.TScrollbar', background=c['btn'], troughcolor=c['bg'],
        bordercolor=c['border'], arrowcolor=c['fg'])
    _sm(style, 'Vertical.TScrollbar', background=[('active', c['btn_hover'])])
    _sc(style, 'Horizontal.TProgressbar', background=c['bar'],
        troughcolor=c['trough'], bordercolor=c['border'],
        lightcolor=c['bar'], darkcolor=c['bar'])
    _sc(style, 'TScale', background=c['bg'], troughcolor=c['trough'],
        bordercolor=c['border'])
    _sc(style, 'Horizontal.TScale', background=c['bg'], troughcolor=c['trough'])

    for m in menus:
        try:
            m.configure(bg=c['menu_bg'], fg=c['fg'],
                        activebackground=c['menu_active'],
                        activeforeground=c['selectfg'],
                        bd=0, relief='flat')
        except Exception:
            pass


def _duration_of(path):
    """用 mutagen 读总时长（秒），失败返回 0"""
    if not _MutagenFile:
        return 0.0
    try:
        mf = _MutagenFile(path)
        if mf is not None and mf.info is not None:
            return float(mf.info.length or 0)
    except Exception:
        pass
    return 0.0


class PreviewPlayer:
    """内嵌试听（miniaudio）

    miniaudio 的 Windows 文件名处理不认中文路径（中文父目录报 MA_DOES_NOT_EXIST），
    所以所有要播放的文件都先中转到 %TEMP%\\nm_preview 下的纯 ASCII 文件名。
    暂停用「输出静音、不推进解码」实现，进度帧数停在原地。
    """
    SAMPLE_RATE = 44100

    def __init__(self):
        self.cache_dir = os.path.join(tempfile.gettempdir(), 'nm_preview')
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
        except Exception:
            pass
        self.dev = None
        self.state = 'idle'          # idle | playing | paused
        self.label = ''
        self.path = ''               # 当前播放文件（跳转时重建解码器用）
        self.frames = 0              # 已播放帧
        self.total_frames = 0
        self.ended = False
        self._paused = False
        self.volume = 0.8
        # 进度用墙钟累计：设备启动时会预填缓冲（一次性多拉几百毫秒），
        # 直接数帧会让进度一开始就快 0.8s 左右
        self._pos_base = 0.0
        self._anchor = None

    # ---------- 播放控制 ----------
    def play(self, path, label='', total=0.0):
        """播放一个 ASCII 路径的音频；不可用时抛异常，由调用方回退外部播放器"""
        if not _HAS_MINIAUDIO:
            raise RuntimeError('miniaudio 未安装')
        if self.dev is None:
            self.dev = miniaudio.PlaybackDevice(sample_rate=self.SAMPLE_RATE)
            try:
                self.dev.set_master_volume(self.volume)
            except Exception:
                pass
        gen = self._make_gen(path)
        try:
            self.dev.stop()
        except Exception:
            pass
        self.frames = 0
        self.total_frames = int(total * self.SAMPLE_RATE) if total else 0
        self.ended = False
        self._paused = False
        self.label = label
        self.path = path
        self.state = 'playing'
        self._pos_base = 0.0
        self._anchor = time.time()
        self.dev.start(gen)

    def stop(self):
        if self.dev is not None:
            try:
                self.dev.stop()
            except Exception:
                pass
        self.state = 'idle'
        self.label = ''
        self.path = ''
        self.frames = 0
        self.total_frames = 0
        self.ended = False
        self._paused = False
        self._pos_base = 0.0
        self._anchor = None

    def toggle_pause(self):
        if self.state == 'playing':
            self._pos_base = self.position()
            self._anchor = None
            self._paused = True
            self.state = 'paused'
        elif self.state == 'paused':
            self._paused = False
            self.state = 'playing'
            self._anchor = time.time()

    def set_volume(self, v):
        self.volume = max(0.0, min(1.0, float(v)))
        if self.dev is not None:
            try:
                self.dev.set_master_volume(self.volume)
            except Exception:
                pass

    def position(self):
        pos = self._pos_base
        if self._anchor is not None and not self.ended:
            pos += time.time() - self._anchor
        total = self.total()
        if total and pos > total:
            pos = total
        return pos

    def _mark_ended(self):
        if self._anchor is not None:
            self._pos_base += time.time() - self._anchor
            self._anchor = None
        self.ended = True

    def total(self):
        return self.total_frames / float(self.SAMPLE_RATE) if self.total_frames else 0.0

    def seek(self, pos):
        """跳到指定秒数（拖动进度条松手时调用）；成功返回 True"""
        if self.state == 'idle' or not self.path or self.dev is None:
            return False
        try:
            pos = float(pos)
        except (TypeError, ValueError):
            return False
        total = self.total()
        pos = max(0.0, pos)
        if total and pos >= total - 0.05:
            pos = max(0.0, total - 0.05)   # 别跳到文件末尾之外
        start = int(pos * self.SAMPLE_RATE)
        try:
            gen = self._make_gen(self.path, start)
        except Exception:
            return False                   # 越界/坏文件：保持原进度
        try:
            self.dev.stop()
        except Exception:
            pass
        self.frames = start
        self._pos_base = pos
        self.ended = False
        if self.state == 'paused':
            self._paused = True
            self._anchor = None
        else:
            self._paused = False
            self._anchor = time.time()
        try:
            self.dev.start(gen)
        except Exception:
            return False
        return True

    def _make_gen(self, path, start=0):
        def gen():
            inner = miniaudio.stream_file(path, frames_to_read=1024,
                                          seek_frame=int(start))
            next(inner)                       # 预热，之后才能 send(帧数)
            n = None
            while True:
                if self._paused or self.ended:
                    # 暂停/播完：输出静音，不推进解码，进度停在原地
                    nf = n or 1024
                    n = yield b'\x00' * (nf * 4)
                    continue
                try:
                    chunk = next(inner) if n is None else inner.send(n)
                except StopIteration:
                    self._mark_ended()
                    continue
                self.frames += len(chunk) // 2   # s16 立体声：2 样本/帧
                n = yield chunk

        g = gen()
        next(g)
        return g


class SimpleDownloaderGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("网易云音乐下载器")
        # 初始高度要同时容下：搜索结果 / 下载列表 / 设置 / 试听 / 试听进度条 / 按钮 / 进度条 / 状态栏
        self.root.geometry("880x848")
        self.root.minsize(720, 700)

        self.events = queue.Queue()
        self.is_downloading = False
        self.stop_event = threading.Event()
        self.search_results = []
        self.search_page = 1            # 当前结果页码（从 1 开始）
        self.search_total = None        # 结果总条数（Meting 源拿不到时为 None）
        self.search_has_more = False    # 是否还有下一页
        self.search_kw = ''             # 最近一次搜索的关键词（翻页沿用）
        self._searching = False         # 搜索/翻页请求进行中（防重入）
        self.rows = {}          # uid -> {"id","title","artist","status","progress"}
        self.next_uid = 0
        self.worker = None
        self.player = PreviewPlayer()
        self._pump_job = None
        self._seeking = False         # 正在拖动试听进度条
        self._seek_ts = 0.0           # 最近一次进度条交互（松手丢失时超时兜底）
        self.avatar_label = None
        self.update_info = None          # check_for_update 的结果
        self.update_thread = None
        self.update_downloading = False
        self._checking_update = False
        self._update_dlg = None
        self._updating = False

        # 主题：记住上次选择，第一次运行跟随 Windows 设置
        cfg = load_config()
        self.dark = bool(cfg.get('dark')) if 'dark' in cfg else system_prefers_dark()
        self.style = ttk.Style(self.root)

        # 上次更新留下的旧 exe（* .old-时间戳.exe）顺手删掉
        try:
            updater.cleanup_leftovers()
        except Exception:
            pass

        self.setup_ui()
        self.apply_current_theme()
        self.pump_events()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # 启动后延迟静默检查更新，不耽误打开界面
        if '--updated-from' in sys.argv:
            i = sys.argv.index('--updated-from')
            old = sys.argv[i + 1] if i + 1 < len(sys.argv) else '旧版本'
            self.status_var.set(f'已自动更新到 v{APP_VERSION}（原 v{old}），设置和下载目录保持不变')
        self.root.after(1200, lambda: self.check_updates(silent=True))

    # =========================================================
    # UI
    # =========================================================
    def setup_ui(self):
        # ---------- 上部：搜索 / 手动添加 ----------
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=False, padx=6, pady=(6, 0))

        # --- Tab 搜索 ---
        self.tab_search = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(self.tab_search, text="🔍 搜索歌曲 / MV")

        sbar = ttk.Frame(self.tab_search)
        sbar.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(sbar, text="关键词:").pack(side=tk.LEFT)
        self.search_entry = ttk.Entry(sbar)
        self.search_entry.pack(side=tk.LEFT, padx=6, fill=tk.X, expand=True)
        self.search_entry.bind('<Return>', lambda e: self.do_search())
        self.search_kind_var = tk.StringVar(value='song')
        ttk.Radiobutton(sbar, text="歌曲", value='song', variable=self.search_kind_var,
                        command=self._on_search_kind).pack(side=tk.LEFT, padx=(0, 2))
        ttk.Radiobutton(sbar, text="MV", value='mv', variable=self.search_kind_var,
                        command=self._on_search_kind).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(sbar, text="搜索", command=self.do_search).pack(side=tk.LEFT, padx=2)
        ttk.Button(sbar, text="清空", command=lambda: self.search_entry.delete(0, tk.END)).pack(side=tk.LEFT)
        self.theme_btn = ttk.Button(
            sbar, text=self._theme_btn_text(), width=8, command=self.toggle_theme)
        self.theme_btn.pack(side=tk.LEFT, padx=(10, 0))

        rres = ttk.LabelFrame(self.tab_search, text="搜索结果（双击添加到下载列表 / 可多选；MV 无试听）", padding=4)
        rres.pack(fill=tk.BOTH, expand=True)

        self.result_tree = ttk.Treeview(
            rres, columns=('title', 'artist', 'album', 'duration'),
            show='headings', height=6, selectmode='extended')
        for c, t, w, a in (('title', '歌名', 240, tk.W),
                           ('artist', '歌手', 160, tk.W),
                           ('album', '专辑', 200, tk.W),
                           ('duration', '时长', 70, tk.CENTER)):
            self.result_tree.heading(c, text=t)
            self.result_tree.column(c, width=w, anchor=a)
        self.result_tree.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)
        rs = ttk.Scrollbar(rres, orient=tk.VERTICAL, command=self.result_tree.yview)
        rs.pack(side=tk.RIGHT, fill=tk.Y)
        self.result_tree.configure(yscrollcommand=rs.set)
        self.result_tree.bind('<Double-1>', lambda e: self.add_from_search())

        self.result_menu = tk.Menu(self.root, tearoff=0)
        self.result_menu.add_command(label="▶ 试听", command=self.preview_search)
        self.result_menu.add_separator()
        self.result_menu.add_command(label="添加到下载列表", command=self.add_from_search)
        self.result_menu.add_command(label="只下载此歌曲的 MV（不下载音乐）",
                                     command=self.add_mv_only_from_search)
        self.result_menu.add_command(label="复制歌曲链接", command=self.copy_song_link)
        self.result_tree.bind('<Button-3>', self.show_result_menu)

        # --- 搜索翻页栏 ---
        pbar = ttk.Frame(self.tab_search)
        pbar.pack(fill=tk.X, pady=(4, 0))
        self.page_prev_btn = ttk.Button(
            pbar, text="⏮ 上一页", state=tk.DISABLED, command=self.search_prev_page)
        self.page_prev_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.page_next_btn = ttk.Button(
            pbar, text="下一页 ⏭", state=tk.DISABLED, command=self.search_next_page)
        self.page_next_btn.pack(side=tk.LEFT, padx=(0, 10))
        self.page_label_var = tk.StringVar(value="第 1 页")
        ttk.Label(pbar, textvariable=self.page_label_var).pack(side=tk.LEFT, padx=(0, 12))
        self.page_info_var = tk.StringVar(value="每页 30 条")
        ttk.Label(pbar, textvariable=self.page_info_var, style='Muted.TLabel').pack(
            side=tk.LEFT)

        sbtns = ttk.Frame(self.tab_search)
        sbtns.pack(fill=tk.X, pady=6)
        ttk.Button(sbtns, text="＋ 添加选中到下载列表（不切页）",
                   command=self.add_from_search).pack(
            side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 3))
        ttk.Button(sbtns, text="⬇ 仅下载选中歌曲的 MV",
                   command=self.add_mv_only_from_search).pack(
            side=tk.LEFT, expand=True, fill=tk.X, padx=(3, 0))

        # --- Tab 手动添加 ---
        self.tab_manual = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(self.tab_manual, text="➕ 手动添加")
        mbar = ttk.Frame(self.tab_manual)
        mbar.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(mbar, text="歌曲/MV 链接:").pack(side=tk.LEFT)
        self.url_entry = ttk.Entry(mbar)
        self.url_entry.pack(side=tk.LEFT, padx=6, fill=tk.X, expand=True)
        self.url_entry.bind('<Return>', lambda e: self.add_song())
        ttk.Button(mbar, text="添加", command=self.add_song).pack(side=tk.LEFT, padx=2)
        ttk.Button(mbar, text="粘贴", command=self.paste_url).pack(side=tk.LEFT, padx=2)
        ttk.Label(self.tab_manual, style='Muted.TLabel',
                  text="支持：纯数字歌曲ID、music.163.com/song?id=xxx、y.music.163.com 分享链接、MV 链接 music.163.com/mv?id=xxx；可一次粘贴多行批量添加").pack(anchor='w')

        # ---------- 中部：下载列表 ----------
        lf = ttk.LabelFrame(self.root, text="下载列表", padding=4)
        lf.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        cols = ('kind', 'id', 'title', 'artist', 'status', 'progress')
        self.tree = ttk.Treeview(lf, columns=cols, show='headings',
                                 height=7, selectmode='extended')
        for c, t, w, a in (('kind', '类型', 48, tk.CENTER),
                           ('id', 'ID', 84, tk.CENTER),
                           ('title', '歌名 / MV', 210, tk.W),
                           ('artist', '歌手', 130, tk.W),
                           ('status', '状态', 185, tk.W),
                           ('progress', '进度', 60, tk.CENTER)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor=a)
        self.tree.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)
        ts = ttk.Scrollbar(lf, orient=tk.VERTICAL, command=self.tree.yview)
        ts.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=ts.set)

        self.ctx = tk.Menu(self.root, tearoff=0)
        self.ctx.add_command(label="▶ 试听（本地优先）", command=self.preview_list)
        self.ctx.add_separator()
        self.ctx.add_command(label="下载选中", command=self.start_selected)
        self.ctx.add_command(label="重置为待下载", command=self.reset_selected)
        self.ctx.add_separator()
        self.ctx.add_command(label="删除选中", command=self.remove_selected)
        self.ctx.add_command(label="清空列表", command=self.clear_list)
        self.tree.bind('<Button-3>', self.show_ctx)
        self.tree.bind('<Delete>', lambda e: self.remove_selected())

        # ---------- 底部控制区 ----------
        bottom = ttk.Frame(self.root, padding=(6, 0, 6, 6))
        bottom.pack(fill=tk.X)

        # 第一行：保存目录
        row1 = ttk.Frame(bottom)
        row1.pack(fill=tk.X, pady=2)
        ttk.Label(row1, text="保存到:", width=7).pack(side=tk.LEFT)
        self.output_dir = tk.StringVar(value=os.path.abspath("downloads"))
        ttk.Entry(row1, textvariable=self.output_dir).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        ttk.Button(row1, text="浏览…", command=self.browse_output).pack(side=tk.LEFT)

        # 第二行：选项（音质 / 元数据 / 并发） —— 左上
        opts = ttk.Frame(bottom)
        opts.pack(fill=tk.X, pady=2)

        ttk.Label(opts, text="音质:").pack(side=tk.LEFT)
        self.quality_var = tk.StringVar(value="128k（标准）")
        qcb = ttk.Combobox(opts, textvariable=self.quality_var, state='readonly',
                           width=14, values=[q[0] for q in QUALITY_LABELS])
        qcb.pack(side=tk.LEFT, padx=(4, 12))

        self.meta_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="写入元数据（封面/歌词/标签）",
                        variable=self.meta_var).pack(side=tk.LEFT, padx=(0, 12))

        self.sublyric_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="翻译另起一行",
                        variable=self.sublyric_var).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(opts, text="并发:").pack(side=tk.LEFT)
        self.jobs_var = tk.IntVar(value=3)
        ttk.Spinbox(opts, from_=1, to=8, width=4,
                    textvariable=self.jobs_var).pack(side=tk.LEFT, padx=4)

        # MV 选项：歌曲行可选同时下载官方关联 MV；MV 行始终下载视频+封面
        mvrow = ttk.Frame(bottom)
        mvrow.pack(fill=tk.X, pady=2)
        self.mv_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(mvrow, text="歌曲同时下载官方 MV（MP4）",
                        variable=self.mv_var).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(mvrow, text="MV 清晰度:").pack(side=tk.LEFT)
        self.mv_quality_var = tk.StringVar(value="最高可用")
        ttk.Combobox(mvrow, textvariable=self.mv_quality_var, state='readonly',
                     width=9, values=[q[0] for q in MV_QUALITY_LABELS]).pack(side=tk.LEFT, padx=(4, 12))
        self.mv_suffix_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(mvrow, text="MV 文件名加 _mv 后缀",
                        variable=self.mv_suffix_var).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(mvrow, style='Muted.TLabel',
                  text="同文件夹 · 自动选清晰度").pack(side=tk.LEFT)

        # 第三行：试听控制
        prow = ttk.Frame(bottom)
        prow.pack(fill=tk.X, pady=2)

        self.prev_btn = ttk.Button(prow, text="▶ 试听",
                                   command=self.preview_selected)
        self.prev_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.pause_btn = ttk.Button(prow, text="⏸ 暂停", state=tk.DISABLED,
                                    command=self.toggle_pause)
        self.pause_btn.pack(side=tk.LEFT, padx=4)
        self.stop_prev_btn = ttk.Button(prow, text="⏹ 停止", state=tk.DISABLED,
                                        command=self.stop_preview)
        self.stop_prev_btn.pack(side=tk.LEFT, padx=4)

        ttk.Label(prow, text="音量").pack(side=tk.LEFT, padx=(12, 2))
        self.vol_var = tk.DoubleVar(value=self.player.volume)
        ttk.Scale(prow, from_=0.0, to=1.0, variable=self.vol_var, length=90,
                  command=self._on_volume).pack(side=tk.LEFT)

        self.preview_var = tk.StringVar(value="试听: —")
        ttk.Label(prow, textvariable=self.preview_var,
                  style='Accent.TLabel').pack(side=tk.LEFT, padx=12)

        # 第三行半：试听进度条 —— 拖动/点按后松手跳转
        srow = ttk.Frame(bottom)
        srow.pack(fill=tk.X, pady=2)
        self.seek_var = tk.DoubleVar(value=0.0)
        self.seek_scale = ttk.Scale(srow, from_=0.0, to=1.0,
                                    variable=self.seek_var, state=tk.DISABLED)
        self.seek_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.seek_time_var = tk.StringVar(value="0:00 / 0:00")
        ttk.Label(srow, textvariable=self.seek_time_var, width=14, anchor='e',
                  style='Muted.TLabel').pack(side=tk.LEFT)
        self.seek_scale.bind('<ButtonPress-1>', self._on_seek_press)
        self.seek_scale.bind('<B1-Motion>', self._on_seek_motion)
        self.seek_scale.bind('<ButtonRelease-1>', self._on_seek_release)
        self.root.bind('<ButtonRelease-1>', self._on_seek_release_root)

        # 第四行：按钮 —— 右侧对齐（右下角）
        btns = ttk.Frame(bottom)
        btns.pack(fill=tk.X, pady=(4, 0))

        self.start_btn = ttk.Button(btns, text="▶ 一键开始下载", command=self.start_all)
        self.start_btn.pack(side=tk.RIGHT, padx=4, ipadx=14, ipady=4)
        self.stop_btn = ttk.Button(btns, text="■ 停止", state=tk.DISABLED, command=self.stop_download)
        self.stop_btn.pack(side=tk.RIGHT, padx=4, ipadx=14, ipady=4)
        ttk.Button(btns, text="打开文件夹", command=self.open_output_folder).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="清理坏文件", command=self.cleanup_broken).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="开始下载选中", command=self.start_selected).pack(side=tk.RIGHT, padx=4)

        # 进度条
        self.progress_var = tk.DoubleVar(value=0)
        ttk.Progressbar(bottom, variable=self.progress_var, maximum=100).pack(fill=tk.X, pady=(4, 0))

        # 状态栏（左：状态文字；右：作者署名）
        sbar2 = ttk.Frame(self.root, style='Status.TFrame')
        sbar2.pack(fill=tk.X, side=tk.BOTTOM)

        # 右下角署名先占位，状态文字再长也不会把它挤出窗口
        self._build_credit_bar(sbar2)
        # 版本号 + 检查更新（在署名左侧）
        self._build_update_bar(sbar2)

        self.status_var = tk.StringVar(value="就绪 — 搜索歌名/MV，或粘贴链接添加，然后点「一键开始下载」")
        ttk.Label(sbar2, textvariable=self.status_var, style='Status.TLabel',
                  anchor=tk.W, padding=(8, 3)).pack(side=tk.LEFT, fill=tk.X, expand=True)

        # 让下载列表最后分配空间：窗口再小也只压缩列表，不挤掉底部按钮/进度条/状态栏
        lf.pack_forget()
        lf.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

    # =========================================================
    # 右下角作者署名：头像（点开 B 站）+ By Vcode + GitHub
    # =========================================================
    def _palette(self):
        return PALETTES['dark' if self.dark else 'light']

    def _load_avatar_image(self, size):
        """把内嵌的 base64 圆头像解码成 Tk 图片（失败返回 None，不影响主界面）"""
        try:
            import base64
            data = base64.b64decode(AVATAR_PNG_B64)
            img = tk.PhotoImage(data=data)
            # base64 里的 PNG 已按 24x24 生成；窗口缩放比例大时按需放大
            factor = max(1, size // 24)
            if factor > 1:
                img = img.zoom(factor, factor)
            return img
        except Exception:
            return None

    def _build_credit_bar(self, parent):
        c = self._palette()
        self.credit_bar = ttk.Frame(parent, style='Status.TFrame')
        self.credit_bar.pack(side=tk.RIGHT, padx=(8, 10), pady=2)

        # 头像：点击打开 B 站个人空间
        self.avatar_img = self._load_avatar_image(24)
        if self.avatar_img is not None:
            self.avatar_label = tk.Label(
                self.credit_bar, image=self.avatar_img, bd=0,
                cursor='hand2', bg=c['status_bg'], highlightthickness=0)
            self.avatar_label.pack(side=tk.LEFT, padx=(0, 4))
            self.avatar_label.bind('<Button-1>', lambda e: self._open_url(BILIBILI_URL, '哔哩哔哩主页'))

        # By Vcode：同样点开 B 站主页
        self.author_label = ttk.Label(self.credit_bar, text=f'By {APP_AUTHOR}',
                                      style='Author.TLabel', cursor='hand2')
        self.author_label.pack(side=tk.LEFT)
        self.author_label.bind('<Button-1>', lambda e: self._open_url(BILIBILI_URL, '哔哩哔哩主页'))

        ttk.Label(self.credit_bar, text=' · ', style='MutedStatus.TLabel').pack(side=tk.LEFT)

        # GitHub 仓库链接
        self.github_label = ttk.Label(self.credit_bar, text='GitHub',
                                      style='Link.TLabel', cursor='hand2')
        self.github_label.pack(side=tk.LEFT)
        self.github_label.bind('<Button-1>', lambda e: self._open_url(GITHUB_URL, 'GitHub 仓库'))

    def _restyle_credit_bar(self):
        """切换主题时同步 tk.Label（头像）的底色，ttk 的会自己更新"""
        c = self._palette()
        try:
            if getattr(self, 'avatar_label', None) is not None:
                self.avatar_label.configure(bg=c['status_bg'], activebackground=c['status_bg'])
        except Exception:
            pass

    def _open_url(self, url, name):
        try:
            webbrowser.open(url)
            self.status_var.set(f'已在浏览器打开{name}：{url}')
        except Exception as e:
            self.status_var.set(f'打开{name}失败：{e}')

    # =========================================================
    # 自动更新
    # =========================================================
    def _build_update_bar(self, parent):
        """状态栏里的版本号 + 「检查更新」；发现新版本时变成可点的提示"""
        bar = ttk.Frame(parent, style='Status.TFrame')
        bar.pack(side=tk.RIGHT, padx=(8, 6), pady=2)
        self.update_bar = bar

        self.version_label = ttk.Label(bar, text=f'v{APP_VERSION}',
                                       style='MutedStatus.TLabel')
        self.version_label.pack(side=tk.LEFT, padx=(0, 0))

        ttk.Label(bar, text=' · ', style='MutedStatus.TLabel').pack(side=tk.LEFT)

        self.update_link = ttk.Label(bar, text='检查更新', style='Link.TLabel',
                                     cursor='hand2')
        self.update_link.pack(side=tk.LEFT)
        self.update_link.bind('<Button-1>', lambda e: self.check_updates(silent=False))

    def _set_update_link(self, text, style='Link.TLabel'):
        try:
            self.update_link.configure(text=text, style=style)
        except Exception:
            pass

    def check_updates(self, silent=False):
        """silent=True：启动时静默检查，有新版本只在状态栏提示，不弹窗"""
        if self._checking_update or self._updating:
            if not silent:
                self.status_var.set('正在检查更新，请稍候…')
            return
        self._checking_update = True
        self._silent_check = silent
        self._set_update_link('检查中…')
        if not silent:
            self.status_var.set(f'正在检查更新（当前 v{APP_VERSION}）…')
        threading.Thread(target=self._check_update_worker, daemon=True).start()

    def _check_update_worker(self):
        try:
            info = updater.check_for_update()
            self.events.put(('update_checked', info))
        except Exception as e:
            self.events.put(('update_check_err', str(e)))

    def _on_update_checked(self, info):
        self._checking_update = False
        silent = getattr(self, '_silent_check', False)
        self.update_info = info
        if info.get('available'):
            self._set_update_link(f'⬆ 新版本 v{info["latest"]}', style='Author.TLabel')
            if silent:
                self.status_var.set(
                    f'发现新版本 v{info["latest"]}（当前 v{APP_VERSION}）'
                    f' — 点状态栏的「新版本」即可更新')
            else:
                self.status_var.set(f'发现新版本 v{info["latest"]}（当前 v{APP_VERSION}）')
                self._show_update_dialog(info)
        else:
            self._set_update_link('检查更新')
            if not silent:
                self.status_var.set(f'已是最新版本 v{APP_VERSION}')
                messagebox.showinfo(
                    '检查更新',
                    f'当前已是最新版本：v{APP_VERSION}\n\n'
                    f'项目主页：{updater.RELEASES_PAGE}')
            # 静默检查且已是最新：不改状态栏文字，避免覆盖「已自动更新到…」等提示

    def _on_update_check_err(self, msg):
        self._checking_update = False
        silent = getattr(self, '_silent_check', False)
        self._set_update_link('检查更新')
        if silent:
            # 断网/接口抽风时不要打扰用户
            return
        self.status_var.set(f'检查更新失败：{msg}')
        messagebox.showwarning(
            '检查更新失败',
            f'无法连接 GitHub 检查更新：\n{msg}\n\n'
            f'可以手动打开下载页：{updater.RELEASES_PAGE}')

    def _show_update_dialog(self, info):
        """新版本详情窗口：更新说明 + 立即更新 / 稍后 / 打开下载页"""
        if getattr(self, '_update_dlg', None) is not None:
            try:
                self._update_dlg.lift()
                return
            except Exception:
                self._update_dlg = None

        c = self._palette()
        dlg = tk.Toplevel(self.root)
        self._update_dlg = dlg
        dlg.title(f'发现新版本 v{info["latest"]}')
        dlg.transient(self.root)
        dlg.configure(bg=c['bg'])
        dlg.resizable(True, True)
        try:
            dlg.geometry('560x420')
            dlg.minsize(460, 300)
        except Exception:
            pass

        head = ttk.Frame(dlg, padding=(12, 10, 12, 6))
        head.pack(fill=tk.X)
        ttk.Label(head, text=f'发现新版本 v{info["latest"]}',
                  style='Accent.TLabel').pack(side=tk.LEFT)
        ttk.Label(head, text=f'  当前 v{APP_VERSION}',
                  style='Muted.TLabel').pack(side=tk.LEFT)

        body = ttk.Frame(dlg, padding=(12, 0, 12, 0))
        body.pack(fill=tk.BOTH, expand=True)
        txt = tk.Text(body, wrap='word', height=12, bd=0, relief='flat',
                      bg=c['panel'], fg=c['fg'], insertbackground=c['fg'],
                      padx=8, pady=8)
        sb = ttk.Scrollbar(body, orient='vertical', command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        txt.insert('1.0', info.get('notes') or '（该版本没有填写更新说明）')
        txt.configure(state='disabled')

        foot = ttk.Frame(dlg, padding=(12, 8, 12, 12))
        foot.pack(fill=tk.X)

        self._dlg_progress = ttk.Progressbar(foot, maximum=100)
        self._dlg_status = tk.StringVar(
            value=('点击「立即更新」会自动下载并替换为新版本，'
                   '重启后完成更新' if updater.is_frozen()
                   else '当前是源码运行，自动更新只支持打包后的 exe'))

        def close_dialog():
            self._update_dlg = None
            try:
                dlg.destroy()
            except Exception:
                pass

        def open_page():
            self._open_url(info.get('url') or updater.RELEASES_PAGE, 'GitHub 发行页')

        def start_update():
            if not updater.is_frozen():
                messagebox.showinfo(
                    '自动更新不可用',
                    '当前是源码运行模式，无法自动替换程序。\n'
                    '请前往 GitHub 发行页下载新版 exe，或重新打包。')
                open_page()
                return
            self._start_update_download(info)

        btn_row = ttk.Frame(foot)
        btn_row.pack(fill=tk.X)
        self._dlg_update_btn = ttk.Button(btn_row, text='立即更新', command=start_update)
        self._dlg_update_btn.pack(side=tk.RIGHT, padx=(6, 0), ipadx=10)
        ttk.Button(btn_row, text='稍后', command=close_dialog).pack(side=tk.RIGHT, padx=6)
        ttk.Button(btn_row, text='打开下载页', command=open_page).pack(side=tk.RIGHT)

        ttk.Label(foot, textvariable=self._dlg_status,
                  style='Muted.TLabel', wraplength=520,
                  justify=tk.LEFT).pack(fill=tk.X, pady=(6, 0))

        dlg.protocol('WM_DELETE_WINDOW', close_dialog)

    def _start_update_download(self, info):
        if self._updating:
            return
        self._updating = True
        try:
            self._dlg_update_btn.configure(state=tk.DISABLED)
        except Exception:
            pass
        try:
            self._dlg_progress.pack(fill=tk.X, pady=(4, 2))
            self._dlg_progress['value'] = 0
        except Exception:
            pass
        self._dlg_status.set('正在下载新版本…')
        self.status_var.set(f'正在下载 v{info["latest"]} …')
        threading.Thread(target=self._update_download_worker, args=(info,),
                         daemon=True).start()

    def _update_download_worker(self, info):
        last = [0.0]

        def cb(done, total):
            # 限流，别把事件队列灌爆
            now = time.time()
            if now - last[0] >= 0.15 or (total and done >= total):
                last[0] = now
                self.events.put(('update_progress', done, total))

        try:
            path = updater.download_update(info, progress_cb=cb)
            self.events.put(('update_downloaded', path, info))
        except Exception as e:
            self.events.put(('update_download_err', str(e)))

    def _on_update_progress(self, done, total):
        try:
            if total:
                pct = min(100.0, done * 100.0 / total)
                self._dlg_progress['value'] = pct
                self._dlg_status.set(
                    f'正在下载新版本… {done / 1048576:.1f} / {total / 1048576:.1f} MB'
                    f'（{pct:.0f}%）')
                self.status_var.set(f'下载新版本：{pct:.0f}%')
            else:
                self._dlg_progress['value'] = 0
                self._dlg_status.set(f'正在下载新版本… {done / 1048576:.1f} MB')
        except Exception:
            pass

    def _on_update_downloaded(self, path, info):
        self._updating = False
        try:
            self._dlg_progress['value'] = 100
            self._dlg_status.set('下载完成，正在校验并替换程序…')
        except Exception:
            pass
        self.status_var.set('下载完成，正在替换为新版本…')
        self.root.update_idletasks()

        ok, msg, started = updater.apply_update(
            path, on_log=lambda m: self.status_var.set(m))
        if not ok:
            self.status_var.set(f'更新失败：{msg}')
            try:
                self._dlg_status.set(f'更新失败：{msg}')
                self._dlg_update_btn.configure(state=tk.NORMAL)
            except Exception:
                pass
            messagebox.showerror(
                '更新失败',
                f'{msg}\n\n可以手动到发行页下载新版：\n{updater.RELEASES_PAGE}')
            return

        if started:
            self._dlg_status.set('更新完成，正在重启…')
            self.status_var.set('更新完成，正在重启…')
            self.root.update_idletasks()
            time.sleep(0.4)
            self._on_close()          # 关掉旧进程，新版本已经在运行
        else:
            # 已替换但没能自动启动：提示用户手动打开
            self._dlg_status.set(msg)
            messagebox.showinfo(
                '更新完成',
                f'{msg}\n\n新版程序位置：\n{updater.current_exe()}\n\n请手动打开它。')
            self._on_close()

    def _on_update_download_err(self, msg):
        self._updating = False
        self.status_var.set(f'下载新版本失败：{msg}')
        try:
            self._dlg_status.set(f'下载失败：{msg}')
            self._dlg_update_btn.configure(state=tk.NORMAL)
            self._dlg_progress.pack_forget()
        except Exception:
            pass
        messagebox.showerror('下载失败',
                             f'{msg}\n\n可以手动到发行页下载：\n{updater.RELEASES_PAGE}')

    # =========================================================
    # 主题切换
    # =========================================================
    def _theme_btn_text(self):
        return "☀ 浅色" if self.dark else "🌙 深色"

    def apply_current_theme(self):
        apply_theme(self.root, self.style, self.dark,
                    menus=(self.result_menu, self.ctx))
        try:
            self.theme_btn.config(text=self._theme_btn_text())
        except Exception:
            pass
        self._restyle_credit_bar()

    def toggle_theme(self):
        self.dark = not self.dark
        self.apply_current_theme()
        save_config(dark=self.dark)
        self.status_var.set("已切换到深色模式" if self.dark else "已切换到浅色模式")

    # =========================================================
    # 搜索
    # =========================================================
    def do_search(self):
        kw = self.search_entry.get().strip()
        if not kw:
            return
        if self._searching:
            return
        kind = self.search_kind_var.get() or 'song'
        self.search_kw = kw
        self.search_page = 1
        self.search_total = None
        self.search_has_more = False
        self._searching = True
        self.result_tree.delete(*self.result_tree.get_children())
        self.search_results.clear()
        self._update_page_bar()
        self.status_var.set(f"正在搜索{' MV' if kind == 'mv' else ''}：{kw} …")
        threading.Thread(target=self._search_worker, args=(kw, kind, 1), daemon=True).start()

    def search_prev_page(self):
        self._goto_page(self.search_page - 1)

    def search_next_page(self):
        self._goto_page(self.search_page + 1)

    def _goto_page(self, page):
        """翻页：沿用上次关键词与类型加载指定页（结果到达前不清空旧列表）"""
        if self._searching or page < 1 or not self.search_kw:
            return
        if page > 1 and not self.search_has_more:
            return
        kind = self.search_kind_var.get() or 'song'
        self._searching = True
        self._update_page_bar()
        self.status_var.set(f"正在加载第 {page} 页 …")
        threading.Thread(
            target=self._search_worker, args=(self.search_kw, kind, page),
            daemon=True).start()

    def _update_page_bar(self):
        """按当前翻页状态刷新按钮可用性与页码文案"""
        try:
            self.page_prev_btn.configure(
                state=tk.NORMAL if (not self._searching and self.search_page > 1)
                else tk.DISABLED)
            self.page_next_btn.configure(
                state=tk.NORMAL if (not self._searching and self.search_has_more)
                else tk.DISABLED)
            self.page_label_var.set(f"第 {self.search_page} 页")
            if self.search_total:
                pages = (self.search_total + 29) // 30
                self.page_info_var.set(
                    f"共 {self.search_total} 条 / {pages} 页 · 每页 30 条")
            else:
                self.page_info_var.set("每页 30 条")
        except Exception:
            pass

    def _on_search_kind(self):
        self.search_page = 1
        self.search_total = None
        self.search_has_more = False
        self._update_page_bar()
        self.result_tree.delete(*self.result_tree.get_children())
        self.search_results.clear()
        if self.search_kind_var.get() == 'mv':
            self.result_tree.heading('album', text='播放热度')
            self.status_var.set("MV 搜索：输入歌名/歌手/MV 名，搜索结果双击即可加入下载列表")
        else:
            self.result_tree.heading('album', text='专辑')
            self.status_var.set("歌曲搜索：输入歌名或歌手，搜索结果双击即可加入下载列表")

    def _search_worker(self, kw, kind='song', page=1):
        offset = (page - 1) * 30
        if kind == 'mv':
            try:
                mvs, mv_total = NeteaseDownloader.search_mv(
                    kw, limit=30, offset=offset, return_total=True)
                results = [{
                    'id': m['id'],
                    'title': m['title'],
                    'artist': m['artist'],
                    'album': (f"播放 {m['play_count']:,}" if m.get('play_count') else '—'),
                    'duration': NeteaseDownloader._fmt_ms(m.get('duration') or 0),
                    'cover': m.get('cover') or '',
                    'kind': 'mv',
                } for m in mvs]
                # 越界护栏：偏移超出总数时接口可能绕回，明确当作没有更多
                if mv_total and offset >= mv_total:
                    results = []
                if results:
                    self.events.put(('search_ok', kind, results, page, mv_total or None))
                elif page > 1:
                    self.events.put(('search_page_empty', page))
                else:
                    self.events.put(('search_err', '没有找到相关 MV，换个关键词试试（例如歌手名 + 歌名）'))
            except Exception as e:
                self.events.put(('search_err', f'MV 搜索失败：{e}'))
            return

        # 主源：祈杰 Meting-API；被限流/无结果时回退网易云搜索（元数据更全）
        results, err, total = [], None, None
        try:
            url = ("https://api.qijieya.cn/meting/?type=search&limit=30&offset="
                   + str(offset) + "&id=" + urllib.parse.quote(kw))
            req = urllib.request.Request(url, headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            })
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            for s in (data if isinstance(data, list) else []):
                sid = NeteaseDownloader.extract_song_id(s.get('url') or '')
                if sid:
                    results.append({
                        'id': sid,
                        'title': s.get('name', ''),
                        'artist': s.get('artist', ''),
                        'album': '—',
                        'duration': '—',
                        'kind': 'song',
                    })
        except Exception as e:
            err = f'Meting-API: {e}'

        if not results:
            try:
                url = ("https://music.163.com/api/cloudsearch/pc?s="
                       + urllib.parse.quote(kw) + f"&type=1&limit=30&offset={offset}")
                req = urllib.request.Request(url, headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                    'Referer': 'https://music.163.com/',
                })
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                songs = ((data.get('result') or {}).get('songs') or [])
                total = (data.get('result') or {}).get('songCount')
                for s in songs:
                    dt = s.get('dt') or 0
                    results.append({
                        'id': str(s['id']),
                        'title': s.get('name', ''),
                        'artist': ', '.join(a.get('name', '')
                                            for a in (s.get('ar') or [])),
                        'album': (s.get('al') or {}).get('name', ''),
                        'duration': f"{dt//60000}:{(dt % 60000)//1000:02d}",
                        'kind': 'song',
                    })
                # 越界护栏：cloudsearch 对越界 offset 会绕回返回第一页数据，
                # 偏移已达总数就明确当作空页（没有更多）
                if total and offset >= total:
                    results = []
            except Exception as e:
                err = f'{err or ""}；网易云: {e}'.strip('；')

        if results:
            self.events.put(('search_ok', kind, results, page, total))
        elif page > 1:
            self.events.put(('search_page_empty', page))
        else:
            self.events.put(('search_err', err or '搜索无结果'))

    def add_from_search(self):
        sel = self.result_tree.selection()
        if not sel:
            return
        added = 0
        for item in sel:
            idx = self.result_tree.index(item)
            if 0 <= idx < len(self.search_results):
                s = self.search_results[idx]
                if self._add_row(s['id'], s['title'], s['artist'],
                                 kind=s.get('kind', 'song')):
                    added += 1
        # 不切页，只提示
        unit = '个 MV' if self.search_kind_var.get() == 'mv' else '首'
        self.status_var.set(f"已添加 {added} {unit}到下载列表" if added else "所选条目已在列表中")

    def add_mv_only_from_search(self):
        """搜索结果右键/按钮：只下载选中歌曲的关联 MV（不下载音乐/歌词）"""
        sel = self.result_tree.selection()
        if not sel:
            self.status_var.set("请先在搜索结果中选中歌曲")
            return
        added = 0
        for item in sel:
            idx = self.result_tree.index(item)
            if 0 <= idx < len(self.search_results):
                s = self.search_results[idx]
                if s.get('kind', 'song') != 'song':
                    continue
                if self._add_row(s['id'], s['title'], s['artist'],
                                 kind='song-mv'):
                    added += 1
                    threading.Thread(target=self._fill_info,
                                     args=(s['id'], 'song-mv'),
                                     daemon=True).start()
        if added:
            self.status_var.set(
                f"已添加 {added} 个「仅下载 MV」任务（下载时解析官方 MV，"
                "没有关联 MV 的会提示）")
        else:
            self.status_var.set("所选条目已在列表中（或不是歌曲）")

    def copy_song_link(self):
        sel = self.result_tree.selection()
        if not sel:
            return
        idx = self.result_tree.index(sel[0])
        if 0 <= idx < len(self.search_results):
            s = self.search_results[idx]
            if s.get('kind') == 'mv':
                link = f"https://music.163.com/mv?id={s['id']}"
            else:
                link = f"https://music.163.com/song?id={s['id']}"
            self.root.clipboard_clear()
            self.root.clipboard_append(link)
            self.status_var.set(f"已复制：{link}")

    def show_result_menu(self, event):
        item = self.result_tree.identify_row(event.y)
        if item:
            if item not in self.result_tree.selection():
                self.result_tree.selection_set(item)
            self.result_menu.post(event.x_root, event.y_root)

    # =========================================================
    # 试听
    # =========================================================
    @staticmethod
    def _fmt_sec(s):
        s = max(0, int(s))
        return f"{s // 60}:{s % 60:02d}"

    def preview_search(self):
        sel = self.result_tree.selection()
        if not sel:
            self.status_var.set("试听：请先在搜索结果中选中一首")
            return
        idx = self.result_tree.index(sel[0])
        if 0 <= idx < len(self.search_results):
            s = self.search_results[idx]
            if s.get('kind') == 'mv':
                self.status_var.set("试听：MV 不支持试听，可直接加入下载列表下载视频；歌曲可试听")
                return
            self._preview_song(s['id'], f"{s['title']} - {s['artist']}")

    def preview_list(self):
        uids = self.tree.selection()
        if not uids or uids[0] not in self.rows:
            self.status_var.set("试听：请先在下载列表中选中一首")
            return
        r = self.rows[uids[0]]
        if r.get('kind') == 'mv':
            self.status_var.set("试听：MV 不支持试听，可直接下载视频；歌曲可试听")
            return
        self._preview_song(r['id'], f"{r['title']} - {r['artist']}")

    def preview_selected(self):
        """底部按钮：优先下载列表选中，其次搜索结果选中"""
        if self.tree.selection():
            self.preview_list()
        elif self.result_tree.selection():
            self.preview_search()
        else:
            self.status_var.set("试听：请先选中一首歌（搜索结果或下载列表）")

    def _preview_song(self, song_id, label):
        self.status_var.set(f"试听准备中：{label} …")
        # tk 控件只能在主线程读，路径先取好再交给工作线程
        out_dir = self.output_dir.get()
        threading.Thread(target=self._preview_worker,
                         args=(song_id, label, out_dir), daemon=True).start()

    def _preview_worker(self, song_id, label, out_dir):
        try:
            path = self._find_local_audio(song_id, out_dir)
            if not path:
                path = self._fetch_preview(song_id)
            if not path:
                self.events.put(('preview_err', '拿不到可试听的音频'))
                return
            self.events.put(('preview_ready', path, label,
                             _duration_of(path)))
        except Exception as e:
            self.events.put(('preview_err', str(e)))

    def _find_local_audio(self, song_id, out_dir=None):
        """在保存目录里找已下载的音频：文件夹名以 [歌曲ID] 结尾"""
        if out_dir is None:
            out_dir = self.output_dir.get()
        out = os.path.abspath(out_dir)
        if not os.path.isdir(out):
            return None
        suffix = f"[{song_id}]"
        try:
            entries = os.listdir(out)
        except OSError:
            return None
        for name in entries:
            if not name.endswith(suffix):
                continue
            d = os.path.join(out, name)
            if not os.path.isdir(d):
                continue
            for f in sorted(os.listdir(d)):
                ext = os.path.splitext(f)[1].lower()
                if ext in ('.mp3', '.flac', '.m4a', '.ogg', '.wav'):
                    p = os.path.join(d, f)
                    if os.path.isfile(p) and os.path.getsize(p) > 4096:
                        return p
        return None

    def _cache_path(self, name):
        return os.path.join(self.player.cache_dir, name)

    def _to_cache(self, src):
        """本地文件中转到 ASCII 缓存路径（miniaudio 播放中文路径会失败）"""
        ext = os.path.splitext(src)[1].lower() or '.mp3'
        key = hashlib.md5(os.path.abspath(src).encode('utf-8')).hexdigest()[:16]
        dst = self._cache_path('L' + key + ext)
        try:
            if (os.path.isfile(dst)
                    and os.path.getsize(dst) == os.path.getsize(src)):
                return dst
            shutil.copyfile(src, dst)
            return dst
        except OSError:
            return None

    @staticmethod
    def _preview_audio_ok(data):
        """试听数据必须是真音频（ID3/MP3同步字/fLaC/OggS），拦截警告页/HTML"""
        if not data or len(data) < 10000:
            return False
        head = data[:4]
        return (head[:3] == b'ID3'
                or head[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2', b'\xff\xfa')
                or head == b'fLaC' or head == b'OggS')

    def _fetch_preview(self, song_id):
        """在线取回试听音频（128k，缓存后复用）。

        主源祈杰 type=url 失败（服务端故障/VIP 受限）时依次换：
        网易云原生 player/url（免费歌）→ 网易云外链 outer/url（免费歌）。
        """
        dst = self._cache_path(f'S{song_id}_128.mp3')
        if os.path.isfile(dst) and os.path.getsize(dst) > 10000:
            with open(dst, 'rb') as f:
                head = f.read(16)
            if head[:3] == b'ID3' or head[:2] in (b'\xff\xfb', b'\xff\xf3',
                                                  b'\xff\xf2', b'\xff\xfa'):
                return dst
            try:
                os.remove(dst)
            except OSError:
                pass
        candidates = [f"https://api.qijieya.cn/meting/?type=url&id={song_id}&br=128"]
        try:
            ids = urllib.parse.quote(json.dumps([int(song_id)]))
            u = ("https://music.163.com/api/song/enhance/player/url?ids="
                 + ids + "&br=128000")
            req = urllib.request.Request(u, headers={
                'User-Agent': UA, 'Referer': 'https://music.163.com/'})
            with urllib.request.urlopen(req, timeout=20) as resp:
                d = json.loads(resp.read().decode('utf-8'))
            it = ((d.get('data') or [None])[0]) or {}
            if it.get('url'):
                candidates.append(it['url'])
        except Exception:
            pass
        candidates.append(
            f"https://music.163.com/song/media/outer/url?id={song_id}.mp3")
        for url in candidates:
            try:
                req = urllib.request.Request(url, headers={
                    'User-Agent': UA, 'Referer': 'https://music.163.com/'})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = resp.read()
            except Exception:
                continue
            if not self._preview_audio_ok(data):
                continue
            tmp = dst + '.part'
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, dst)
            return dst
        raise RuntimeError('暂无可用音源（该歌曲可能无版权或需要VIP），稍后再试')

    def toggle_pause(self):
        if self.player.state in ('playing', 'paused'):
            self.player.toggle_pause()

    def stop_preview(self):
        self.player.stop()
        self.preview_var.set("试听: —")
        self.status_var.set("已停止试听")

    def _on_volume(self, v):
        try:
            self.player.set_volume(float(v))
        except Exception:
            pass

    def _on_seek_press(self, _event=None):
        if str(self.seek_scale['state']) == tk.DISABLED:
            return
        self._seeking = True
        self._seek_ts = time.time()

    def _on_seek_motion(self, _event=None):
        if self._seeking:
            self._seek_ts = time.time()

    def _on_seek_release(self, _event=None):
        # 进度条上的松手
        if self._seeking:
            self._seeking = False
            self._apply_seek()

    def _on_seek_release_root(self, _event=None):
        # 兜底：松手落在进度条以外（ttk.Scale 没有隐式 grab）
        if self._seeking:
            self._seeking = False
            self._apply_seek()

    def _apply_seek(self):
        p = self.player
        if p.state == 'idle' or not p.total():
            return
        try:
            target = float(self.seek_var.get())
        except (tk.TclError, ValueError):
            return
        if p.seek(target):
            self.status_var.set(f"试听跳转到 {self._fmt_sec(target)}")
            self._update_preview_label()

    def _start_playback(self, path, label, total):
        """主线程启动内嵌播放，失败则回退系统默认播放器"""
        try:
            self.player.play(path, label, total)
            src = "本地" if not os.path.basename(path).startswith('S') else "在线"
            self.status_var.set(f"试听中（{src}）：{label}")
        except Exception as e:
            try:
                os.startfile(path)
                self.status_var.set(f"试听（外部播放器）：{label}")
                self.preview_var.set(f"▶ 外部播放: {label}")
            except Exception as e2:
                self.status_var.set(f"试听失败：{e} / {e2}")

    def _update_preview_label(self):
        p = self.player
        # 拖动进度条后若松手事件丢了（如拖出窗口），超时自动恢复刷新
        if self._seeking and time.time() - self._seek_ts > 3.0:
            self._seeking = False
        if p.state == 'idle' or not p.label:
            if self.pause_btn['state'] != tk.DISABLED:
                self.pause_btn.config(state=tk.DISABLED, text="⏸ 暂停")
                self.stop_prev_btn.config(state=tk.DISABLED)
            if str(self.seek_scale['state']) != tk.DISABLED:
                self.seek_scale.config(state=tk.DISABLED)
            if not self._seeking and float(self.seek_var.get()) != 0.0:
                self.seek_var.set(0.0)
            if self.seek_time_var.get() != "0:00 / 0:00":
                self.seek_time_var.set("0:00 / 0:00")
            return
        self.pause_btn.config(state=tk.NORMAL,
                              text="⏸ 暂停" if p.state == 'playing' else "▶ 继续")
        self.stop_prev_btn.config(state=tk.NORMAL)
        pos = p.position()
        total = p.total()
        # 进度条：拿到总时长才允许拖动跳转
        if total:
            if str(self.seek_scale['state']) == tk.DISABLED:
                self.seek_scale.config(state=tk.NORMAL)
            if abs(float(self.seek_scale['to']) - total) > 0.5:
                self.seek_scale.config(to=total)
        elif str(self.seek_scale['state']) != tk.DISABLED:
            self.seek_scale.config(state=tk.DISABLED)
        if not self._seeking:
            self.seek_var.set(min(pos, total) if total else pos)
        self.seek_time_var.set(
            f"{self._fmt_sec(pos)} / {self._fmt_sec(total) if total else '?:??'}")
        if p.ended:
            mark, extra = '✅', '播完'
        elif p.state == 'paused':
            mark, extra = '⏸', '已暂停'
        else:
            mark, extra = '▶', '试听中'
        self.preview_var.set(f"{mark} {extra}: {p.label}")

    # =========================================================
    # 手动添加 / 列表操作
    # =========================================================
    def add_song(self):
        raw = self.url_entry.get().strip()
        if not raw:
            return
        lines = [l.strip() for l in raw.splitlines() if l.strip()]
        added = 0
        for line in lines:
            # 先识别 MV 链接；纯数字仍按歌曲 ID
            if NeteaseDownloader.is_mv_link(line):
                mid = NeteaseDownloader.extract_mv_id(line)
                if not mid:
                    messagebox.showwarning("无效输入", f"无法识别 MV 链接：{line}")
                    continue
                if self._add_row(mid, "获取中…", "", kind='mv'):
                    added += 1
                    threading.Thread(target=self._fill_info, args=(mid, 'mv'), daemon=True).start()
                continue
            sid = NeteaseDownloader.extract_song_id(line)
            if not sid:
                messagebox.showwarning("无效输入", f"无法识别：{line}")
                continue
            if self._add_row(sid, "获取中…", "", kind='song'):
                added += 1
                threading.Thread(target=self._fill_info, args=(sid, 'song'), daemon=True).start()
        if added:
            self.url_entry.delete(0, tk.END)
            self.status_var.set(f"已添加 {added} 项到下载列表")

    def _add_row(self, song_id, title, artist, kind='song'):
        """加入下载列表。kind: 'song'（歌曲，可配合"同时下载官方 MV"）或 'mv'（只下 MV+封面）。"""
        for r in self.rows.values():
            if r['id'] == song_id and r.get('kind', 'song') == kind:
                return False
        uid = str(self.next_uid)
        self.next_uid += 1
        self.rows[uid] = {'id': song_id, 'title': title, 'artist': artist,
                          'kind': kind, 'status': '待下载', 'progress': 0,
                          'state': 'pending'}
        self.tree.insert('', tk.END, iid=uid,
                         values=(self._kind_label(kind), song_id, title, artist,
                                 '待下载', '0%'))
        return True

    @staticmethod
    def _kind_label(kind):
        if kind == 'mv':
            return 'MV'
        if kind == 'song-mv':
            return '仅MV'
        return '歌曲'

    def _fill_info(self, song_id, kind='song'):
        try:
            if kind == 'mv':
                d = NeteaseDownloader.fetch_mv_detail(song_id)
                self.events.put(('info', song_id, kind,
                                 d.get('title') or '未知', d.get('artist') or '未知'))
                return
            r = __import__('requests').get(
                "https://api.qijieya.cn/meting/",
                params={'type': 'song', 'id': song_id}, timeout=15)
            d = NeteaseDownloader.parse_api_json(r.text)
            item = d[0] if isinstance(d, list) and d else {}
            self.events.put(('info', song_id, kind,
                             item.get('name') or '未知',
                             item.get('artist') or '未知'))
        except Exception:
            pass

    def paste_url(self):
        try:
            self.url_entry.delete(0, tk.END)
            self.url_entry.insert(0, self.root.clipboard_get())
        except Exception:
            pass

    def _selected_uids(self):
        return list(self.tree.selection())

    def remove_selected(self):
        for uid in self._selected_uids():
            if uid in self.rows:
                del self.rows[uid]
            self.tree.delete(uid)

    def clear_list(self):
        if not self.rows:
            return
        if messagebox.askyesno("确认", "清空整个下载列表？"):
            self.tree.delete(*self.tree.get_children())
            self.rows.clear()

    def reset_selected(self):
        for uid in self._selected_uids():
            r = self.rows.get(uid)
            if r and r['state'] != 'running':
                r['status'] = '待下载'
                r['progress'] = 0
                r['state'] = 'pending'
                self._refresh_row(uid)

    def show_ctx(self, event):
        item = self.tree.identify_row(event.y)
        if item:
            if item not in self.tree.selection():
                self.tree.selection_set(item)
            self.ctx.post(event.x_root, event.y_root)

    def _refresh_row(self, uid):
        r = self.rows.get(uid)
        if not r:
            return
        try:
            self.tree.item(uid, values=(self._kind_label(r.get('kind', 'song')),
                                        r['id'], r['title'], r['artist'],
                                        r['status'], f"{int(r['progress'])}%"))
        except tk.TclError:
            pass

    # =========================================================
    # 下载
    # =========================================================
    def _quality_code(self):
        label = self.quality_var.get()
        for lb, code in QUALITY_LABELS:
            if lb == label:
                return code
        return '128k'

    def _mv_quality_code(self):
        label = self.mv_quality_var.get()
        for lb, code in MV_QUALITY_LABELS:
            if lb == label:
                return code
        return 'best'

    def start_all(self):
        # 只处理「未完成」和「之前失败（可重试）」的行；
        # 已完成、下载中、无版权/VIP 的行不再重复下
        uids = [u for u, r in self.rows.items()
                if r.get('state') in ('pending', 'failed')]
        if not uids and self.rows:
            done = sum(1 for r in self.rows.values() if r.get('state') == 'done')
            na = sum(1 for r in self.rows.values() if r.get('state') == 'unavailable')
            msg = "所有条目都已处理过，无需重复下载"
            if done or na:
                msg += f"\n（已完成 {done} 项"
                if na:
                    msg += f"，无版权/VIP {na} 项"
                msg += "）"
            messagebox.showinfo("提示", msg)
            return
        self._start(uids)

    def start_selected(self):
        uids = [u for u in self._selected_uids()
                if u in self.rows and self.rows[u].get('state') != 'running']
        if not uids:
            messagebox.showinfo("提示", "请先在列表中选择歌曲")
            return
        self._start(uids)

    def _start(self, uids):
        if self.is_downloading:
            messagebox.showinfo("提示", "正在下载中，请先停止")
            return
        if not uids:
            messagebox.showinfo("提示", "没有待下载的歌曲")
            return

        self.is_downloading = True
        self.stop_event.clear()
        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self.progress_var.set(0)

        jobs = max(1, int(self.jobs_var.get()))
        self.status_var.set(f"开始下载 {len(uids)} 项，并发 {jobs} …")

        self.worker = threading.Thread(
            target=self._download_worker,
            args=(uids, jobs, self.output_dir.get(), self._quality_code(),
                  self.meta_var.get(), self.sublyric_var.get(),
                  self.mv_var.get(), self._mv_quality_code(),
                  self.mv_suffix_var.get()),
            daemon=True)
        self.worker.start()

    def _download_worker(self, uids, jobs, out_dir, quality, meta, sublyric,
                         download_mv=False, mv_quality='best', mv_suffix=True):
        try:
            dl = NeteaseDownloader(
                output_dir=out_dir, max_workers=jobs, quality=quality,
                write_metadata=meta, include_sub_lyric=sublyric,
                download_mv=download_mv, mv_quality=mv_quality,
                mv_suffix='_mv' if mv_suffix else '')
        except Exception as e:
            self.events.put(('done', 0, len(uids), str(e)))
            return

        total = len(uids)
        state = {'done': 0, 'ok': 0}
        lock = threading.Lock()
        cancel_event = threading.Event()
        dl.cancel_event = cancel_event

        def task(uid):
            if self.stop_event.is_set():
                cancel_event.set()
                return
            r = self.rows.get(uid)
            if not r:
                return
            song_id = r['id']
            kind = r.get('kind', 'song')

            def status_cb(text):
                self.events.put(('status', uid, text))

            r['state'] = 'running'
            self.events.put(('status', uid, '开始…'))
            ok, msg = False, '失败'
            try:
                if kind == 'mv':
                    result = dl.process_mv(song_id, status_cb=status_cb)
                    ok = bool(result.get('success'))
                    if ok:
                        msg = f"完成（MV {result.get('quality') or '—'}P）"
                    else:
                        msg = result.get('error') or 'MV 下载失败'
                elif kind == 'song-mv':
                    # 搜索歌曲 → 只下它的关联 MV：不下载音乐/歌词，
                    # 文件夹沿用「歌名 - 歌手 [歌曲ID]」，MV 文件带 _mv 后缀
                    status_cb('查询关联 MV')
                    mv_id = dl.find_song_mv_id(song_id)
                    if not mv_id:
                        ok, msg = False, '这首歌没有关联官方 MV'
                    else:
                        result = dl.process_mv(mv_id, status_cb=status_cb,
                                               companion_song_id=song_id)
                        ok = bool(result.get('success'))
                        if ok:
                            msg = f"完成（MV {result.get('quality') or '—'}P）"
                        else:
                            msg = result.get('error') or 'MV 下载失败'
                else:
                    result = dl.process_song(song_id, status_cb=status_cb)
                    ok = bool(result.get('success'))
                    if ok:
                        msg = f"完成 [{result['quality']}]"
                        if result.get('mv_requested'):
                            if result.get('mv'):
                                msg += f" + MV {result.get('mv_quality') or '—'}P"
                            elif result.get('mv_error'):
                                msg += f"；MV 未下载：{result['mv_error']}"
                    else:
                        msg = result.get('error') or '失败'
                        if result.get('folder'):
                            msg += '；封面/歌词已保存'
            except Exception as e:
                # 单首异常不能拖垮整个下载线程
                ok, msg = False, f'异常: {e}'
            with lock:
                state['done'] += 1
                if ok:
                    state['ok'] += 1
                self.events.put(('progress', state['done'] * 100 // total))
            self.events.put(('finish_one', uid, ok, msg))

        err = None
        try:
            with ThreadPoolExecutor(max_workers=jobs) as ex:
                list(ex.map(task, uids))
        except Exception as e:
            err = str(e)

        self.events.put(('done', state['ok'], total, err))

    def stop_download(self):
        if self.is_downloading:
            self.stop_event.set()
            self.status_var.set("正在停止…（等待当前任务结束，进行中的 MV 会立即中断）")

    def download_done(self, ok, total, error):
        self.is_downloading = False
        self.start_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        if error:
            self.status_var.set(f"出错：{error}")
            messagebox.showerror("出错", error)
            return
        self.status_var.set(f"完成：成功 {ok}/{total} — 保存在 {self.output_dir.get()}")
        try:
            if self.progress_var.get() >= 100:
                self.progress_var.set(100)
        except Exception:
            pass

    # =========================================================
    # 事件泵
    # =========================================================
    def pump_events(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]

                if kind == 'search_ok':
                    _, res_kind, results, page, total = ev
                    self.search_results = results
                    self.search_page = page
                    if total is not None:
                        self.search_total = total
                    offset = (page - 1) * 30
                    if self.search_total is not None:
                        # 本页不满一页 → 已是最后一页（MV 接口的 mvCount 虚高时
                        # 靠这个条件防止翻进空页）；满页时用总数精确判断
                        self.search_has_more = (
                            len(results) >= 30
                            and offset + len(results) < self.search_total)
                    else:
                        self.search_has_more = len(results) >= 30
                    self._searching = False
                    self.result_tree.delete(*self.result_tree.get_children())
                    self.result_tree.heading('album', text='播放热度' if res_kind == 'mv' else '专辑')
                    for s in results:
                        self.result_tree.insert(
                            '', tk.END,
                            values=(s['title'], s['artist'], s['album'], s['duration']))
                    self.result_tree.yview_moveto(0.0)  # 翻页后回到列表顶部
                    self._update_page_bar()
                    if results:
                        desc = f"第 {page} 页"
                        if self.search_total:
                            desc += f" / {(self.search_total + 29) // 30} 页，共 {self.search_total} 条"
                        self.status_var.set(
                            f"搜索完成：{desc}，本页 {len(results)} 条"
                            f"{' MV' if res_kind == 'mv' else '歌曲'}结果（双击添加）")
                    else:
                        self.status_var.set("搜索完成，没有找到结果")
                elif kind == 'search_page_empty':
                    # 翻页请求超出结果范围：保留旧列表，只更新状态与按钮
                    self._searching = False
                    self.search_has_more = False
                    self._update_page_bar()
                    total_desc = f"（共 {self.search_total} 条）" if self.search_total else ""
                    self.status_var.set(
                        f"第 {ev[1]} 页没有更多结果了{total_desc}，可点「上一页」返回")
                elif kind == 'search_err':
                    self._searching = False
                    self._update_page_bar()
                    self.status_var.set(f"搜索失败：{ev[1]}")
                    messagebox.showerror("搜索失败", ev[1])
                elif kind == 'info':
                    _, sid, item_kind, title, artist = ev
                    for uid, r in self.rows.items():
                        if r['id'] == sid and r.get('kind', 'song') == item_kind:
                            r['title'], r['artist'] = title, artist
                            self._refresh_row(uid)
                elif kind == 'status':
                    _, uid, text = ev
                    r = self.rows.get(uid)
                    if r:
                        r['status'] = text
                        if r.get('state') in ('pending', 'failed'):
                            r['state'] = 'running'
                        self._refresh_row(uid)
                elif kind == 'finish_one':
                    _, uid, ok, msg = ev
                    r = self.rows.get(uid)
                    if r:
                        if ok:
                            r['state'] = 'done'
                            prefix = '✅ '
                        elif ('无版权' in msg or '需要VIP' in msg
                              or '-110' in msg or '-111' in msg):
                            # 换账号/换接口都下不了，一键开始时不再反复重试
                            r['state'] = 'unavailable'
                            prefix = '⛔ '
                        else:
                            r['state'] = 'failed'
                            prefix = '❌ '
                        r['status'] = prefix + msg
                        r['progress'] = 100 if ok else r['progress']
                        self._refresh_row(uid)
                elif kind == 'progress':
                    self.progress_var.set(ev[1])
                elif kind == 'done':
                    self.download_done(ev[1], ev[2], ev[3])
                elif kind == 'cleanup_done':
                    n = ev[1]
                    if n < 0:
                        self.status_var.set(f"清理失败：{ev[2]}")
                        messagebox.showerror("清理失败", ev[2])
                    else:
                        self.status_var.set(f"清理完成：删除 {n} 个坏文件")
                        messagebox.showinfo(
                            "清理完成",
                            f"已删除 {n} 个坏文件（下载到网页的假音频/无效视频）\n"
                            "对应歌曲/MV 重新下载即可，无版权/VIP 内容仍会失败")
                elif kind == 'preview_ready':
                    self._start_playback(ev[1], ev[2], ev[3])
                elif kind == 'preview_err':
                    self.status_var.set(f"试听失败：{ev[1]}")
                elif kind == 'update_checked':
                    self._on_update_checked(ev[1])
                elif kind == 'update_check_err':
                    self._on_update_check_err(ev[1])
                elif kind == 'update_progress':
                    self._on_update_progress(ev[1], ev[2])
                elif kind == 'update_downloaded':
                    self._on_update_downloaded(ev[1], ev[2])
                elif kind == 'update_download_err':
                    self._on_update_download_err(ev[1])
        except queue.Empty:
            pass
        self._update_preview_label()
        try:
            self._pump_job = self.root.after(100, self.pump_events)
        except tk.TclError:
            pass        # 窗口已关闭

    # =========================================================
    # 其它
    # =========================================================
    def browse_output(self):
        d = filedialog.askdirectory(initialdir=self.output_dir.get())
        if d:
            self.output_dir.set(d)

    def open_output_folder(self):
        p = self.output_dir.get()
        if os.path.isdir(p):
            os.startfile(p)
        else:
            messagebox.showinfo("提示", "目录尚未创建，下载完成后会自动创建")

    def cleanup_broken(self):
        """删除下成网页的坏音频文件"""
        p = self.output_dir.get()
        if not os.path.isdir(p):
            messagebox.showinfo("提示", "目录还不存在，没有需要清理的文件")
            return
        threading.Thread(target=self._cleanup_worker, args=(p,), daemon=True).start()

    def _cleanup_worker(self, p):
        try:
            dl = NeteaseDownloader(output_dir=p)
            removed = dl.cleanup_broken()
            self.events.put(('cleanup_done', len(removed)))
        except Exception as e:
            self.events.put(('cleanup_done', -1, str(e)))

    def _on_close(self):
        # 先停掉事件泵的定时回调，避免关窗后回调再触发报错
        try:
            if self._pump_job is not None:
                self.root.after_cancel(self._pump_job)
                self._pump_job = None
        except Exception:
            pass
        try:
            self.player.stop()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    SimpleDownloaderGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()
