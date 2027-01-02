#!/usr/bin/env python3
"""
网易云音乐下载工具 - 核心模块
基于 https://api.qijieya.cn/meting/ 祈杰 Meting-API（支持解析网易云 VIP 歌曲）

功能：
- 批量下载（多线程）
- 音乐 / 封面 / 歌词 统一文件名，每首歌一个文件夹
- 音质选择（128k / 192k / 320k / FLAC无损）
- MV 下载：歌曲可同时下载官方 MV（MP4），也可只下载 MV + 封面；
   MV 文件名默认带 _mv 后缀（可关），避免和歌曲/歌词混淆
- 可将封面、歌词、标题、歌手、专辑写入音频元数据（需 mutagen）
- 歌词全部来自网易云原生接口：双语 .lrc + 拼音/罗马音 .拼音.lrc + 逐字 .yrc（有则保存）

MV 接口（网易云音乐，全部需要 Referer: https://music.163.com/）：
  /api/cloudsearch/pc  type=1004 搜索 MV；type=1 搜索歌曲（含 mv 字段）
  /api/mv/detail?id=MV_ID        MV 详情 + brs（240/480/720/1080 -> MP4 直链）
  /api/v3/song/detail?c=[{"id":歌曲ID}]  歌曲详情，mv 字段为官方 MV ID（0 表示没有）
  /api/song/lyric?id=歌曲ID&lv=1&kv=1&tv=-1&rv=1  歌词：原文 lrc / 翻译 tlyric / 拼音 romalrc
  /api/song/lyric/v1?...&yrc=1    逐字歌词 yrc（JSON 行与逐字行混合）

Meting-API（全部 GET，UTF-8）：
  type=song    单曲信息 -> [{name, artist, url, pic, lrc}]
  type=url     音频直链（br: 2000=FLAC / 320 / 192 / 128，流式直下）
  type=pic     封面图（id 用 song 返回的 pic 链接里的图片ID，cover: 300/500）
  type=lrc     LRC 歌词文本（原生歌词接口失败时的兜底）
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
MV_EXTS = ('.mp4',)
MV_QUALITY_CHOICES = ('best', '1080', '720', '480', '240')
_NETEASE_HEADERS = {
    'User-Agent': UA,
    'Referer': 'https://music.163.com/',
}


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

    - 原文：优先用 clean_lrc（干净原文，不含括号翻译）；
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

    # 从原始歌词中拆出括号翻译，并得到去掉翻译的原文（兜底来源原文可能带行尾括号）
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


def yrc_to_text(yrc):
    """逐字歌词 yrc -> 可读文本。

    yrc 是混合行格式：
      - JSON 行（元数据行，如作词/作曲）：{"t":0,"c":[{"tx":"作词: "},...]}
      - 逐字行（网易逐字时间格式）：[起始ms,时长ms](字起,字长,0)字...
    JSON 行转成 [00:00.000]文字；逐字行原样保留（保留逐字时间信息）。
    """
    out = []
    for line in (yrc or '').splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('{'):
            try:
                j = json.loads(line)
                txt = ''.join((seg.get('tx') or '') for seg in (j.get('c') or []))
                if txt:
                    out.append(f'[00:00.000]{txt}')
                continue
            except Exception:
                pass
        out.append(line)
    return ('\n'.join(out) + '\n') if out else ''


class NeteaseDownloader:
    API_BASE = "https://api.qijieya.cn/meting/"
    # 歌词（原文/翻译/拼音/逐字）与专辑名、备用封面：全部走网易云原生接口，不依赖第三方
    LYRIC_API = "https://music.163.com/api/song/lyric"       # 原文 + 翻译 + 拼音/罗马音（纯 LRC）
    LYRIC_V1_API = "https://music.163.com/api/song/lyric/v1"  # 逐字歌词 yrc

    MV_DETAIL_API = "https://music.163.com/api/mv/detail"
    MV_SEARCH_API = "https://music.163.com/api/cloudsearch/pc"
    SONG_DETAIL_V3_API = "https://music.163.com/api/v3/song/detail"
    # 备用音源：网易云原生播放接口（免费歌直取）与外链（免费歌可用）
    PLAYER_URL_API = "https://music.163.com/api/song/enhance/player/url"
    OUTER_URL_TPL = "https://music.163.com/song/media/outer/url?id={id}.mp3"

    def __init__(self, output_dir="downloads", max_workers=3,
                 quality="128k", write_metadata=True, include_sub_lyric=True,
                 download_mv=False, mv_quality="best", mv_suffix="_mv"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.max_workers = max_workers
        self.quality = quality
        self.write_metadata = write_metadata
        self.include_sub_lyric = include_sub_lyric
        self.download_mv = bool(download_mv)
        self.mv_quality = mv_quality if mv_quality in MV_QUALITY_CHOICES else 'best'
        # MV 文件名后缀（默认 _mv）：MV 视频/封面/info 与歌曲三件套区分；
        # 传 '' 可关闭，回到与音乐同名的老行为
        self.mv_suffix = mv_suffix if isinstance(mv_suffix, str) else '_mv'
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': UA})
        self.last_error = None
        # 可选的取消事件（threading.Event）：置位后大文件（MV）会尽快停止并清理 .part
        self.cancel_event = None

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
    def extract_mv_id(text):
        """从数字MV ID / 网易云 MV 链接中提取 MV ID。

        支持：
          - 纯数字（MV 模式下手动输入时按 MV ID 理解）
          - https://music.163.com/mv?id=5436706
          - https://music.163.com/#/mv?id=5436706
          - https://music.163.com/mv/5436706
          - https://y.music.163.com/m/mv?id=5436706
        普通歌曲链接返回 None（避免把歌曲 ID 当成 MV ID）。
        """
        text = (text or '').strip()
        if not text:
            return None
        if text.isdigit():
            return text
        patterns = [
            r'music\.163\.com[^\s]*?/mv/(\d+)',
            r'music\.163\.com[^\s]*?/mv(?:[/?#][^\s]*?)?[?&]id=(\d+)',
        ]
        for p in patterns:
            m = re.search(p, text)
            if m:
                return m.group(1)
        return None

    @staticmethod
    def is_mv_link(text):
        """文本看起来是不是网易云 MV 链接"""
        return bool(re.search(r'(?:music\.163\.com|y\.music\.163\.com)[^\s]*?/mv(?:[/?#]|$)', text or ''))

    @staticmethod
    def sanitize_filename(name):
        name = re.sub(r'[\\/:*?"<>|\r\n\t]', '_', str(name))
        name = name.strip('. ')
        return name[:180] or 'unknown'

    @staticmethod
    def _fmt_ms(ms):
        try:
            s = max(0, int(int(ms) / 1000))
        except Exception:
            return '—'
        return f"{s // 60}:{s % 60:02d}"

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
    def sniff_video(path):
        """识别是否为 MP4 视频（ftyp + moov 内含 vide 视频轨）；不是视频返回 None。

        纯音频 .m4a（只有 soun 轨）不会被误判为 MV。
        """
        try:
            total = os.path.getsize(path)
            with open(path, 'rb') as f:
                head = f.read(12)
                if len(head) < 12 or head[4:8] != b'ftyp':
                    return None
                pos = 0
                moov = None
                while pos + 8 <= total:
                    f.seek(pos)
                    hdr = f.read(16)
                    if len(hdr) < 8:
                        break
                    size = int.from_bytes(hdr[:4], 'big')
                    typ = hdr[4:8]
                    hdr_len = 8
                    if size == 1:
                        if len(hdr) < 16:
                            break
                        size = int.from_bytes(hdr[8:16], 'big')
                        hdr_len = 16
                    elif size == 0:
                        size = total - pos
                    if size < hdr_len:
                        break
                    if typ == b'moov':
                        f.seek(pos + hdr_len)
                        moov = f.read(size - hdr_len)
                        break
                    pos += size
                if not moov:
                    return None
                # hdlr 负载：version/flags(4) + pre_defined(4) + handler_type(4)
                idx = 0
                while True:
                    i = moov.find(b'hdlr', idx)
                    if i < 0:
                        break
                    if i + 16 <= len(moov) and moov[i + 12:i + 16] == b'vide':
                        return 'mp4'
                    idx = i + 4
        except Exception:
            return None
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
    def _fetch_native_lyric(self, song_id):
        """网易云原生歌词接口：原文 / 翻译 / 拼音（romalrc）/ 逐字（yrc）。

        返回 {'lyric', 'sub_lyric', 'pinyin_lyric', 'yrc'}，取不到的字段为空串（尽力而为）。
        """
        out = {'lyric': '', 'sub_lyric': '', 'pinyin_lyric': '', 'yrc': ''}
        # 普通 LRC：tv=-1 取全部翻译版本，rv=1 取罗马音/拼音（romalrc）
        try:
            d = self._netease_get_json(
                self.LYRIC_API,
                params={'id': song_id, 'lv': 1, 'kv': 1, 'tv': -1, 'rv': 1},
                timeout=15) or {}
            out['lyric'] = ((d.get('lrc') or {}).get('lyric')) or ''
            out['sub_lyric'] = ((d.get('tlyric') or {}).get('lyric')) or ''
            out['pinyin_lyric'] = ((d.get('romalrc') or {}).get('lyric')) or ''
        except Exception:
            pass
        # 逐字歌词（yrc）：v1 接口 + yrc=1
        try:
            d = self._netease_get_json(
                self.LYRIC_V1_API,
                params={'id': song_id, 'lv': 1, 'kv': 1, 'tv': -1,
                        'rv': 1, 'yv': 1, 'yrc': 1},
                timeout=15) or {}
            out['yrc'] = ((d.get('yrc') or {}).get('lyric')) or ''
        except Exception:
            pass
        return out

    @staticmethod
    def parse_api_json(text):
        """解析可能被 PHP Deprecated 警告污染的 JSON。

        祈杰 Meting-API 服务端升级 PHP 后，部分接口会在 JSON 正文前打印
        `<br /><b>Deprecated</b>...` 警告，直接 resp.json()/json.loads 会失败
        （下载列表里表现为「获取歌曲信息失败」）。这里从第一个 [ 或 { 起
        用 raw_decode 解析，容忍尾部多余内容。
        """
        if isinstance(text, (bytes, bytearray)):
            text = bytes(text).decode('utf-8', 'replace')
        text = text or ''
        try:
            return json.loads(text)
        except Exception:
            pass
        positions = [i for i in (text.find('['), text.find('{')) if i >= 0]
        if not positions:
            raise ValueError('响应中没有 JSON')
        return json.JSONDecoder().raw_decode(text[min(positions):])[0]

    def fetch_song_info(self, song_id):
        """祈杰 Meting-API 取歌曲信息，歌词/专辑/备用封面取自网易云原生接口。

        返回 info dict：
          title / artist / album / link(音频直链) / cover(qijieya封面)
          cover_fallback(备用封面，v3详情) / lyric(原生原文LRC) /
          sub_lyric(翻译tlyric) / pinyin_lyric(拼音romalrc) / yrc(逐字歌词)
        获取失败返回 None。
        """
        try:
            resp = self.session.get(self.API_BASE,
                                    params={'type': 'song', 'id': song_id},
                                    timeout=30)
            resp.raise_for_status()
            data = self.parse_api_json(resp.text)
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
            'pinyin_lyric': '',
            'yrc': '',
            'source': 'qijieya',
        }

        # 歌词：网易云原生接口（原文 + 翻译 + 拼音/罗马音 + 逐字），不依赖第三方
        native = self._fetch_native_lyric(song_id)
        info['lyric'] = native['lyric']
        info['sub_lyric'] = native['sub_lyric']
        info['pinyin_lyric'] = native['pinyin_lyric']
        info['yrc'] = native['yrc']

        # 原生歌词为空（个别歌曲）时兜底回祈杰歌词接口
        if not info['lyric']:
            try:
                r = self.session.get(self.API_BASE,
                                     params={'type': 'lrc', 'id': song_id},
                                     timeout=20)
                if r.ok:
                    txt = r.text or ''
                    # 服务端可能在 LRC 前打印 PHP 警告，只取第一个时间标签起的内容
                    if txt.lstrip().startswith('<'):
                        i = txt.find('[')
                        if i > 0:
                            txt = txt[i:]
                    info['lyric'] = txt
            except Exception:
                pass

        # 专辑名 / 备用封面：网易云歌曲详情 v3（失败不影响下载）
        try:
            data = self._netease_get_json(
                self.SONG_DETAIL_V3_API,
                params={'c': json.dumps([{'id': int(song_id)}])}, timeout=15)
            for s in (data.get('songs') or []):
                if str(s.get('id')) == str(song_id):
                    al = s.get('al') or s.get('album') or {}
                    if al.get('name'):
                        info['album'] = al['name']
                    if al.get('picUrl'):
                        info['cover_fallback'] = al['picUrl']
                    break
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

    def audio_fallbacks(self, song_id):
        """主音源（祈杰 type=url）失败后的备用音源列表 [(url, 标签)]。

        备用1：网易云原生 player/url（免费歌可直取；VIP/无版权返回 null 跳过）；
        备用2：网易云外链 outer/url（免费歌可用，受限歌曲404）。
        """
        out = []
        try:
            ids = json.dumps([int(song_id)])
            br = QUALITY_MAP.get(self.quality, '320')
            native_br = {'2000': 999000, '320': 320000,
                         '192': 192000, '128': 128000}.get(br, 128000)
            data = self._netease_get_json(
                self.PLAYER_URL_API,
                params={'ids': ids, 'br': native_br}, timeout=15) or {}
            it = (data.get('data') or [None])[0] or {}
            if it.get('url'):
                out.append((it['url'], '音乐(备用源)'))
        except Exception:
            pass
        out.append((self.OUTER_URL_TPL.format(id=song_id), '音乐(外链)'))
        return out

    # ---------------- MV（网易云官方接口） ----------------
    @classmethod
    def _netease_get_json(cls, url, params=None, timeout=20):
        """带 Referer 的网易云 GET，返回解析后的 JSON；失败抛异常（无状态，可当静态工具用）"""
        resp = requests.get(url, params=params, headers=dict(_NETEASE_HEADERS), timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    @classmethod
    def search_mv(cls, keyword, limit=30, offset=0, return_total=False):
        """搜索 MV，返回列表：id/title/artist/cover/duration(ms)/play_count/desc/publish_time

        offset 分页：第 page 页传 offset=(page-1)*limit，每页 limit 条。
        return_total=True 时返回 (列表, mvCount 总数)，便于翻页栏显示总页数。
        """
        keyword = (keyword or '').strip()
        if not keyword:
            return ([], 0) if return_total else []
        data = cls._netease_get_json(
            cls.MV_SEARCH_API,
            params={'s': keyword, 'type': 1004, 'limit': limit, 'offset': int(offset or 0)},
            timeout=20)
        if data.get('code') != 200:
            raise RuntimeError(data.get('message') or f"接口返回 code={data.get('code')}")
        res = data.get('result') or {}
        mvs = res.get('mvs') or []
        total = res.get('mvCount') or 0
        out = []
        for m in mvs:
            artists = m.get('artists') or []
            artist = m.get('artistName') or ', '.join(
                a.get('name', '') for a in artists if a.get('name')) or '未知'
            out.append({
                'id': str(m.get('id')),
                'title': m.get('name') or '未知',
                'artist': artist,
                'cover': m.get('cover') or '',
                'duration': m.get('duration') or 0,
                'play_count': m.get('playCount') or 0,
                'desc': m.get('desc') or m.get('briefDesc') or '',
                'publish_time': m.get('publishTime') or '',
            })
        return (out, total) if return_total else out

    @classmethod
    def fetch_mv_detail(cls, mv_id):
        """获取 MV 详情（含各清晰度 MP4 地址）。失败抛 RuntimeError。"""
        try:
            data = cls._netease_get_json(cls.MV_DETAIL_API, params={'id': mv_id}, timeout=20)
        except Exception as e:
            raise RuntimeError(f'获取 MV 详情失败: {e}')
        if data.get('code') != 200 or not data.get('data'):
            raise RuntimeError(f"MV {mv_id} 不存在或已下架（code={data.get('code')}）")
        d = data['data']
        brs = {str(k): v for k, v in (d.get('brs') or {}).items() if v}
        artists = d.get('artists') or []
        artist = d.get('artistName') or ', '.join(
            a.get('name', '') for a in artists if a.get('name')) or '未知'
        return {
            'id': str(d.get('id') or mv_id),
            'title': d.get('name') or '未知',
            'artist': artist,
            'cover': d.get('cover') or '',
            'duration': d.get('duration') or 0,
            'play_count': d.get('playCount') or 0,
            'desc': d.get('desc') or d.get('briefDesc') or '',
            'publish_time': d.get('publishTime') or '',
            'brs': brs,
        }

    @staticmethod
    def resolve_mv_url(brs, preferred='best'):
        """按偏好选清晰度，返回 (清晰度, 地址)。偏好不存在时自动降/升到可用清晰度。

        preferred: 'best'（默认，取最高清晰度）或 '1080'/'720'/'480'/'240'。
        """
        preferred = preferred or 'best'
        avail = {}
        for k, v in (brs or {}).items():
            if not v:
                continue
            try:
                avail[int(k)] = str(v)
            except Exception:
                continue
        if not avail:
            return None, None
        levels = sorted(avail.keys(), reverse=True)
        if preferred == 'best':
            return str(levels[0]), avail[levels[0]]
        try:
            want = int(preferred)
        except Exception:
            want = levels[0]
        if want in avail:
            return str(want), avail[want]
        # 优先向下取最接近的一档，其次向上
        lower = [lv for lv in levels if lv < want]
        chosen = max(lower) if lower else min(levels)
        return str(chosen), avail[chosen]

    @classmethod
    def find_song_mv_id(cls, song_id, info=None):
        """查询歌曲关联的官方 MV ID；没有关联 MV 返回 None。

        仅当网易云歌曲详情（v3）里的 mv 字段 > 0 时才算命中，不做模糊匹配，
        避免把翻唱/同名 MV 当成官方 MV。
        """
        try:
            data = cls._netease_get_json(
                cls.SONG_DETAIL_V3_API,
                params={'c': json.dumps([{'id': int(song_id)}])},
                timeout=15)
            songs = data.get('songs') or []
            for s in songs:
                if str(s.get('id')) == str(song_id):
                    mv = s.get('mv') or 0
                    return str(mv) if int(mv) > 0 else None
        except Exception:
            pass
        return None

    def download_file(self, url, filepath, desc, progress_cb=None, chunk=65536,
                      expect_audio=False, expect_video=False, timeout=60,
                      headers=None, cancel_event=None, save_cover=False):
        """流式下载 + 校验。expect_video=True 时校验 MP4 并报告 MB 进度。

        progress_cb(percent) 音频 / progress_cb(percent, done_bytes, total_bytes) 视频。
        cancel_event：threading.Event，置位后在下一个数据块停止并清理 .part。
        save_cover=True：封面是纯图片字节，跳过音频嗅探，改按图片魔数校验。
        """
        self.last_error = None
        if not url:
            self.last_error = f'{desc}地址为空（未登录/无版权）'
            print(f"  ✗ {self.last_error}")
            return False
        filepath = Path(filepath)
        tmp = Path(str(filepath) + '.part')
        if expect_video:
            desc = f'{desc} {filepath.stem}'
        try:
            with self.session.get(url, timeout=timeout, stream=True, headers=headers) as resp:
                resp.raise_for_status()
                ctype = (resp.headers.get('Content-Type') or '').lower()
                # 网易对无版权/VIP 歌曲返回 text/html 错误页，直接拦下
                if save_cover and 'text/html' in ctype:
                    self.last_error = f'{desc}接口返回网页而非图片'
                    print(f"  ✗ {self.last_error}")
                    return False
                if expect_audio and not save_cover and 'text/html' in ctype:
                    self.last_error = '服务器返回网页而非音频（无版权或需要VIP）'
                    print(f"  ✗ {desc} {self.last_error}")
                    return False
                if expect_video and ('text/html' in ctype or 'json' in ctype):
                    self.last_error = '服务器返回网页/JSON 而非视频（MV 可能需要 VIP 或已失效）'
                    print(f"  ✗ {desc} {self.last_error}")
                    return False
                total = int(resp.headers.get('Content-Length') or 0)
                done = 0
                filepath.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp, 'wb') as f:
                    for piece in resp.iter_content(chunk):
                        if cancel_event is not None and cancel_event.is_set():
                            self.last_error = '已停止'
                            raise InterruptedError('cancelled')
                        if not piece:
                            continue
                        f.write(piece)
                        done += len(piece)
                        if progress_cb:
                            if expect_video:
                                progress_cb(done * 100 // total if total else None, done, total)
                            elif total:
                                progress_cb(done * 100 // total)
                if expect_video and done == 0:
                    self.last_error = '下载到的视频为空（MV 可能需要 VIP 或已失效）'
                    print(f"  ✗ {desc} {self.last_error}")
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                    return False
            # 落盘后再校验真实格式
            if save_cover:
                if not self._sniff_image(tmp):
                    self.last_error = f'{desc}返回的不是图片'
                    print(f"  ✗ {self.last_error}")
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                    return False
            if expect_audio and not save_cover and not self.sniff_audio(tmp):
                what = self.sniff_non_audio(tmp) or '未知内容'
                self.last_error = f'下载到的是{what}，不是音频（无版权或需要VIP）'
                print(f"  ✗ {desc} {self.last_error}")
                try:
                    tmp.unlink()
                except Exception:
                    pass
                return False
            if expect_video and not self.sniff_video(tmp):
                what = self.sniff_non_audio(tmp) or '非 MP4 内容'
                self.last_error = f'下载到的是{what}，不是视频（MV 可能需要 VIP 或已失效）'
                print(f"  ✗ {desc} {self.last_error}")
                try:
                    tmp.unlink()
                except Exception:
                    pass
                return False
            if cancel_event is not None and cancel_event.is_set():
                self.last_error = '已停止'
                raise InterruptedError('cancelled')
            tmp.replace(filepath)
            if expect_video:
                size_mb = filepath.stat().st_size / 1048576
                print(f"  ✓ {desc} 下载完成 ({size_mb:.1f} MB): {filepath.name}")
            else:
                print(f"  ✓ {desc} 下载完成 ({filepath.stat().st_size/1024:.1f} KB): {filepath.name}")
            return True
        except Exception as e:
            if not self.last_error:
                self.last_error = '下载已取消' if isinstance(e, InterruptedError) else f'{desc}下载失败: {e}'
            print(f"  ✗ {self.last_error}")
            try:
                tmp.unlink()
            except Exception:
                pass
            return False

    def _save_cover(self, folder, base, cover_urls, st=None):
        """下载封面（先找已有，再按给定地址逐个尝试），按魔数纠正扩展名。返回 Path 或 None。"""
        for p in sorted(folder.glob(base + '.*')):
            if p.suffix.lower() in IMAGE_EXTS and p.stat().st_size > 0:
                if st:
                    st('封面已存在')
                return p
        if st:
            st('下载封面')
        tmp_cover = folder / f"{base}.jpg"
        for url, tag in cover_urls:
            if not url:
                continue
            if self.download_file(url, tmp_cover, tag, timeout=30, headers=dict(_NETEASE_HEADERS),
                                  save_cover=True):
                fmt = self._sniff_image(tmp_cover)
                want = fmt or '.jpg'
                cover_path = tmp_cover
                if want != tmp_cover.suffix:
                    renamed = tmp_cover.with_suffix(want)
                    if not renamed.exists():
                        try:
                            tmp_cover.rename(renamed)
                            cover_path = renamed
                        except Exception:
                            pass
                # 下载到的不是图片（例如接口返回错误网页）则丢弃重试下一个源
                if self._sniff_image(cover_path):
                    return cover_path
                try:
                    cover_path.unlink()
                except Exception:
                    pass
        return None

    def _download_mv_into(self, folder, base, mv_id, status_cb=None, overwrite=False,
                          cover_urls=None):
        """把一个 MV 下载到指定文件夹，文件基名 = base + mv_suffix（默认 _mv）。

        MV 的画面/字幕和原曲对不上，所以默认给 MV 文件加 _mv 后缀，
        与音乐/封面/歌词的同名三件套区分开；文件夹仍与歌曲共用。
        """
        def st(text):
            if status_cb:
                try:
                    status_cb(text)
                except Exception:
                    pass
        out = {'mv_path': None, 'mv_quality': '', 'mv_error': None,
               'mv_exists': False, 'mv_id': None}
        try:
            detail = self.fetch_mv_detail(mv_id)
        except Exception as e:
            out['mv_error'] = str(e)
            return out
        out['mv_id'] = mv_id
        out['mv_title'] = detail.get('title') or ''
        out['mv_artist'] = detail.get('artist') or ''
        out['mv'] = detail
        mv_base = f"{base}{self.mv_suffix}"
        target = folder / f"{mv_base}.mp4"
        existing = None
        for p in sorted(folder.glob(mv_base + '.*')):
            if p.suffix.lower() in MV_EXTS and self.sniff_video(p):
                existing = p
                break
        if existing is None and self.mv_suffix:
            # 老版本（无后缀）下载的 MV：直接改名沿用，不重复下载
            for p in sorted(folder.glob(base + '.*')):
                if p.suffix.lower() in MV_EXTS and self.sniff_video(p):
                    renamed = folder / f"{mv_base}{p.suffix.lower()}"
                    try:
                        if not renamed.exists():
                            p.rename(renamed)
                            p = renamed
                    except Exception:
                        pass
                    existing = p
                    break
        if existing and not overwrite:
            out['mv_path'] = existing
            out['mv_exists'] = True
            q, _ = self.resolve_mv_url(detail.get('brs'), self.mv_quality or 'best')
            out['mv_quality'] = q or ''
            st('MV 已存在')
        else:
            level, url = self.resolve_mv_url(detail.get('brs'), self.mv_quality or 'best')
            if not url:
                out['mv_error'] = '该 MV 暂无可用清晰度'
                return out
            out['mv_quality'] = level
            st('下载 MV…')
            last_pct = [-1]

            def pcb(pct, done, total):
                if pct is None:
                    return
                pct = max(0, min(99, int(pct)))
                if pct != last_pct[0]:
                    last_pct[0] = pct
                    st(f'下载 MV {pct}%')

            ok = self.download_file(
                url, target, f'MV {level}P', progress_cb=pcb,
                expect_video=True, timeout=120, cancel_event=self.cancel_event)
            if ok:
                out['mv_path'] = target
            else:
                out['mv_error'] = self.last_error or 'MV 下载失败'
                # MV 单独下载时失败不留空文件夹
                return out
        # 封面与视频同文件夹、同基名；带后缀时存成 base_mv.*，
        # 不会覆盖歌曲自己的专辑封面，且优先用 MV 自带封面
        urls = list(cover_urls or [])
        mv_cover = detail.get('cover') or ''
        if self.mv_suffix:
            if mv_cover:
                urls = [(mv_cover, 'MV封面')] + [
                    u for u in urls if u and u[0] and u[0] != mv_cover]
        elif mv_cover:
            urls.append((mv_cover, 'MV封面'))
        if urls:
            self._save_cover(folder, mv_base, urls, st=st)
        return out

    def process_mv(self, mv_id, status_cb=None, overwrite=False, companion_song_id=None,
                   fallback_cover=''):
        """只下载 MV（+封面）。companion_song_id：从歌曲加入的 MV，沿用歌曲的
        文件夹与统一基名（歌名 - 歌手 [歌曲ID]），方便和音乐/歌词放在一起。"""
        def st(text):
            if status_cb:
                try:
                    status_cb(text)
                except Exception:
                    pass
        result = {'song_id': mv_id, 'mv_id': mv_id, 'success': False, 'folder': None,
                  'error': None, 'title': '', 'artist': '', 'quality': ''}

        st('获取 MV 信息')
        try:
            detail = self.fetch_mv_detail(mv_id)
        except Exception as e:
            result['error'] = str(e)
            return result
        title = detail.get('title') or '未知'
        artist = detail.get('artist') or '未知'
        info = dict(detail)
        folder_tag = companion_song_id or mv_id
        base_title, base_artist = title, artist
        if companion_song_id:
            try:
                d = self._netease_get_json(
                    self.SONG_DETAIL_V3_API,
                    params={'c': json.dumps([{'id': int(companion_song_id)}])}, timeout=15)
                for s in d.get('songs') or []:
                    if str(s.get('id')) == str(companion_song_id):
                        base_title = s.get('name') or title
                        base_artist = ', '.join(a.get('name', '') for a in (s.get('ar') or [])) or artist
                        break
            except Exception:
                pass
        result['title'], result['artist'] = base_title, base_artist
        base = f"{self.sanitize_filename(base_title)} - {self.sanitize_filename(base_artist)}"
        folder = self.output_dir / self.sanitize_filename(f"{base} [{folder_tag}]")
        # 只下载 MV 且失败时不留下空文件夹：先检查已有文件，否则立刻删除本次新建的空目录
        folder_existed = folder.exists() and any(folder.iterdir())
        folder.mkdir(parents=True, exist_ok=True)

        urls = [(detail.get('cover') or '', 'MV封面')]
        if fallback_cover:
            urls.append((fallback_cover, 'MV封面(备用)'))
        mv = self._download_mv_into(
            folder, base, mv_id, status_cb=status_cb, overwrite=overwrite,
            cover_urls=urls)
        if mv.get('mv_error'):
            result['error'] = mv['mv_error']
            if not any(folder.iterdir()):
                try:
                    folder.rmdir()
                except Exception:
                    pass
            result['folder'] = str(folder) if folder.exists() and (folder_existed or any(folder.iterdir())) else None
            return result
        result['mv_id'] = mv.get('mv_id') or mv_id
        result['quality'] = mv.get('mv_quality') or ''
        result['mv_path'] = str(mv.get('mv_path') or '')
        result['success'] = True
        result['folder'] = str(folder)
        try:
            # 带后缀时 info 也用 base_mv.info.json，不覆盖歌曲自己的 info.json
            with open(folder / f"{base}{self.mv_suffix}.info.json",
                      'w', encoding='utf-8') as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        st('MV 已存在' if mv.get('mv_exists') else '完成')
        return result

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
                  'error': None, 'title': '', 'artist': '', 'quality': '',
                  'mv': False, 'mv_path': None, 'mv_quality': '', 'mv_id': None,
                  'mv_error': None, 'mv_requested': bool(self.download_mv)}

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
            if not ok and self.last_error != '已停止':
                # 主源失败 → 备用音源（原生 player/url、外链），免费歌仍可下到
                for fb_url, fb_tag in self.audio_fallbacks(song_id):
                    st('主源失败，尝试备用音源')
                    if self.download_file(
                            fb_url, target, fb_tag, expect_audio=True,
                            progress_cb=lambda p: st(f'下载音乐 {p}%')):
                        ok = True
                        break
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
                if self.download_file(url, tmp_cover, tag, save_cover=True):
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

        # 拼音/罗马音歌词（romalrc，外语歌常见；有则保存，失败不影响下载）
        pinyin_text = (info.get('pinyin_lyric') or '').strip()
        if pinyin_text:
            try:
                with open(folder / f"{base}.拼音.lrc", 'w', encoding='utf-8') as f:
                    f.write(pinyin_text + '\n')
            except Exception as e:
                print(f"  ⚠ 拼音歌词保存失败: {e}")

        # 逐字歌词（yrc，逐字时间；有则保存，失败不影响下载）
        yrc_text = yrc_to_text(info.get('yrc') or '')
        if yrc_text:
            try:
                with open(folder / f"{base}.yrc", 'w', encoding='utf-8') as f:
                    f.write(yrc_text)
            except Exception as e:
                print(f"  ⚠ 逐字歌词保存失败: {e}")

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

        # 同时下载 MV（可选）：只认歌曲官方关联的 MV；没有关联不影响音乐下载
        if self.download_mv:
            st('查询关联 MV')
            mv_id = self.find_song_mv_id(song_id, info)
            result['mv_id'] = mv_id
            if not mv_id:
                result['mv_error'] = '这首歌没有关联官方 MV'
                st('无关联 MV')
            else:
                info['mv_id'] = mv_id
                mv = self._download_mv_into(
                    folder, base, mv_id, status_cb=status_cb, overwrite=overwrite,
                    cover_urls=[(info.get('cover') or '', '封面'),
                                 (info.get('cover_fallback') or '', '封面(备用)')])
                if mv.get('mv_error'):
                    result['mv_error'] = mv['mv_error']
                else:
                    result['mv'] = True
                    result['mv_path'] = str(mv.get('mv_path') or '')
                    result['mv_quality'] = mv.get('mv_quality') or ''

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
        """批量下载：输入可以是歌曲ID/歌曲链接，也可以是 MV 链接（music.163.com/mv?id=…）。"""
        tasks = []
        seen = set()
        for inp in inputs:
            raw = (inp or '').strip()
            if not raw:
                continue
            mv_id = self.extract_mv_id(raw)
            if mv_id and self.is_mv_link(raw):
                key = ('mv', mv_id)
                if key not in seen:
                    seen.add(key)
                    tasks.append(key)
                continue
            sid = self.extract_song_id(raw)
            if sid:
                key = ('song', sid)
                if key not in seen:
                    seen.add(key)
                    tasks.append(key)
            else:
                print(f"⚠ 无法解析: {inp}")
        if not tasks:
            print("没有有效的歌曲ID或MV链接")
            return []

        n_song = sum(1 for k in tasks if k[0] == 'song')
        n_mv = len(tasks) - n_song
        print(f"\n准备下载 {n_song} 首歌曲" + (f"、{n_mv} 个 MV" if n_mv else "") + "...")
        print("=" * 50)
        results = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as ex:
            futs = {}
            for kind, ident in tasks:
                if kind == 'song':
                    futs[ex.submit(self.process_song, ident)] = (kind, ident)
                else:
                    futs[ex.submit(self.process_mv, ident)] = (kind, ident)
            for fut in as_completed(futs):
                kind, ident = futs[fut]
                r = fut.result()
                results.append(r)
                if r['success']:
                    label = 'MV' if kind == 'mv' else '歌曲'
                    level = f" {r['quality']}P" if kind == 'mv' and r.get('quality') else ''
                    extra = ''
                    if kind == 'song' and r.get('mv_requested'):
                        if r.get('mv'):
                            extra = f" + MV{r['mv_quality']}P"
                        elif r.get('mv_error'):
                            extra = f"（MV未下载：{r['mv_error']}）"
                    print(f"  ✅ {label}完成: {r['title']} - {r['artist']} [{r['quality']}{level}]{extra}")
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
        """扫描输出目录，删掉下成 HTML/错误页的假音频文件，以及不是有效 MP4 的 MV 文件"""
        removed, kept = [], 0
        for p in sorted(self.output_dir.rglob('*')):
            if not p.is_file():
                continue
            suffix = p.suffix.lower()
            if suffix in MV_EXTS:
                if self.sniff_video(p):
                    kept += 1
                    continue
                what = self.sniff_non_audio(p) or '非 MP4 内容'
                try:
                    p.unlink()
                    removed.append((str(p), what))
                except Exception as e:
                    print(f"  ✗ 删除失败 {p}: {e}")
                continue
            if suffix not in AUDIO_EXTS:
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
    parser.add_argument('inputs', nargs='*', help='歌曲ID/歌曲链接，或 MV 链接（music.163.com/mv?id=…）')
    parser.add_argument('-f', '--file', help='从文件读取（每行一个，可混合歌曲与 MV 链接）')
    parser.add_argument('-o', '--output', default='downloads', help='输出目录')
    parser.add_argument('-j', '--jobs', type=int, default=3, help='并发数（默认3）')
    parser.add_argument('-q', '--quality', default='128k',
                        choices=['128k', '192k', '320k', 'flac'], help='音质')
    parser.add_argument('--no-metadata', action='store_true', help='不写入音频元数据')
    parser.add_argument('--no-sub-lyric', action='store_true',
                        help='不输出翻译歌词，只保留原文（原文同样不带括号翻译）')
    parser.add_argument('--with-mv', action='store_true',
                        help='下载歌曲时同时下载关联的官方 MV（MP4），与音乐同文件夹，'
                             '文件名默认带 _mv 后缀')
    parser.add_argument('--mv-quality', default='best',
                        choices=list(MV_QUALITY_CHOICES),
                        help='MV 清晰度偏好（默认 best 最高可用；不存在时自动降级）')
    parser.add_argument('--no-mv-suffix', action='store_true',
                        help='MV 文件名不加 _mv 后缀（默认加，避免和歌曲/歌词混淆）')
    parser.add_argument('--cleanup', action='store_true',
                        help='清理下载目录中下成网页的坏音频/视频文件')
    args = parser.parse_args()

    dl = NeteaseDownloader(
        output_dir=args.output,
        max_workers=args.jobs,
        quality=args.quality,
        write_metadata=not args.no_metadata,
        include_sub_lyric=not args.no_sub_lyric,
        download_mv=args.with_mv,
        mv_quality=args.mv_quality,
        mv_suffix='' if args.no_mv_suffix else '_mv',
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
