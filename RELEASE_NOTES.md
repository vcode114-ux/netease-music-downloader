# 发行说明

## v1.0.8（2027-01-02）

### 下载
- **NeteaseMusicDownloader-v1.0.8-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.8.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 修复
- 🔧 **批量下载全部「获取歌曲信息失败」**：祈杰 Meting-API 服务端升级 PHP 后，部分接口会在 JSON 前打印 `Deprecated` 警告，导致歌曲信息解析失败、整批任务 0% 报错。现已容错解析（自动剥离警告），歌曲信息、封面、歌词恢复正常。
- 🔧 **VIP 歌曲音频主源失败**：祈杰 `type=url` 音源当前对 VIP / 无版权歌只返回警告页。下载失败时自动改用备用音源（网易云原生 `player/url`、外链 `outer/url`）；免费歌可正常下到，确实无版权的歌曲明确提示「服务器返回网页而非音频（无版权或需要VIP）」，且封面与歌词照常保存，不再整首失败。
- 🖱 **翻页后回到列表顶部**：此前翻页后列表停留在上一页的滚动位置，现在自动回到顶部。

### 说明
- VIP / 无版权歌曲能否下载到音频取决于服务端音源可用性；本版本保证信息解析、封面、歌词不再受服务端警告影响。

## v1.0.7（2027-01-02）

### 下载
- **NeteaseMusicDownloader-v1.0.7-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.7.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- 🎚 **试听进度条**：试听控制下方新增可拖动进度条，实时显示播放位置，右侧显示 `当前 / 总时长`；拖动或点按进度条后松手即可跳转到任意位置，暂停中跳转会保持暂停状态。读不到总时长时进度条自动置灰，跳转越界自动钳到文件末尾之前。

### 说明
- 松手落在进度条以外（如拖出窗口）会自动按当前位置跳转；进度条拖动期间的显示不会被播放刷新覆盖，事件丢失 3 秒后自动恢复。

## v1.0.6（2027-01-02）

### 下载
- **NeteaseMusicDownloader-v1.0.6-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.6.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- 📄 **搜索结果翻页**：搜索结果每页 30 条，结果列表下方新增「⏮ 上一页 / 下一页 ⏭」翻页栏，实时显示当前页码与总条数（如「共 272 条 / 10 页」）。歌曲搜索按网易云 `cloudsearch` 的 offset 翻页，MV 搜索按接口 `mvCount` 翻页；翻到没有更多时保留当前列表并在状态栏提示，不会闪空。
- 🛡 **翻页边界保护**：搜索进行中防重复点击；切换「歌曲 / MV」自动回到第 1 页；网易云对越界 offset 会绕回返回第一页数据，程序已加护栏，越界一律按「没有更多结果」处理。

### 说明
- MV 搜索接口实际最多返回约 49 条（`mvCount` 虚高），本页不满 30 条时自动判定为最后一页，「下一页」禁用。

---

## v1.0.5（2026-12-25）

### 下载
- **NeteaseMusicDownloader-v1.0.5-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.5.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- 🏷 **MV 文件名加 `_mv` 后缀（默认开启，可关）**：MV 视频、MV 封面、MV 信息文件统一存成 `歌名 - 歌手_mv.mp4 / .jpg / .info.json`，与音乐/封面/歌词三件套区分开——MV 的画面和原曲歌词对不上，放一起容易混淆。文件夹仍与歌曲共用；取消勾选「MV 文件名加 `_mv` 后缀」（或命令行 `--no-mv-suffix`）可回到同名行为；老版本已下载的无后缀 MV 会自动改名沿用，不重复下载。
- 🎤 **搜歌曲，单独下 MV**：搜索结果右键「只下载此歌曲的 MV（不下载音乐）」，或点结果下方「⬇ 仅下载选中歌曲的 MV」，把歌曲加入列表成「仅MV」类型——下载时按网易云关联解析官方 MV，只下视频+封面，不下载音乐和歌词；文件夹沿用 `歌名 - 歌手 [歌曲ID]`，以后再下这首歌会自动归到一起。
- 📝 **歌词源切换为网易云原生接口**：双语 `.lrc` 的原文/翻译、拼音/罗马音（有则另存 `歌名 - 歌手.拼音.lrc`）、逐字歌词（有则另存 `歌名 - 歌手.yrc`）全部改由网易云原生接口（`music.163.com/api/song/lyric`）提供，不再依赖保罗 API（`api.paugram.com`）；专辑名与备用封面同样来自网易云歌曲详情接口。

### 说明
- 「仅MV」的行在下载时才解析关联 MV；歌曲没有关联 MV 时列表明确提示「这首歌没有关联官方 MV」。
- 命令行 `--with-mv` 同样默认带 `_mv` 后缀，`--no-mv-suffix` 关闭后缀。

---

## v1.0.4（2026-12-25）

### 下载
- **NeteaseMusicDownloader-v1.0.4-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.4.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- 🎬 **MV 下载（MP4）**：可搜索 MV，或粘贴 MV 链接 / MV ID 下载官方 MV 视频 + 封面（MV 没有歌词与试听）；MV 支持多清晰度，按「最高可用 / 1080P / 720P / 480P / 240P」偏好自动选择接口实际提供的最高档。
- 🎵 **歌曲 + MV 一起下**：勾选「歌曲同时下载官方 MV（MP4）」，每首歌会按网易云关联的 MV 自动附带下载；音乐、封面、歌词、MV 视频全部放在同一文件夹、使用同一个基础文件名。
- 📋 **批量链接**：手动添加支持多行混合粘贴歌曲链接 / MV 链接 / 数字 ID，自动识别类型并并发下载；列表新增「类型」列（歌曲 / MV）。
- 🧹 **坏文件清理覆盖 MV**：清理坏文件时会校验视频文件头，删除误存成网页或空的无效 `.mp4`。

### 说明
- MV 清晰度受版权与账号权限限制：接口只提供较低档位（如 480P / 240P）时自动降级，并在下载列表与结果中标明实际下载的清晰度。
- 歌曲没有关联 MV 时不影响歌曲本身下载，列表会提示「MV 未下载」的原因。
- MV 下载仅支持 MP4（不下载 FLAC / MKV / 蓝光等会员专属格式）。

---

## v1.0.3（2026-12-21）

### 下载
- **NeteaseMusicDownloader-v1.0.3-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.3.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- ⬆ **自动更新**：启动约 1 秒后静默检查 GitHub Releases；有新版本时只在状态栏提示（不弹窗），「检查更新」变为 **⬆ 新版本 vX.Y.Z**，点击打开更新说明窗口。
- 🚀 **一键更新**：在弹窗里点「立即更新」→ 下载新版 exe（实时进度）→ 校验 MZ 头 / 大小 / SHA256 → 旧 exe 改名备份 → 写入新 exe → 自动重启新版；下次启动清理旧备份。只替换程序文件，下载目录与主题设置不变。
- 🧭 **手动检查**：状态栏右侧始终显示当前版本号与「检查更新」，可随时手动检查；已是最新 / 检查失败均有明确提示。
- 🛡 **网络容错**：GitHub API 匿名限流（403）时自动回退到网页方式（`/releases/latest` 跳转 + `releases.atom` 更新日志），无需 token。
- 📄 新增 `updater.py`（检查版本、下载校验、原地替换，仅用标准库），打包进单文件 exe。

### 说明
- 源码运行模式只做检查与提示，不替换源文件。
- 更新需要程序所在目录可写；无权限时会给出明确失败原因。
- README、TUTORIAL 同步新增「自动更新」说明。

---

## v1.0.2（2026-12-21）

### 下载
- **NeteaseMusicDownloader-v1.0.2-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.2.md**：图文教程，随发行版附送；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- 👤 **右下角作者署名**：状态栏右侧固定显示「工作区圆形头像 + `By Vcode` + `GitHub`」，深色 / 浅色主题自动配色。
  - 点击头像或 `By Vcode` → 打开作者的哔哩哔哩个人空间 <https://space.bilibili.com/398211438>
  - 点击 `GitHub` → 打开项目仓库 <https://github.com/vcode114-ux/netease-music-downloader>
  - 悬停显示手型指针，点击后用系统默认浏览器打开并在状态栏提示；头像内嵌在程序里，单文件 exe 无需附带图片。

### 说明
- 窗口缩到最小（720×700）或状态栏文字很长时，署名栏不会被挤出窗口。
- 教程、README 同步补充「右下角作者署名与链接」章节与截图。

---

## v1.0.1（2026-12-20）

### 下载
- **NeteaseMusicDownloader-v1.0.1-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.1.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 修复与改进
- 🎤 **歌词格式修复**：`.lrc` 改为逐句双语格式——每句原文单独一行（不再带行尾括号翻译），翻译另起一行并紧跟原文、使用相同时间戳；不再在文末重复追加 `=== 翻译歌词 ===` 整段翻译。
- 🏷 **元数据一致**：写入音频标签的歌词与 `.lrc` 文件内容一致（同样为逐句双语格式）。
- 🖥 **界面文案**：底部选项「合并翻译歌词」更名为「**翻译另起一行**」，默认保持勾选；取消勾选即仅输出原文。
- 📝 文档同步更新歌词格式说明与示例。

---

## v1.0.0（2026-12-20）

首个公开的 SimpleGUI 发行版。

### 下载
- **NeteaseMusicDownloader-v1.0.0-win64.exe**：Windows 64 位免安装单文件版，仅含 SimpleGUI，双击即用，无需安装 Python。
- **GUIDE-v1.0.0.md**：图文教程，随发行版附带；也可在仓库直接阅读 [TUTORIAL.md](https://github.com/vcode114-ux/netease-music-downloader/blob/main/TUTORIAL.md)。

### 新增
- 🌙 **深色模式**：搜索栏右侧一键切换深色 / 浅色，重启记住选择；首次启动跟随 Windows 深浅色设置。
- 📖 **使用教程**：随发行版附带，涵盖下载、搜索、批量链接、试听、主题、常见问题。

### 功能一览（SimpleGUI）
- 🔍 搜索歌名 / ➕ 手动粘贴链接（支持一次多行批量添加）
- ▶ 底部一键试听：本地文件优先、在线 128k 回退，暂停 / 继续 / 停止 / 音量 / 实时进度
- 🎵 音乐 + 🖼 封面 + 📝 歌词三件套，统一文件名，一首歌一个文件夹
- 💎 音质 128k / 192k / 320k / 无损 FLAC，支持解析 VIP / 无版权歌曲
- 🏷 可选写入音频标签（标题 / 歌手 / 专辑 / 封面 / 歌词），翻译歌词合并入 .lrc（v1.0.1 起改为逐句另起一行）
- ✅ 下载后内容校验，🧹 一键清理坏文件，并发数可调

### 数据来源
- 主数据源：祈杰 Meting-API（`https://api.qijieya.cn/meting/`）
- 歌词 / 专辑补充：保罗 API（`https://api.paugram.com/help/netease`）
- 搜索回退：网易云音乐 `cloudsearch`

### ⚠️ 声明
**本程序仅供学习交流使用，下载后请在 24 小时内删除。** 音乐、封面、歌词版权归网易云音乐及原作者所有，请勿用于商业用途或二次分发。

---

作者：**Vcode**
