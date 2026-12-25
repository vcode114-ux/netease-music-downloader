"""自动更新模块

从 GitHub Releases 检查新版本、下载新版 exe，并在 Windows 上原地替换自身。

要点：
- 单文件 exe（PyInstaller）运行中无法覆盖，但**可以改名**；
  因此更新流程是：下载新 exe → 把正在运行的 exe 改名成 *.old-时间戳.exe
  → 把新 exe 放到原路径 → 启动新 exe → 旧进程退出 → 下次启动清理 *.old。
- 没有任何依赖，只用标准库，方便打包进单文件 exe。
- 非 exe（源码运行）时只做「检查 + 打开下载页」，不做自替换。
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

APP_VERSION = '1.0.5'
GITHUB_REPO = 'vcode114-ux/netease-music-downloader'
# 默认走官方 GitHub；可用环境变量改到镜像/测试服务器（NMD_UPDATE_API / NMD_UPDATE_WEB）
_GITHUB_WEB = (os.environ.get('NMD_UPDATE_WEB') or 'https://github.com').rstrip('/')
_GITHUB_API = (os.environ.get('NMD_UPDATE_API') or 'https://api.github.com').rstrip('/')
RELEASES_API = f'{_GITHUB_API}/repos/{GITHUB_REPO}/releases/latest'
RELEASES_PAGE = f'{_GITHUB_WEB}/{GITHUB_REPO}/releases/latest'
RELEASES_FEED_URL = f'{_GITHUB_WEB}/{GITHUB_REPO}/releases.atom'
EXE_ASSET_PREFIX = 'NeteaseMusicDownloader-v'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
      'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36')
OLD_SUFFIX_RE = re.compile(r'\.old-\d+\.exe$', re.IGNORECASE)


# =========================================================
# 版本号
# =========================================================
def parse_version(text):
    """'v1.2.3' / '1.2.3-beta' -> (1, 2, 3)；解析不出返回 (0,)"""
    if not text:
        return (0,)
    s = str(text).strip().lstrip('vV')
    m = re.match(r'(\d+(?:\.\d+)*)', s)
    if not m:
        return (0,)
    parts = tuple(int(x) for x in m.group(1).split('.'))
    # 补零，方便 (1,2) 和 (1,2,0) 比较
    return parts + (0,) * (4 - len(parts)) if len(parts) < 4 else parts


def is_newer(remote, current):
    return parse_version(remote) > parse_version(current)


# =========================================================
# 检查更新
# =========================================================
def _http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _pick_asset(release):
    """优先挑 vX.Y.Z 的 Windows exe 资产，其次任意 .exe"""
    assets = release.get('assets') or []
    exes = [a for a in assets if (a.get('name') or '').lower().endswith('.exe')]
    if not exes:
        return None
    tag = (release.get('tag_name') or '').strip().lstrip('vV')
    for a in exes:
        name = a.get('name') or ''
        if name.startswith(EXE_ASSET_PREFIX) and tag and tag in name:
            return a
    return exes[0]


def check_for_update(timeout=20):
    """返回 dict：
    {
      'available': bool, 'current': '1.0.3', 'latest': '1.0.4',
      'tag': 'v1.0.4', 'name': 发行标题, 'notes': 说明, 'url': 下载页,
      'asset_url': exe 下载地址或 None, 'asset_name': 文件名, 'asset_size': 字节,
      'published': 发布时间, 'source': 'api' | 'web'
    }
    API 被限流（403）或失败时自动回退到网页方式（解析 /releases/latest 跳转），
    保证普通用户不会因为匿名 API 次数用完而无法检查更新。
    """
    try:
        info = _check_via_api(timeout)
        info['source'] = 'api'
        return info
    except Exception as api_err:
        try:
            info = _check_via_web(timeout)
            info['source'] = 'web'
            info['api_error'] = str(api_err)
            return info
        except Exception:
            raise api_err


def _check_via_api(timeout=20):
    rel = _http_json(RELEASES_API, timeout=timeout)
    tag = (rel.get('tag_name') or '').strip()
    latest = tag.lstrip('vV')
    asset = _pick_asset(rel)
    return {
        'available': is_newer(latest, APP_VERSION),
        'current': APP_VERSION,
        'latest': latest or APP_VERSION,
        'tag': tag,
        'name': rel.get('name') or tag,
        'notes': rel.get('body') or '',
        'url': rel.get('html_url') or RELEASES_PAGE,
        'published': rel.get('published_at') or '',
        'asset_url': (asset or {}).get('browser_download_url'),
        'asset_name': (asset or {}).get('name') or '',
        'asset_size': int((asset or {}).get('size') or 0),
        'asset_digest': (asset or {}).get('digest') or '',
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def _latest_tag_from_web(timeout=20):
    """访问 /releases/latest，从 302 跳转地址里取出 tag"""
    req = urllib.request.Request(RELEASES_PAGE, headers={'User-Agent': UA})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            final = resp.geturl()
    except urllib.error.HTTPError as e:
        final = e.headers.get('Location') or ''
    m = re.search(r'/releases/tag/([^/?#]+)', final or '')
    if not m:
        raise RuntimeError('无法从 GitHub 获取最新版本号')
    return urllib.parse.unquote(m.group(1))


def _web_feed_info(tag=None, timeout=20):
    """GitHub 公共 Atom 订阅源（不需要登录、限流比 API 宽松）：
    返回 {'tag': tag, 'title': 标题, 'notes': 纯文本说明, 'url': 发行页}"""
    url = RELEASES_FEED_URL
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        xml_text = resp.read().decode('utf-8', 'replace')
    import html as _html
    entries = re.findall(r'<entry>(.*?)</entry>', xml_text, re.S)
    for ent in entries:
        m_id = re.search(r'<id>([^<]+)</id>', ent)
        m_link = re.search(r'<link[^>]+href="([^"]+)"', ent)
        m_title = re.search(r'<title>(.*?)</title>', ent, re.S)
        m_cont = re.search(r'<content[^>]*>(.*?)</content>', ent, re.S)
        e_tag = ''
        if m_link:
            mm = re.search(r'/releases/tag/([^/?#"]+)', m_link.group(1))
            if mm:
                e_tag = mm.group(1)
        if not e_tag and m_id and '/v' in m_id.group(1):
            e_tag = m_id.group(1).rsplit('/', 1)[-1]
        if tag and e_tag != tag:
            continue
        title = _html.unescape(m_title.group(1)).strip() if m_title else e_tag
        notes = ''
        if m_cont:
            raw = m_cont.group(1)
            if raw.startswith('<![CDATA['):
                raw = raw[9:-3] if raw.endswith(']]>') else raw[9:]
            raw = _html.unescape(raw)
            notes = _html_to_text(raw)
        return {
            'tag': e_tag,
            'title': title,
            'notes': notes,
            'url': (m_link.group(1) if m_link else
                    f'{_GITHUB_WEB}/{GITHUB_REPO}/releases/tag/{e_tag}'),
        }
    raise RuntimeError('订阅源里没有找到对应的发行版')


def _html_to_text(html_text):
    """把发行说明里的简单 HTML 转成可读纯文本"""
    import html as _html
    s = re.sub(r'(?is)<(script|style)[^>]*>.*?</\1>', '', html_text or '')
    s = re.sub(r'(?i)<br\s*/?>', '\n', s)
    s = re.sub(r'(?i)<li[^>]*>', '\n• ', s)
    s = re.sub(r'(?i)</(p|div|h[1-6]|ul|ol|pre|blockquote|table|tr)>', '\n', s)
    s = re.sub(r'(?i)<h[1-6][^>]*>', '\n', s)
    s = re.sub(r'(?i)<code[^>]*>', '', s)
    s = re.sub(r'<[^>]+>', '', s)
    s = _html.unescape(s)
    s = re.sub(r'[ \t]+\n', '\n', s)
    s = re.sub(r'\n{3,}', '\n\n', s).strip()
    return s


def _check_via_web(timeout=20):
    tag = _latest_tag_from_web(timeout)
    notes, title, page = '', '', f'{_GITHUB_WEB}/{GITHUB_REPO}/releases/tag/{tag}'
    try:
        feed = _web_feed_info(tag, timeout=timeout)
        notes = feed.get('notes') or ''
        title = feed.get('title') or ''
        page = feed.get('url') or page
    except Exception:
        pass
    latest = tag.lstrip('vV')
    name = f'{EXE_ASSET_PREFIX}{latest}-win64.exe'
    url = (f'https://github.com/{GITHUB_REPO}/releases/download/'
           f'{urllib.parse.quote(tag)}/{name}')
    size = 0
    try:
        req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            size = int(resp.headers.get('Content-Length') or 0)
    except Exception:
        size = 0
    if not size:
        # 有的镜像/CDN 不支持 HEAD，试着只读第一个字节
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Range': 'bytes=0-0'})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                cr = resp.headers.get('Content-Range') or ''
                m = re.search(r'/(\d+)\s*$', cr)
                if m:
                    size = int(m.group(1))
                else:
                    size = int(resp.headers.get('Content-Length') or 0)
        except Exception:
            size = 0
    return {
        'available': is_newer(latest, APP_VERSION),
        'current': APP_VERSION,
        'latest': latest or APP_VERSION,
        'tag': tag,
        'name': title or f'v{latest}',
        'notes': notes,
        'url': page,
        'published': '',
        'asset_url': url if size else None,
        'asset_name': name,
        'asset_size': size,
        'asset_digest': '',
    }


# =========================================================
# 下载
# =========================================================
def download_file(url, dest, progress_cb=None, timeout=60, chunk=256 * 1024):
    """流式下载到 dest，progress_cb(已下载字节, 总字节或0)"""
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    tmp = dest + '.part'
    done = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total = int(resp.headers.get('Content-Length') or 0)
        with open(tmp, 'wb') as f:
            while True:
                buf = resp.read(chunk)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                if progress_cb:
                    try:
                        progress_cb(done, total)
                    except Exception:
                        pass
    os.replace(tmp, dest)
    return done


def verify_exe(path, expect_size=0):
    """确认下载到的是 Windows 可执行文件（MZ 头），大小对得上"""
    if not os.path.isfile(path):
        return False, '文件不存在'
    size = os.path.getsize(path)
    if size < 1024 * 1024:
        return False, f'文件太小（{size} 字节），可能下载失败'
    if expect_size and abs(size - expect_size) > 0:
        return False, f'大小不符：期望 {expect_size}，实际 {size}'
    with open(path, 'rb') as f:
        if f.read(2) != b'MZ':
            return False, '不是有效的 exe（缺少 MZ 头）'
    return True, 'ok'


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for buf in iter(lambda: f.read(1 << 20), b''):
            h.update(buf)
    return h.hexdigest()


def verify_digest(path, digest):
    """GitHub 新版 API 会给 sha256:xxx；没有就不校验"""
    if not digest or ':' not in digest:
        return True, 'no-digest'
    algo, want = digest.split(':', 1)
    if algo.lower() != 'sha256':
        return True, 'skip'
    got = _sha256(path)
    if got.lower() != want.lower():
        return False, f'SHA256 不符（{got[:12]}… != {want[:12]}…）'
    return True, 'ok'


# =========================================================
# 自身替换
# =========================================================
def is_frozen():
    return bool(getattr(sys, 'frozen', False))


def current_exe():
    return os.path.abspath(sys.executable if is_frozen() else sys.argv[0])


def exe_dir():
    return os.path.dirname(current_exe())


def cleanup_leftovers(directory=None):
    """删掉上次更新留下的 *.old-时间戳.exe（可能正被占用，失败就跳过）"""
    directory = directory or exe_dir()
    removed = []
    if not is_frozen():
        return removed          # 源码运行时 exe_dir 是源码目录，绝不碰
    try:
        names = os.listdir(directory)
    except OSError:
        return removed
    me = os.path.normcase(os.path.abspath(current_exe()))
    for name in names:
        if OLD_SUFFIX_RE.search(name):
            p = os.path.join(directory, name)
            if os.path.normcase(os.path.abspath(p)) == me:
                continue
            try:
                os.remove(p)
                removed.append(p)
            except OSError:
                pass
    return removed


def apply_update(new_exe, exe_path=None, on_log=None):
    """把 new_exe 替换到正在运行的 exe 位置，并启动新进程。

    返回 (ok, message, started)。成功时调用方应当立刻退出（新进程已经起来）。
    """
    def log(msg):
        if on_log:
            try:
                on_log(msg)
            except Exception:
                pass

    exe_path = os.path.abspath(exe_path or current_exe())
    if not os.path.isfile(exe_path):
        return False, f'找不到当前程序：{exe_path}', False
    if not is_frozen():
        return False, '源码运行模式不支持自动替换，请前往下载页', False

    backup = f'{exe_path}.old-{int(time.time())}.exe'
    log('正在替换程序文件…')
    try:
        os.rename(exe_path, backup)
    except OSError as e:
        return False, f'无法重命名当前程序（可能没有写入权限）：{e}', False

    try:
        shutil.copyfile(new_exe, exe_path)
    except OSError as e:
        # 回滚
        try:
            os.rename(backup, exe_path)
        except OSError:
            pass
        return False, f'写入新版本失败（可能没有写入权限）：{e}', False

    log('正在启动新版本…')
    try:
        flags = 0
        if sys.platform == 'win32':
            flags = getattr(subprocess, 'DETACHED_PROCESS', 0) | \
                    getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        # 关键：清掉 PyInstaller 单文件启动器给当前子进程设的 _PYI_* 环境变量，
        # 否则新进程会误以为自己是旧进程的子进程，指向旧 _MEI 临时目录
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith('_PYI_') and k != '_MEIPASS2'}
        subprocess.Popen([exe_path, '--updated-from', APP_VERSION],
                         cwd=os.path.dirname(exe_path), close_fds=True,
                         env=env, creationflags=flags)
    except Exception as e:
        return True, f'已替换为新版本，但自动启动失败（{e}）', False
    return True, '更新完成，新版本已启动', True


def update_temp_dir():
    d = os.path.join(tempfile.gettempdir(), 'nm_downloader_update')
    os.makedirs(d, exist_ok=True)
    return d


def download_update(info, progress_cb=None):
    """按 check_for_update 的结果下载 exe，返回本地路径（已校验）"""
    url = info.get('asset_url')
    if not url:
        raise RuntimeError('该发行版没有可下载的 exe 附件')
    name = info.get('asset_name') or 'NeteaseMusicDownloader-new-win64.exe'
    dest = os.path.join(update_temp_dir(), name)
    if os.path.exists(dest):
        try:
            os.remove(dest)
        except OSError:
            pass
    download_file(url, dest, progress_cb=progress_cb)
    ok, msg = verify_exe(dest, info.get('asset_size') or 0)
    if not ok:
        raise RuntimeError(f'下载的文件校验失败：{msg}')
    ok, msg = verify_digest(dest, info.get('asset_digest') or '')
    if not ok:
        raise RuntimeError(f'下载的文件校验失败：{msg}')
    return dest
