#!/usr/bin/env python3
"""
网易云音乐下载工具 - 核心模块
基于 https://api.qijieya.cn/meting/ 祈杰 Meting-API（支持解析网易云 VIP 歌曲）

功能：
- 批量下载（多线程）
- 音乐 / 封面 / 歌词 统一文件名，每首歌一个文件夹
- 音质选择（128k / 192k / 320k / FLAC无损）
- 可将封面、歌词、标题、歌手、专辑写入音频元数据（需 mutagen）

Meting-API（全部 GET，UTF-8）：
  type=song    单曲信息 -> [{name, artist, url, pic, lrc}]
  type=url     音频直链（br: 2000=FLAC / 320 / 192 / 128，流式直下）
  type=pic     封面图（id 用 song 返回的 pic 链接里的图片ID，cover: 300/500）
  type=lrc     LRC 歌词文本
  type=search  搜索（id=关键词，limit/page）
"""

import os
import re
import sys
import json
import argparse
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# 管道/重定向输出时 Windows 默认 GBK，✗ ✓等符号会 UnicodeEncodeError，
# 这里统一成 UTF-8（控制台本身就是 UTF-8，不受影响）
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass


UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

# 音质 -> Meting-API 的 br 参数（2000 = FLAC）
QUALITY_MAP = {
    '128k': '128',
    '192k': '192',
    '320k': '320',
    'flac': '2000',
}

AUDIO_EXTS = ('.mp3', '.flac', '.m4a', '.aac', '.wav', '.ogg')
IMAGE_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif')


# ---------------- LRC 双语歌词处理 ----------------
_LRC_TIME_RE = re.compile(r'\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]')
_CJK_RE = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]')
_OLD_SUB_HEADER = '=== 翻译歌词 ==='


def _lrc_ts_to_ms(minutes, seconds, frac):
    ms = int((frac.ljust(3, '0'))[:3]) if frac else 0
    return (int(minutes) * 60 + int(seconds)) * 1000 + ms


def _norm_text(text):
    return re.sub(r'\s+', ' ', (text or '')).strip()


def parse_lrc(text):
    """解析 LRC 文本，返回 (meta_lines, entries)。

    entries 为 [(毫秒时间戳, 原始时间标签, 歌词文本), ...]（保持文件顺序）；
    meta_lines 为不带时间标签的元数据行（[ti:]/[ar:]/[by:] 等）。
    """
    meta, entries = [], []
    for raw in (text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        line = raw.lstrip('\ufeff').strip()
        if not line:
            continue
        tags = list(_LRC_TIME_RE.finditer(line))
        if not tags:
            if line != _OLD_SUB_HEADER:
                meta.append(line)
            continue
        text_part = _LRC_TIME_RE.sub('', line).strip()
        for m in tags:
            ms = _lrc_ts_to_ms(m.group(1), m.group(2), m.group(3))
            entries.append((ms, m.group(0), text_part))
    return meta, entries


def split_bracket_translation(text):
    """拆分「原文 (翻译)」行尾的括号翻译。

    qijieya 的 LRC 把翻译直接跟在原文后面的括号里，例如：
        Hello, hello (你好 你好)
    返回 (原文, 翻译)；括号里不是翻译（如 (oh)、(The Kid LAROI)）或
    没有括号时原样返回 (text, '')。
    """
    s = (text or '').rstrip()
    if not s or s[-1] not in ')）':
        return s, ''
    depth, start, groups = 0, -1, []
    for i, ch in enumerate(s):
        if ch in '（(':
            if depth == 0:
                start = i
            depth += 1
        elif ch in '）)':
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    groups.append((start, i))
                    start = -1
    if depth != 0 or not groups:
        return s, ''
    gs, ge = groups[-1]
    if ge != len(s) - 1 or gs == 0:
        return s, ''
    before = s[:gs]
    # 括号前必须是空白（或紧跟另一个括号组，如 "(oh) (翻译)"）
    if before and not (before[-1].isspace() or before[-1] in ')）'):
        return s, ''
    inner = s[gs + 1:ge].strip()
    if not inner or not _CJK_RE.search(inner):
        return s, ''
    return before.rstrip(), inner


def build_bilingual_lyric(raw_lrc, clean_lrc='', sub_lrc='', include_translation=True):
    """生成干净的 LRC 歌词。

    - 原文：优先用 clean_lrc（保罗 API 返回的不含括号翻译的原文）；
      没有时从 raw_lrc 中拆掉行尾括号翻译作为原文。
    - 翻译：优先用 sub_lrc（带时间戳的翻译歌词），缺失时回退到
      raw_lrc 括号里拆出来的翻译。
    - include_translation=True 时，每句翻译单独占一行、与原文使用同一
      时间戳（播放器会把两行同时显示）；False 时只保留原文。
    - 不再输出括号内翻译，也不再在末尾重复追加「=== 翻译歌词 ===」整段。
    """
    raw_meta, raw_entries = parse_lrc(raw_lrc)
    clean_meta, clean_entries = parse_lrc(clean_lrc)
    _, sub_entries = parse_lrc(sub_lrc)

    # 从 qijieya 原始歌词中拆出括号翻译，并得到去掉翻译的原文
    paren_tr = {}
    stripped_entries = []
    for ms, tag, text in raw_entries:
        if text:
            orig, trans = split_bracket_translation(text)
            if trans:
                paren_tr.setdefault(ms, trans)
                text = orig
        stripped_entries.append((ms, tag, text))

    originals = clean_entries if clean_entries else stripped_entries
    if not originals:
        plain = (raw_lrc or '').replace('\r\n', '\n').strip()
        return plain + '\n' if plain else ''

    orig_keys = sorted({ms for ms, _, _ in originals})
    orig_key_set = set(orig_keys)

    def match_ts(ms):
        """把翻译的时间戳对齐到最近的原文时间戳（容忍几毫秒误差）。"""
        if ms in orig_key_set:
            return ms
        near = [k for k in orig_keys if abs(k - ms) <= 100]
        return min(near, key=lambda k: abs(k - ms)) if len(near) == 1 else None

    # 翻译表：sub_lyric 优先，同一时间点再用括号翻译兜底
    tr_map = {}
    for ms, _tag, text in sub_entries:
        t = (text or '').strip()
        if not t:
            continue
        key = match_ts(ms)
        if key is not None:
            tr_map.setdefault(key, t)
    for ms, t in paren_tr.items():
        key = match_ts(ms)
        if key is not None:
            tr_map.setdefault(key, t.strip())

    meta = raw_meta or clean_meta
    out = list(meta)
    for ms, tag, text in originals:
        out.append(f'{tag}{text}' if text else tag)
        if not include_translation:
            continue
        tr = tr_map.get(ms, '')
        if not tr or _norm_text(tr) == _norm_text(text):
            continue
        out.append(f'{tag}{tr}')
    return '\n'.join(out) + '\n'


class NeteaseDownloader:
    API_BASE = "https://api.qijieya.cn/meting/"
    # 专辑名 / 翻译歌词 / 封面备用图：qijieya 不提供这几个字段，用 paugram 补充（尽力而为）
    META_SUPPLEMENT = "https://api.paugram.com/netease/"

    def __init__(self, output_dir="downloads", max_workers=3,
                 quality="128k", write_metadata=True, include_sub_lyric=True):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.max_workers = max_workers
        self.quality = quality
        self.write_metadata = write_metadata
        self.include_sub_lyric = include_sub_lyric
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': UA})
        self.last_error = None

    # ---------------- 工具方法 ----------------
    @staticmethod
    def extract_song_id(text):
        """从数字ID / 各种链接中提取歌曲ID"""
        text = (text or '').strip()
        if not text:
            return None
        if text.isdigit():
            return text
        patterns = [
            r'music\.163\.com.*[?&]id=(\d+)',
            r'music\.163\.com.*song/(\d+)',
            r'y\.music\.163\.com.*[/=](\d+)',
        ]
        for p in patterns:
            m = re.search(p, text)
            if m:
                return m.group(1)
        try:
            q = parse_qs(urlparse(text).query)
            if 'id' in q:
                return q['id'][0]
        except Exception:
            pass
        return None

    @staticmethod
    def sanitize_filename(name):
        name = re.sub(r'[\\/:*?"<>|\r\n\t]', '_', str(name))
        name = name.strip('. ')
        return name[:180] or 'unknown'

    @staticmethod
    def _ext_from_url(url, allowed, default):
        try:
            path = urlparse(url).path.lower()
            for ext in allowed:
                if path.endswith(ext):
                    return ext
        except Exception:
            pass
        return default

    # ---------------- 内容识别 ----------------
    @staticmethod
    def sniff_audio(path):
        """识别文件是否为真实音频，返回格式名；不是音频返回 None"""
        try:
            with open(path, 'rb') as f:
                head = f.read(64)
        except Exception:
            return None
        if len(head) < 12:
            return None
        if head[:3] == b'ID3':
            return 'mp3'
        if head[:4] == b'fLaC':
            return 'flac'
        if head[:4] == b'OggS':
            return 'ogg'
        if head[4:8] == b'ftyp':
            return 'm4a'
        if head[:4] == b'RIFF' and head[8:12] == b'WAVE':
            return 'wav'
        # MPEG 帧同步 FFEx / FFFx
        if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
            return 'mp3'
        return None

    @staticmethod
    def _sniff_image(path):
        """按魔数识别图片格式，返回扩展名（.png/.jpg/.gif/.webp），失败返回 None"""
        try:
            with open(path, 'rb') as f:
                head = f.read(16)
        except Exception:
            return None
        if head[:8] == b'\x89PNG\r\n\x1a\n':
            return '.png'
        if head[:2] == b'\xff\xd8':
            return '.jpg'
        if head[:6] in (b'GIF87a', b'GIF89a'):
            return '.gif'
        if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
            return '.webp'
        return None

    @staticmethod
    def sniff_non_audio(path):
        """判断下到的到底是什么（HTML/JSON 等错误内容），是音频则返回 None"""
        try:
            with open(path, 'rb') as f:
                head = f.read(400)
        except Exception:
            return None
        low = head.lower().lstrip()
        if low.startswith(b'<!doctype html') or low.startswith(b'<html') \
                or low.startswith(b'<head') or low.startswith(b'<script') \
                or b'<title>' in low[:300]:
            return 'HTML 错误页'
        if low[:1] in (b'{', b'['):
            return 'JSON 错误信息'
        if low.startswith(b'<!doctype') or low.startswith(b'<\x3fxml'):
            return 'XML/HTML 文档'
        return '未知非音频内容'

    # ---------------- 网络 ----------------
    def fetch_song_info(self, song_id):
        """通过祈杰 Meting-API 获取歌曲信息 + 歌词文本。

        返回 info dict：
          title / artist / album / link(音频直链) / cover(qijieya封面)
          cover_fallback(备用封面) / lyric(qijieya原始LRC) /
          clean_lyric(paugram无括号原文) / sub_lyric(翻译歌词)
        获取失败返回 None。
        """
        try:
            resp = self.session.get(self.API_BASE,
                                    params={'type': 'song', 'id': song_id},
                                    timeout=30)
            resp.raise_for_status()
            data = resp.json()
            item = data[0] if isinstance(data, list) and data else None
            if not item or not item.get('name'):
                return None
        except Exception as e:
            print(f"  ✗ 获取歌曲 {song_id} 信息失败: {e}")
            return None

        info = {
            'id': song_id,
            'title': item.get('name') or '未知',
            'artist': item.get('artist') or '未知',
            'album': '未知专辑',
            'link': item.get('url') or '',
            'cover': item.get('pic') or '',
            'cover_fallback': '',
            'lyric': '',
            'clean_lyric': '',
            'sub_lyric': '',
            'source': 'qijieya',
        }

        # 歌词文本
        try:
            r = self.session.get(self.API_BASE,
                                 params={'type': 'lrc', 'id': song_id},
                                 timeout=20)
            if r.ok:
                info['lyric'] = r.text or ''
        except Exception:
            pass

        # 补充：专辑名 / 翻译歌词 / 备用封面（qijieya 没有这些字段，失败不影响下载）
        try:
            r = self.session.get(self.META_SUPPLEMENT,
                                 params={'id': song_id}, timeout=10)
            d = r.json() or {}
            if d.get('album'):
                info['album'] = d['album']
            if d.get('lyric'):
                info['clean_lyric'] = d['lyric']
            if d.get('sub_lyric'):
                info['sub_lyric'] = d['sub_lyric']
            if d.get('cover'):
                info['cover_fallback'] = d['cover']
        except Exception:
            pass

        return info

    def resolve_audio_url(self, song_id, fallback=None):
        """构建 Meting-API 音频直链接口地址（流式直下，无跳转）。

        返回 (url, quality, err)。实际能否拿到音频由下载时的文件头嗅探把关，
        这里 err 恒为 None。
        """
        br = QUALITY_MAP.get(self.quality, '320')
        url = f"{self.API_BASE}?type=url&id={song_id}&br={br}"
        return url, self.quality, None

    def download_file(self, url, filepath, desc, progress_cb=None, chunk=65536,
                      expect_audio=False):
        self.last_error = None
        if not url:
            self.last_error = f'{desc}地址为空（未登录/无版权）'
            print(f"  ✗ {self.last_error}")
            return False
        tmp = Path(str(filepath) + '.part')
        try:
            with self.session.get(url, timeout=60, stream=True) as resp:
                resp.raise_for_status()
                ctype = (resp.headers.get('Content-Type') or '').lower()
                # 网易对无版权/VIP 歌曲返回 text/html 错误页，直接拦下
                if expect_audio and 'text/html' in ctype:
                    self.last_error = '服务器返回网页而非音频（无版权或需要VIP）'
                    print(f"  ✗ {desc} {self.last_error}")
                    return False
                total = int(resp.headers.get('Content-Length') or 0)
                done = 0
                filepath.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp, 'wb') as f:
                    for piece in resp.iter_content(chunk):
                        if not piece:
                            continue
                        f.write(piece)
                        done += len(piece)
                        if progress_cb and total:
                            progress_cb(done * 100 // total)
            # 落盘后再校验真实格式
            if expect_audio:
                if not self.sniff_audio(tmp):
                    what = self.sniff_non_audio(tmp) or '未知内容'
                    self.last_error = f'下载到的是{what}，不是音频（无版权或需要VIP）'
                    print(f"  ✗ {desc} {self.last_error}")
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                    return False
            tmp.replace(filepath)
            print(f"  ✓ {desc} 下载完成 ({filepath.stat().st_size/1024:.1f} KB): {filepath.name}")
            return True
        except Exception as e:
            print(f"  ✗ {desc} 下载失败: {e}")
            try:
                tmp.unlink()
            except Exception:
                pass
            return False

    # ---------------- 元数据写入 ----------------
    def _write_metadata(self, audio_path, info, cover_bytes, cover_mime, lyric_text):
        """将标题/歌手/专辑/封面/歌词写入音频文件"""
        try:
            from mutagen.id3 import (ID3, ID3NoHeaderError, TIT2, TPE1, TALB,
                                     APIC, USLT)
            from mutagen.flac import FLAC, Picture
            from mutagen.mp4 import MP4, MP4Cover
        except ImportError:
            return False, '未安装 mutagen'

        suffix = audio_path.suffix.lower()
        title = info.get('title', '')
        artist = info.get('artist', '')
        album = info.get('album', '')

        try:
            if suffix == '.mp3':
                try:
                    tags = ID3(str(audio_path))
                except ID3NoHeaderError:
                    tags = ID3()
                if title:
                    tags.add(TIT2(encoding=3, text=title))
                if artist:
                    tags.add(TPE1(encoding=3, text=artist))
                if album:
                    tags.add(TALB(encoding=3, text=album))
                if cover_bytes:
                    tags.add(APIC(encoding=3, mime=cover_mime, type=3,
                                  desc='Cover', data=cover_bytes))
                if lyric_text:
                    tags.add(USLT(encoding=3, lang='chi', desc='', text=lyric_text))
                tags.save(str(audio_path))

            elif suffix == '.flac':
                audio = FLAC(str(audio_path))
                if title:
                    audio['title'] = title
                if artist:
                    audio['artist'] = artist
                if album:
                    audio['album'] = album
                if lyric_text:
                    audio['lyrics'] = lyric_text
                if cover_bytes:
                    pic = Picture()
                    pic.type = 3
                    pic.mime = cover_mime
                    pic.desc = 'Cover'
                    pic.data = cover_bytes
                    audio.clear_pictures()
                    audio.add_picture(pic)
                audio.save()

            elif suffix in ('.m4a', '.mp4', '.aac'):
                audio = MP4(str(audio_path))
                if title:
                    audio['\xa9nam'] = [title]
                if artist:
                    audio['\xa9ART'] = [artist]
                if album:
                    audio['\xa9alb'] = [album]
                if lyric_text:
                    audio['\xa9lyr'] = [lyric_text]
                if cover_bytes:
                    fmt = MP4Cover.FORMAT_PNG if 'png' in cover_mime else MP4Cover.FORMAT_JPEG
                    audio['covr'] = [MP4Cover(cover_bytes, imageformat=fmt)]
                audio.save()

            else:
                return False, f'不支持的类型 {suffix}'
            return True, None
        except Exception as e:
            return False, str(e)

    # ---------------- 单曲处理 ----------------
    def process_song(self, song_id, status_cb=None, overwrite=False):
        def st(text):
            if status_cb:
                try:
                    status_cb(text)
                except Exception:
                    pass

        result = {'song_id': song_id, 'success': False, 'folder': None,
                  'error': None, 'title': '', 'artist': '', 'quality': ''}

        st('获取信息')
        info = self.fetch_song_info(song_id)
        if not info:
            result['error'] = '获取歌曲信息失败'
            return result

        title = info.get('title') or '未知'
        artist = info.get('artist') or '未知'
        album = info.get('album') or '未知专辑'
        result['title'], result['artist'] = title, artist

        base = f"{self.sanitize_filename(title)} - {self.sanitize_filename(artist)}"
        folder = self.output_dir / self.sanitize_filename(f"{base} [{song_id}]")
        folder.mkdir(parents=True, exist_ok=True)

        # 解析音频地址
        st('解析音质')
        audio_url, used_quality, resolve_err = self.resolve_audio_url(
            song_id, info.get('link'))
        result['quality'] = used_quality

        # 已有音频扫描：URL 无扩展名，下载后按嗅探结果定扩展名，
        # 所以这里按 base.* 找所有音频后缀
        def _find_audio():
            for p in sorted(folder.glob(base + '.*')):
                if p.suffix.lower() in AUDIO_EXTS and self.sniff_audio(p):
                    return p
            return None

        music_path = _find_audio()
        audio_ok = True
        audio_err = None
        if music_path and not overwrite:
            st('音乐已存在')
        else:
            # 先用预估扩展名落地，下载完按真实格式纠正
            est_ext = '.flac' if self.quality == 'flac' else '.mp3'
            target = folder / f"{base}{est_ext}"
            st('下载音乐 0%')
            ok = self.download_file(
                audio_url, target, '音乐', expect_audio=True,
                progress_cb=lambda p: st(f'下载音乐 {p}%'))
            if ok:
                # 嗅探真实格式，扩展名不对就改名（如 br=2000 下到 flac）
                fmt = self.sniff_audio(target)
                want = f'.{fmt}' if fmt in ('mp3', 'flac', 'ogg', 'm4a', 'wav') \
                    else target.suffix
                if want != target.suffix:
                    renamed = target.with_suffix(want)
                    if not renamed.exists():
                        try:
                            target.rename(renamed)
                            target = renamed
                        except Exception:
                            pass
                music_path = target
            else:
                # 已有坏文件先清掉，避免残留
                if target.exists() and not self.sniff_audio(target):
                    try:
                        target.unlink()
                    except Exception:
                        pass
                audio_ok = False
                audio_err = resolve_err or self.last_error or '音乐下载失败'
                # 音频拿不到，但封面/歌词仍可用，继续保存给用户

        # 封面：先找已有的，再下 qijieya 的 pic，404 时用备用源
        def _find_cover():
            for p in sorted(folder.glob(base + '.*')):
                if p.suffix.lower() in IMAGE_EXTS and p.stat().st_size > 0:
                    return p
            return None

        cover_path = _find_cover()
        if cover_path:
            st('封面已存在')
        else:
            st('下载封面')
            cover_path = None
            for url, tag in ((info.get('cover') or '', '封面'),
                             (info.get('cover_fallback') or '', '封面(备用)')):
                if not url:
                    continue
                tmp_cover = folder / f"{base}.jpg"
                if self.download_file(url, tmp_cover, tag):
                    # 图片魔数定真实扩展名（接口可能返回 PNG 却标 image/jpg）
                    fmt = self._sniff_image(tmp_cover)
                    want = fmt or '.jpg'
                    if want != tmp_cover.suffix:
                        renamed = tmp_cover.with_suffix(want)
                        if not renamed.exists():
                            try:
                                tmp_cover.rename(renamed)
                                tmp_cover = renamed
                            except Exception:
                                pass
                    cover_path = tmp_cover
                    break

        # 歌词：原文不带括号翻译；翻译另起一行、同时间戳；不再重复附加翻译段
        lyric_text = build_bilingual_lyric(
            info.get('lyric') or '',
            info.get('clean_lyric') or '',
            info.get('sub_lyric') or '',
            include_translation=self.include_sub_lyric,
        )

        lyric_path = folder / f"{base}.lrc"
        st('保存歌词')
        try:
            with open(lyric_path, 'w', encoding='utf-8') as f:
                f.write(lyric_text)
        except Exception as e:
            if audio_ok:
                result['error'] = f'歌词保存失败: {e}'
                return result
            audio_err = f'{audio_err}；歌词保存失败: {e}'

        # 元数据（没有音频文件时跳过）
        if self.write_metadata and audio_ok and self.sniff_audio(music_path):
            st('写入元数据')
            cover_bytes, cover_mime = None, 'image/jpeg'
            if cover_path and cover_path.exists():
                try:
                    cover_bytes = cover_path.read_bytes()
                    # 按字节魔数定 mime，不信扩展名
                    if cover_bytes[:8] == b'\x89PNG\r\n\x1a\n':
                        cover_mime = 'image/png'
                    elif cover_bytes[:6] in (b'GIF87a', b'GIF89a'):
                        cover_mime = 'image/gif'
                    elif cover_bytes[:4] == b'RIFF' and cover_bytes[8:12] == b'WEBP':
                        cover_mime = 'image/webp'
                    else:
                        cover_mime = 'image/jpeg'
                except Exception:
                    cover_bytes = None
            ok, err = self._write_metadata(music_path, info, cover_bytes,
                                           cover_mime, lyric_text)
            if not ok:
                print(f"  ⚠ 元数据写入跳过: {err}")

        # 原始信息备份
        try:
            with open(folder / f"{base}.info.json", 'w', encoding='utf-8') as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

        result['success'] = audio_ok
        result['folder'] = str(folder)
        if audio_ok:
            st('完成')
        else:
            result['error'] = audio_err
            st('仅封面/歌词')
        return result

    # ---------------- 批量 ----------------
    def download_batch(self, inputs):
        song_ids = []
        for inp in inputs:
            sid = self.extract_song_id(inp)
            if sid:
                song_ids.append(sid)
            else:
                print(f"⚠ 无法解析: {inp}")
        song_ids = list(dict.fromkeys(song_ids))
        if not song_ids:
            print("没有有效的歌曲ID")
            return []

        print(f"\n准备下载 {len(song_ids)} 首歌曲...")
        print("=" * 50)
        results = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futs = {ex.submit(self.process_song, sid): sid for sid in song_ids}
            for fut in as_completed(futs):
                r = fut.result()
                results.append(r)
                if r['success']:
                    print(f"  ✅ 完成: {r['title']} - {r['artist']} [{r['quality']}]")
                else:
                    extra = '（封面/歌词已保存）' if r.get('folder') else ''
                    print(f"  ❌ 失败: {r['song_id']} - {r['error']}{extra}")
                print("-" * 30)

        ok = sum(1 for r in results if r['success'])
        print(f"\n{'='*50}\n下载完成: 成功 {ok}/{len(results)}")
        print(f"文件保存在: {self.output_dir.absolute()}")
        return results

    # ---------------- 清理坏文件 ----------------
    def cleanup_broken(self):
        """扫描输出目录，删掉下成 HTML/错误页的假音频文件"""
        removed, kept = [], 0
        for p in sorted(self.output_dir.rglob('*')):
            if not p.is_file() or p.suffix.lower() not in AUDIO_EXTS:
                continue
            if self.sniff_audio(p):
                kept += 1
                continue
            what = self.sniff_non_audio(p) or '未知内容'
            try:
                p.unlink()
                removed.append((str(p), what))
            except Exception as e:
                print(f"  ✗ 删除失败 {p}: {e}")
        for path, what in removed:
            print(f"  🗑 已删除坏文件（{what}）: {path}")
        print(f"清理完成：删除 {len(removed)} 个坏文件，保留 {kept} 个正常音频")
        return removed


def main():
    parser = argparse.ArgumentParser(
        description='网易云音乐批量下载工具 - 音乐/封面/歌词',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python netease_downloader.py 517567145
  python netease_downloader.py -f songs.txt -o ./music -j 5
  python netease_downloader.py --quality 320k 517567145
""")
    parser.add_argument('inputs', nargs='*', help='歌曲ID或网易云链接')
    parser.add_argument('-f', '--file', help='从文件读取（每行一个）')
    parser.add_argument('-o', '--output', default='downloads', help='输出目录')
    parser.add_argument('-j', '--jobs', type=int, default=3, help='并发数（默认3）')
    parser.add_argument('-q', '--quality', default='128k',
                        choices=['128k', '192k', '320k', 'flac'], help='音质')
    parser.add_argument('--no-metadata', action='store_true', help='不写入音频元数据')
    parser.add_argument('--no-sub-lyric', action='store_true',
                        help='不输出翻译歌词，只保留原文（原文同样不带括号翻译）')
    parser.add_argument('--cleanup', action='store_true',
                        help='清理下载目录中下成网页的坏音频文件')
    args = parser.parse_args()

    dl = NeteaseDownloader(
        output_dir=args.output,
        max_workers=args.jobs,
        quality=args.quality,
        write_metadata=not args.no_metadata,
        include_sub_lyric=not args.no_sub_lyric,
    )

    if args.cleanup:
        dl.cleanup_broken()
        return

    inputs = list(args.inputs)
    if args.file:
        with open(args.file, 'r', encoding='utf-8') as f:
            inputs.extend(l.strip() for l in f if l.strip())
    if not inputs:
        parser.print_help()
        return

    dl.download_batch(inputs)


if __name__ == '__main__':
    main()
