#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""学生端——老师发起“文件收集”或学生点「交作业」时弹出的文件提交窗口。

对应学生端「文件提交」：
  · 自动列出老师指定目录中符合扩展名要求的文件，默认全部勾选；
  · 支持把文件/文件夹直接拖进窗口（整窗任意位置均可，松开即加入列表）；
  · 支持「添加文件…」「添加文件夹…」，可取消勾选或移除选中；
  · 老师可限制最多文件数 / 总大小（MB），超限时提示并阻止提交；
  · 底部显示已选数量与总大小；上传时显示进度，可点「停止」取消后续文件；
  · 点「提交选中文件」逐个上传到教师机（复用 /api/submit_upload 签名校验）；
  · 结果以一行 JSON 输出到 stdout，agent 据此回报 done/failed。

用法（agent 调用）：
  labprotect-py collect_dialog.py --server URL --token TOKEN \
      --path /opt/labshare/homework --exts doc,docx,pdf \
      [--max-count 20] [--max-mb 100]
"""
import argparse
import json
import os
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIRS = ["/opt/labshare/homework", "/opt/labshare/作业",
                os.path.expanduser("~/桌面/作业"), os.path.expanduser("~/作业")]

# 单实例锁：同一学生机同一时间只允许一个“文件提交”窗口。
# 以前学生连点几次「交作业」会拉起好几个一模一样的窗口，现在已开着就不再重复打开，
# 尽量把已有窗口提到最前。
_LOCK_FD = None


def collect_lock_path():
    d = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return os.path.join(d, "labprotect-collect-%d.lock" % os.getuid())


def acquire_single_instance():
    """拿到进程级单实例锁返回 True；已有提交窗口开着返回 False。"""
    global _LOCK_FD
    try:
        fd = os.open(collect_lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
    except Exception:
        return True
    try:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except Exception:
        try:
            os.close(fd)
        except Exception:
            pass
        return False
    _LOCK_FD = fd
    try:
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode("ascii"))
    except Exception:
        pass
    return True


def activate_existing_window(name="文件提交"):
    """已有提交窗口在开着：尽量用 wmctrl 提到最前（没有该工具就安静跳过）。"""
    try:
        import shutil
        import subprocess
        if not shutil.which("wmctrl"):
            return
        subprocess.Popen(["wmctrl", "-a", name], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


def _norm_exts(exts):
    if not exts:
        return None
    allow = {e.strip().lower().lstrip(".") for e in str(exts).split(",") if e.strip()}
    return allow or None


def scan_files(path, exts=None, limit=200):
    """按老师的目录与扩展名要求，列出可提交的文件。"""
    allow = _norm_exts(exts)
    folder = (path or "").strip()
    if not folder or not os.path.isdir(folder):
        folder = ""
        for cand in DEFAULT_DIRS:
            if os.path.isdir(cand):
                folder = cand
                break
    files = []
    if not folder:
        return files
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for n in sorted(names):
            if n.startswith("."):
                continue
            if allow and os.path.splitext(n)[1].lower().lstrip(".") not in allow:
                continue
            fp = os.path.join(root, n)
            try:
                if os.path.isfile(fp):
                    files.append(fp)
                    if len(files) >= limit:
                        return files
            except Exception:
                pass
    return files


class CollectDialog:
    """延迟导入 Qt：--scan-only 模式不需要图形环境。"""

    @staticmethod
    def run(server, token, path, exts, max_count=0, max_mb=0.0):
        from PyQt5.QtCore import Qt, QEvent, QTimer
        from PyQt5.QtWidgets import (QApplication, QDialog, QFileDialog,
                                     QHBoxLayout, QLabel, QListWidget,
                                     QListWidgetItem, QMessageBox, QProgressBar,
                                     QPushButton, QVBoxLayout, QWidget)

        max_count = int(max_count or 0)
        max_mb = float(max_mb or 0)

        class _DropList(QListWidget):
            """支持把文件/文件夹直接拖进来加入提交列表。"""

            def __init__(self, dlg):
                super().__init__()
                self._dlg = dlg
                self.setAcceptDrops(True)

            def dragEnterEvent(self, e):
                try:
                    if e.mimeData() is not None and e.mimeData().hasUrls():
                        e.acceptProposedAction()
                        return
                except Exception:
                    pass
                super().dragEnterEvent(e)

            def dragMoveEvent(self, e):
                try:
                    if e.mimeData() is not None and e.mimeData().hasUrls():
                        e.acceptProposedAction()
                        return
                except Exception:
                    pass
                super().dragMoveEvent(e)

            def dropEvent(self, e):
                md = e.mimeData()
                if md is not None and md.hasUrls():
                    paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
                    self._dlg._add_dropped_paths(paths)
                    e.acceptProposedAction()
                else:
                    super().dropEvent(e)

        class _Dialog(QDialog):
            def __init__(self):
                super().__init__()
                self.setWindowTitle("文件提交 - 老师要求提交文件")
                self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
                self.resize(700, 520)
                self.setAcceptDrops(True)
                self.result_data = {"ok": False, "msg": "学生取消提交"}
                self._busy = False
                self._stop = False
                self._prog_trace = []
                self.start_dir = self._pick_start_dir(path)

                v = QVBoxLayout(self)
                title = QLabel("老师发起了文件收集，请勾选要提交的文件：")
                title.setStyleSheet("font-size:15px;font-weight:600;")
                self.title_label = title
                v.addWidget(title)

                info = []
                if exts:
                    info.append("要求类型：%s" % exts.replace(",", "、"))
                if path:
                    info.append("老师指定位置：%s" % path)
                limits = []
                if max_count > 0:
                    limits.append("最多 %d 个文件" % max_count)
                if max_mb > 0:
                    limits.append("总大小不超过 %g MB" % max_mb)
                if limits:
                    info.append("老师限制：" + "，".join(limits))
                info.append("可以直接把文件 / 文件夹拖进这个窗口（整窗都可以放，支持多选/文件夹），"
                            "也可以点「添加文件… / 添加文件夹…」选择")
                sub = QLabel("\n".join(info))
                sub.setWordWrap(True)
                sub.setStyleSheet("color:#666;")
                self.hint_label = sub
                v.addWidget(sub)

                self.list = _DropList(self)
                v.addWidget(self.list, 1)
                auto = scan_files(path, exts, limit=(max_count if max_count > 0 else 200))
                self._add_paths(auto)
                if not auto:
                    hint = QListWidgetItem("（把要交的文件或文件夹直接拖到这里，或点下方「添加文件…」选择）")
                    hint.setFlags(Qt.NoItemFlags)
                    self.list.addItem(hint)

                row = QHBoxLayout()
                b_add = QPushButton("添加文件…")
                b_add.clicked.connect(self._add_files)
                row.addWidget(b_add)
                self.b_folder = QPushButton("添加文件夹…")
                self.b_folder.clicked.connect(self._add_folder)
                row.addWidget(self.b_folder)
                b_del = QPushButton("移除选中")
                b_del.clicked.connect(self._remove_selected)
                row.addWidget(b_del)
                b_all = QPushButton("全选")
                b_all.clicked.connect(lambda: self._set_all(True))
                row.addWidget(b_all)
                b_none = QPushButton("全不选")
                b_none.clicked.connect(lambda: self._set_all(False))
                row.addWidget(b_none)
                row.addStretch()
                v.addLayout(row)

                self.tip = QLabel("")
                self.tip.setStyleSheet("color:#4E5969;")
                v.addWidget(self.tip)
                # 上传进度条：总进度 + 当前文件百分比（老师端同时能看到上传中的机器）
                self.prog = QProgressBar()
                self.prog.setRange(0, 100)
                self.prog.setValue(0)
                self.prog.setTextVisible(True)
                self.prog.setFormat("上传进度 0%")
                self.prog.setFixedHeight(18)
                self.prog.setVisible(False)
                v.addWidget(self.prog)
                self._update_tip()

                bottom = QHBoxLayout()
                bottom.addStretch()
                self.b_stop = QPushButton("停止")
                self.b_stop.setEnabled(False)
                self.b_stop.clicked.connect(self._do_stop)
                bottom.addWidget(self.b_stop)
                b_cancel = QPushButton("稍后再交")
                b_cancel.clicked.connect(self.reject)
                bottom.addWidget(b_cancel)
                self.b_submit = QPushButton("文件提交")
                self.b_submit.setObjectName("primaryBtn")
                self.b_submit.setStyleSheet(
                    "QPushButton{background:#2E7CF6;color:#fff;border:none;"
                    "border-radius:6px;padding:7px 18px;font-size:13px;}"
                    "QPushButton:disabled{background:#A9C8FA;}")
                self.b_submit.clicked.connect(self._submit)
                bottom.addWidget(self.b_submit)
                v.addLayout(bottom)

                # ---- 拖拽上传：整个窗口任意位置都能接文件 ----
                # Qt 的拖拽事件只发给鼠标下那个子控件；只给 QDialog/QListWidget 设
                # acceptDrops 时，拖到标题文字、提示、按钮上会没反应（学生以为不支持
                # 拖拽）。这里给窗口及所有子控件装事件过滤器统一接管，并在拖入时
                # 盖上醒目的“松开鼠标即可添加”提示层。
                self._drop_active = False
                self._drop_overlay = QLabel(
                    "松开鼠标，添加到提交列表\n支持同时拖入多个文件或文件夹", self)
                self._drop_overlay.setAlignment(Qt.AlignCenter)
                self._drop_overlay.setStyleSheet(
                    "QLabel{background: rgba(46,124,246,235); color:#FFFFFF;"
                    " font-size:19px; font-weight:600;"
                    " border:3px dashed #FFFFFF; border-radius:10px;}")
                self._drop_overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                self._drop_overlay.hide()
                self._drop_hide_timer = QTimer(self)
                self._drop_hide_timer.setSingleShot(True)
                self._drop_hide_timer.timeout.connect(self._hide_drop_feedback)
                self.installEventFilter(self)
                for _w in self.findChildren(QWidget):
                    _w.installEventFilter(self)

            # ---- 拖拽事件（整窗接管）----
            def _mime_paths(self, ev):
                try:
                    md = ev.mimeData()
                    if md is None or not md.hasUrls():
                        return []
                    return [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
                except Exception:
                    return []

            def _place_drop_overlay(self):
                try:
                    self._drop_overlay.setGeometry(self.rect().adjusted(10, 10, -10, -10))
                except Exception:
                    pass

            def _show_drop_feedback(self):
                self._drop_hide_timer.stop()
                self._drop_active = True
                self._place_drop_overlay()
                self._drop_overlay.show()
                self._drop_overlay.raise_()
                self.list.setStyleSheet(
                    "QListWidget{border:2px solid #2E7CF6; background:#F2F7FF;}")

            def _hide_drop_feedback(self):
                self._drop_active = False
                try:
                    self._drop_hide_timer.stop()
                    self._drop_overlay.hide()
                    self.list.setStyleSheet("")
                except Exception:
                    pass

            def eventFilter(self, obj, ev):
                t = ev.type()
                if t in (QEvent.DragEnter, QEvent.DragMove):
                    if self._mime_paths(ev):
                        try:
                            ev.acceptProposedAction()
                        except Exception:
                            pass
                        self._show_drop_feedback()
                        return True
                elif t == QEvent.DragLeave:
                    # 在子控件之间移动也会触发 DragLeave；稍等一下，下一个
                    # DragEnter 到来时会取消隐藏，避免提示层闪烁。
                    self._drop_hide_timer.start(240)
                    return False
                elif t == QEvent.Drop:
                    paths = self._mime_paths(ev)
                    if paths:
                        self._hide_drop_feedback()
                        try:
                            ev.acceptProposedAction()
                        except Exception:
                            pass
                        self._add_dropped_paths(paths)
                        return True
                return super().eventFilter(obj, ev)

            def resizeEvent(self, e):
                super().resizeEvent(e)
                self._place_drop_overlay()

            def dragEnterEvent(self, e):
                if self._mime_paths(e):
                    e.acceptProposedAction()
                    self._show_drop_feedback()
                    return
                super().dragEnterEvent(e)

            def dragMoveEvent(self, e):
                if self._mime_paths(e):
                    e.acceptProposedAction()
                    return
                super().dragMoveEvent(e)

            def dropEvent(self, e):
                paths = self._mime_paths(e)
                if paths:
                    self._hide_drop_feedback()
                    self._add_dropped_paths(paths)
                    e.acceptProposedAction()
                else:
                    super().dropEvent(e)

            def _pick_start_dir(self, p):
                p = (p or "").strip()
                if p and os.path.isdir(p):
                    return p
                cands = [os.path.expanduser("~/桌面"), os.path.expanduser("~/Desktop")]
                # 学生端弹窗以 root 服务账户拉起时 ~ 是 /root，这里补上真实学生桌面
                try:
                    for n in sorted(os.listdir("/home")):
                        h = os.path.join("/home", n)
                        if os.path.isdir(h):
                            cands += [os.path.join(h, "桌面"), os.path.join(h, "Desktop")]
                except Exception:
                    pass
                cands.append(os.path.expanduser("~"))
                for cand in cands:
                    if os.path.isdir(cand):
                        return cand
                return "/"

            def _add_paths(self, paths):
                exist = set()
                real_n = 0
                for i in range(self.list.count()):
                    it = self.list.item(i)
                    fp = it.data(Qt.UserRole)
                    if fp:
                        exist.add(fp)
                        real_n += 1
                added = 0
                for p in paths:
                    p = os.path.abspath(p)
                    if not p or p in exist or not os.path.isfile(p):
                        continue
                    try:
                        sz = "%.1f KB" % (os.path.getsize(p) / 1024.0)
                    except Exception:
                        sz = ""
                    it = QListWidgetItem("%s    %s    %s"
                                         % (os.path.basename(p), sz, p))
                    it.setData(Qt.UserRole, p)
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    it.setCheckState(Qt.Checked)
                    self.list.addItem(it)
                    exist.add(p)
                    added += 1
                if added:
                    # 首次真正加入文件后去掉“请拖入或点添加”的占位提示
                    for i in range(self.list.count() - 1, -1, -1):
                        if not self.list.item(i).data(Qt.UserRole):
                            self.list.takeItem(i)
                    try:
                        self.list.scrollToBottom()
                    except Exception:
                        pass
                return added

            def _add_files(self):
                files, _ = QFileDialog.getOpenFileNames(
                    self, "选择要提交的文件", self.start_dir)
                if files:
                    self._add_paths(files)
                    self._update_tip()

            def _add_dropped_paths(self, paths):
                """把拖进窗口的文件/文件夹加入提交列表。

                单个文件按老师要求的扩展名过滤；文件夹递归找符合条件的文件；
                不符合类型或没有可提交文件的给出提示，不让老师这一单莫名失败。
                """
                allow = _norm_exts(exts)
                files, bad, empty_dirs = [], [], []
                for p in paths or []:
                    if not p:
                        continue
                    if os.path.isdir(p):
                        found = scan_files(p, exts, limit=500)
                        if found:
                            files.extend(found)
                        else:
                            empty_dirs.append(os.path.basename(p.rstrip("/")) or p)
                    elif os.path.isfile(p):
                        if allow and os.path.splitext(p)[1].lower().lstrip(".") not in allow:
                            bad.append(os.path.basename(p))
                            continue
                        files.append(p)
                added = self._add_paths(files)
                self._update_tip()
                notes = []
                if added:
                    notes.append("已拖入 %d 个文件" % added)
                if bad:
                    notes.append("忽略 %d 个类型不符的文件（%s）"
                                 % (len(bad), "、".join(bad[:3])))
                if empty_dirs:
                    notes.append("文件夹里没有可提交的文件（%s）"
                                 % "、".join(empty_dirs[:2]))
                if not files:
                    if os.environ.get("LP_COLLECT_SELFTEST") == "1" or \
                            os.environ.get("LP_COLLECT_NOBOX") == "1":
                        self.tip.setText("没有可提交的文件：" + "；".join(notes))
                    else:
                        QMessageBox.information(self, "拖入的文件",
                                                "没有可提交的文件。\n" + "\n".join(notes))
                elif notes:
                    if added:
                        self._last_drop_note = "已拖入 %d 个文件" % added
                        if len(notes) > 1:
                            self._last_drop_note += "；" + "；".join(notes[1:])
                    self.tip.setText(self.tip.text() + "  ·  " + "；".join(notes))
                return added

            def _add_folder(self):
                folder = QFileDialog.getExistingDirectory(
                    self, "选择要提交的文件夹", self.start_dir)
                if not folder:
                    return
                files = scan_files(folder, exts, limit=500)
                if not files:
                    QMessageBox.information(
                        self, "文件夹里没有可提交的文件",
                        "这个文件夹里没有%s文件。"
                        % (("符合类型（%s）的" % exts) if exts else ""))
                    return
                self._add_paths(files)
                self._update_tip()

            def _remove_selected(self):
                for it in self.list.selectedItems():
                    fp = it.data(Qt.UserRole)
                    if fp:
                        self.list.takeItem(self.list.row(it))
                self._update_tip()

            def _set_all(self, on):
                for i in range(self.list.count()):
                    it = self.list.item(i)
                    if it.data(Qt.UserRole):
                        it.setCheckState(Qt.Checked if on else Qt.Unchecked)
                self._update_tip()

            def _checked(self):
                out = []
                for i in range(self.list.count()):
                    it = self.list.item(i)
                    fp = it.data(Qt.UserRole)
                    if fp and it.checkState() == Qt.Checked:
                        out.append(fp)
                return out

            def _size_of(self, fp):
                try:
                    return os.path.getsize(fp)
                except Exception:
                    return 0

            def _total_size(self, files=None):
                total = 0
                for fp in (files if files is not None else self._checked()):
                    try:
                        total += os.path.getsize(fp)
                    except Exception:
                        pass
                return total

            def _update_tip(self):
                files = self._checked()
                n = len(files)
                mb = self._total_size(files) / (1024.0 * 1024.0)
                if not n:
                    self.tip.setText("还没有勾选文件。")
                else:
                    extra = []
                    if max_count > 0:
                        extra.append("上限 %d 个" % max_count)
                    if max_mb > 0:
                        extra.append("上限 %g MB" % max_mb)
                    self.tip.setText("已勾选 %d 个文件，共 %.2f MB%s"
                                     % (n, mb, ("（%s）" % "，".join(extra)) if extra else ""))

            def _do_stop(self):
                self._stop = True
                self.b_stop.setEnabled(False)
                self.tip.setText("正在停止…（正在上传的文件会中断）")

            def _validate(self, files):
                if not files:
                    QMessageBox.information(self, "还没有选择文件",
                                            "请先勾选文件，或点「添加文件…」选择要提交的作业。")
                    return False
                if max_count > 0 and len(files) > max_count:
                    QMessageBox.warning(
                        self, "超过数量限制",
                        "老师限制最多提交 %d 个文件，当前勾选了 %d 个，请取消多选的文件。"
                        % (max_count, len(files)))
                    return False
                if max_mb > 0:
                    size_mb = self._total_size(files) / (1024.0 * 1024.0)
                    if size_mb > max_mb:
                        QMessageBox.warning(
                            self, "超过大小限制",
                            "老师限制总大小不超过 %g MB，当前勾选了 %.2f MB，请减少文件。"
                            % (max_mb, size_mb))
                        return False
                return True

            def _upload_one(self, fp, name, url, base_done, total_bytes,
                            idx, total_files):
                """带进度的分块上传；返回 (ok, err_msg)。逐块 send 以便 UI 显示百分比。"""
                import http.client
                from PyQt5.QtWidgets import QApplication
                sys.path.insert(0, HERE)
                import agent as ag
                with open(fp, "rb") as fh:
                    data = fh.read()
                n = len(data)
                u = urllib.parse.urlsplit(url)
                host = u.hostname or "127.0.0.1"
                port = u.port or (443 if u.scheme == "https" else 80)
                path_q = u.path + (("?" + u.query) if u.query else "")
                try:
                    conn = http.client.HTTPConnection(host, port, timeout=600)
                    conn.putrequest("POST", path_q)
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Content-Length", str(n))
                    for k, v in ag.sig_headers(token, data).items():
                        conn.putheader(k, v)
                    conn.endheaders()
                except Exception as e:
                    return False, "连接教师机失败：%s" % e
                sent = 0
                chunk = 64 * 1024
                last_ui = 0.0
                aborted = False
                try:
                    while sent < n:
                        if self._stop:
                            aborted = True
                            break
                        part = data[sent:sent + chunk]
                        conn.send(part)
                        sent += len(part)
                        now = time.time()
                        done_all = base_done + sent
                        pct = int(done_all * 100 / total_bytes) if total_bytes else 100
                        # 每 30ms 或百分比一变化就刷新一次：小文件也能看到进度在走
                        if (now - last_ui >= 0.03 or sent >= n
                                or pct != getattr(self, "_last_prog_pct", -1)):
                            last_ui = now
                            self._last_prog_pct = pct
                            cur_pct = int(sent * 100 / n) if n else 100
                            self.prog.setValue(pct)
                            if not self._prog_trace or self._prog_trace[-1] != pct:
                                self._prog_trace.append(pct)
                            self.prog.setFormat(
                                "总进度 %d%%  ·  当前文件 %s %d%%"
                                % (pct, name[:(18 if len(name) <= 18 else 15)] + ("…" if len(name) > 18 else ""), cur_pct))
                            self.tip.setText(
                                "正在上传 %d/%d：%s · %d%%（%.1f / %.1f MB）"
                                % (idx, total_files, name, cur_pct,
                                   done_all / 1048576.0, total_bytes / 1048576.0))
                            QApplication.processEvents()
                    if aborted:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        return False, "已停止（未传完）"
                    resp = conn.getresponse()
                    body = resp.read()
                    conn.close()
                    if resp.status == 200 and json.loads(body.decode("utf-8", "ignore") or "{}").get("ok"):
                        return True, ""
                    return False, "HTTP %s %s" % (resp.status, body[:80].decode("utf-8", "ignore"))
                except Exception as e:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    if self._stop:
                        return False, "已停止（未传完）"
                    return False, str(e)

            def _submit(self):
                if self._busy:
                    return
                from PyQt5.QtWidgets import QApplication
                files = self._checked()
                if not self._validate(files):
                    return
                self._busy = True
                self._stop = False
                self.b_submit.setEnabled(False)
                self.b_stop.setEnabled(True)
                self.prog.setValue(0)
                self.prog.setFormat("准备上传…")
                self._last_prog_pct = -1
                self.prog.setVisible(True)
                from PyQt5.QtWidgets import QApplication as _QApp
                _QApp.processEvents()      # 让进度条立刻画出来（不等第一块发完）
                ok_n = 0
                failed = []
                total = len(files)
                total_bytes = sum(self._size_of(f) for f in files) or 1
                base_done = 0
                try:
                    for idx, fp in enumerate(files, 1):
                        if self._stop:
                            break
                        name = os.path.basename(fp)
                        self.tip.setText("准备上传 %d/%d：%s" % (idx, total, name))
                        self.prog.setValue(int(base_done * 100 / total_bytes))
                        QApplication.processEvents()
                        qs = urllib.parse.quote(name)
                        url = ("%s/api/submit_upload?token=%s&name=%s"
                               % (server.rstrip("/"), urllib.parse.quote(token), qs))
                        ok, err = self._upload_one(fp, name, url, base_done,
                                                   total_bytes, idx, total)
                        if ok:
                            ok_n += 1
                        else:
                            failed.append("%s: %s" % (name, err))
                        base_done += self._size_of(fp)
                        self.prog.setValue(int(base_done * 100 / total_bytes))
                        QApplication.processEvents()
                finally:
                    self.b_stop.setEnabled(False)
                    self.b_submit.setEnabled(True)
                    self._busy = False
                # 小文件在局域网里可能几十毫秒就传完：让 100% 停留一下再收起，
                # 否则进度条一闪而过，看起来像“没动/没出现”。
                try:
                    self.prog.setValue(100)
                    self.prog.setFormat("上传完成 100%")
                    _QApp.processEvents()
                    if os.environ.get("LP_COLLECT_NOBOX") != "1":
                        time.sleep(0.35)
                except Exception:
                    pass
                self.prog.setVisible(False)
                stopped = self._stop
                if stopped:
                    msg = "已停止提交：成功 %d/%d 份" % (ok_n, total)
                else:
                    msg = "成功提交 %d/%d 份" % (ok_n, total)
                if failed:
                    msg += "，失败 %d 份：\n%s" % (len(failed), "\n".join(failed[:5]))
                    if os.environ.get("LP_COLLECT_NOBOX") != "1":
                        QMessageBox.warning(self, "提交结果", msg)
                else:
                    if os.environ.get("LP_COLLECT_NOBOX") != "1":
                        QMessageBox.information(self, "提交完成", msg)
                self.result_data = {"ok": (ok_n > 0 and not failed), "msg": msg}
                self.accept()

        app = QApplication.instance() or QApplication(sys.argv[:1])
        try:
            import fontsetup
            fontsetup.apply(app)
        except Exception:
            pass
        dlg = _Dialog()
        if os.environ.get("LP_COLLECT_SELFTEST") == "1":
            # 自动化自检：不弹出模态窗口，直接返回预填列表信息
            if os.environ.get("LP_COLLECT_AUTORUN") == "1":
                # 真正走一遍带进度条的分块上传（跳过完成弹窗），返回结果与进度轨迹
                dlg._submit()
                return {"ok": bool(dlg.result_data.get("ok")),
                        "msg": dlg.result_data.get("msg", ""),
                        "prog_trace": list(dlg._prog_trace),
                        "final_tip": dlg.tip.text()}
            info_out = {"ok": True, "msg": "selftest", "count": dlg.list.count(),
                        "checked": len(dlg._checked()), "files": dlg._checked(),
                        "tip": dlg.tip.text(), "has_prog": hasattr(dlg, "prog"),
                        "prog_visible_init": dlg.prog.isVisible(),
                        "accept_drops": bool(dlg.acceptDrops()),
                        "list_accept_drops": bool(dlg.list.acceptDrops()),
                        "drop_list_cls": dlg.list.__class__.__name__,
                        "has_overlay": hasattr(dlg, "_drop_overlay"),
                        "has_filter": bool(dlg.title_label is not None)}
            # 模拟真实拖放事件，验证拖到窗口任意控件（标题/提示/列表/对话框）
            # 都能被事件过滤器接住、提示层随拖入出现并在松手后消失。
            sim_paths = os.environ.get("LP_COLLECT_DND_TEST_PATHS", "")
            if sim_paths:
                from PyQt5.QtCore import QMimeData, QUrl, QPoint
                from PyQt5.QtGui import QDragEnterEvent, QDropEvent
                paths = [x for x in sim_paths.split("|") if x]
                dnd_res = {}
                _only = os.environ.get("LP_COLLECT_DND_TARGET", "")
                for _name, _w in (("title", dlg.title_label),
                                  ("hint", dlg.hint_label),
                                  ("list", dlg.list),
                                  ("dialog", dlg)):
                    if _only and _name != _only:
                        continue
                    md = QMimeData()
                    md.setUrls([QUrl.fromLocalFile(x) for x in paths])
                    enter = QDragEnterEvent(QPoint(10, 10), Qt.CopyAction, md,
                                            Qt.LeftButton, Qt.NoModifier)
                    QApplication.sendEvent(_w, enter)
                    on = bool(dlg._drop_active) and not dlg._drop_overlay.isHidden()
                    dr = QDropEvent(QPoint(10, 10), Qt.CopyAction, md,
                                    Qt.LeftButton, Qt.NoModifier)
                    QApplication.sendEvent(_w, dr)
                    off = (not dlg._drop_active) and dlg._drop_overlay.isHidden()
                    dnd_res[_name] = {
                        "enter_accepted": bool(enter.isAccepted()),
                        "drop_accepted": bool(dr.isAccepted()),
                        "overlay_on": on, "overlay_off": off,
                        "count": dlg.list.count(),
                    }
                info_out["dnd"] = dnd_res
                info_out["count"] = dlg.list.count()
                info_out["checked"] = len(dlg._checked())
                info_out["tip"] = dlg.tip.text()
                info_out["files"] = dlg._checked()
            drop_env = os.environ.get("LP_COLLECT_DROP_PATHS", "")
            if drop_env:
                added = dlg._add_dropped_paths([x for x in drop_env.split("|") if x])
                info_out.update({"drop_added": added,
                                 "drop_count": dlg.list.count(),
                                 "drop_checked": len(dlg._checked()),
                                 "drop_tip": dlg.tip.text()})
            return info_out
        try:
            dlg.exec_()
            return dlg.result_data
        except Exception as e:
            return {"ok": False, "msg": "提交窗口异常：%s" % e}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--path", default="")
    ap.add_argument("--exts", default="")
    ap.add_argument("--max-count", type=int, default=0)
    ap.add_argument("--max-mb", type=float, default=0.0)
    ap.add_argument("--scan-only", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--autorun", action="store_true",
                    help="自检用：直接执行一次上传（需配合 --selftest，不弹完成提示）")
    a = ap.parse_args()

    if a.scan_only:
        files = scan_files(a.path, a.exts, limit=(a.max_count if a.max_count > 0 else 200))
        print(json.dumps({"ok": True, "files": files}, ensure_ascii=False))
        return 0
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    if a.selftest:
        os.environ["LP_COLLECT_SELFTEST"] = "1"
    if a.autorun:
        os.environ["LP_COLLECT_AUTORUN"] = "1"
        os.environ["LP_COLLECT_NOBOX"] = "1"
        os.environ["LP_COLLECT_SELFTEST"] = "1"
    if not a.selftest:
        # 单实例：窗口已经开着就不再开第二个（连点「交作业」/老师重复发起都只保留一个）
        if not acquire_single_instance():
            activate_existing_window()
            print(json.dumps({"ok": True, "reused": True,
                              "msg": "文件提交窗口已经打开，未重复打开"},
                             ensure_ascii=False), flush=True)
            return 0
    res = CollectDialog.run(a.server, a.token, a.path, a.exts,
                            a.max_count, a.max_mb)
    print(json.dumps(res, ensure_ascii=False), flush=True)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
