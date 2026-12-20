#!/usr/bin/env python3
"""
网易云音乐下载工具 - GUI版本
基于 https://api.qijieya.cn/meting/ 祈杰 Meting-API（支持网易云VIP歌曲）
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
import threading
import queue
import os
import sys

# 导入核心下载逻辑
from netease_downloader import NeteaseDownloader


class DownloaderGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("网易云音乐下载工具")
        self.root.geometry("700x600")
        self.root.minsize(600, 500)

        self.downloader = None
        self.download_thread = None
        self.log_queue = queue.Queue()
        self.is_downloading = False

        self.setup_ui()
        self.process_log_queue()

    def setup_ui(self):
        # 主框架
        main_frame = ttk.Frame(self.root, padding="10")
        main_frame.pack(fill=tk.BOTH, expand=True)

        # 标题
        title_label = ttk.Label(main_frame, text="网易云音乐批量下载工具", font=("微软雅黑", 14, "bold"))
        title_label.pack(pady=(0, 10))

        # 输入区域
        input_frame = ttk.LabelFrame(main_frame, text="输入歌曲ID或链接", padding="10")
        input_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        # 文本输入框
        self.text_input = scrolledtext.ScrolledText(input_frame, height=10, wrap=tk.WORD)
        self.text_input.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
        self.text_input.insert(tk.END, "每行一个歌曲ID或链接，例如：\n517567145\nhttps://music.163.com/song?id=123456")

        # 按钮行
        btn_frame = ttk.Frame(input_frame)
        btn_frame.pack(fill=tk.X)

        ttk.Button(btn_frame, text="从文件导入", command=self.import_file).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(btn_frame, text="清空输入", command=self.clear_input).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="粘贴剪贴板", command=self.paste_clipboard).pack(side=tk.LEFT, padx=5)

        # 设置区域
        settings_frame = ttk.LabelFrame(main_frame, text="下载设置", padding="10")
        settings_frame.pack(fill=tk.X, pady=(0, 10))

        # 输出目录
        dir_frame = ttk.Frame(settings_frame)
        dir_frame.pack(fill=tk.X, pady=2)
        ttk.Label(dir_frame, text="输出目录:", width=10).pack(side=tk.LEFT)
        self.output_dir = tk.StringVar(value=os.path.abspath("downloads"))
        ttk.Entry(dir_frame, textvariable=self.output_dir).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        ttk.Button(dir_frame, text="浏览", command=self.browse_output).pack(side=tk.LEFT)

        # 并发数
        jobs_frame = ttk.Frame(settings_frame)
        jobs_frame.pack(fill=tk.X, pady=2)
        ttk.Label(jobs_frame, text="并发数:", width=10).pack(side=tk.LEFT)
        self.jobs_var = tk.IntVar(value=3)
        ttk.Spinbox(jobs_frame, from_=1, to=10, textvariable=self.jobs_var, width=5).pack(side=tk.LEFT, padx=5)
        ttk.Label(jobs_frame, text="(建议 1-5)").pack(side=tk.LEFT)

        # 下载按钮
        self.download_btn = ttk.Button(main_frame, text="开始下载", command=self.start_download, style="Accent.TButton")
        self.download_btn.pack(fill=tk.X, pady=5, ipady=8)

        # 进度条
        self.progress_var = tk.DoubleVar()
        self.progress_bar = ttk.Progressbar(main_frame, variable=self.progress_var, maximum=100)
        self.progress_bar.pack(fill=tk.X, pady=(0, 5))

        # 状态标签
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(main_frame, textvariable=self.status_var).pack(anchor=tk.W)

        # 日志区域
        log_frame = ttk.LabelFrame(main_frame, text="下载日志", padding="5")
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = scrolledtext.ScrolledText(log_frame, height=10, state=tk.DISABLED)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # 底部信息
        info_frame = ttk.Frame(main_frame)
        info_frame.pack(fill=tk.X, pady=(5, 0))
        ttk.Label(info_frame, text="API来源: https://api.qijieya.cn/meting/", foreground="gray").pack(side=tk.LEFT)
        ttk.Label(info_frame, text="音乐版权归网易云音乐所有", foreground="gray").pack(side=tk.RIGHT)

    def import_file(self):
        filepath = filedialog.askopenfilename(
            title="选择包含歌曲ID/链接的文本文件",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")]
        )
        if filepath:
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    content = f.read()
                self.text_input.delete(1.0, tk.END)
                self.text_input.insert(tk.END, content)
                self.log(f"已导入文件: {filepath}")
            except Exception as e:
                messagebox.showerror("错误", f"读取文件失败: {e}")

    def clear_input(self):
        self.text_input.delete(1.0, tk.END)

    def paste_clipboard(self):
        try:
            content = self.root.clipboard_get()
            self.text_input.delete(1.0, tk.END)
            self.text_input.insert(tk.END, content)
        except:
            pass

    def browse_output(self):
        dirpath = filedialog.askdirectory(title="选择输出目录", initialdir=self.output_dir.get())
        if dirpath:
            self.output_dir.set(dirpath)

    def log(self, message):
        self.log_queue.put(message)

    def process_log_queue(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                self.log_text.config(state=tk.NORMAL)
                self.log_text.insert(tk.END, msg + "\n")
                self.log_text.see(tk.END)
                self.log_text.config(state=tk.DISABLED)
        except queue.Empty:
            pass
        self.root.after(100, self.process_log_queue)

    def start_download(self):
        if self.is_downloading:
            return

        # 获取输入内容
        content = self.text_input.get(1.0, tk.END).strip()
        if not content:
            messagebox.showwarning("提示", "请输入歌曲ID或链接")
            return

        inputs = [line.strip() for line in content.split('\n') if line.strip()]
        output_dir = self.output_dir.get()
        jobs = self.jobs_var.get()

        # 禁用按钮
        self.is_downloading = True
        self.download_btn.config(state=tk.DISABLED, text="下载中...")
        self.progress_var.set(0)
        self.status_var.set("正在下载...")

        # 清空日志
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete(1.0, tk.END)
        self.log_text.config(state=tk.DISABLED)

        # 启动下载线程
        self.download_thread = threading.Thread(
            target=self.run_download,
            args=(inputs, output_dir, jobs),
            daemon=True
        )
        self.download_thread.start()

    def run_download(self, inputs, output_dir, jobs):
        try:
            # 创建自定义下载器，重定向日志
            class LoggingDownloader(NeteaseDownloader):
                def __init__(self, *args, log_callback=None, **kwargs):
                    super().__init__(*args, **kwargs)
                    self.log_callback = log_callback

                def log(self, msg):
                    if self.log_callback:
                        self.log_callback(msg)
                    else:
                        print(msg)

                def download_file(self, url, filepath, desc, **kwargs):
                    self.log(f"  ↓ {desc}: {filepath.name}")
                    return super().download_file(url, filepath, desc, **kwargs)

                def process_song(self, song_id):
                    self.log(f"\n🎵 处理歌曲 ID: {song_id}")
                    result = super().process_song(song_id)
                    if result['success']:
                        self.log(f"  ✅ 完成: {result['title']} - {result['artist']}")
                    else:
                        self.log(f"  ❌ 失败: {result['error']}")
                    return result

            downloader = LoggingDownloader(
                output_dir=output_dir,
                max_workers=jobs,
                log_callback=self.log
            )

            results = downloader.download_batch(inputs)

            # 统计结果
            success = sum(1 for r in results if r['success'])
            total = len(results)
            self.log(f"\n{'='*40}")
            self.log(f"下载完成: 成功 {success}/{total}")

            # 更新UI
            self.root.after(0, lambda: self.download_finished(success, total))

        except Exception as e:
            self.log(f"\n❌ 发生错误: {e}")
            self.root.after(0, lambda: self.download_finished(0, 0, str(e)))

    def download_finished(self, success, total, error=None):
        self.is_downloading = False
        self.download_btn.config(state=tk.NORMAL, text="开始下载")
        self.progress_var.set(100 if success > 0 else 0)
        self.status_var.set(f"完成: {success}/{total}")

        if error:
            messagebox.showerror("下载失败", error)
        elif success > 0:
            messagebox.showinfo("完成", f"下载完成！\n成功: {success}/{total}\n文件保存在: {self.output_dir.get()}")
        else:
            messagebox.showwarning("完成", "没有成功下载任何歌曲")


def main():
    root = tk.Tk()
    # 设置主题
    try:
        from tkinter import ttk
        style = ttk.Style()
        style.theme_use('vista' if sys.platform == 'win32' else 'clam')
    except:
        pass

    app = DownloaderGUI(root)
    root.mainloop()


if __name__ == '__main__':
    main()