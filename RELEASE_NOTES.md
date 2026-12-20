# 发行说明

## v1.0.0（2026-12-20）

首个公开的 SimpleGUI 发行版。

### 下载
- **NeteaseMusicDownloader-v1.0.0-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **TUTORIAL-v1.0.0.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- 🌙 **深色模式**：搜索栏右侧一键切换深色 / 浅色，重启记住选择；首次启动跟随 Windows 深浅色设置。
- 📖 **使用教程**：随发行版附带，涵盖下载、搜索、批量链接、试听、主题、常见问题。

### 功能一览（SimpleGUI）
- 🔍 搜索歌名 / ➕ 手动粘贴链接（支持一次多行批量添加）
- ▶ 底部一键试听：本地文件优先、在线 128k 回退，暂停 / 继续 / 停止 / 音量 / 实时进度
- 🎵 音乐 + 🖼 封面 + 📝 歌词三件套，统一文件名，一首歌一个文件夹
- 💎 音质 128k / 192k / 320k / 无损 FLAC，支持解析 VIP / 无版权歌曲
- 🏷 可选写入音频标签（标题 / 歌手 / 专辑 / 封面 / 歌词），合并翻译歌词
- ✅ 下载后内容校验，🧹 一键清理坏文件，并发数可调

### 数据来源
- 主数据源：祈杰 Meting-API（`https://api.qijieya.cn/meting/`）
- 歌词 / 专辑补充：保罗 API（`https://api.paugram.com/help/netease`）
- 搜索回退：网易云音乐 `cloudsearch`

### ⚠️ 声明
**本程序仅供学习交流使用，下载后请在 24 小时内删除。** 音乐、封面、歌词版权归网易云音乐及原作者所有，请勿用于商业用途或二次分发。

---

作者：**Vcode**
