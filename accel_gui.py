# -*- coding: utf-8 -*-
"""accel_gui.py — 本机多连接下载加速器 图形界面（tkinter）"""
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

import accel


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("本机下载加速器")
        self.geometry("720x460")
        self.q = queue.Queue()

        frm = ttk.Frame(self, padding=10)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="下载链接 (直链 / m3u8):").pack(anchor="w")
        self.url = ttk.Entry(frm)
        self.url.pack(fill="x", pady=(2, 8))

        row = ttk.Frame(frm)
        row.pack(fill="x", pady=(0, 8))
        ttk.Label(row, text="并发数:").pack(side="left")
        self.threads = ttk.Spinbox(row, from_=1, to=64, width=6)
        self.threads.set(16)
        self.threads.pack(side="left", padx=(4, 16))
        ttk.Label(row, text="保存为:").pack(side="left")
        self.out = ttk.Entry(row)
        self.out.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ttk.Button(row, text="浏览", command=self.browse).pack(side="left")

        self.btn = ttk.Button(frm, text="开始下载", command=self.start)
        self.btn.pack(pady=(0, 8))

        self.txt = scrolledtext.ScrolledText(frm, height=16)
        self.txt.pack(fill="both", expand=True)

        self.after(200, self.pump)

    def browse(self):
        p = filedialog.asksaveasfilename(defaultextension=".mp4")
        if p:
            self.out.delete(0, "end")
            self.out.insert(0, p)

    def write(self, s):
        self.q.put(s)

    def pump(self):
        while not self.q.empty():
            self.txt.insert("end", self.q.get())
            self.txt.see("end")
        self.after(200, self.pump)

    def start(self):
        url = self.url.get().strip()
        if not url:
            messagebox.showwarning("提示", "请填写下载链接")
            return
        out = self.out.get().strip() or accel.guess_name(url)
        n = int(self.threads.get() or 16)
        self.btn.config(state="disabled")

        def run():
            old = accel.log
            accel.log = lambda m: self.write(m + "\n")
            try:
                accel.cmd_grab(type("A", (), {"url": url, "output": out,
                                              "threads": n, "header": None})())
                self.write("== 完成 ==\n")
            except Exception as e:
                self.write(f"== 失败: {e} ==\n")
            finally:
                accel.log = old
                self.after(0, lambda: self.btn.config(state="normal"))

        threading.Thread(target=run, daemon=True).start()


if __name__ == "__main__":
    App().mainloop()
