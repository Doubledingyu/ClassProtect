# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
课堂管理系统 - 管理端桌面程序 v1.0
功能：还原管控（冻结/解冻/一键还原/多点还原/定时还原）、密码安全体系、
      功能室分组、锁屏/解锁、消息、文件分发、USB管控、关机重启、
      批量装机/卸载/系统更新、监控终端（实时截图）、广播教学、
      上网控制、考试模式、IP配置、资产管理
运行: /opt/labprotect-manager/start-manager.sh（桌面图标/开始菜单，普通用户即可，无需 sudo）
默认密码：首次登录后请立即在「设置」页修改
"""
import sys
import os
import re
import json
import time
import io
import base64
import queue
import threading
import traceback

import requests

# 局域网管理软件不应继承系统 HTTP 代理，否则 127.0.0.1/内网请求可能被代理误路由。
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
requests.Session.trust_env = False
# 管理端用包内自带 Python 3.8 + PyQt5 启动时，启动器会给本进程设置 PYTHONHOME/PYTHONPATH。
# 这两个变量绝不能传给子进程（浏览器、xdg-open、系统 python 辅助脚本），否则子进程会
# 加载到包内裁剪过的 Python 3.8 运行时，出现“管理端里调不起奇安信浏览器”等怪问题。
# 当前进程的 sys.path 已在解释器启动时确定，这里清掉环境变量不影响管理端自己。
os.environ.pop("PYTHONHOME", None)
os.environ.pop("PYTHONPATH", None)


def _ensure_desktop_env(env=None, uid=None):
    """补全启动浏览器/桌面程序需要的会话环境（缺了也不会覆盖已有值）。"""
    env = os.environ if env is None else env
    try:
        uid = os.getuid() if uid is None else int(uid)
    except Exception:
        uid = 0
    rt = str(env.get("XDG_RUNTIME_DIR") or "").strip()
    if (not rt) or (not os.path.isdir(rt)):
        cand = "/run/user/%d" % uid
        if os.path.isdir(cand):
            rt = cand
            env["XDG_RUNTIME_DIR"] = rt
    if rt:
        bus = os.path.join(rt, "bus")
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(bus):
            env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=%s" % bus
        if not env.get("WAYLAND_DISPLAY"):
            for wl in ("wayland-0", "wayland-1"):
                if os.path.exists(os.path.join(rt, wl)):
                    env["WAYLAND_DISPLAY"] = wl
                    break
    env.setdefault("DISPLAY", ":0")
    return env


# 本地打开多条网址时，逐个交给浏览器：第一条给足冷启动时间（奇安信/Chromium 内核
# 冷启动要 1~3 秒），后续 450ms 一条。以前一次性同时调 N 次 xdg-open，Chromium 多实例
# 同时抢同一 profile 的 SingletonLock，容易卡死成“无窗口的后台进程”，之后桌面点浏览器
# 也只把网址转给这个卡住的实例，表现为整机浏览器打不开。
LOCAL_OPEN_GAP_MS = 1200


def _spawn_open_url(url):
    """QDesktopServices 没能调起浏览器时的兜底：用干净环境直接调 xdg-open。"""
    try:
        import shutil
        import subprocess
        env = _ensure_desktop_env(dict(os.environ))
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        exe = shutil.which("xdg-open") or "/usr/bin/xdg-open"
        if not os.path.isfile(exe):
            return False
        subprocess.Popen([exe, str(url)], env=env, cwd=os.path.expanduser("~"),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except Exception:
        return False
from PyQt5.QtWidgets import (
    QTreeWidget, QTreeWidgetItem,
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QTableWidget,
    QMenu, QFrame,
    QTableWidgetItem, QPushButton, QLabel, QLineEdit, QMessageBox, QFileDialog,
    QProgressBar, QTabWidget, QPlainTextEdit, QComboBox, QDialog, QGroupBox,
    QGridLayout, QTimeEdit, QCheckBox, QInputDialog, QFormLayout, QTextEdit,
    QRadioButton,
    QSpinBox, QSizePolicy, QHeaderView, QScrollArea, QToolButton,
    QStackedWidget, QListWidget, QListWidgetItem, QSplitter, QRubberBand,
)
from PyQt5.QtGui import (QPixmap, QGuiApplication, QIcon, QColor, QBrush, QImage,
                         QPainter, QPen, QFont, QFontMetrics, QLinearGradient,
                         QPainterPath, QPolygonF, QDesktopServices, QPalette,
                         QCursor, QSessionManager)
from PyQt5.QtCore import (Qt, QTimer, QTime, QThread, pyqtSignal, QRect, QPoint,
                          QRectF, QSize, QPointF, QUrl, QEvent)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from server import start_server, DB_PATH  # noqa: E402
from common.security import make_hash, verify_hash, password_strength  # noqa: E402

SERVER_PORT = int(os.environ.get("LABPROTECT_PORT", "8600"))
# 机器表格列下标（写死数字出过 bug：广播房间取成了 MAC 列）
COL_CHECK, COL_NAME, COL_IP, COL_MAC, COL_ROOM, COL_OS = 0, 1, 2, 3, 4, 5
COL_STATE, COL_FROZEN, COL_LOCKED, COL_USB = 6, 7, 8, 9
COL_MEM, COL_DISK, COL_NET, COL_NOTE = 10, 11, 12, 13
TABLE_COLS = 14
ROOM_COL = COL_ROOM
BASE = f"http://127.0.0.1:{SERVER_PORT}"

# 应用身份：任务栏图标/窗口分组依赖这三项。
# 不设置时 Qt 会用脚本名当 WM_CLASS，任务栏只能显示 python3 的默认图标。
APP_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ID = "labprotect-manager"
ICON_PATH = os.path.join(APP_DIR, "labprotect.png")


def _window_icon_path():
    """窗口图标用 ≤128px 的 PNG。

    实测 Qt 5.15 的 xcb 后端：把 256×256 / 512×512 的大图设成窗口图标时
    _NET_WM_ICON 会被写成空，UKUI 任务栏/标题栏就退回 python 默认图标；
    128 及以下的尺寸能正常写入。
    """
    for p in (
        os.path.join(APP_DIR, "assets", "icons", "labprotect-128.png"),
        os.path.join(APP_DIR, "assets", "icons", "labprotect-64.png"),
        os.path.join(APP_DIR, "labprotect-128.png"),
        os.path.join(APP_DIR, "labprotect-64.png"),
        "/usr/share/icons/hicolor/128x128/apps/labprotect.png",
        "/usr/share/icons/hicolor/64x64/apps/labprotect.png",
        ICON_PATH,
    ):
        try:
            if p and os.path.isfile(p):
                return p
        except Exception:
            pass
    return ICON_PATH


# 系统会话正在结束（关机/重启/注销）标志。
# UKUI 的会话管理器通过 XSMP 请求应用退出；如果主窗口 closeEvent 仍然 ignore
# （为了“点关闭收起到顶部悬浮条”），会话管理器会中止关机/注销并弹出
# “manager.py取消了本次操作”。收到会话结束请求时必须放行关闭并退出。
_SESSION_ENDING = False
_MAIN_WIN = None


def _session_ending():
    if _SESSION_ENDING:
        return True
    try:
        return bool(QGuiApplication.isSavingSession())
    except Exception:
        return False


def _shutdown_for_session():
    """系统正在关机/重启/注销：放行窗口关闭并退出，不阻碍系统操作。"""
    global _SESSION_ENDING
    _SESSION_ENDING = True
    win = globals().get("_MAIN_WIN")
    if win is not None:
        try:
            win._allow_close = True
            win._closing_win = True
        except Exception:
            pass
        try:
            win._close_teacher_bar()
        except Exception:
            pass
        try:
            win.close()
        except Exception:
            pass
    try:
        app = QApplication.instance()
        if app is not None:
            app.closeAllWindows()
            app.quit()
    except Exception:
        pass


def _on_session_commit(sm=None):
    """XSMP 注销/关机：commitDataRequest。"""
    try:
        if sm is not None:
            sm.setRestartHint(QSessionManager.RestartNever)
    except Exception:
        pass
    _shutdown_for_session()
    try:
        if sm is not None:
            sm.release()
    except Exception:
        pass


def _on_session_save(sm=None):
    """XSMP 保存会话状态请求（saveStateRequest）。

    注意：XSMP 的 SaveYourself 不只在注销时发——客户端刚注册到会话管理器时
    UKUI 也会发一次（Wayland 下约在 QApplication 创建后 0.1 秒）。这里只能
    回应“状态已保存”，绝不能调用 _shutdown_for_session()/app.quit()，否则
    管理端刚启动就自我退出（登录窗口来不及显示、退出码 0，桌面表现就是
    “双击图标没反应”）。真正要退出的注销/关机走 commitDataRequest
    （_on_session_commit）以及 logind 的 PrepareForShutdown。
    """
    try:
        if sm is not None:
            sm.setRestartHint(QSessionManager.RestartNever)
    except Exception:
        pass
    try:
        if sm is not None:
            sm.release()
    except Exception:
        pass


def _install_session_handlers(app):
    """接住 XSMP（UKUI 会话管理器）和 logind 的关机/重启/注销通知。"""
    try:
        app.commitDataRequest.connect(_on_session_commit)
    except Exception:
        pass
    try:
        app.saveStateRequest.connect(_on_session_save)
    except Exception:
        pass
    # systemd-logind：正在关机/重启时放行退出（休眠/睡眠不退出，管理端保持运行）
    try:
        from PyQt5.QtDBus import QDBusConnection
        bus = QDBusConnection.systemBus()
        bus.connect("org.freedesktop.login1", "/org/freedesktop/login1",
                    "org.freedesktop.login1.Manager", "PrepareForShutdown",
                    lambda active: _shutdown_for_session() if active else None)
    except Exception:
        pass


def _real_home():
    """当前图形登录用户的真实家目录。

    管理端被提权/以 root 运行时 os.path.expanduser("~") 是 /root，
    老师保存的白板、导出文件全跑到 /root 里，界面上根本找不见。
    这里尽量定位真正在桌面前操作的普通用户家目录。
    """
    try:
        if os.geteuid() != 0:
            return os.path.expanduser("~")
    except Exception:
        pass
    for k in ("SUDO_USER", "PKEXEC_USER", "USER", "LOGNAME"):
        u = (os.environ.get(k) or "").strip()
        if u and u != "root" and os.path.isdir(os.path.join("/home", u)):
            return os.path.join("/home", u)
    # 找当前图形会话/桌面进程（ukui/peony/mate/gnome/Xorg…）的 uid
    try:
        import pwd
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    cmd = f.read().decode("utf-8", "ignore")
            except Exception:
                continue
            if not any(k in cmd for k in ("ukui-session", "ukui-wm", "peony",
                                          "mate-session", "gnome-session",
                                          "ksmserver", "kwin_x11", "Xorg")):
                continue
            try:
                uid = os.stat("/proc/" + pid).st_uid
                if uid >= 1000:
                    d = pwd.getpwuid(uid).pw_dir
                    if d and os.path.isdir(d) and not d.startswith("/root"):
                        return d
            except Exception:
                continue
    except Exception:
        pass
    try:
        cands = [os.path.join("/home", n) for n in os.listdir("/home")
                 if not n.startswith(".") and os.path.isdir(os.path.join("/home", n))]
        if cands:
            return max(cands, key=lambda x: os.path.getmtime(x))
    except Exception:
        pass
    return os.path.expanduser("~")


def _user_desktop():
    """真实用户的桌面目录（中文「桌面」优先，其次 Desktop/图片/文档/家目录）。"""
    home = _real_home()
    for n in ("桌面", "Desktop"):
        d = os.path.join(home, n)
        if os.path.isdir(d):
            return d
    for n in ("图片", "Pictures", "文档", "Documents"):
        d = os.path.join(home, n)
        if os.path.isdir(d):
            return d
    return home


def export_dir(create=True):
    """白板/屏幕笔/拍照/下载/导出文件的默认保存目录：桌面/课堂管理系统。

    统一放在桌面的「课堂管理系统」文件夹里，老师一眼就能找到。
    """
    d = os.path.join(_user_desktop(), "课堂管理系统")
    # 1.0.8 改名兼容：老版本保存目录叫「机房还原」，首次运行时自动改名成新目录，
    # 老师之前存的白板/截图/作业文件不丢（只在旧目录存在且新目录不存在时迁移）。
    try:
        _old_save = os.path.join(_user_desktop(), "机房还原")
        if not os.path.isdir(d) and os.path.isdir(_old_save):
            os.rename(_old_save, d)
    except Exception:
        pass
    if create:
        try:
            os.makedirs(d, exist_ok=True)
            _fix_owner(d)
        except Exception:
            return _user_desktop()
    return d


def _fix_owner(path):
    """root 往用户目录写文件后把属主改回该用户，避免用户删不掉/改不了。"""
    try:
        if os.geteuid() != 0:
            return
        import pwd
        st = os.stat(_real_home())
        os.chown(path, st.st_uid, st.st_gid)
    except Exception:
        pass


def _mime_local_paths(mime):
    """从拖放事件的 MIME 数据里取本地文件路径。"""
    out = []
    try:
        if mime is not None and mime.hasUrls():
            for u in mime.urls():
                if u.isLocalFile():
                    p = u.toLocalFile()
                    if p:
                        out.append(p)
    except Exception:
        pass
    return out
def _read_app_ver(default="1.0.8"):
    try:
        with open(os.path.join(APP_DIR, "VERSION"), "r", encoding="utf-8") as f:
            v = f.read().strip()
        return v or default
    except Exception:
        return default


APP_VER = _read_app_ver()


def _client_ver_tuple(v):
    """把 "3.1.96" / "3.1.96-rc1" 解析成 (3,1,96)；解析不出返回 ()。"""
    nums = re.findall(r"\d+", str(v or ""))
    if not nums:
        return ()
    try:
        return tuple(int(x) for x in nums[:4])
    except Exception:
        return ()


def _client_ver_ge(v, need):
    """学生端版本是否 >= need（如 (3,1,96)）；未知版本按“旧版”处理。

    版本号自 1.0.0 起重置为正式版本线（1.x 已包含此前 3.1.x 的全部功能），
    因此对旧版本线的门槛（need 主版本为 3）时，1.x 一律视为满足；
    旧版本线（3.x）之间仍按数值比较。
    """
    cur = _client_ver_tuple(v)
    if not cur:
        return False
    need = tuple(need)
    if cur[0] == 1 and need and need[0] == 3:
        return True
    cur = cur + (0,) * (len(need) - len(cur))
    return cur >= need


# 会话状态（登录后填充）
SESSION = {"token": "", "pw_hash": ""}


class SessionExpired(Exception):
    """登录会话已失效（服务重启/会话过期/改密后被吊销）。

    api() 收到 401 时只弹一次重新登录窗；取消登录或重登后仍失败则抛这个异常，
    由调用方（或全局异常兜底）安静处理，不再反复弹模态框。
    """


def signed_headers(path, method="post"):
    """构造带会话令牌 + 防重放字段的请求头"""
    import secrets
    h = {"Authorization": f"Bearer {SESSION['token']}"}
    if method == "post":
        h["X-Nonce"] = secrets.token_hex(12)
        h["X-Ts"] = f"{time.time():.3f}"
    return h

# 需要密码二次确认的危险操作。
# 批量关机/重启是课堂高频动作（下课前关机器），不设管理密码，和极域一样直接下发。
DANGEROUS = {"unfreeze", "restore", "uninstall", "system_update",
             "net_off", "use_baseline", "software_deploy", "reset_baseline"}

# 全局样式主题（现代扁平风）
STYLE = """
/* ===== 麒麟 UKUI 风格配色 ===== */
QWidget { background: transparent; color: #1D2129; }
QMainWindow, QDialog {
    background: #F7F8FA;
    color: #1D2129;
    font-family: "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", sans-serif;
    font-size: 13px;
}
/* 全局 QWidget 透明会让 QMenu（远程命令下拉、右键菜单）在麒麟合成器下透出底层文字，
   必须显式给菜单/下拉列表/提示框铺不透明底色 */
QMenu {
    background: #FFFFFF;
    color: #1D2129;
    border: 1px solid #DCDFE6;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    background: transparent;
    color: #1D2129;
    padding: 6px 24px 6px 12px;
    border-radius: 4px;
}
QMenu::item:selected { background: #EAF2FE; color: #1557C0; }
QMenu::item:disabled { color: #C9CDD4; }
QMenu::separator { height: 1px; background: #EBEDF0; margin: 4px 8px; }
/* 全局 QWidget 透明会让下拉弹窗（QComboBoxPrivateContainer）在麒麟合成器下透出
   底层文字，看着像“下拉显示乱了/看不清”；容器和列表必须显式铺白底 */
QComboBoxPrivateContainer {
    background: #FFFFFF;
    border: 1px solid #DCDFE6;
    border-radius: 6px;
}
QComboBox QAbstractItemView {
    background: #FFFFFF;
    color: #1D2129;
    border: 1px solid #DCDFE6;
    border-radius: 6px;
    padding: 4px 0;
    outline: 0;
    selection-background-color: #EAF2FE;
    selection-color: #1557C0;
    show-decoration-selected: 1;
}
/* 下拉项太挤时文字上下被切、悬浮没反应：统一 30px 行高 + 悬浮/选中高亮 */
QComboBox QAbstractItemView::item {
    min-height: 30px;
    padding: 4px 12px;
    color: #1D2129;
}
QComboBox QAbstractItemView::item:hover {
    background: #F5F9FF;
    color: #1D2129;
}
QComboBox QAbstractItemView::item:selected {
    background: #EAF2FE;
    color: #1557C0;
}
QToolTip {
    background: #FFFFFF;
    color: #1D2129;
    border: 1px solid #DCDFE6;
    padding: 4px 6px;
}

/* ---- 实时监控画面墙 ---- */
#liveTile {
    background: #ffffff;
    border: 1px solid #EBEDF0;
    border-radius: 8px;
}
/* 选中只描边不填色：50 台默认全勾，填色会让整面墙变成一片蓝，反而看不出重点 */
#liveTile[checked="1"] {
    background: #FFFFFF;
    border: 1px solid #2E7CF6;
    outline: 1px solid #2E7CF6;
}
#liveTile:hover { border-color: #BCD3F8; }
/* 50 台一屏时格子小、状态点被收起来了，靠整格变灰让老师一眼看出哪台掉线 */
#liveTile[offline="1"] {
    background: #F7F8FA;
    border: 1px solid #EBEDF0;
}
#liveTile[offline="1"][checked="1"] {
    background: #F7F8FA;
    border: 1px solid #BCD3F8;
}
#livePic {
    background: #EEF1F6;
    color: #86909C;
    border-radius: 5px;
    font-size: 12px;
}
#liveName {
    color: #1D2129;
    font-size: 12px;
}
#liveDot { color: #00B42A; font-size: 13px; }
#liveDot[off="1"] { color: #C9CDD4; }
/* 休眠中：橙色状态点（不算离线，可远程唤醒） */
#liveDot[off="2"] { color: #FF7D00; }
#liveTile[sleeping="1"] { background: #FFF9F0; border: 1px solid #FFD591; }
/* 管理端本机（与学生端互斥）：虚线边框，不参与勾选与控制 */
#liveTile[local="1"] { background: #F7F9FC; border: 1px dashed #A9B0BB; }
#liveAge { color: #86909C; font-size: 11px; }
/* 学生举手：红色小角标，一眼能找到是谁在举手 */
#liveHand {
    background: #F53F3F;
    color: #FFFFFF;
    border-radius: 3px;
    padding: 0 4px;
    font-size: 10px;
}
#wallStat { color: #4E5969; font-size: 12px; }

/* 顶部标签栏：分段控件风格 */
QTabWidget { background: #F7F8FA; }QTabBar { background: #F7F8FA; }
QTabWidget::pane {
    border: none;
    background: #ffffff;
    border-radius: 6px;
    margin-top: 6px;
}
QTabWidget::tab-bar { alignment: left; }
QTabBar::tab {
    background: #F2F3F5;
    color: #4E5969;
    padding: 9px 22px;
    margin: 6px 3px 0 0;
    border-radius: 6px;
    font-size: 13px;
    font-weight: 500;
}
QTabBar::tab:hover { background: #EBEDF0; color: #1D2129; }
QTabBar::tab:selected {
    background: #EAF2FE;
    color: #1557C0;
    font-weight: 600;
    border: none;
    border-bottom: 2px solid #2E7CF6;
}

/* 按钮：中文界面用更大的点击面积，hover 走麒麟蓝描边 */
QPushButton {
    background: #ffffff;
    color: #1D2129;
    border: 1px solid #E5E6EB;
    border-radius: 6px;
    padding: 6px 14px;
    min-height: 20px;
    font-size: 13px;
}
QPushButton:hover { background: #EEF0F3; border-color: #2E7CF6; color: #1557C0; }
QPushButton:pressed { background: #E5E6EB; }
QPushButton:disabled { color: #C9CDD4; background: #F7F8FA; }

/* 主操作按钮：每屏只留一个，指向"老师现在该点的下一步" */
QPushButton#primaryBtn {
    background: #2E7CF6;
    color: #FFFFFF;
    border: 1px solid #2E7CF6;
    font-weight: 600;
    padding: 6px 18px;
}
QPushButton#primaryBtn:hover { background: #1E6AE0; border-color: #1E6AE0; color: #FFFFFF; }
QPushButton#primaryBtn:pressed { background: #1557C0; }
QPushButton#primaryBtn:disabled { background: #C9CDD4; border-color: #C9CDD4; color: #FFFFFF; }

/* 次级/危险按钮，用于"停止广播""清空"这类要看得见但别误点的动作 */
QPushButton#dangerBtn {
    background: #FFFFFF;
    color: #D93026;
    border: 1px solid #F5B5B0;
}
QPushButton#dangerBtn:hover { background: #FEF1F0; border-color: #D93026; }

/* 表格：斑马纹 + 蓝色高亮 */
QTableWidget {
    background: #ffffff;
    alternate-background-color: #FAFBFC;
    gridline-color: #f0f0f2;
    border: 1px solid #E5E6EB;
    border-radius: 6px;
    selection-background-color: #2E7CF6;
    selection-color: #ffffff;
    padding: 2px;
}
QTableWidget::item { padding: 5px 6px; border: none; }
QTableWidget::item:selected { background: #2E7CF6; color: #ffffff; }
QHeaderView::section {
    background: #F7F8FA;
    color: #4E5969;
    border: none;
    border-bottom: 1px solid #E5E6EB;
    padding: 8px 6px;
    font-weight: 600;
    font-size: 12px;
}

/* 分组卡片 */
QGroupBox {
    background: #ffffff;
    border: 1px solid #E5E6EB;
    border-radius: 6px;
    margin-top: 10px;
    padding: 15px 12px 12px 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 14px;
    padding: 0 6px;
    background: #ffffff;
    color: #1D2129;
    font-size: 13px;
    font-weight: 600;
}

/* 输入控件 */
QLineEdit, QComboBox, QSpinBox, QTimeEdit, QPlainTextEdit, QTextEdit {
    background: #ffffff;
    color: #1D2129;
    border: 1px solid #E5E6EB;
    border-radius: 6px;
    padding: 6px 9px;
    min-height: 18px;
    font-size: 13px;
    selection-background-color: #2E7CF6;
    selection-color: #ffffff;
}
/* 隐藏数字/时间控件自带的上下箭头（macOS 风格不显示） */
QSpinBox::up-button, QSpinBox::down-button,
QTimeEdit::up-button, QTimeEdit::down-button {
    width: 0;
    border: none;
    background: transparent;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTimeEdit:focus {
    border: 2px solid #2E7CF6;
    padding: 5px 8px;
}
/* 下拉框专属：右侧留出 32px 给箭头，长文字不再被小三角压住；
   combobox-popup:0 让弹出列表按内容自适应宽度（长选项不被截断） */
QComboBox {
    padding: 6px 32px 6px 10px;
    combobox-popup: 0;
}
QComboBox:focus { padding: 5px 31px 5px 9px; }
/* 下拉箭头交给 Qt 自己画：之前用 border 拼 CSS 三角，
   Qt 的 QSS 不支持这种写法，渲染出来是个灰色小方块。 */
QComboBox::drop-down {
    border: none;
    width: 28px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}
QComboBox::drop-down:hover {
    background: #F2F3F5;
    border-top-right-radius: 5px;
    border-bottom-right-radius: 5px;
}

QLabel { color: #1D2129; }
QAbstractItemView {
    background: #ffffff;
    color: #1D2129;
    border: 1px solid #E5E6EB;
    border-radius: 6px;
    selection-background-color: #2E7CF6;
    selection-color: #ffffff;
}
QAbstractItemView::item { padding: 5px; }
QAbstractItemView::item:hover { background: #F7F8FA; }
/* 勾选框：显式给边框、底色和对勾图片。
   只写 width/height 的话，麒麟主题下会渲染成空白，真机上根本看不到勾选框 */
QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border: 1px solid #A9B0BB;   /* 离线卡片是浅灰底，边框太浅会看不出方框 */
    border-radius: 3px;
    background: #FFFFFF;
}
QCheckBox::indicator:hover { border-color: #2E7CF6; }
QCheckBox::indicator:checked {
    background: #2E7CF6;
    border-color: #2E7CF6;
    image: url(@CHECK@);
}
QCheckBox::indicator:disabled { border-color: #E5E6EB; background: #F7F8FA; }
/* 单选按钮：跟勾选框同源的坑——只给尺寸不给样式，麒麟主题下会渲染成空白。
   这里用"粗蓝环 + 白芯"画选中态，不依赖任何图片资源。 */
QRadioButton::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid #A9B0BB;
    border-radius: 9px;
    background: #FFFFFF;
}
QRadioButton::indicator:hover { border-color: #2E7CF6; }
QRadioButton::indicator:checked {
    border: 5px solid #2E7CF6;
    background: #FFFFFF;
}
QRadioButton::indicator:disabled { border-color: #E5E6EB; background: #F7F8FA; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #C9CDD4; border-radius: 5px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #C9CDD4; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; }
QScrollBar::handle:horizontal { background: #C9CDD4; border-radius: 5px; min-width: 24px; }
QToolTip {
    background: #1D2129;
    color: #ffffff;
    border: none;
    border-radius: 6px;
    padding: 6px 9px;
}

#auditTip { color: #86909C; font-size: 12px; padding: 2px 0 8px 2px; }
/* 表单区块标题：比正文重一档，与说明文字区分 */
#hintCard {
    background: #F7F8FA;
    border: 1px solid #F2F3F5;
    border-left: 3px solid #B8C0CC;
    border-radius: 6px;
    color: #4E5969;
    font-size: 12px;
    padding: 8px 11px;
    margin-top: 14px;
}
#formSec {
    color: #1D2129;
    font-size: 13px;
    font-weight: 600;
    padding: 10px 0 4px 0;
}


/* ===== 班级模型 / 事件与消息 / 状态栏 ===== */
#classModel {
    background: #FFFFFF;
    border: 1px solid #EBEDF0;
    border-radius: 8px;
}
#cmTitle {
    font-size: 13px;
    font-weight: 600;
    color: #1D2129;
    padding: 2px 0 0 1px;
}
QPushButton#cmToggle {
    background: transparent;
    border: none;
    color: #86909C;
    font-size: 14px;
    padding: 0;
}
QPushButton#cmToggle:hover { color: #1557C0; background: #EAF2FE; border-radius: 4px; }
#cmTree { background: transparent; border: none; font-size: 13px; color: #1D2129; }
#cmTree::item { padding: 3px 0; border-radius: 4px; }
#cmTree::item:hover { background: #F5F6F8; }
#cmTree::item:selected { background: #EAF2FE; color: #1557C0; }
#eventPanel { background: transparent; }
#evText {
    background: #FFFFFF;
    border: 1px solid #EBEDF0;
    border-left: 3px solid #2E7CF6;
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 12px;
    color: #1D2129;
}
QPushButton#linkBtn {
    background: transparent;
    border: none;
    color: #2E7CF6;
    font-size: 12px;
    padding: 0 4px;
}
QPushButton#linkBtn:hover { color: #1557C0; }
QPushButton#moreBtn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    color: #4E5969;
    font-size: 13px;
    padding: 2px 10px;
    margin: 4px 2px 0 0;
}
QPushButton#moreBtn:hover { background: #EBEDF0; color: #1D2129; }
#sbItem { color: #86909C; font-size: 12px; padding: 0 10px; }
#sbConn { color: #00B42A; font-size: 12px; padding: 0 10px 0 4px; }
#sbConn[down="1"] { color: #F53F3F; }
QStatusBar { background: #FFFFFF; border-top: 1px solid #F2F3F5; }
QStatusBar::item { border: none; }
QStatusBar QLabel { color: #86909C; font-size: 12px; }

/* ===== 右侧常驻快捷面板 ===== */
#rightDock { background: transparent; }
#rightTitle { font-size: 13px; font-weight: 600; color: #1D2129; padding: 2px 0 0 2px; }
QPushButton#rightQuickBtn {
    background: #FFFFFF;
    border: 1px solid #EBEDF0;
    border-radius: 6px;
    color: #1D2129;
    font-size: 12px;
    padding: 5px 4px;
    text-align: center;
}
QPushButton#rightQuickBtn:hover { border-color: #2E7CF6; color: #1557C0; background: #F5F9FF; }
QPushButton#rightQuickBtn:pressed { background: #EAF2FE; }
QTabWidget#rightTabs::pane {
    border: 1px solid #EBEDF0;
    border-radius: 6px;
    background: #FFFFFF;
}
QTabWidget#rightTabs QTabBar::tab {
    background: #F2F3F5;
    color: #4E5969;
    padding: 5px 10px;
    font-size: 12px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
}
QTabWidget#rightTabs QTabBar::tab:selected { background: #FFFFFF; color: #1557C0; font-weight: 600; }

/* ===== 左侧功能栏（课堂软件的"功能在左、画面在右"）===== */
#sideBar { background: transparent; }
#sideGroupBox {
    background: #FFFFFF;
    border: 1px solid #EBEDF0;
    border-radius: 8px;
}
#sideGroup {
    color: #86909C;
    font-size: 12px;
    font-weight: 600;
    padding: 0 0 1px 2px;
}
/* 分组标题：可折叠，左侧一条主色竖线给出层级 */
QPushButton#sideGroupBtn {
    background: transparent;
    border: none;
    border-left: 3px solid #2E7CF6;
    color: #1D2129;
    font-size: 13px;
    font-weight: 600;
    text-align: left;
    padding: 1px 2px 1px 8px;
    margin: 1px 0 2px 0;
}
QPushButton#sideGroupBtn:hover { color: #1557C0; border-left-color: #1557C0; }
QPushButton#sideBtn {
    background: #FAFBFC;
    color: #1D2129;
    border: 1px solid #EBEDF0;
    border-radius: 6px;
    padding: 0 10px;
    text-align: left;
    font-size: 13px;
}
QPushButton#sideBtn:hover {
    background: #EAF2FE;
    border-color: #BCD3F8;
    color: #1557C0;
}
QPushButton#sideBtn:pressed { background: #DCE9FD; }
QPushButton#sideBtn:disabled { background: #FAFBFC; color: #C9CDD4; border-color: #F2F3F5; }
/* 正在进行中的操作：左侧栏按钮深色高亮，老师一眼知道现在在做什么 */
QPushButton#sideBtn[active="1"] {
    background: #1D2129;
    color: #FFFFFF;
    border: 1px solid #1D2129;
    font-weight: 600;
}
QPushButton#sideBtn[active="1"]:hover {
    background: #2B3440;
    color: #FFFFFF;
    border-color: #2B3440;
}
QPushButton#sideBtn[active="1"]:pressed { background: #11151B; }
QLabel#sideActiveBanner {
    background: #1D2129;
    color: #FFFFFF;
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 600;
}
"""


def _ensure_arrow_png():
    """生成下拉框的小三角图标。

    QSS 里一旦自定义了 QComboBox::drop-down，箭头就得自己给图片；
    用 CSS border 拼三角 Qt 不支持（会渲染成灰色小方块），
    所以这里画一张 12x8 的 PNG 交给样式表引用。
    """
    try:
        from server import DATA_DIR
        path = os.path.join(DATA_DIR, "ui-arrow-down.png")
    except Exception:
        path = os.path.join(os.path.expanduser("~"), ".cache", "ui-arrow-down.png")
    if os.path.isfile(path) and os.path.getsize(path) > 60:
        return path
    try:
        from PyQt5.QtGui import QPainter, QPolygon
        from PyQt5.QtCore import QPoint
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        pm = QPixmap(12, 8)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#6e6e73"))
        p.drawPolygon(QPolygon([QPoint(0, 1), QPoint(12, 1), QPoint(6, 7)]))
        p.end()
        pm.save(path, "PNG")
        return path
    except Exception:
        return ""


def load_bundled_fonts(app):
    """加载随包的中文字体与 Qt 翻译。

    精简安装的麒麟可能只有很少字体，中文会显示成方块；标准按钮（确定/取消）
    也会是英文。两项都随包带一份，装到任何机器上表现一致。
    """
    import glob
    try:
        from PyQt5.QtGui import QFontDatabase
        here = os.path.dirname(os.path.abspath(__file__))
        dirs = [os.path.join(here, "vendor", "fonts"),
                "/usr/share/fonts/opentype/noto"]
        for d in dirs:
            for f in sorted(glob.glob(os.path.join(d, "*.tt[cf]")))[:4]:
                try:
                    QFontDatabase.addApplicationFont(f)
                except Exception:
                    pass
    except Exception:
        pass
    try:
        from PyQt5.QtCore import QTranslator, QLocale
        here = os.path.dirname(os.path.abspath(__file__))
        tdir = os.path.join(here, "vendor", "translations")
        tr = QTranslator(app)
        # 不同发行版文件名不同：麒麟给的常常是 qt_zh_CN.qm，Qt 官方是 qtbase_zh_CN.qm
        for name in ("qtbase_zh_CN", "qt_zh_CN"):
            if tr.load(name, tdir):
                app.installTranslator(tr)
                app._lp_translator = tr    # 保持引用，否则会被回收
                break
    except Exception:
        pass


def _ensure_check_png():
    """生成勾选框的对勾图标。

    QSS 里只写 `QCheckBox::indicator { width; height }` 而不给图片时，
    麒麟 UKUI 主题下会渲染成一块空白 —— 真机上老师看不到勾选框，
    点也点不到（表现为"勾选不了"）。这里画一张白对勾交给样式表引用。
    """
    try:
        from server import DATA_DIR
        path = os.path.join(DATA_DIR, "ui-check.png")
    except Exception:
        path = os.path.join(os.path.expanduser("~"), ".cache", "ui-check.png")
    if os.path.isfile(path) and os.path.getsize(path) > 60:
        return path
    try:
        from PyQt5.QtGui import QPainter, QPen
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        pm = QPixmap(16, 16)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor("#FFFFFF"))
        pen.setWidth(2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(4, 8, 7, 11)
        p.drawLine(7, 11, 12, 5)
        p.end()
        pm.save(path, "PNG")
        return path
    except Exception:
        return ""


def apply_style(app):
    """统一应用样式表（下拉箭头图标路径在运行时才知道）。"""
    load_bundled_fonts(app)
    arrow = _ensure_arrow_png()
    css = STYLE
    if arrow:
        css = css.replace("@ARROW@", arrow.replace("\\", "/"))
        css += ("\nQComboBox::down-arrow { image: url(%s); width: 12px; height: 8px;"
                " margin-right: 9px; }\n" % arrow.replace("\\", "/"))
    check = _ensure_check_png()
    if check:
        css = css.replace("@CHECK@", check.replace("\\", "/"))
    app.setStyleSheet(css)


LOGIN_QSS = """
#loginRoot {
    background: #ffffff;
    border: 1px solid #E5E6EB;
    border-radius: 8px;
}
#loginHead {
    background: #F7F8FA;
    border-bottom: 1px solid #E5E6EB;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}
#loginTitle {
    font-size: 16px;
    font-weight: 600;
    color: #1D2129;
}
#loginSub {
    font-size: 12px;
    color: #86909C;
}
#loginLabel {
    font-size: 13px;
    color: #4E5969;
}
QLineEdit#loginPw, QLineEdit#setupInput {
    background: #FFFFFF;
    border: 1px solid #DCDFE6;
    border-radius: 6px;
    padding: 0 12px;
    font-size: 14px;
    color: #1D2129;
}
QLineEdit#loginPw:focus, QLineEdit#setupInput:focus {
    border: 1px solid #2E7CF6;
    background: #FFFFFF;
}
#loginErr {
    color: #F53F3F;
    font-size: 12px;
}
QPushButton#loginBtn {
    background: #2E7CF6;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    font-size: 14px;
    font-weight: 600;
}
QPushButton#loginBtn:hover { background: #2F80E8; }
QPushButton#loginBtn:pressed { background: #2470D6; }
QPushButton#loginBtn:disabled { background: #A9CBF8; color: #FFFFFF; }
#loginHint {
    color: #C9CDD4;
    font-size: 11px;
}
"""



def draw_board_stroke(p, st, w, h):
    """按统一协议绘制一条白板笔迹（笔/线/矩形/椭圆/箭头/文字/橡皮）。"""
    pts = st.get("pts") or []
    if not pts:
        return
    tool = st.get("tool") or "pen"
    norm = bool(st.get("n"))

    def conv(pt):
        x, y = pt[0], pt[1]
        return QPoint(int(x * w), int(y * h)) if norm else QPoint(int(x), int(y))

    color = QColor(st.get("c") or "#F53F3F")
    pen = QPen(color)
    pen.setWidth(max(1, int(st.get("w") or 3)))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    if tool == "text":
        f = QFont()
        f.setPixelSize(max(10, int(int(st.get("fs") or 24) * (h / 900.0 if h else 1.0))))
        p.setFont(f)
        p.setPen(pen)
        p.drawText(conv(pts[0]), str(st.get("text") or ""))
        return
    if tool in ("line", "rect", "ellipse", "arrow") and len(pts) >= 2:
        a, b = conv(pts[0]), conv(pts[1])
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        if tool == "line":
            p.drawLine(a, b)
        elif tool == "rect":
            p.drawRect(QRect(a, b).normalized())
        elif tool == "ellipse":
            p.drawEllipse(QRect(a, b).normalized())
        else:
            import math
            p.drawLine(a, b)
            ang = math.atan2(b.y() - a.y(), b.x() - a.x())
            L = 12 + pen.width() * 2
            for da in (2.6, -2.6):
                p.drawLine(b, QPoint(int(b.x() + L * math.cos(ang + da)),
                                     int(b.y() + L * math.sin(ang + da))))
        return
    poly = [conv(pt) for pt in pts]
    p.setPen(pen)
    if len(poly) == 1:
        p.drawPoint(poly[0])
    for i in range(len(poly) - 1):
        p.drawLine(poly[i], poly[i + 1])


def _decimate_pts(pts, max_n=600):
    """把一条笔迹的点等距抽稀到最多 max_n 个（保留首尾两点），避免长笔画被截断。"""
    n = len(pts)
    if n <= max_n or max_n < 2:
        return list(pts)
    step = (n - 1) / float(max_n - 1)
    out, last = [], -1
    for i in range(max_n):
        k = int(round(i * step))
        if k == last:
            continue
        last = k
        out.append(pts[k])
    return out


class BoardCanvas(QWidget):
    """共享白板的画布：支持画笔/直线/矩形/椭圆/箭头/文字/橡皮。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(560, 360)
        self.setStyleSheet("background:#FFFFFF;border:1px solid #E5E6EB;border-radius:6px;")
        self.strokes = []          # [{"_id","c","w","tool","text","fs","pts":[[x,y],...]}]
        self.pushed = 0            # 兼容旧字段（新协议按 _dirty 增量更新）
        self._next_id = 1
        self._dirty = set()        # 上次推送后有变化（新增/继续画/刚松手）的笔迹 _id
        self._id_prefix = "%x" % (id(self) & 0xffffff)
        self.color = QColor("#F53F3F")
        self.pen_w = 3          # 别叫 width：会覆盖 QWidget.width()
        self.tool = "pen"
        self.font_size = 24
        self._cur = None
        self.on_stroke_end = None   # 松手立即推送一次（不等定时器），学生端笔迹收尾更跟手

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        x, y = e.x(), e.y()
        if self.tool == "text":
            txt, ok = QInputDialog.getText(self, "插入文字", "要写入白板的文字：")
            if ok and str(txt).strip():
                self._add_stroke({"c": self.color.name(), "w": self.pen_w,
                                  "tool": "text", "text": str(txt).strip()[:200],
                                  "fs": self.font_size, "pts": [[x, y]]})
                self.update()
            return
        tool = self.tool
        color = "#FFFFFF" if tool == "erase" else self.color.name()
        w = max(18, self.pen_w * 4) if tool == "erase" else self.pen_w
        if tool in ("line", "rect", "ellipse", "arrow"):
            self._cur = {"c": color, "w": w, "tool": tool, "pts": [[x, y], [x, y]]}
        else:
            self._cur = {"c": color, "w": w, "tool": tool, "pts": [[x, y]]}
        self._add_stroke(self._cur)
        self.update()

    def _add_stroke(self, st):
        """给笔迹分配稳定 id 并标脏（首次推送 + 后续继续画都靠它做同 id 覆盖更新）。"""
        st["_id"] = "%s-%d" % (self._id_prefix, self._next_id)
        self._next_id += 1
        self.strokes.append(st)
        self._dirty.add(st["_id"])
        return st

    def mouseMoveEvent(self, e):
        if self._cur is not None and (e.buttons() & Qt.LeftButton):
            if self._cur.get("tool") in ("line", "rect", "ellipse", "arrow"):
                self._cur["pts"][1] = [e.x(), e.y()]
            else:
                self._cur["pts"].append([e.x(), e.y()])
            sid = self._cur.get("_id")
            if sid:
                self._dirty.add(sid)
            self.update()

    def mouseReleaseEvent(self, e):
        if self._cur is not None:
            sid = self._cur.get("_id")
            if sid:
                self._dirty.add(sid)      # 松手时把最终形态再推一次
        self._cur = None
        cb = self.on_stroke_end
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def clear(self):
        self.strokes = []
        self._dirty.clear()
        self._cur = None
        self.pushed = 0
        self.update()

    def pending(self):
        """取出自上次推送后有变化的笔迹（新笔画 + 正在画/刚松手的笔画的完整当前状态）。

        关键：同一条笔迹带稳定 id 反复推送，服务端按 id 覆盖更新（不再像 3.1.111 之前
        那样“笔迹数到 pushed 就永不重发”——长笔画只推了前 300ms 的一小段，后半截学生
        端永远收不到，现场就是“有的笔画画着画着就没了/学生机画面和老师不一样”）。
        坐标转 0~1 归一化；点数 > 600 时等距抽稀（保留首尾），不丢笔画尾巴。
        """
        w = max(1, self.width())
        h = max(1, self.height())
        res = []
        for st in self.strokes:
            sid = st.get("_id")
            if sid is None or sid not in self._dirty:
                continue
            try:
                pts = []
                for pt in st.get("pts") or []:
                    pts.append([round(pt[0] / float(w), 4), round(pt[1] / float(h), 4)])
                if not pts:
                    continue
                if len(pts) > 600:
                    pts = _decimate_pts(pts, 600)
                item = {
                    "id": sid,
                    "c": st.get("c") or "#F53F3F", "w": st.get("w") or 3, "n": True,
                    "tool": st.get("tool") or "pen",
                    "pts": pts,
                }
                if st.get("tool") == "text":
                    item["text"] = st.get("text", "")
                    item["fs"] = int(st.get("fs") or self.font_size)
                res.append(item)
            except Exception:
                continue
        self._dirty.clear()
        self.pushed = len(self.strokes)
        return res

    def paintEvent(self, e):
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), QColor("#FFFFFF"))
            p.setRenderHint(QPainter.Antialiasing, True)
            for st in self.strokes:
                try:
                    draw_board_stroke(p, st, self.width(), self.height())
                except Exception:
                    continue
            p.setPen(QPen(QColor("#E5E6EB")))
            p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        except Exception:
            pass
        finally:
            p.end()


class WhiteBoardDialog(QDialog):
    """共享白板：老师画，学生机全屏同步；不锁键鼠，不影响学生自己操作。"""

    def __init__(self, parent, api):
        super().__init__(parent)
        self.api = api
        self.setWindowTitle("共享白板 —— 笔迹实时同步到学生机")
        self.resize(820, 620)
        v = QVBoxLayout(self)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        for name, col in (("红", "#F53F3F"), ("蓝", "#2E7CF6"), ("黑", "#1D2129"), ("绿", "#00B42A")):
            b = QPushButton(name)
            b.setFixedWidth(44)
            b.clicked.connect(lambda _c=False, x=col: self.set_color(x))
            bar.addWidget(b)
        self.tool_cb = QComboBox()
        for txt, code in (("画笔", "pen"), ("直线", "line"), ("矩形", "rect"),
                          ("椭圆", "ellipse"), ("箭头", "arrow"),
                          ("文字", "text"), ("橡皮", "erase")):
            self.tool_cb.addItem(txt, code)
        self.tool_cb.currentIndexChanged.connect(
            lambda _i: setattr(self.canvas, "tool", self.tool_cb.currentData() or "pen"))
        bar.addWidget(self.tool_cb)
        bar.addWidget(QLabel("粗细"))
        self.w_cb = QComboBox()
        self.w_cb.addItems(["2", "3", "5", "8"])
        self.w_cb.setCurrentText("3")
        self.w_cb.currentTextChanged.connect(lambda t: setattr(self.canvas, "pen_w", int(t)))
        bar.addWidget(self.w_cb)
        save = QPushButton("保存图片")
        save.clicked.connect(self.save_image)
        bar.addWidget(save)
        clr = QPushButton("清空白板")
        clr.clicked.connect(self.clear)
        bar.addWidget(clr)
        bar.addStretch()
        stop = QPushButton("结束共享")
        stop.clicked.connect(self.stop_share)
        bar.addWidget(stop)
        v.addLayout(bar)

        self.canvas = BoardCanvas(self)
        # 注意：绝不能写 self.canvas.width = 3 —— 那会把 QWidget.width() 方法
        # 覆盖成整数，之后 pending()/paintEvent 里 self.width() 抛 TypeError，
        # 画第一笔重绘时管理端直接闪退（3.1.55 现场“共享白板崩溃”的根因）。
        self.canvas.pen_w = 3
        v.addWidget(self.canvas, 1)

        tip = QLabel("学生机已打开白板窗口；你在这里画，那边会跟着出现。"
                     "结束后学生端的窗口会自动关闭。")
        tip.setObjectName("auditTip")
        v.addWidget(tip)

        self.canvas.on_stroke_end = self.push
        # 80ms 推送一拍：老师边画学生端边出现（原来 300ms 一拍 + 学生端 600ms 轮询，
        # 叠加起来动画延迟近 1 秒，现场就是“学生机白板动画一卡一卡的”）
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.push)
        self.timer.start(80)

    def set_color(self, c):
        from PyQt5.QtGui import QColor
        self.canvas.color = QColor(c)

    def push(self):
        try:
            pend = self.canvas.pending()
            if pend:
                self.api("post", "/api/board_push", json={"strokes": pend})
        except Exception:
            pass

    def clear(self):
        self.canvas.clear()
        try:
            self.api("post", "/api/board_push", json={"clear": True})
        except Exception:
            pass

    def save_image(self):
        default = os.path.join(export_dir(),
                               "白板_%s.png" % time.strftime("%Y%m%d-%H%M%S"))
        path, _ = QFileDialog.getSaveFileName(
            self, "保存白板图片", default, "PNG 图片 (*.png)")
        if path and not path.lower().endswith(".png"):
            path += ".png"
        if path:
            if self.canvas.grab().save(path, "PNG"):
                _fix_owner(path)
                QMessageBox.information(self, "已保存",
                                        "白板图片已保存到桌面「课堂管理系统」文件夹：\n%s" % path)
            else:
                QMessageBox.warning(self, "保存失败", "无法写入：%s" % path)

    def stop_share(self):
        self.timer.stop()
        try:
            self.cur_tokens = getattr(self, "cur_tokens", [])
        except Exception:
            pass
        self.accept()

    def closeEvent(self, e):
        self.timer.stop()
        super().closeEvent(e)


class PaperDialog(QDialog):
    """答题卡编辑器：题目一行一条，客观题填标准答案即可自动判分。"""

    def __init__(self, parent, api):
        super().__init__(parent)
        self.api = api
        self.setWindowTitle("答题卡 —— 编辑试卷")
        self.resize(980, 560)
        v = QVBoxLayout(self)

        top = QHBoxLayout()
        top.addWidget(QLabel("试卷名称："))
        self.title_edit = QLineEdit("随堂测验")
        top.addWidget(self.title_edit, 1)
        v.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["题号", "类型", "题目", "选项（逗号分隔）", "标准答案", "分值"])
        hh = self.table.horizontalHeader()
        for i, w_ in enumerate((52, 92, 300, 220, 100, 64)):
            self.table.setColumnWidth(i, w_)
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        v.addWidget(self.table, 1)

        bar = QHBoxLayout()
        add = QPushButton("添加一题")
        add.clicked.connect(lambda: self.add_row())
        bar.addWidget(add)
        rm = QPushButton("删除选中")
        rm.clicked.connect(self.del_row)
        bar.addWidget(rm)
        bar.addStretch()
        save = QPushButton("保存并开始考试")
        save.clicked.connect(self.save_and_start)
        bar.addWidget(save)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        bar.addWidget(cancel)
        v.addLayout(bar)

        tip = QLabel("类型：choice=单选（答案写 A）／multi=多选（答案写 AB）／"
                     "judge=判断（答案写 对 或 错）／text=填空论述（不自动判分）／"
                     "hand=手写题（学生端画板，不自动判分）。单选/多选/判断题按标准答案自动给分。")
        tip.setObjectName("auditTip")
        tip.setWordWrap(True)
        v.addWidget(tip)

        self.add_row("choice", "", "对,错", "A", "5")
        self.add_row("choice", "", "", "", "5")

    def add_row(self, typ="choice", title="", options="", answer="", score="5"):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(str(r + 1)))
        cb = QComboBox()
        cb.addItems(["choice", "multi", "judge", "text", "hand"])
        cb.setCurrentText(typ)
        self.table.setCellWidget(r, 1, cb)
        for c, val in ((2, title), (3, options), (4, answer), (5, score)):
            self.table.setItem(r, c, QTableWidgetItem(val))

    def del_row(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            for i in range(self.table.rowCount()):
                self.table.setItem(i, 0, QTableWidgetItem(str(i + 1)))

    def build(self):
        qs = []
        for r in range(self.table.rowCount()):
            def cell(c):
                it = self.table.item(r, c)
                return (it.text() if it else "").strip()
            cb = self.table.cellWidget(r, 1)
            typ = cb.currentText() if cb else "choice"
            opts = [x.strip() for x in cell(3).replace("，", ",").split(",") if x.strip()]
            if typ == "text" and not cell(2):
                continue
            if not cell(2):
                continue
            qs.append({"type": typ, "title": cell(2), "options": opts,
                       "answer": cell(4), "score": int(cell(5) or 5)})
        return {"title": self.title_edit.text().strip() or "试卷", "questions": qs}

    def save_and_start(self):
        paper = self.build()
        if not paper["questions"]:
            QMessageBox.warning(self, "题目为空", "至少要填一道题的题目。")
            return
        try:
            r = self.api("post", "/api/paper_save", json={"paper": paper}).json()
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))
            return
        if not r.get("ok"):
            QMessageBox.warning(self, "保存失败", r.get("error", ""))
            return
        self.paper_id = r.get("id")
        self.accept()


# ===================== 3.1.123 首次安装初始化向导 =====================
DISCLAIMER_VERSION = "5"
# 开发者与软件信息（关于窗口、协议、安装提示、手册统一使用这一份）
SOFTWARE_NAME = "课堂管理系统（ClassProtect）"
DEVELOPER_NAME = "吴丁丁"
DEVELOPER_PHONE = "13080232879"
DEVELOPER_WECHAT = "13080232879"
DEVELOPER_EMAIL = "491261694@qq.com"
LICENSE_NAME = "GNU General Public License v3.0（GPL-3.0-only）"
DISCLAIMER_TEXT = """课堂管理系统 软件使用许可及免责协议（GPL-3.0 开源版）

第一部分 软件开源许可（GPL-3.0）

一、开源许可
  本软件（含程序代码、界面设计、图标、使用手册及相关文档；随包第三方组件除外）为开源软件，整体以 GNU General Public License version 3（GPL-3.0）发布，版权归开发者吴丁丁所有（联系方式见第十条）。
  您可以在遵守 GPL-3.0 的前提下自由使用、复制、修改、合并、发布和分发本软件（包括商业性分发和收费服务），无需向开发者支付许可费。GPL-3.0 许可证全文见随软件附带的 LICENSE 文件与 licenses/GPL-3.0.txt。

二、分发时的义务
  当您分发本软件或其修改版时，您必须：
  1. 附带完整的 GPL-3.0 许可证文本与本协议；
  2. 保留原有版权声明与许可声明，并标明您所做的修改及修改日期；
  3. 以 GPL-3.0 许可向接收者提供完整的对应源代码（随发行包附带或提供书面获取途径）；
  4. 不得附加 GPL-3.0 之外的额外限制（如禁止反向工程、禁止再分发、限制使用范围等）。
  仅在内部使用或修改而不对外分发时，无需公开您的修改。

三、第三方开源组件
  本软件随包使用了若干第三方开源组件（包括自带的 Python 3.8 运行时、PyQt5 5.15.4、requests、urllib3、certifi、chardet、idna、six、pkg_resources、Noto Sans CJK 与 Droid Sans Fallback 字体、Qt 中文翻译，以及 Wayland 协议 org_kde_kwin_fake_input 的公开接口定义等）。
  这些第三方组件分别适用其各自的开源许可证；本软件整体按 GPL-3.0 发布，与 PyQt5（GPL-3.0）等组件的许可要求相容。各第三方组件的版权与许可证全文见随软件附带的 THIRD_PARTY_NOTICES.txt 与 licenses/ 目录（也可在「设置」页点「查看开源组件与许可声明」查看）。开源许可证仅适用于对应第三方组件本身。

第二部分 使用提示与免责说明

以下内容为使用提示与免责说明，不构成对 GPL-3.0 所授予权利的额外限制。

四、使用范围
  本软件用于校园机房的教学管理与系统还原，请在法律法规和学校规章制度允许的范围内使用；使用前请确认已获得学校或信息中心的授权。

五、数据与还原
  冻结、还原、系统更新、批量重启/关机、远程卸载等操作会修改或清除学生机系统盘中的数据。执行前请确认学生已将重要资料保存到其他位置；因误操作、未备份或未及时解冻造成的数据丢失，由使用人自行承担。

六、课堂管控与隐私
  屏幕监控、远程控制、键鼠同步、文件收集等功能仅限课堂教学管理使用。启用前请告知学生，不得用于与教学无关的监控、窃取他人信息或任何侵犯他人合法权益的用途。

七、账号与密码
  管理员账号和密码由使用人自行设置并保管，请勿告知无关人员，也不要在公共场合泄露；因密码保管不当造成的损失由使用人自行负责。忘记密码时，可在教师机终端执行：
      sudo labprotect-manager --reset-password
  重置为临时密码后，重新打开管理端，按首次使用向导设置新的管理员账号和密码。

八、软件说明
  本软件按“现状”提供，不附带任何明示或默示的担保（详见 GPL-3.0 第 15、16 条）。使用前建议先在测试机器上验证功能与兼容性；因系统环境变更、第三方软件冲突、断电、网络故障或不可抗力造成的问题，开发者不承担由此产生的间接损失。

九、确认
  勾选“我已阅读、理解并同意《软件使用许可及免责协议》”并继续，即表示您已阅读并理解本协议（含 GPL-3.0 开源许可、第三方组件说明及使用提示与免责说明）。

十、开发者与联系方式
  开发者：吴丁丁
  联系电话 / 微信：13080232879（微信同号）
  电子邮箱：491261694@qq.com
  本软件以 GPL-3.0 开源发布。使用中的问题反馈、缺陷报告、修改建议以及对应源代码获取，均可通过以上方式联系开发者。"""

SETUP_QSS = """
#setupRoot { background:#FFFFFF; border:1px solid #E5E6EB; border-radius:8px; }
#setupHead { background:#F7F8FA; border-bottom:1px solid #E5E6EB; border-top-left-radius:8px; border-top-right-radius:8px; }
#setupTitle { font-size:17px; font-weight:600; color:#1D2129; }
#setupSub { font-size:12px; color:#86909C; }
#setupStep { font-size:12px; color:#2E7CF6; font-weight:600; }
#setupPageTitle { font-size:15px; font-weight:600; color:#1D2129; }
#setupTip { font-size:12px; color:#86909C; }
#setupErr { color:#F53F3F; font-size:12px; }
QTextEdit#setupNotice { background:#F7F8FA; border:1px solid #E5E6EB; border-radius:6px; padding:8px; font-size:13px; color:#1D2129; }
QCheckBox#setupAgree { font-size:13px; color:#1D2129; spacing:8px; }
QListWidget#setupList { background:#FFFFFF; border:1px solid #DCDFE6; border-radius:6px; font-size:13px; padding:4px; }
QListWidget#setupList::item { min-height:28px; padding:2px 6px; }
QPushButton#setupGhost { background:#FFFFFF; color:#1D2129; border:1px solid #DCDFE6; border-radius:6px; padding:6px 14px; font-size:13px; }
QPushButton#setupGhost:hover { border-color:#2E7CF6; color:#2E7CF6; }
QPushButton#setupGhost:disabled { color:#C9CDD4; border-color:#E5E6EB; }
QGroupBox { font-size:13px; color:#1D2129; border:1px solid #E5E6EB; border-radius:6px; margin-top:10px; padding:12px 10px 8px; }
QGroupBox::title { subcontrol-origin: margin; left:10px; padding:0 4px; }
"""


def make_license_dialog(parent=None):
    """构造《软件使用许可及免责协议》只读查看窗（首次向导与设置页共用同一份文本）。"""
    dlg = QDialog(parent)
    dlg.setWindowTitle("软件使用许可及免责协议")
    dlg.resize(700, 580)
    dlg.setStyleSheet(LOGIN_QSS + SETUP_QSS)
    v = QVBoxLayout(dlg)
    v.setContentsMargins(14, 14, 14, 12)
    v.setSpacing(10)
    ed = QTextEdit()
    ed.setObjectName("setupNotice")
    ed.setReadOnly(True)
    ed.setPlainText(DISCLAIMER_TEXT)
    v.addWidget(ed, 1)
    hb = QHBoxLayout()
    hb.addStretch()
    btn = QPushButton("关闭")
    btn.setObjectName("loginBtn")
    btn.setFixedHeight(34)
    btn.setMinimumWidth(96)
    btn.setCursor(Qt.PointingHandCursor)
    btn.clicked.connect(dlg.accept)
    hb.addWidget(btn)
    v.addLayout(hb)
    return dlg


def show_license_dialog(parent=None):
    d = make_license_dialog(parent)
    d.exec_()
    return d


def third_party_text():
    """读取随包附带的第三方开源组件与许可声明原文（THIRD_PARTY_NOTICES.txt）。"""
    cands = [os.path.join(APP_DIR, "THIRD_PARTY_NOTICES.txt"),
             "/opt/labprotect-manager/THIRD_PARTY_NOTICES.txt",
             "/opt/labprotect/THIRD_PARTY_NOTICES.txt"]
    for p in cands:
        try:
            with open(p, "r", encoding="utf-8") as f:
                txt = f.read()
            if txt.strip():
                return txt
        except Exception:
            continue
    return ("第三方开源组件与许可声明文件未找到（THIRD_PARTY_NOTICES.txt）。\n"
            "本软件使用了 Python 3.8（PSF License）、PyQt5 5.15.4（GPL-3.0 或商业许可）、"
            "requests（Apache-2.0）、urllib3（MIT）、certifi（MPL-2.0）、chardet（LGPL-2.1）、"
            "idna（BSD-3-Clause）、six（MIT）、pkg_resources（MIT）、Noto Sans CJK（OFL-1.1）、"
            "Droid Sans Fallback（Apache-2.0）等第三方组件；许可证全文见安装目录 licenses/。")


def make_third_party_dialog(parent=None):
    """构造「开源组件与许可声明」只读查看窗。"""
    dlg = QDialog(parent)
    dlg.setWindowTitle("开源组件与许可声明")
    dlg.resize(760, 620)
    dlg.setStyleSheet(LOGIN_QSS + SETUP_QSS)
    v = QVBoxLayout(dlg)
    v.setContentsMargins(14, 14, 14, 12)
    v.setSpacing(10)
    ed = QTextEdit()
    ed.setObjectName("setupNotice")
    ed.setReadOnly(True)
    ed.setPlainText(third_party_text())
    v.addWidget(ed, 1)
    lb = QLabel("许可证全文目录：/opt/labprotect-manager/licenses/（客户端为 /opt/labprotect/licenses/）")
    lb.setObjectName("setupTip")
    lb.setWordWrap(True)
    v.addWidget(lb)
    hb = QHBoxLayout()
    hb.addStretch()
    btn = QPushButton("关闭")
    btn.setObjectName("loginBtn")
    btn.setFixedHeight(34)
    btn.setMinimumWidth(96)
    btn.setCursor(Qt.PointingHandCursor)
    btn.clicked.connect(dlg.accept)
    hb.addWidget(btn)
    v.addLayout(hb)
    return dlg


def show_third_party_dialog(parent=None):
    d = make_third_party_dialog(parent)
    d.exec_()
    return d


def make_about_dialog(parent=None):
    """「关于本软件」窗口：显示版本、开发者吴丁丁及联系方式、开源许可。"""
    dlg = QDialog(parent)
    dlg.setWindowTitle("关于 课堂管理系统")
    dlg.setObjectName("aboutDlg")
    dlg.setFixedSize(560, 500)
    dlg.setStyleSheet(LOGIN_QSS + SETUP_QSS + """
#aboutCard { background:#F7F8FA; border:1px solid #E5E6EB; border-radius:8px; }
#aboutName { font-size:18px; font-weight:600; color:#1D2129; }
#aboutSub { font-size:12px; color:#86909C; }
#aboutKey { font-size:13px; color:#4E5969; }
#aboutVal { font-size:13px; color:#1D2129; font-weight:600; }
#aboutNote { font-size:12px; color:#86909C; }
""")
    outer = QVBoxLayout(dlg)
    outer.setContentsMargins(18, 18, 18, 14)
    outer.setSpacing(12)

    head = QHBoxLayout()
    head.setSpacing(14)
    ic = QLabel()
    ic.setFixedSize(56, 56)
    pm = QPixmap(_window_icon_path())
    if pm.isNull():
        pm = QPixmap(ICON_PATH)
    if not pm.isNull():
        ic.setPixmap(pm.scaled(56, 56, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    head.addWidget(ic)
    tv = QVBoxLayout()
    tv.setSpacing(3)
    dlg.name_lbl = QLabel(SOFTWARE_NAME)
    dlg.name_lbl.setObjectName("aboutName")
    tv.addWidget(dlg.name_lbl)
    dlg.ver_lbl = QLabel("银河麒麟 · 教师端 / 学生端    版本 v%s" % APP_VER)
    dlg.ver_lbl.setObjectName("aboutSub")
    tv.addWidget(dlg.ver_lbl)
    head.addLayout(tv, 1)
    outer.addLayout(head)

    card = QFrame()
    card.setObjectName("aboutCard")
    form = QFormLayout(card)
    form.setContentsMargins(16, 12, 16, 12)
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(8)
    dlg.dev_lbl = QLabel(DEVELOPER_NAME)
    dlg.phone_lbl = QLabel("%s（微信同号）" % DEVELOPER_PHONE)
    dlg.email_lbl = QLabel(DEVELOPER_EMAIL)
    dlg.lic_lbl = QLabel(LICENSE_NAME)
    dlg.copyright_lbl = QLabel("Copyright (C) 2026 %s" % DEVELOPER_NAME)
    for _lb in (dlg.dev_lbl, dlg.phone_lbl, dlg.email_lbl, dlg.lic_lbl, dlg.copyright_lbl):
        _lb.setObjectName("aboutVal")
        _lb.setTextInteractionFlags(Qt.TextSelectableByMouse)

    def _key(text):
        _l = QLabel(text)
        _l.setObjectName("aboutKey")
        return _l

    form.addRow(_key("开发者:"), dlg.dev_lbl)
    form.addRow(_key("电话 / 微信:"), dlg.phone_lbl)
    form.addRow(_key("电子邮箱:"), dlg.email_lbl)
    form.addRow(_key("开源许可:"), dlg.lic_lbl)
    form.addRow(_key("版权声明:"), dlg.copyright_lbl)
    outer.addWidget(card)

    note = QLabel(
        "本软件为开源软件，按 GNU GPL v3.0 发布，可自由使用、复制、修改和分发（含商业分发）；"
        "对外分发时请附带 LICENSE 与协议、保留版权与许可声明、标明修改并提供完整对应源代码。\n"
        "随包第三方开源组件（Python 3.8、PyQt5 5.15.4 等）适用各自许可证，"
        "详见随包的 THIRD_PARTY_NOTICES.txt 与 licenses/ 目录。")
    note.setObjectName("aboutNote")
    note.setWordWrap(True)
    outer.addWidget(note)
    outer.addStretch()

    row = QHBoxLayout()
    row.setSpacing(8)
    dlg.copy_btn = QPushButton("复制联系方式")
    dlg.copy_btn.setObjectName("setupGhost")
    dlg.copy_btn.setCursor(Qt.PointingHandCursor)

    def _restore_btn():
        try:
            dlg.copy_btn.setText("复制联系方式")
        except Exception:
            pass

    def _copy_contact():
        QApplication.clipboard().setText(
            "开发者：%s\n电话/微信：%s（微信同号）\n邮箱：%s"
            % (DEVELOPER_NAME, DEVELOPER_PHONE, DEVELOPER_EMAIL))
        dlg.copy_btn.setText("已复制")
        QTimer.singleShot(1500, _restore_btn)

    dlg.copy_btn.clicked.connect(_copy_contact)
    row.addWidget(dlg.copy_btn)
    dlg.lic_btn = QPushButton("查看许可协议")
    dlg.lic_btn.setObjectName("setupGhost")
    dlg.lic_btn.setCursor(Qt.PointingHandCursor)
    dlg.lic_btn.clicked.connect(lambda: show_license_dialog(dlg))
    row.addWidget(dlg.lic_btn)
    dlg.tp_btn = QPushButton("开源组件声明")
    dlg.tp_btn.setObjectName("setupGhost")
    dlg.tp_btn.setCursor(Qt.PointingHandCursor)
    dlg.tp_btn.clicked.connect(lambda: show_third_party_dialog(dlg))
    row.addWidget(dlg.tp_btn)
    row.addStretch()
    dlg.close_btn = QPushButton("关闭")
    dlg.close_btn.setObjectName("loginBtn")
    dlg.close_btn.setFixedHeight(34)
    dlg.close_btn.setMinimumWidth(88)
    dlg.close_btn.setCursor(Qt.PointingHandCursor)
    dlg.close_btn.clicked.connect(dlg.accept)
    row.addWidget(dlg.close_btn)
    outer.addLayout(row)
    return dlg


def show_about_dialog(parent=None):
    d = make_about_dialog(parent)
    d.exec_()
    return d


def _local_initial_password():
    """读取本机安装时生成的初始密码（供首次使用向导「填入本机初始密码」）。"""
    cands = []
    env = os.environ.get("LABPROTECT_DATA", "").strip()
    if env:
        cands.append(os.path.join(env, "initial-password"))
    cands.append("/etc/labprotect/initial-password")
    for p in cands:
        try:
            with open(p, "r", encoding="utf-8") as f:
                pw = f.read().strip()
            if pw:
                return pw
        except Exception:
            continue
    return ""


class LoginDialog(QDialog):
    """管理员登录窗。

    旧版用的是半透明卡片压在壁纸上，文字和背景糊在一起（老师反馈"透明不得劲"）。
    这里改成实心白卡片：顶部浅灰标题区 + 图标 + 标题，中间表单，主按钮用麒麟蓝，
    错误提示内联显示（不再弹窗打断操作）。
    """

    def __init__(self, username="admin"):
        super().__init__()
        self.setWindowTitle("课堂管理端 - 登录")
        self.setFixedSize(404, 372)
        self.setObjectName("loginDlg")
        self.setStyleSheet(LOGIN_QSS)
        self.token = None
        self.username = str(username or "admin")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        root = QWidget()
        root.setObjectName("loginRoot")
        outer.addWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # ---- 标题区 ----
        head = QWidget()
        head.setObjectName("loginHead")
        hv = QHBoxLayout(head)
        hv.setContentsMargins(22, 18, 22, 16)
        hv.setSpacing(14)

        ic = QLabel()
        ic.setFixedSize(38, 38)
        pm = QPixmap(ICON_PATH)
        if not pm.isNull():
            ic.setPixmap(pm.scaled(38, 38, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        hv.addWidget(ic)

        tv = QVBoxLayout()
        tv.setSpacing(3)
        t1 = QLabel("课堂管理端")
        t1.setObjectName("loginTitle")
        tv.addWidget(t1)
        t2 = QLabel("银河麒麟 · 教师端  v%s" % APP_VER)
        t2.setObjectName("loginSub")
        tv.addWidget(t2)
        hv.addLayout(tv, 1)
        v.addWidget(head)

        # ---- 表单区 ----
        body = QWidget()
        bv = QVBoxLayout(body)
        bv.setContentsMargins(22, 18, 22, 18)
        bv.setSpacing(9)

        ulab = QLabel("管理员账号")
        ulab.setObjectName("loginLabel")
        bv.addWidget(ulab)

        self.user = QLineEdit()
        self.user.setObjectName("setupInput")
        self.user.setFixedHeight(38)
        self.user.setMaxLength(20)
        self.user.setText(self.username)
        self.user.setPlaceholderText("请输入管理员账号")
        bv.addWidget(self.user)

        lab = QLabel("管理员密码")
        lab.setObjectName("loginLabel")
        bv.addWidget(lab)

        self.pw = QLineEdit()
        self.pw.setObjectName("loginPw")
        self.pw.setEchoMode(QLineEdit.Password)
        self.pw.setFixedHeight(38)
        self.pw.setPlaceholderText("请输入管理员密码")
        bv.addWidget(self.pw)

        # 错误提示固定占位，避免出现/消失时整个窗口跳动
        self.err = QLabel("")
        self.err.setObjectName("loginErr")
        self.err.setFixedHeight(16)
        bv.addWidget(self.err)

        ok = QPushButton("登 录")
        ok.setObjectName("loginBtn")
        ok.setFixedHeight(40)
        ok.setCursor(Qt.PointingHandCursor)
        ok.clicked.connect(self.try_login)
        bv.addWidget(ok)

        hint = QLabel("连续输错会被临时锁定 · 忘记密码：sudo labprotect-manager --reset-password")
        hint.setObjectName("loginHint")
        hint.setAlignment(Qt.AlignCenter)
        bv.addWidget(hint)
        bv.addStretch()
        v.addWidget(body, 1)

        self.pw.returnPressed.connect(self.try_login)
        self.pw.setFocus()

    def _fail(self, msg):
        """内联显示错误（比弹窗轻，输入框留在原处可以直接重输）。"""
        self.err.setText(msg)
        self.pw.selectAll()
        self.pw.setFocus()

    def try_login(self):
        user = self.user.text().strip() if hasattr(self, "user") else self.username
        if not user:
            self.err.setText("请先输入管理员账号")
            try:
                self.user.setFocus()
            except Exception:
                pass
            return
        pw = self.pw.text()
        if not pw:
            self.err.setText("请先输入管理员密码")
            self.pw.setFocus()
            return
        self.err.setText("")
        try:
            r = requests.post(f"{BASE}/api/login",
                              json={"username": user, "password": pw}, timeout=8)
            d = r.json()
        except requests.exceptions.Timeout:
            QMessageBox.critical(self, "登录超时",
                                 "本机管理服务 8 秒内没有响应，可能仍在启动。\n"
                                 "请稍等几秒后重试；若一直超时，请关闭窗口重新打开管理端。")
            return
        except requests.exceptions.RequestException:
            QMessageBox.critical(self, "无法连接管理服务",
                                 "连不上本机管理服务（127.0.0.1:%d）。\n"
                                 "一般是后台服务未就绪或已退出，请关闭窗口重新打开管理端。\n"
                                 "如需排查，可在终端执行：labprotect-manager --diag" % SERVER_PORT)
            return
        except ValueError:
            QMessageBox.critical(self, "响应异常",
                                 "管理服务返回的数据无法解析，请查看日志：\n"
                                 "%s" % os.path.join(_log_dir(), "labprotect-manager.log"))
            return
        if not d.get("ok"):
            err = d.get("error") or "账号或密码错误"
            self._fail(err)
            return
        self.token = d["token"]
        SESSION["token"] = self.token
        SESSION["user"] = d.get("admin_user") or user
        SESSION["pw_hash"] = make_hash(pw)
        SESSION["using_default_pw"] = bool(d.get("using_default_pw"))
        self.accept()


class SetupWizardDialog(QDialog):
    """首次安装初始化向导（3.1.123）。

    参照正式机房管理软件的初次启动流程：
      1. 软件使用许可及免责协议（保护协议 + 使用须知）—— 阅读并勾选同意；
      2. 管理员账号与密码 —— 输入初始密码，设置新的管理员账号与密码；
      3. 创建班级（功能室）—— 可添加多个，指定新装学生机默认归入的班级；
      4. 部署学生机并完成 —— 显示管理端地址、默认班级与部署提示，写入设置并进入管理端。
    中途关闭向导不写入完成标记，下次打开仍会继续进入向导。
    """

    _PAGE_IDX = {"notice": 0, "account": 1, "classes": 2, "deploy": 3}

    def __init__(self, setup_info=None, parent=None):
        super().__init__(parent)
        self.setObjectName("setupDlg")
        self.setWindowTitle("课堂管理端 - 首次使用向导")
        self.setFixedSize(740, 610)
        self.setStyleSheet(LOGIN_QSS + SETUP_QSS)
        info = dict(setup_info or {})
        self._info = info
        self._account_done = bool(info.get("account_done"))
        self._admin_user = str(info.get("admin_user") or "admin")
        self._classes = [str(x).strip()[:20] for x in (info.get("classes") or [])
                         if str(x).strip()]
        if not self._classes:
            self._classes = ["机房1"]
        self._classes = self._classes[:20]
        self._default_room = str(info.get("default_room") or "")
        if self._default_room not in self._classes:
            self._default_room = self._classes[0]
        self._token = ""
        self._net_url = ""
        self._steps = ["notice", "account", "classes", "deploy"]
        self._step_i = 0
        self._build_ui()
        self._apply_account_mode()
        self._refresh_classes_ui()
        self._show_step(0)

    # ---------------- 界面 ----------------
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(0)
        root = QWidget()
        root.setObjectName("setupRoot")
        outer.addWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        head = QWidget()
        head.setObjectName("setupHead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(22, 14, 22, 12)
        hl.setSpacing(12)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        t1 = QLabel("欢迎使用课堂管理系统")
        t1.setObjectName("setupTitle")
        tv.addWidget(t1)
        t2 = QLabel("首次安装请先完成初始化：阅读并同意软件使用许可协议 → 管理员账号密码 → 创建班级 → 部署学生机")
        t2.setObjectName("setupSub")
        tv.addWidget(t2)
        hl.addLayout(tv, 1)
        self.step_lbl = QLabel("步骤 1 / 4")
        self.step_lbl.setObjectName("setupStep")
        hl.addWidget(self.step_lbl, 0, Qt.AlignTop)
        v.addWidget(head)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._page_notice())
        self.stack.addWidget(self._page_account())
        self.stack.addWidget(self._page_classes())
        self.stack.addWidget(self._page_deploy())
        v.addWidget(self.stack, 1)

        foot = QWidget()
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(22, 8, 22, 14)
        fl.setSpacing(10)
        self.err_lbl = QLabel("")
        self.err_lbl.setObjectName("setupErr")
        self.err_lbl.setWordWrap(True)
        fl.addWidget(self.err_lbl, 1)
        self.back_btn = QPushButton("上一步")
        self.back_btn.setObjectName("setupGhost")
        self.back_btn.setFixedHeight(36)
        self.back_btn.setMinimumWidth(88)
        self.back_btn.setCursor(Qt.PointingHandCursor)
        self.back_btn.clicked.connect(self._prev)
        self.next_btn = QPushButton("下一步")
        self.next_btn.setObjectName("loginBtn")
        self.next_btn.setFixedHeight(36)
        self.next_btn.setMinimumWidth(132)
        self.next_btn.setCursor(Qt.PointingHandCursor)
        self.next_btn.clicked.connect(self._next)
        fl.addWidget(self.back_btn)
        fl.addWidget(self.next_btn)
        v.addWidget(foot)

    def _page_notice(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(22, 16, 22, 8)
        v.setSpacing(10)
        title = QLabel("第一步：阅读并同意《软件使用许可及免责协议》")
        title.setObjectName("setupPageTitle")
        v.addWidget(title)
        self.notice_txt = QTextEdit()
        self.notice_txt.setObjectName("setupNotice")
        self.notice_txt.setReadOnly(True)
        self.notice_txt.setPlainText(DISCLAIMER_TEXT)
        v.addWidget(self.notice_txt, 1)
        self.agree_cb = QCheckBox("我已阅读、理解并同意《软件使用许可及免责协议》（含使用须知/免责说明）")
        self.agree_cb.setObjectName("setupAgree")
        self.agree_cb.stateChanged.connect(self._on_agree_changed)
        v.addWidget(self.agree_cb)
        return w

    def _page_account(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(22, 16, 22, 8)
        v.setSpacing(8)
        self.acc_title = QLabel("第二步：设置管理员账号和密码")
        self.acc_title.setObjectName("setupPageTitle")
        v.addWidget(self.acc_title)
        self.acc_tip = QLabel("")
        self.acc_tip.setObjectName("setupTip")
        self.acc_tip.setWordWrap(True)
        v.addWidget(self.acc_tip)

        # ---- 设置模式：初始密码 + 新账号 + 新密码 ----
        self.setup_box = QWidget()
        sv = QVBoxLayout(self.setup_box)
        sv.setContentsMargins(0, 6, 0, 0)
        sv.setSpacing(8)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        self.user_edit = QLineEdit(self._admin_user)
        self.user_edit.setObjectName("setupInput")
        self.user_edit.setFixedHeight(36)
        self.user_edit.setMaxLength(20)
        self.user_edit.setPlaceholderText("2~20 位中文、字母、数字或下划线")
        form.addRow("管理员账号:", self.user_edit)

        old_row = QHBoxLayout()
        old_row.setContentsMargins(0, 0, 0, 0)
        old_row.setSpacing(8)
        self.old_pw_edit = QLineEdit()
        self.old_pw_edit.setObjectName("setupInput")
        self.old_pw_edit.setFixedHeight(36)
        self.old_pw_edit.setEchoMode(QLineEdit.Password)
        self.old_pw_edit.setPlaceholderText("安装时生成的初始密码")
        self.fill_btn = QPushButton("填入本机初始密码")
        self.fill_btn.setObjectName("setupGhost")
        self.fill_btn.setFixedHeight(36)
        self.fill_btn.setCursor(Qt.PointingHandCursor)
        self.fill_btn.clicked.connect(self._fill_initial_pw)
        old_row.addWidget(self.old_pw_edit, 1)
        old_row.addWidget(self.fill_btn)
        form.addRow("初始密码:", old_row)

        self.new_pw_edit = QLineEdit()
        self.new_pw_edit.setObjectName("setupInput")
        self.new_pw_edit.setFixedHeight(36)
        self.new_pw_edit.setEchoMode(QLineEdit.Password)
        self.new_pw_edit.setPlaceholderText("至少 8 位，需同时包含字母和数字")
        form.addRow("新密码:", self.new_pw_edit)

        self.new_pw2_edit = QLineEdit()
        self.new_pw2_edit.setObjectName("setupInput")
        self.new_pw2_edit.setFixedHeight(36)
        self.new_pw2_edit.setEchoMode(QLineEdit.Password)
        self.new_pw2_edit.setPlaceholderText("再输入一次新密码")
        form.addRow("确认新密码:", self.new_pw2_edit)
        sv.addLayout(form)

        self.pw_rule = QLabel(
            "初始密码是安装管理端时生成的随机口令，可在终端执行 "
            "sudo cat /etc/labprotect/initial-password 查看，或直接点「填入本机初始密码」。\n"
            "新密码至少 8 位，需同时包含字母和数字，且不能与初始密码相同。")
        self.pw_rule.setObjectName("setupTip")
        self.pw_rule.setWordWrap(True)
        sv.addWidget(self.pw_rule)
        v.addWidget(self.setup_box)

        # ---- 验证模式：账号已设置过（例如上次向导中途关闭），输入密码验证身份 ----
        self.verify_box = QWidget()
        vv = QVBoxLayout(self.verify_box)
        vv.setContentsMargins(0, 6, 0, 0)
        vv.setSpacing(8)
        vf = QFormLayout()
        vf.setContentsMargins(0, 0, 0, 0)
        vf.setHorizontalSpacing(12)
        vf.setVerticalSpacing(8)
        self.verify_pw_edit = QLineEdit()
        self.verify_pw_edit.setObjectName("setupInput")
        self.verify_pw_edit.setFixedHeight(36)
        self.verify_pw_edit.setEchoMode(QLineEdit.Password)
        self.verify_pw_edit.setPlaceholderText("管理员密码")
        vf.addRow("管理员密码:", self.verify_pw_edit)
        vv.addLayout(vf)
        self.verify_tip = QLabel("管理员账号和密码已经设置好，请输入密码验证身份后继续完成初始化。")
        self.verify_tip.setObjectName("setupTip")
        self.verify_tip.setWordWrap(True)
        vv.addWidget(self.verify_tip)
        v.addWidget(self.verify_box)
        v.addStretch()
        return w

    def _page_classes(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(22, 16, 22, 8)
        v.setSpacing(8)
        title = QLabel("第三步：创建班级（功能室）")
        title.setObjectName("setupPageTitle")
        v.addWidget(title)
        tip = QLabel(
            "新安装的学生机会自动归入「默认班级」；之后可在主界面「管理班级」中导入学生名单、"
            "按学生机批量调整功能室，也可以在「设置」页修改默认功能室。")
        tip.setObjectName("setupTip")
        tip.setWordWrap(True)
        v.addWidget(tip)

        row = QHBoxLayout()
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(8)
        self.cls_edit = QLineEdit()
        self.cls_edit.setObjectName("setupInput")
        self.cls_edit.setFixedHeight(36)
        self.cls_edit.setMaxLength(40)
        self.cls_edit.setPlaceholderText("输入班级或功能室名称，如：高一(1)班、计算机1班、机房1")
        self.cls_edit.returnPressed.connect(self._add_class)
        self.cls_add_btn = QPushButton("添加班级")
        self.cls_add_btn.setObjectName("setupGhost")
        self.cls_add_btn.setFixedHeight(36)
        self.cls_add_btn.setCursor(Qt.PointingHandCursor)
        self.cls_add_btn.clicked.connect(self._add_class)
        row.addWidget(self.cls_edit, 1)
        row.addWidget(self.cls_add_btn)
        v.addLayout(row)

        self.cls_list = QListWidget()
        self.cls_list.setObjectName("setupList")
        v.addWidget(self.cls_list, 1)

        brow = QHBoxLayout()
        brow.setContentsMargins(0, 2, 0, 0)
        brow.setSpacing(8)
        self.cls_del_btn = QPushButton("删除选中")
        self.cls_del_btn.setObjectName("setupGhost")
        self.cls_del_btn.setFixedHeight(32)
        self.cls_del_btn.setCursor(Qt.PointingHandCursor)
        self.cls_del_btn.clicked.connect(self._del_class)
        brow.addWidget(self.cls_del_btn)
        brow.addStretch()
        brow.addWidget(QLabel("默认班级（新装学生机自动归入）:"))
        self.room_combo = QComboBox()
        self.room_combo.setMinimumWidth(170)
        self.room_combo.currentTextChanged.connect(self._on_default_changed)
        brow.addWidget(self.room_combo)
        v.addLayout(brow)
        return w

    def _page_deploy(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(22, 16, 22, 8)
        v.setSpacing(10)
        title = QLabel("第四步：部署学生机并完成")
        title.setObjectName("setupPageTitle")
        v.addWidget(title)

        box = QGroupBox("已完成的初始化设置")
        form = QFormLayout(box)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        self.dep_user_lbl = QLabel("—")
        self.dep_room_lbl = QLabel("—")
        self.dep_addr_lbl = QLabel("—")
        for _lb in (self.dep_user_lbl, self.dep_room_lbl, self.dep_addr_lbl):
            _lb.setWordWrap(True)
            _lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow("管理员账号:", self.dep_user_lbl)
        form.addRow("默认班级:", self.dep_room_lbl)
        form.addRow("管理端地址:", self.dep_addr_lbl)
        v.addWidget(box)

        self.auto_cb = QCheckBox("允许学生机免密码自动接入（部署完成后可在「设置」页关闭）")
        self.auto_cb.setChecked(True)
        v.addWidget(self.auto_cb)

        tips = QLabel(
            "1. 把「课堂客户端」安装包（课堂客户端_*.deb）拷到学生机双击安装，"
            "装完会自动发现本管理端并加入默认班级，无需手工填写地址和密码。\n"
            "2. 也可以在「设置」页复制内部安装命令，或查看/刷新管理端地址。\n"
            "3. 忘记管理员密码时，在教师机终端执行 sudo labprotect-manager --reset-password，"
            "重置为临时密码后重新打开管理端，按向导设置新密码即可。")
        tips.setObjectName("setupTip")
        tips.setWordWrap(True)
        v.addWidget(tips)
        v.addStretch()
        return w

    # ---------------- 状态切换 ----------------
    def _apply_account_mode(self):
        if self._account_done:
            self.acc_title.setText("第二步：验证管理员身份")
            self.acc_tip.setText(
                "管理员账号和密码已经设置好（账号：%s），请输入管理员密码验证身份后继续。"
                % self._admin_user)
            self.setup_box.setVisible(False)
            self.verify_box.setVisible(True)
        else:
            self.acc_title.setText("第二步：设置管理员账号和密码")
            self.acc_tip.setText(
                "请先用安装时的初始密码验证，再设置以后登录管理端使用的管理员账号和密码。")
            self.setup_box.setVisible(True)
            self.verify_box.setVisible(False)

    def _refresh_classes_ui(self):
        self.cls_list.blockSignals(True)
        self.cls_list.clear()
        for nm in self._classes:
            self.cls_list.addItem(QListWidgetItem(nm))
        self.cls_list.blockSignals(False)
        self.room_combo.blockSignals(True)
        self.room_combo.clear()
        self.room_combo.addItems(list(self._classes))
        if self._default_room in self._classes:
            self.room_combo.setCurrentText(self._default_room)
        elif self._classes:
            self.room_combo.setCurrentIndex(0)
            self._default_room = self._classes[0]
        self.room_combo.blockSignals(False)

    def _on_default_changed(self, text):
        t = str(text or "").strip()
        if t:
            self._default_room = t

    def _show_step(self, i):
        if i < 0:
            i = 0
        if i >= len(self._steps):
            i = len(self._steps) - 1
        self._step_i = i
        key = self._steps[i]
        self.stack.setCurrentIndex(self._PAGE_IDX[key])
        self.step_lbl.setText("步骤 %d / %d" % (i + 1, len(self._steps)))
        self.err_lbl.setText("")
        self.back_btn.setVisible(i > 0)
        self.next_btn.setText("完成并进入管理端" if key == "deploy" else "下一步")
        if key == "notice":
            self.next_btn.setEnabled(self.agree_cb.isChecked())
        else:
            self.next_btn.setEnabled(True)
        if key == "account":
            self._apply_account_mode()
            if self._account_done:
                self.verify_pw_edit.setFocus()
            elif not self.old_pw_edit.text():
                self.old_pw_edit.setFocus()
        elif key == "classes":
            self._refresh_classes_ui()
            self.cls_edit.setFocus()
        elif key == "deploy":
            self._prepare_deploy()

    def _on_agree_changed(self, *_a):
        if self._steps[self._step_i] == "notice":
            self.next_btn.setEnabled(bool(self.agree_cb.isChecked()))

    def _err(self, msg):
        self.err_lbl.setText(str(msg or ""))

    def _prev(self):
        if self._step_i > 0:
            self._show_step(self._step_i - 1)

    def _fill_initial_pw(self):
        pw = _local_initial_password()
        if not pw:
            self._err("未读取到本机初始密码，请在终端执行 sudo cat /etc/labprotect/initial-password 查看后手动输入")
            return
        self.old_pw_edit.setText(pw)
        self._err("")
        self.new_pw_edit.setFocus()

    # ---------------- 班级编辑 ----------------
    def _add_class(self):
        txt = str(self.cls_edit.text() or "")
        for sep in ("，", ",", "、", ";", "；", "\n"):
            txt = txt.replace(sep, "\n")
        added = 0
        for nm in txt.split("\n"):
            nm = nm.strip()[:20]
            if not nm:
                continue
            if nm in self._classes:
                continue
            if len(self._classes) >= 20:
                self._err("最多创建 20 个班级")
                break
            self._classes.append(nm)
            added += 1
        if not added:
            if txt.strip() and not self.err_lbl.text():
                self._err("该班级已存在，或名称为空")
            return
        self._default_room = self._classes[0] if self._default_room not in self._classes else self._default_room
        self.cls_edit.clear()
        self._err("")
        self._refresh_classes_ui()

    def _del_class(self):
        row = self.cls_list.currentRow()
        if row < 0:
            self._err("请先在列表里选中要删除的班级")
            return
        if 0 <= row < len(self._classes):
            nm = self._classes.pop(row)
            if nm == self._default_room or self._default_room not in self._classes:
                self._default_room = self._classes[0] if self._classes else ""
            self._err("")
            self._refresh_classes_ui()

    # ---------------- 步骤逻辑 ----------------
    def _next(self):
        key = self._steps[self._step_i]
        self._err("")
        if key == "notice":
            if not self.agree_cb.isChecked():
                self._err("请先阅读并勾选同意《软件使用许可及免责协议》")
                return
            self._show_step(self._step_i + 1)
        elif key == "account":
            if self._account_done:
                self._do_verify_login()
            else:
                self._do_setup_account()
        elif key == "classes":
            if not self._classes:
                self._err("请至少创建一个班级（功能室）")
                return
            t = self.room_combo.currentText().strip()
            if t in self._classes:
                self._default_room = t
            if self._default_room not in self._classes:
                self._default_room = self._classes[0]
            self._show_step(self._step_i + 1)
        elif key == "deploy":
            self._do_finish()

    def _do_setup_account(self):
        user = self.user_edit.text().strip()
        old = self.old_pw_edit.text()
        nw = self.new_pw_edit.text()
        nw2 = self.new_pw2_edit.text()
        if not (2 <= len(user) <= 20):
            self._err("管理员账号需为 2~20 位中文、字母、数字或下划线")
            return
        if not old:
            self._err("请输入安装时生成的初始密码（可点「填入本机初始密码」）")
            self.old_pw_edit.setFocus()
            return
        if not nw:
            self._err("请输入新密码")
            self.new_pw_edit.setFocus()
            return
        if nw != nw2:
            self._err("两次输入的新密码不一致")
            self.new_pw2_edit.setFocus()
            return
        okp, msg = password_strength(nw)
        if not okp:
            self._err(msg or "新密码不符合要求")
            self.new_pw_edit.setFocus()
            return
        if nw == old:
            self._err("新密码不能与初始密码相同")
            self.new_pw_edit.setFocus()
            return
        try:
            r = requests.post(f"{BASE}/api/setup_account", timeout=10, json={
                "username": user, "old_password": old, "new_password": nw})
            d = r.json()
        except requests.exceptions.RequestException:
            self._err("无法连接本机管理服务（127.0.0.1:%d），请稍后重试或重新打开管理端" % SERVER_PORT)
            return
        except ValueError:
            self._err("管理服务返回数据异常，请查看日志后重试")
            return
        if not d.get("ok"):
            self._err(d.get("error") or "设置失败")
            return
        tok = d.get("token") or ""
        SESSION["token"] = tok
        SESSION["user"] = d.get("admin_user") or user
        SESSION["pw_hash"] = make_hash(nw)
        SESSION["using_default_pw"] = False
        self._token = tok
        self._admin_user = SESSION["user"]
        self._account_done = True
        self._show_step(self._step_i + 1)

    def _do_verify_login(self):
        pw = self.verify_pw_edit.text()
        if not pw:
            self._err("请输入管理员密码")
            self.verify_pw_edit.setFocus()
            return
        try:
            r = requests.post(f"{BASE}/api/login", timeout=10, json={
                "username": self._admin_user, "password": pw})
            d = r.json()
        except requests.exceptions.RequestException:
            self._err("无法连接本机管理服务（127.0.0.1:%d），请稍后重试或重新打开管理端" % SERVER_PORT)
            return
        except ValueError:
            self._err("管理服务返回数据异常，请查看日志后重试")
            return
        if not d.get("ok"):
            self._err(d.get("error") or "账号或密码错误")
            self.verify_pw_edit.selectAll()
            return
        tok = d.get("token") or ""
        SESSION["token"] = tok
        SESSION["user"] = d.get("admin_user") or self._admin_user
        SESSION["pw_hash"] = make_hash(pw)
        SESSION["using_default_pw"] = bool(d.get("using_default_pw"))
        self._token = tok
        self._show_step(self._step_i + 1)

    def _prepare_deploy(self):
        self.dep_user_lbl.setText("%s（管理员）" % self._admin_user)
        self.dep_room_lbl.setText("%s（共 %d 个班级：%s）"
                                  % (self._default_room, len(self._classes),
                                     "、".join(self._classes)))
        self._net_url = ""
        try:
            r = requests.get(f"{BASE}/api/net_info", timeout=5,
                             headers={"Authorization": "Bearer " + (self._token or SESSION.get("token", ""))})
            d = r.json() if r.status_code == 200 else {}
            if d.get("url"):
                self._net_url = str(d["url"])
        except Exception:
            pass
        self.dep_addr_lbl.setText(
            self._net_url or "未检测到局域网地址（进入主界面后可在「设置」页点刷新）")

    def _do_finish(self):
        tok = self._token or SESSION.get("token", "")
        if not tok:
            self._err("登录状态已失效，请关闭后重新打开管理端")
            return
        try:
            r = requests.post(
                f"{BASE}/api/setup_finish", timeout=10,
                headers={"Authorization": "Bearer " + tok},
                json={"agree": bool(self.agree_cb.isChecked()),
                      "classes": list(self._classes),
                      "default_room": self._default_room,
                      "auto_install": bool(self.auto_cb.isChecked())})
            d = r.json()
        except requests.exceptions.RequestException:
            self._err("无法连接本机管理服务（127.0.0.1:%d），初始化未完成，请稍后重试" % SERVER_PORT)
            return
        except ValueError:
            self._err("管理服务返回数据异常，初始化未完成，请查看日志后重试")
            return
        if not d.get("ok"):
            self._err(d.get("error") or "初始化未完成")
            return
        SESSION["token"] = tok
        SESSION["user"] = self._admin_user
        SESSION["using_default_pw"] = False
        self.accept()


class UploadDialog(QDialog):
    """上传 deb 包 / 分发文件（支持把文件直接拖进窗口，不必须点按钮选）"""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self.kind = kind  # pkg / file
        self.setWindowTitle("上传软件包 (.deb)" if kind == "pkg" else "上传分发文件")
        self.resize(500, 190)
        self.setAcceptDrops(True)
        self._files = []
        lay = QVBoxLayout(self)
        tip = QLabel("点「选择文件…」选择，或直接把文件拖到这个窗口里（可拖多个文件/文件夹）")
        tip.setStyleSheet("color:#86909C; font-size:12px;")
        tip.setAlignment(Qt.AlignCenter)
        tip.setMinimumHeight(30)
        lay.addWidget(tip)
        h = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText("还没有选择文件（也可以拖进来）")
        btn = QPushButton("选择文件…")
        btn.clicked.connect(self.pick)
        h.addWidget(self.path_edit, 1)
        h.addWidget(btn)
        lay.addLayout(h)
        self.prog = QProgressBar()
        self.prog.setVisible(False)
        lay.addWidget(self.prog)
        ok = QPushButton("上传")
        ok.clicked.connect(self.upload)
        lay.addWidget(ok)
        lay.addStretch()

    def pick(self):
        if self.kind == "pkg":
            files, _ = QFileDialog.getOpenFileNames(
                self, "选择软件包", "", "deb 软件包 (*.deb);;所有文件 (*)")
        else:
            files, _ = QFileDialog.getOpenFileNames(self, "选择要上传的文件")
        if files:
            self._set_files(files)

    def _set_files(self, paths):
        files = []
        for p in paths or []:
            if p and os.path.isfile(p):
                if self.kind == "pkg" and not p.lower().endswith(".deb"):
                    continue
                files.append(p)
        if self.kind == "pkg" and len(files) > 1:
            files = files[:1]
        if not files:
            return
        self._files = files
        if len(files) == 1:
            self.path_edit.setText(files[0])
        else:
            names = "、".join(os.path.basename(x) for x in files[:4])
            if len(files) > 4:
                names += "…"
            self.path_edit.setText("%d 个文件：%s" % (len(files), names))

    # ---- 拖放：把文件直接拖进窗口 ----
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
        paths = _mime_local_paths(e.mimeData())
        files = [p for p in paths if os.path.isfile(p)]
        for d in [p for p in paths if os.path.isdir(p)]:
            try:
                for n in sorted(os.listdir(d)):
                    fp = os.path.join(d, n)
                    if not os.path.isfile(fp):
                        continue
                    if self.kind == "pkg" and not n.lower().endswith(".deb"):
                        continue
                    files.append(fp)
            except Exception:
                pass
        if not files:
            QMessageBox.information(self, "没有可上传的文件",
                                    "请拖入文件（软件包需要 .deb 文件）。")
            return
        self._set_files(files)
        if not self._files:
            QMessageBox.information(self, "没有可上传的文件",
                                    "请拖入文件（软件包需要 .deb 文件）。")
            return
        e.acceptProposedAction()

    def upload(self):
        if not self._files:
            f = self.path_edit.text().strip()
            if os.path.isfile(f):
                self._files = [f]
        if not self._files:
            return QMessageBox.information(
                self, "请选择文件", "请先选择要上传的文件，或把文件拖进这个窗口。")
        api = "/api/upload_pkg" if self.kind == "pkg" else "/api/upload_file"
        self.prog.setVisible(True)
        self.prog.setRange(0, len(self._files))
        self.prog.setValue(0)
        done, failed = 0, []
        for i, f in enumerate(self._files, 1):
            name = os.path.basename(f)
            QApplication.processEvents()
            try:
                with open(f, "rb") as fp:
                    r = requests.post(f"{BASE}{api}", params={"name": name}, data=fp,
                                      headers=signed_headers(api), timeout=1800)
                if getattr(r, "status_code", 0) == 200:
                    done += 1
                else:
                    failed.append("%s (HTTP %s)" % (name, getattr(r, "status_code", "?")))
            except Exception as e:
                failed.append("%s: %s" % (name, e))
            self.prog.setValue(i)
            QApplication.processEvents()
        if failed:
            QMessageBox.warning(self, "部分上传失败",
                                "成功 %d 个，失败 %d 个：\n%s"
                                % (done, len(failed), "\n".join(failed[:5])))
        else:
            QMessageBox.information(self, "完成", "%d 个文件已上传" % done)
        if done:
            self.accept()


def normalize_web_url(raw):
    """规范化教师输入的网址：去空白、拦截危险协议、缺协议自动补 https://。

    返回 (ok, url 或错误说明)。与客户端 open_url 的校验规则保持一致。
    """
    from urllib.parse import urlparse
    url = (raw or "").strip()
    if not url:
        return False, "请输入网址"
    if re.match(r"^(javascript|data|vbscript|about|file|blob|chrome):", url, re.I):
        return False, "只允许 http / https 网址"
    if "://" not in url:
        url = "https://" + url
    try:
        u = urlparse(url)
    except Exception:
        return False, "网址格式不正确"
    if u.scheme.lower() not in ("http", "https") or not u.netloc:
        return False, "只允许 http / https 网址（如 https://www.example.com）"
    if len(url) > 2000:
        return False, "网址过长（最多 2000 个字符）"
    return True, url


class UrlLibraryDialog(QDialog):
    """批量打开网页 —— 网址收藏夹。

    · 老师先输入网址点「保存到列表」，可以保存很多很多条（服务端持久化，重开还在）；
    · 在列表里点选一条或多条（Ctrl/Shift 可多选）后：
        - 「远程打开」：让主窗口已勾选的学生机同时打开这些网址（学生机浏览器自动最大化）；
        - 「本地打开」：直接用本教师机的默认浏览器打开这些网址（无需勾选学生机）。
    """

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.items = []            # [{"name": str, "url": str}]，与 /api/url_library 同步
        self.setWindowTitle("批量打开网页 — 网页收藏")
        self.resize(760, 580)
        try:
            _ip = _window_icon_path()
            if os.path.isfile(_ip):
                self.setWindowIcon(QIcon(_ip))
        except Exception:
            pass

        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(8)

        tip = QLabel(
            "先输入网址点「保存到列表」，可以保存很多条网址（下次打开还在）。\n"
            "要打开时，在下面列表里点选一条或多条（按住 Ctrl/Shift 可多选），"
            "再点「远程打开」（在勾选的学生机浏览器里同时打开，窗口自动最大化）"
            "或「本地打开」（就在本教师机的默认浏览器打开，不需要勾选学生机）。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#555;")
        v.addWidget(tip)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("网址："))
        self.ed_url = QLineEdit()
        self.ed_url.setPlaceholderText(
            "如 https://www.example.com 或 192.168.1.10:8080（不带 http 会自动补 https://）")
        self.ed_url.returnPressed.connect(self._save_current)
        r1.addWidget(self.ed_url, 1)
        v.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("名称（选填）："))
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("给这条网址起个好记的名字，如：学校官网 / 物理实验平台")
        self.ed_name.returnPressed.connect(self._save_current)
        r2.addWidget(self.ed_name, 1)
        self.b_save = QPushButton("保存到列表")
        self.b_save.setObjectName("primaryBtn")
        self.b_save.setToolTip("把上面的网址保存到列表（可保存很多条；同一网址再次保存会自动更新名称）")
        self.b_save.clicked.connect(self._save_current)
        r2.addWidget(self.b_save)
        v.addLayout(r2)

        self.list = QTableWidget(0, 3)
        self.list.setHorizontalHeaderLabels(["序号", "名称", "网址"])
        self.list.verticalHeader().setVisible(False)
        self.list.setEditTriggers(QTableWidget.NoEditTriggers)
        self.list.setSelectionBehavior(QTableWidget.SelectRows)
        self.list.setSelectionMode(QTableWidget.ExtendedSelection)
        self.list.setAlternatingRowColors(True)
        self.list.horizontalHeader().setStretchLastSection(True)
        self.list.setColumnWidth(0, 54)
        self.list.setColumnWidth(1, 170)
        self.list.itemDoubleClicked.connect(self._on_double)
        v.addWidget(self.list, 1)

        self.status = QLabel("")
        self.status.setStyleSheet("color:#666;")
        v.addWidget(self.status)

        r3 = QHBoxLayout()
        self.b_del = QPushButton("删除选中")
        self.b_del.setToolTip("从列表里删除选中的网址（只删收藏，不影响已打开页面）")
        self.b_del.clicked.connect(self._delete_selected)
        r3.addWidget(self.b_del)
        self.lb_sel = QLabel("")
        self.lb_sel.setStyleSheet("color:#666;")
        r3.addWidget(self.lb_sel)
        r3.addStretch()
        self.b_local = QPushButton("本地打开（教师机）")
        self.b_local.setToolTip("用本教师机的默认浏览器打开选中的网址")
        self.b_local.clicked.connect(self._open_local)
        r3.addWidget(self.b_local)
        self.b_remote = QPushButton("远程打开（学生机）")
        self.b_remote.setObjectName("primaryBtn")
        self.b_remote.setToolTip("让主窗口里勾选的学生机同时打开选中的网址（浏览器窗口自动最大化）")
        self.b_remote.clicked.connect(self._open_remote)
        r3.addWidget(self.b_remote)
        self.b_close = QPushButton("关闭")
        self.b_close.clicked.connect(self.accept)
        r3.addWidget(self.b_close)
        v.addLayout(r3)

        self._load()

    # ---- 数据读写 ----
    def _load(self):
        items = []
        try:
            r = self.win.api("get", "/api/url_library")
            d = r.json() if getattr(r, "status_code", 200) == 200 else {}
            if isinstance(d, dict):
                items = d.get("items") or []
            elif isinstance(d, list):
                items = d
        except Exception as e:
            self.status.setText("读取已保存的网址失败：%s" % e)
        self.items = []
        for it in (items or []):
            if isinstance(it, dict):
                url = str(it.get("url") or "").strip()
                if url:
                    self.items.append({"name": str(it.get("name") or "").strip(),
                                       "url": url})
        self._refresh()

    def _persist(self):
        try:
            r = self.win.api("post", "/api/url_library", json={"items": self.items})
            j = r.json() if getattr(r, "status_code", 200) == 200 else {}
            if getattr(r, "status_code", 200) != 200 or not (isinstance(j, dict) and j.get("ok", True)):
                err = (j.get("error") if isinstance(j, dict) else "") or getattr(r, "text", "")[:120]
                QMessageBox.warning(self, "保存失败", "保存网址列表失败：%s" % (err or "请稍后重试"))
                return False
        except Exception as e:
            QMessageBox.warning(self, "保存失败", "保存网址列表失败：%s" % e)
            return False
        return True

    def _refresh(self, select=None):
        self.list.setRowCount(len(self.items))
        for i, it in enumerate(self.items):
            n = QTableWidgetItem(str(i + 1))
            n.setTextAlignment(Qt.AlignCenter)
            nm = QTableWidgetItem(it.get("name") or "—")
            nm.setToolTip(it.get("name") or "")
            ur = QTableWidgetItem(it.get("url") or "")
            ur.setToolTip(it.get("url") or "")
            self.list.setItem(i, 0, n)
            self.list.setItem(i, 1, nm)
            self.list.setItem(i, 2, ur)
        self.list.clearSelection()
        if select is not None and 0 <= select < len(self.items):
            self.list.selectRow(select)
            self.list.scrollToItem(self.list.item(select, 2))
        self._update_sel_label()

    def _update_sel_label(self):
        try:
            n = len(self._selected_rows())
            self.lb_sel.setText("已选 %d 条（列表共 %d 条）" % (n, len(self.items))
                                if self.items else "列表还是空的，先在上面填网址点「保存到列表」")
        except Exception:
            pass

    def _selected_rows(self):
        rows = sorted({i.row() for i in self.list.selectedIndexes()})
        return [r for r in rows if 0 <= r < len(self.items)]

    def _selected_urls(self):
        return [self.items[r]["url"] for r in self._selected_rows()]

    # ---- 保存 / 删除 ----
    def _save_current(self):
        ok, val = normalize_web_url(self.ed_url.text())
        if not ok:
            QMessageBox.warning(self, "网址不正确", val)
            try:
                self.ed_url.setFocus()
            except Exception:
                pass
            return
        url = val
        name = self.ed_name.text().strip()[:100]
        idx = None
        for i, it in enumerate(self.items):
            if it.get("url") == url:
                idx = i
                break
        if idx is not None:
            if name:
                self.items[idx]["name"] = name
            if not self._persist():
                return
            self._refresh(select=idx)
            self.status.setText("该网址已在列表中，已更新（共 %d 条）" % len(self.items))
        else:
            self.items.append({"name": name, "url": url})
            if not self._persist():
                self.items.pop()
                self._refresh()
                return
            self._refresh(select=len(self.items) - 1)
            self.status.setText("已保存到列表（共 %d 条）" % len(self.items))
        self.ed_url.clear()
        self.ed_name.clear()

    def _delete_selected(self):
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "删除选中", "请先在列表里点选要删除的网址。")
            return
        for r in reversed(rows):
            if 0 <= r < len(self.items):
                del self.items[r]
        self._persist()
        self._refresh()
        self.status.setText("已删除 %d 条（还剩 %d 条）" % (len(rows), len(self.items)))

    def _on_double(self, item):
        try:
            r = item.row()
            if 0 <= r < len(self.items):
                self.ed_url.setText(self.items[r]["url"])
                self.ed_name.setText(self.items[r].get("name") or "")
                self.status.setText("已填入输入框：改完名称/网址后再点「保存到列表」")
        except Exception:
            pass

    # ---- 打开 ----
    def _open_local(self):
        urls = self._selected_urls()
        if not urls:
            QMessageBox.information(
                self, "本地打开", "请先在列表里点选要打开的网址（按住 Ctrl/Shift 可多选）。")
            return
        _ensure_desktop_env()
        self._local_queue = list(urls)
        self._local_opened = []
        self._local_failed = []
        self._local_first = True
        self._local_step()

    def _local_step(self):
        """逐条打开选中的网址（间隔交浏览器处理，避免多个冷启动抢同一 profile 锁）。"""
        q = getattr(self, "_local_queue", None) or []
        if not q:
            self._finish_local_open()
            return
        u = q.pop(0)
        ok = False
        try:
            qu = QUrl.fromUserInput(u)
            ok = bool(QDesktopServices.openUrl(qu))
        except Exception:
            ok = False
        if not ok:
            ok = _spawn_open_url(u)
        (self._local_opened if ok else self._local_failed).append(u)
        if q:
            gap = LOCAL_OPEN_GAP_MS if self._local_first else min(LOCAL_OPEN_GAP_MS, 450)
            self._local_first = False
            QTimer.singleShot(int(gap), self._local_step)
        else:
            self._finish_local_open()

    def _finish_local_open(self):
        opened = getattr(self, "_local_opened", []) or []
        failed = getattr(self, "_local_failed", []) or []
        self._local_queue = []
        try:
            self.win.log_event("本地打开网页（教师机）：%s" % "、".join(opened[:4]))
        except Exception:
            pass
        self.status.setText("已在本教师机打开 %d 个网页" % len(opened))
        if failed:
            QMessageBox.warning(
                self, "本地打开失败",
                "以下网址未能调起浏览器：\n%s\n\n"
                "如果桌面上的奇安信浏览器也打不开：先关闭残留浏览器进程，"
                "再在终端执行\n"
                "  bash /opt/labprotect-manager/teacher-browser-fix.sh --fix\n"
                "（或资料里的「教师机_奇安信浏览器打不开_修复.sh」）。" % "\n".join(failed[:5]))

    def _open_remote(self):
        urls = self._selected_urls()
        if not urls:
            QMessageBox.information(
                self, "远程打开", "请先在列表里点选要打开的网址（按住 Ctrl/Shift 可多选）。")
            return
        toks = self.win.selected_tokens() or []
        if not toks:
            QMessageBox.warning(
                self, "批量打开网页",
                "请先在主窗口勾选要打开网页的学生机（远程打开用）；\n"
                "只想在本教师机打开就点「本地打开」。")
            return
        okn, fail = 0, []
        for u in urls:
            try:
                r = self.win.api("post", "/api/enqueue",
                                 json={"tokens": toks, "action": "open_url",
                                       "payload": {"url": u}})
                j = {}
                try:
                    j = r.json() or {}
                except Exception:
                    j = {}
                if getattr(r, "status_code", 200) != 200 or (isinstance(j, dict) and j.get("ok") is False):
                    err = (j.get("error") if isinstance(j, dict) else "") or getattr(r, "text", "")[:80]
                    fail.append("%s：%s" % (u, err or "发送失败"))
                else:
                    okn += 1
            except Exception as e:
                fail.append("%s：%s" % (u, e))
        try:
            self.win.log_event("批量打开网页（远程）：%d 条 → %d 台" % (okn, len(toks)))
        except Exception:
            pass
        self.status.setText("已发送 %d 条网址到 %d 台学生机" % (okn, len(toks)))
        if fail:
            QMessageBox.warning(self, "部分打开失败",
                                "成功 %d 条，失败 %d 条：\n%s"
                                % (okn, len(fail), "\n".join(fail[:5])))
        elif okn:
            QMessageBox.information(
                self, "已下发",
                "已让 %d 台学生机打开 %d 个网页（浏览器窗口自动最大化）。"
                % (len(toks), okn))


class DistDialog(QDialog):
    """文件分发：列出服务器上已上传的文件，选一个发下去。

    支持把文件直接拖进窗口上传（不用先点按钮选择）；上传完自动选中新文件，
    点「发送到学生机」即可下发。
    """

    def __init__(self, files, targets, parent=None):
        super().__init__(parent)
        self.setWindowTitle("文件分发")
        self.setMinimumSize(640, 500)
        self.setAcceptDrops(True)
        self.picked = ""
        v = QVBoxLayout(self)
        v.setSpacing(10)
        head = QLabel("选择要下发的文件，发送后直接保存到学生机桌面（同名但内容不同会自动加序号，不覆盖原有文件）。\n"
                      "也可以直接把文件拖进这个窗口上传（支持多个文件/文件夹）。")
        head.setStyleSheet("color:#4E5969; font-size:12px;")
        head.setWordWrap(True)
        v.addWidget(head)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["文件名", "大小", "上传时间"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        v.addWidget(self.table, 1)

        self._files = []
        self._targets = targets
        self._fill_table(list(files or []))

        self.prog = QProgressBar()
        self.prog.setVisible(False)
        v.addWidget(self.prog)
        self.status_lb = QLabel("")
        self.status_lb.setStyleSheet("color:#4E5969; font-size:12px;")
        v.addWidget(self.status_lb)

        info = QHBoxLayout()
        self.lb_target = QLabel("将发送到 %d 台机器" % targets)
        self.lb_target.setStyleSheet("color:#86909C; font-size:12px;")
        info.addWidget(self.lb_target)
        info.addStretch()
        b = QPushButton("上传新文件…")
        b.clicked.connect(self._upload)
        info.addWidget(b)
        v.addLayout(info)

        bt = QHBoxLayout()
        bt.addStretch()
        ok = QPushButton("发送到学生机")
        ok.setObjectName("primaryBtn")
        ok.clicked.connect(self._ok)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        bt.addWidget(ok)
        bt.addWidget(cancel)
        v.addLayout(bt)

    def _fill_table(self, files, select_name=None):
        self._files = list(files or [])
        self.table.setRowCount(len(self._files))
        sel = 0
        for i, f in enumerate(self._files):
            self.table.setItem(i, 0, QTableWidgetItem(str(f.get("filename") or "")))
            sz = int(f.get("size") or 0)
            it = QTableWidgetItem("—" if not sz else (
                "%.1f MB" % (sz / 1048576.0) if sz >= 1048576 else "%.0f KB" % (sz / 1024.0)))
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 1, it)
            ts = int(f.get("uploaded_at") or 0)
            it = QTableWidgetItem(time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—")
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 2, it)
            if select_name and str(f.get("filename") or "") == select_name:
                sel = i
        if self._files:
            self.table.selectRow(sel)

    def _fetch_files(self):
        parent = self.parent()
        if parent is not None and hasattr(parent, "api"):
            try:
                return parent.api("get", "/api/files").json() or []
            except Exception:
                pass
        try:
            r = requests.get(f"{BASE}/api/files",
                             headers=signed_headers("/api/files", "get"), timeout=10)
            if getattr(r, "status_code", 0) == 200:
                return r.json() or []
        except Exception:
            pass
        return None

    def _reload_files(self, select_name=None):
        rows = self._fetch_files()
        if rows is not None:
            self._fill_table(rows, select_name=select_name)

    # ---- 拖放上传 ----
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
        paths = _mime_local_paths(e.mimeData())
        files = []
        for p in paths:
            if os.path.isfile(p):
                files.append(p)
            elif os.path.isdir(p):
                try:
                    for n in sorted(os.listdir(p)):
                        fp = os.path.join(p, n)
                        if os.path.isfile(fp):
                            files.append(fp)
                except Exception:
                    pass
        if not files:
            QMessageBox.information(self, "没有可上传的文件", "请拖入要分发的文件。")
            return
        e.acceptProposedAction()
        self._upload_files(files)

    def _upload_files(self, files):
        """上传拖入的文件到管理端；完成后刷新列表并选中最后上传的那个。"""
        files = [p for p in (files or []) if p and os.path.isfile(p)]
        if not files:
            return 0
        self.prog.setVisible(True)
        self.prog.setRange(0, len(files))
        self.prog.setValue(0)
        done, failed, last_name = 0, [], ""
        for i, fp in enumerate(files, 1):
            name = os.path.basename(fp)
            self.status_lb.setText("正在上传 %d/%d：%s" % (i, len(files), name))
            QApplication.processEvents()
            try:
                with open(fp, "rb") as fh:
                    r = requests.post(f"{BASE}/api/upload_file", params={"name": name},
                                      data=fh, headers=signed_headers("/api/upload_file"),
                                      timeout=1800)
                if getattr(r, "status_code", 0) == 200:
                    done += 1
                    last_name = name
                else:
                    failed.append("%s (HTTP %s)" % (name, getattr(r, "status_code", "?")))
            except Exception as e:
                failed.append("%s: %s" % (name, e))
            self.prog.setValue(i)
            QApplication.processEvents()
        if failed:
            self.status_lb.setText("上传完成 %d 个，失败 %d 个" % (done, len(failed)))
            QMessageBox.warning(self, "上传结果",
                                "成功 %d 个，失败 %d 个：\n%s"
                                % (done, len(failed), "\n".join(failed[:5])))
        elif done:
            self.status_lb.setText(
                "已上传 %d 个文件，已在列表中选中，点「发送到学生机」即可下发" % done)
        if done:
            self._reload_files(select_name=last_name)
        return done

    def _upload(self):
        dlg = UploadDialog("file", self)
        if dlg.exec_() == QDialog.Accepted:
            self._reload_files()

    def _ok(self):
        r = self.table.currentRow()
        if r < 0 or r >= len(self._files):
            return QMessageBox.information(self, "文件分发", "请先选一个文件（可直接把文件拖进窗口上传）。")
        self.picked = str(self._files[r].get("filename") or "")
        self.accept()


class CinemaDialog(QDialog):
    """网络影院：选影片、选观众、播放/停止。

    影院有播放列表和播放模式；学生端用 mpv/vlc 全屏播放，
    真正的控制粒度就是"播这个文件"和"停"，所以这里围绕这两件事做，
    不摆一堆点了没反应的按钮。
    """

    def __init__(self, videos, selected, online, parent=None):
        super().__init__(parent)
        self.setWindowTitle("网络影院")
        self.setMinimumSize(700, 520)
        self.choice = ("", [], False)      # (文件名, tokens, 是否停止)
        v = QVBoxLayout(self)
        v.setSpacing(10)

        head = QLabel("学生机会全屏播放选中的影片。第一次播放会先把文件传到学生机，"
                      "大文件请提前几分钟点播放。")
        head.setWordWrap(True)
        head.setStyleSheet("color:#4E5969; font-size:12px;")
        v.addWidget(head)

        body = QHBoxLayout()
        body.setSpacing(10)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["影片", "大小", "上传时间"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self._videos = list(videos or [])
        self.table.setRowCount(len(self._videos))
        for i, f in enumerate(self._videos):
            self.table.setItem(i, 0, QTableWidgetItem(str(f.get("filename") or "")))
            sz = int(f.get("size") or 0)
            it = QTableWidgetItem("—" if not sz else (
                "%.0f MB" % (sz / 1048576.0) if sz >= 1048576 else "%.0f KB" % (sz / 1024.0)))
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 1, it)
            ts = int(f.get("uploaded_at") or 0)
            it = QTableWidgetItem(time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—")
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 2, it)
        if self._videos:
            self.table.selectRow(0)
        body.addWidget(self.table, 1)

        side = QVBoxLayout()
        side.setSpacing(8)
        box, boxv = panel("观众", "")
        self.rb_sel = QRadioButton("已勾选的 %d 台" % selected)
        self.rb_all = QRadioButton("全班 %d 台在线" % online)
        if selected > 0:
            self.rb_sel.setChecked(True)
        else:
            self.rb_all.setChecked(True)
            self.rb_sel.setEnabled(False)
        boxv.addWidget(self.rb_sel)
        boxv.addWidget(self.rb_all)
        boxv.addStretch()
        side.addWidget(box, 1)

        b = QPushButton("上传新影片…")
        b.clicked.connect(self._upload)
        side.addWidget(b)
        body.addLayout(side, 1)
        v.addLayout(body, 1)

        bt = QHBoxLayout()
        self.lb_hint = QLabel("")
        self.lb_hint.setStyleSheet("color:#86909C; font-size:12px;")
        bt.addWidget(self.lb_hint)
        bt.addStretch()
        stop = QPushButton("停止播放")
        stop.setObjectName("dangerBtn")
        stop.clicked.connect(self._stop)
        bt.addWidget(stop)
        play = QPushButton("播放")
        play.setObjectName("primaryBtn")
        play.clicked.connect(self._play)
        bt.addWidget(play)
        cancel = QPushButton("关闭")
        cancel.clicked.connect(self.reject)
        bt.addWidget(cancel)
        v.addLayout(bt)

    def _tokens(self):
        raise NotImplementedError

    def _upload(self):
        UploadDialog("file", self).exec_()
        try:
            rows = self.parent().api("get", "/api/files").json() or []
        except Exception:
            rows = []
        self._videos = rows
        self.table.setRowCount(len(rows))
        for i, f in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(str(f.get("filename") or "")))
            sz = int(f.get("size") or 0)
            it = QTableWidgetItem("%.0f MB" % (sz / 1048576.0) if sz >= 1048576
                                  else "%.0f KB" % (sz / 1024.0))
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 1, it)
            self.table.setItem(i, 2, QTableWidgetItem("刚刚"))
        if rows:
            self.table.selectRow(len(rows) - 1)

    def _play(self):
        r = self.table.currentRow()
        if r < 0 or r >= len(self._videos):
            return QMessageBox.information(self, "网络影院", "请先选一个影片。")
        name = str(self._videos[r].get("filename") or "")
        self.choice = (name, [], False)
        self.accept()

    def _stop(self):
        self.choice = ("", [], True)
        self.accept()

    def scope_all(self):
        return self.rb_all.isChecked()


class MessageDialog(QDialog):
    """发送消息：成块编辑器，而不是一个单行输入框。

    老师上课发消息基本是这几种：催进度、给提示、让安静、宣布任务。
    所以左边编辑、右边实时预览"学生机上会看到什么"，上面选发给谁，
    下面一排常用短语点一下就填进去，省得每次手打。
    """

    PHRASES = [
        "上课了，请安静坐好",
        "请看大屏幕",
        "请打开课本第 __ 页",
        "还剩 10 分钟，抓紧完成",
        "这道题我讲一下，先停下手上的操作",
        "完成的小组请举手",
        "下课铃响后请先不要关机",
    ]

    def __init__(self, selected=0, online=0, parent=None):
        super().__init__(parent)
        self.setWindowTitle("发送消息")
        self.setMinimumSize(760, 520)
        self.text = ""
        v = QVBoxLayout(self)
        v.setSpacing(10)

        # 发给谁：勾选的机器 / 全班
        top = QHBoxLayout()
        top.addWidget(QLabel("接收对象"))
        self.cb_scope = QComboBox()
        self.cb_scope.addItem("已勾选的 %d 台机器" % selected)
        self.cb_scope.addItem("全班 %d 台在线机器" % online)
        if selected <= 0:
            self.cb_scope.setCurrentIndex(1)
        top.addWidget(self.cb_scope, 1)
        v.addLayout(top)

        main = QHBoxLayout()
        main.setSpacing(12)
        # 左：编辑区
        left = QVBoxLayout()
        left.setSpacing(6)
        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText("输入要发给学生的消息…\n\n"
                                     "学生机屏幕上会弹出一个窗口显示这段文字，"
                                     "学生点「知道了」才能关掉。")
        self.edit.setStyleSheet("QPlainTextEdit { font-size:13px; padding:8px; }")
        self.edit.textChanged.connect(self._on_text)
        left.addWidget(self.edit, 1)
        self.lb_count = QLabel("0 / 200 字")
        self.lb_count.setStyleSheet("color:#86909C; font-size:11px;")
        self.lb_count.setAlignment(Qt.AlignRight)
        left.addWidget(self.lb_count)
        main.addLayout(left, 3)

        # 右：学生端预览
        right = QVBoxLayout()
        right.setSpacing(6)
        lb = QLabel("学生端预览")
        lb.setStyleSheet("color:#86909C; font-size:12px;")
        right.addWidget(lb)
        self.preview = QLabel("（这里显示学生机上弹窗的样子）")
        self.preview.setWordWrap(True)
        self.preview.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.preview.setStyleSheet(
            "QLabel { background:#FFFFFF; border:1px solid #D9DCE1; border-radius:6px;"
            " padding:14px; color:#1D2129; font-size:13px; line-height:170%; }")
        self.preview.setMinimumWidth(260)
        wrap = QFrame()
        wrap.setStyleSheet("QFrame { background:#F2F3F5; border-radius:8px; }")
        wv = QVBoxLayout(wrap)
        wv.setContentsMargins(10, 10, 10, 10)
        wv.addWidget(self.preview, 1)
        right.addWidget(wrap, 1)
        main.addLayout(right, 2)
        v.addLayout(main, 1)

        # 常用短语
        ph = QLabel("常用短语（点一下填到光标处）")
        ph.setStyleSheet("color:#86909C; font-size:12px;")
        v.addWidget(ph)
        grid = QGridLayout()
        grid.setSpacing(6)
        for i, p in enumerate(self.PHRASES):
            b = QPushButton(p)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet("QPushButton { text-align:left; padding:5px 10px;"
                            " font-size:12px; color:#4E5969; }")
            b.clicked.connect(lambda _c=False, t=p: self._insert(t))
            grid.addWidget(b, i // 4, i % 4)
        v.addLayout(grid)

        # 底部
        bt = QHBoxLayout()
        self.lb_warn = QLabel("")
        self.lb_warn.setStyleSheet("color:#D93026; font-size:12px;")
        bt.addWidget(self.lb_warn)
        bt.addStretch()
        ok = QPushButton("发送")
        ok.setObjectName("primaryBtn")
        ok.clicked.connect(self._ok)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        bt.addWidget(ok)
        bt.addWidget(cancel)
        v.addLayout(bt)
        self.edit.setFocus()

    def _insert(self, t):
        self.edit.insertPlainText(t)
        self.edit.setFocus()

    def _on_text(self):
        s = self.edit.toPlainText()
        self.lb_count.setText("%d / 200 字" % len(s))
        if len(s) > 200:
            self.lb_count.setStyleSheet("color:#D93026; font-size:11px;")
            self.lb_warn.setText("消息太长，学生那一行显示不下，建议控制在 200 字内")
        else:
            self.lb_count.setStyleSheet("color:#86909C; font-size:11px;")
            self.lb_warn.setText("")
        self.preview.setText(s if s.strip() else "（这里显示学生机上弹窗的样子）")
        self.preview.setStyleSheet(
            "QLabel { background:#FFFFFF; border:1px solid #D9DCE1; border-radius:6px;"
            " padding:14px; color:%s; font-size:13px; line-height:170%%; }"
            % ("#1D2129" if s.strip() else "#A9B0BB"))

    def _ok(self):
        s = self.edit.toPlainText().strip()
        if not s:
            self.lb_warn.setText("消息不能为空")
            return
        self.text = s[:200]
        self.accept()

    def scope(self):
        """0 = 只发勾选的机器，1 = 全班"""
        return self.cb_scope.currentIndex()


class PwDialog(QDialog):
    """危险操作二次密码确认"""
    def __init__(self, action_name, parent=None):
        super().__init__(parent)
        self.setWindowTitle("密码确认")
        self.resize(280, 110)
        self.pw = None
        v = QVBoxLayout(self)
        v.addWidget(QLabel(f"「{action_name}」为高危操作，请输入管理员密码："))
        e = QLineEdit()
        e.setEchoMode(QLineEdit.Password)
        v.addWidget(e)
        b = QPushButton("确 认")
        b.clicked.connect(lambda: self._ok(e.text()))
        v.addWidget(b)

    def _ok(self, t):
        try:
            r = requests.post(f"{BASE}/api/login", json={"password": t}, timeout=5).json()
        except Exception:
            QMessageBox.warning(self, "错误", "无法连接本地服务")
            return
        if not r.get("ok"):
            QMessageBox.warning(self, "错误", r.get("error", "密码错误"))
            return
        # 二次确认会新建会话，恢复原会话令牌
        requests.post(f"{BASE}/api/logout", headers={"Authorization": f"Bearer {r['token']}"},
                      timeout=5)
        self.pw = t
        self.accept()


def pixmap_to_jpg(pm, quality=62):
    """QPixmap → JPEG 字节流。

    不能用 pm.save(io.BytesIO(), "JPG")：PyQt5 的 QPixmap.save 只认文件路径或
    QIODevice，传 BytesIO 会抛 TypeError，被 except 吞掉后表现为"广播一直没画面"。
    这里用 QBuffer 包一层，稳定拿到字节。
    """
    from PyQt5.QtCore import QBuffer, QByteArray
    try:
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.WriteOnly)
        pm.save(buf, "JPG", quality)
        buf.close()
        return bytes(ba)
    except Exception:
        return b""


def _cmd_grab_screen():
    """Qt 抓不到屏时的兜底：调系统截屏工具（Wayland 会话常用）。"""
    import subprocess
    import tempfile
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    path = os.path.join(tempfile.gettempdir(), ".lp_bc_shot.png")
    for cmd in (["import", "-window", "root", path],
                ["scrot", "-o", "-z", path],
                ["gnome-screenshot", "-f", path]):
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, timeout=6)
            if r.returncode == 0 and os.path.isfile(path) and os.path.getsize(path) > 1000:
                with open(path, "rb") as f:
                    data = f.read()
                os.remove(path)
                return data
        except Exception:
            continue
    return b""


def grab_screen_jpg(quality=85, max_width=1920):
    """抓当前屏幕并压成 JPEG，返回 (bytes, 错误说明)。"""
    pm = QPixmap()
    try:
        scr = QGuiApplication.primaryScreen()
        if scr:
            pm = scr.grabWindow(0)
    except Exception:
        pm = QPixmap()
    if pm.isNull():
        raw = _cmd_grab_screen()
        if raw:
            pm.loadFromData(raw)
    if pm.isNull():
        return b"", ("抓不到屏幕画面。\n\n"
                     "如果你是用 Wayland 会话登录的，请安装 imagemagick（sudo apt install imagemagick），"
                     "或在登录界面改用「X11 / 银河麒麟 桌面」会话后再广播。")
    if pm.width() > max_width:
        pm = pm.scaledToWidth(max_width, Qt.SmoothTransformation)
    data = pixmap_to_jpg(pm, quality)
    if not data:
        return b"", "JPEG 编码失败，请重试或重启管理端。"
    return data, ""


class BroadcastThread(QThread):
    """教师屏幕广播线程：0.25 秒/帧，可按多个房间同时广播。

    原生分辨率（上限 2560 宽）+ JPEG 88；1920×1080 屏幕不缩放，文字清楚。
    学生端 viewer 0.2 秒拉一帧，服务端毫秒 ETag 保证每帧都被识别，观感接近远程桌面。
    """
    fps_changed = pyqtSignal(int)

    def __init__(self, rooms, tokens=None):
        super().__init__()
        self.rooms = list(rooms) if isinstance(rooms, (list, tuple)) else [rooms]
        self.tokens = list(tokens or [])     # 勾选的接收学生机（1.0.4 定向广播）
        self.on = True
        self.frames = 0          # 累计帧数，界面按差值算实时帧率
        self.last_err = ""

    def run(self):
        while self.on:
            t0 = time.time()
            try:
                data, err = grab_screen_jpg()
                if not data:
                    self.last_err = err.splitlines()[0] if err else "抓屏失败"
                    time.sleep(1.0)
                    continue
                for room in self.rooms:
                    try:
                        requests.post(f"{BASE}/api/broadcast", params={"room": room},
                                      data=data, headers=signed_headers("/api/broadcast"),
                                      timeout=4)
                    except Exception as e:
                        self.last_err = f"{e.__class__.__name__}"
                self.frames += 1
            except Exception as e:
                self.last_err = f"{e.__class__.__name__}: {e}"
                time.sleep(0.5)
            gap = 0.25 - (time.time() - t0)
            time.sleep(max(0.05, gap))

    def stop(self):
        self.on = False


class LivePreviewDialog(QDialog):
    """画面预览：看某房间当前在播什么（教师屏幕，或转播中的学生屏幕）"""

    def __init__(self, room, parent=None):
        super().__init__(parent)
        self.room = room
        self.setWindowTitle(f"画面预览 — {room}（0.2 秒/帧）")
        self.resize(960, 580)
        v = QVBoxLayout(self)
        self.tip = QLabel("正在连接…")
        self.tip.setAlignment(Qt.AlignCenter)
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setMinimumSize(640, 360)
        self.label.setStyleSheet("background:#101014;color:#bbb;border-radius:8px;")
        v.addWidget(self.label, 1)
        v.addWidget(self.tip)
        self.last_mod = ""
        self.etag = ""
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.fetch)
        self.timer.start(200)
        self.fetch()

    def fetch(self):
        try:
            headers = {}
            if self.etag:
                headers["If-None-Match"] = self.etag
            elif self.last_mod:
                headers["If-Modified-Since"] = self.last_mod
            r = requests.get(f"{BASE}/api/broadcast", params={"room": self.room},
                             headers=headers, timeout=4)
            if r.status_code == 304:
                return
            if r.status_code == 200 and len(r.content) > 100:
                self.etag = r.headers.get("ETag", "")
                pm = QPixmap()
                pm.loadFromData(r.content, "JPG")
                if not pm.isNull():
                    self.label.setPixmap(pm.scaled(self.label.size(), Qt.KeepAspectRatio,
                                                   Qt.SmoothTransformation))
                    self.last_mod = r.headers.get("Last-Modified", "")
                    self.tip.setText("")
                    return
        except Exception as e:
            self.tip.setText(f"取画面失败（{e.__class__.__name__}）")
            return
        self.tip.setText("该房间暂无画面（没有老师广播，也没有转播学生）")

    def closeEvent(self, e):
        self.timer.stop()
        super().closeEvent(e)


try:
    from inputsync import InputCapture, compress_events  # noqa: E402
except Exception:                                   # 缺少采集模块时仍可手动发送
    InputCapture = None

    def compress_events(evs):
        return evs


def _local_cursor_pos():
    """教师机当前鼠标坐标（用于手动点击按钮定位）；失败返回 (0, 0)。"""
    try:
        import subprocess
        env = dict(os.environ)
        env.setdefault("DISPLAY", ":0")
        r = subprocess.run(["/usr/bin/xdotool", "getmouselocation"], env=env,
                           capture_output=True, text=True, timeout=3)
        m = re.search(r"x:(\d+)\s+y:(\d+)", r.stdout or "")
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return 0, 0


class SyncPanel(QDialog):
    """键鼠同步控制台：把教师机真实鼠标/键盘实时镜像到勾选的学生机。

    老师点「开始键鼠同步」后：
      1. 给勾选的学生机下发 sync_mode on → 学生机锁定物理键鼠并显示提示条；
      2. 采集老师真实的鼠标移动/点击/滚轮/键盘按键（X11 走 XInput2；Wayland 走
         labprotect-inputcap 采集服务），实时下发到这些机器，学生机用
         fake_input/XTEST 回放（鼠标挪到哪、点哪、打什么字都同步）；
      3. 停止（或窗口关闭）时下发 sync_mode off 恢复学生键鼠。
    采集器每 2 秒发一次 sync_ping，老师端异常断开时学生机 12 秒后自动解锁。
    下方「应急手动发送」默认收起，仅在采集不可用时作为兜底。
    """

    def __init__(self, rooms=None, parent=None, tokens=None, api=None, names=None):
        super().__init__(parent)
        self._owner = parent          # 主窗口引用（窗口被分离成顶层后 parent() 会变，不能靠它）
        self.setWindowTitle("键鼠同步")
        self.resize(660, 330)
        self.rooms = list(rooms or [])
        self.tokens = list(tokens or [])
        self.names = list(names or [])
        self.api_fn = api
        self.capture = None
        self.syncing = False
        self._screen = (1920, 1080)
        self._sent = 0
        self._evt_n = 0          # 真正采集到的键鼠事件数（不含 cursor/reset/心跳）
        self._start_ts = 0.0
        self._last_evt_ts = 0.0
        self._cap_mode = ""
        self._state_msg = "未开始"
        self._capture_failed = False
        self._devs_info = None         # 采集服务识别到的键鼠设备（握手携带）
        self._skip_info = None         # 采集服务跳过的设备及原因
        self._cap_ready = False        # 采集线程已确认可用（收到 on_state(True)）
        self._cap_start_ts = 0.0       # 采集启动时间（用于 2.5 秒启动超时看门狗）
        self._auto_hide = False        # 开始同步后自动把本窗口收回（不挡老师操作）
        self._last_fail_msg = ""
        self._pending_q = queue.Queue(maxsize=4000)

        v = QVBoxLayout(self)
        v.setSpacing(8)
        tip = QLabel(
            "开始后，老师在这台电脑上的鼠标移动、点击（左/中/右）、滚轮和键盘按键"
            "会实时同步到勾选的学生机；\n"
            "学生那边光标跟着挪、点哪点哪、打字同步输入。同步期间学生机物理键鼠被锁定"
            "（防止乱动）。\n"
            "点「开始键鼠同步」后本窗口会自动收回，不遮挡老师操作；要结束请点"
            "「远程命令 → 结束键鼠同步」恢复学生键鼠。")
        tip.setWordWrap(True)
        v.addWidget(tip)

        h = QHBoxLayout()
        self.target_lbl = QLabel("")
        self.target_lbl.setWordWrap(True)
        h.addWidget(self.target_lbl, 1)
        self.btn_sync = QPushButton("▶ 开始键鼠同步")
        self.btn_sync.setCheckable(True)
        self.btn_sync.setObjectName("primaryBtn")
        self.btn_sync.setMinimumHeight(40)
        self.btn_sync.setMinimumWidth(156)
        self.btn_sync.setCursor(Qt.PointingHandCursor)
        self.btn_sync.toggled.connect(self.toggle_sync)
        h.addWidget(self.btn_sync)
        v.addLayout(h)

        self.status = QLabel("状态：未开始")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#1D2129; font-weight:600;")
        v.addWidget(self.status)

        # 应急手动发送：采集不可用（缺 xinput / 采集服务未启动）时的兜底，默认收起
        self.manual_toggle = QPushButton("▸ 应急手动发送 / 输入文字（仅在采集不可用时使用）")
        self.manual_toggle.setCheckable(True)
        self.manual_toggle.setCursor(Qt.PointingHandCursor)
        self.manual_toggle.toggled.connect(self._toggle_manual)
        v.addWidget(self.manual_toggle)

        self.manual_box = QWidget()
        mv = QVBoxLayout(self.manual_box)
        mv.setContentsMargins(0, 2, 0, 0)
        mv.setSpacing(6)
        mv.addWidget(QLabel("快速发送（对同步目标立即执行；没有勾选目标时按功能室发送）："))
        grid = QGridLayout()
        btns = [
            ("左键单击", ("click", "1")), ("右键单击", ("click", "3")),
            ("双击", ("click", "dbl")), ("回车", ("key", "Return")),
            ("Tab", ("key", "Tab")), ("Esc", ("key", "Escape")),
            ("退格", ("key", "BackSpace")), ("删除", ("key", "Delete")),
            ("上一页", ("key", "Page_Up")), ("下一页", ("key", "Page_Down")),
            ("复制 Ctrl+C", ("key", "ctrl+c")), ("粘贴 Ctrl+V", ("key", "ctrl+v")),
            ("全选 Ctrl+A", ("key", "ctrl+a")), ("撤销 Ctrl+Z", ("key", "ctrl+z")),
        ]
        for i, (label, spec) in enumerate(btns):
            b = QPushButton(label)
            b.clicked.connect(lambda _, s=spec: self.send_event(s))
            grid.addWidget(b, i // 4, i % 4)
        mv.addLayout(grid)
        mv.addWidget(QLabel("同步输入文字（中文亦可，所有同步目标输入到当前焦点）："))
        self.text = QTextEdit()
        self.text.setPlaceholderText("输入要同步到学生机的内容，可多行")
        self.text.setMaximumHeight(84)
        mv.addWidget(self.text)
        hb = QHBoxLayout()
        b_type = QPushButton("→ 同步输入这段文字")
        b_type.clicked.connect(self.send_text)
        b_clear = QPushButton("清空输入")
        b_clear.clicked.connect(lambda: self.text.clear())
        hb.addWidget(b_type)
        hb.addWidget(b_clear)
        hb.addStretch()
        mv.addLayout(hb)
        self.manual_box.setVisible(False)
        v.addWidget(self.manual_box)

        bottom = QHBoxLayout()
        b_reset = QPushButton("结束同步并恢复键鼠")
        b_reset.clicked.connect(self.reset)
        bottom.addWidget(b_reset)
        self.btn_fix_svc = QPushButton("重启采集服务")
        self.btn_fix_svc.setToolTip(
            "教师机键鼠采集服务（labprotect-inputcap）未运行或没响应时，点这里输入管理员密码重启它")
        self.btn_fix_svc.clicked.connect(self._fix_capture_service)
        self.btn_fix_svc.setVisible(False)
        bottom.addWidget(self.btn_fix_svc)
        bottom.addStretch()
        v.addLayout(bottom)

        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._refresh_stat)
        self._ui_timer.start(300)
        # 采集线程只往队列塞事件，由主线程定时批量下发（不跨线程碰界面/会话状态）
        self._flush_timer = QTimer(self)
        self._flush_timer.timeout.connect(self._flush_events)
        self._flush_timer.start(30)
        self._refresh_target()

    # ---------- 目标与请求 ----------
    def _selection_provider(self):
        """主窗口提供的“当前勾选学生机”读取函数（1.0.7，没有则为 None）。"""
        w = getattr(self, "_owner", None)
        fn = getattr(w, "_sync_current_targets", None) if w is not None else None
        return fn if callable(fn) else None

    def _pull_selection(self):
        """同步目标跟随主窗口当前勾选（画面墙/列表/悬浮栏都能改勾选）。

        1.0.7：以前目标只在打开窗口那一瞬间取一次；窗口开着时再点“全选”/改勾选，
        这里仍显示旧的“1 台”，点开始就只同步那一台。现在显示中每拍都跟，
        点「开始键鼠同步」前还会再拉一次。已开始同步后目标固定（不中途变）。
        返回 True 表示目标有变化。
        """
        fn = self._selection_provider()
        if fn is None:
            return False
        try:
            toks, names = fn()
        except Exception:
            return False
        toks, names = list(toks or []), list(names or [])
        if toks == list(self.tokens or []) and names == list(self.names or []):
            return False
        self.tokens, self.names = toks, names
        self._refresh_target()
        return True

    def set_targets(self, tokens, names=None, api=None):
        self.tokens = list(tokens or [])
        if names is not None:
            self.names = list(names or [])
        if api is not None:
            self.api_fn = api
        self._refresh_target()

    def _refresh_target(self):
        if self.tokens:
            show = "、".join((self.names or self.tokens)[:6])
            more = " 等" if len(self.tokens) > 6 else ""
            self.target_lbl.setText(
                "同步目标：%d 台  %s%s\n同步内容：鼠标移动 · 左/中/右点击 · 滚轮 · 键盘输入"
                % (len(self.tokens), show, more))
        elif self._selection_provider() is not None:
            # 跟随主窗口勾选的窗口：勾选被取消时直接说未选择，不能退回“整房同步”
            self.target_lbl.setText(
                "同步目标：未选择（请先在监控视图勾选要同步的学生机）\n"
                "同步内容：鼠标移动 · 左/中/右点击 · 滚轮 · 键盘输入")
        elif self.rooms:
            self.target_lbl.setText("同步目标：功能室 %s 内全部学生机（建议先勾选具体机器）"
                                    % "、".join(self.rooms))
        else:
            self.target_lbl.setText("同步目标：未选择（请先关闭本窗口并勾选要同步的学生机）")

    def _room(self):
        return (self.rooms or ["*"])[0] or "*"

    def _post(self, path, body):
        """向管理服务发管理端请求（走主窗口 api 时自动带令牌/防重放）。"""
        if callable(self.api_fn):
            return self.api_fn("post", path, json=body)
        return requests.post(f"{BASE}{path}", json=body,
                             headers=signed_headers(path), timeout=6)

    def _push(self, events):
        """下发同步事件：有勾选机器时按 tokens 精确下发，否则退回按功能室广播。"""
        if not events:
            return True
        if self.tokens:
            body = {"tokens": self.tokens, "events": events}
        else:
            body = {"room": self._room(), "events": events}
        try:
            r = self._post("/api/input_push", body)
            ok = True
            try:
                ok = bool(r.json().get("ok", True))
            except Exception:
                pass
            self._sent += len(events)
            return ok
        except Exception as e:
            self._state_msg = "下发失败：%s" % e
            return False

    def _enqueue_sync_mode(self, on):
        """通知学生机进入/退出键鼠同步模式（锁定/恢复物理键鼠 + 提示条）。"""
        if not self.tokens:
            return
        try:
            self._post("/api/enqueue", {"tokens": self.tokens, "action": "sync_mode",
                                        "payload": {"on": bool(on)}})
        except Exception:
            pass

    # ---------- 采集线程回调（后台线程，只写状态/入队，不动界面） ----------
    def _on_batch(self, events):
        try:
            for e in events or []:
                if e.get("t") not in ("cursor", "reset", "sync_ping"):
                    self._evt_n += 1
                    self._last_evt_ts = time.time()
        except Exception:
            pass
        try:
            self._pending_q.put_nowait(list(events or []))
        except Exception:
            pass
        return True

    def _flush_events(self):
        """主线程定时器：取出采集线程攒下的键鼠事件，合并连续移动后批量下发。"""
        if not self.syncing:
            return
        evs = []
        try:
            while True:
                evs.extend(self._pending_q.get_nowait())
        except queue.Empty:
            pass
        if not evs:
            return
        out = []
        held = getattr(self, "_drag_held", 0)
        held_btns = self._sync_held
        for e in evs:
            t = e.get("t")
            if t == "mdown":
                held += 1
                held_btns.add(str(e.get("btn", "1")))
            elif t == "mup":
                held = max(0, held - 1)
                held_btns.discard(str(e.get("btn", "1")))
            if out and t == "move" and out[-1].get("t") == "move" and held == 0:
                out[-1] = e
            else:
                out.append(e)
        self._drag_held = held
        for i in range(0, len(out), 100):
            if not self.syncing:
                break
            self._push(out[i:i + 100])

    def _drain_pending(self):
        try:
            while True:
                self._pending_q.get_nowait()
        except queue.Empty:
            pass

    def _on_cap_state(self, ok, msg):
        if ok:
            mode = getattr(self.capture, "mode", "") if self.capture is not None else ""
            self._cap_mode = "Wayland 采集服务" if mode == "sock" else "X11 桌面采集"
            self._state_msg = "正在实时同步（%s）" % self._cap_mode
            self._cap_ready = True
            self._last_fail_msg = ""
            try:
                if self.capture is not None:
                    self._devs_info = getattr(self.capture, "devs", None)
                    self._skip_info = getattr(self.capture, "skipped", None)
            except Exception:
                pass
        else:
            self._state_msg = "采集不可用：%s" % (msg or "未知原因")
            self._last_fail_msg = str(msg or "")
            if self.syncing:
                self._capture_failed = True

    def _fix_capture_service(self):
        """按钮：以管理员权限重启键鼠采集服务（Wayland 采集服务没启动时用）。"""
        import subprocess
        try:
            subprocess.Popen(["pkexec", "systemctl", "restart", "labprotect-inputcap"])
            self._state_msg = ("已请求重启键鼠采集服务（按提示输入管理员密码），"
                               "完成后请再点「开始键鼠同步」")
            self._refresh_stat()
        except Exception as e:
            QMessageBox.warning(
                self, "重启采集服务",
                "无法弹出授权窗口：%s\n请在终端执行：\nsudo systemctl restart labprotect-inputcap" % e)

    def _on_cap_size(self, w, h):
        if w > 0 and h > 0:
            self._screen = (int(w), int(h))
            try:
                self._pending_q.put_nowait(
                    [{"t": "cursor", "w": int(w), "h": int(h)}])
            except Exception:
                pass

    def _toggle_manual(self, on):
        show = bool(on)
        self.manual_box.setVisible(show)
        self.manual_toggle.setText(
            ("▾ " if show else "▸ ") + "应急手动发送 / 输入文字（仅在采集不可用时使用）")
        try:
            self.resize(self.width(), 570 if show else 330)
        except Exception:
            pass

    # ---------- 开始 / 停止 ----------
    def toggle_sync(self, on):
        if on:
            self.start_sync()
        else:
            self.stop_sync()

    def start_sync(self):
        if self.syncing:
            return
        if self._selection_provider() is not None:
            # 1.0.7：点开始前再按当前勾选刷新一次，避免面板开着时改了勾选仍按旧目标
            self._pull_selection()
            if not self.tokens:
                self._state_msg = "未选择同步目标：请先在监控视图勾选要同步的学生机"
                self._sync_btn(False)
                self._refresh_stat()
                return
        if not self.tokens and not self.rooms:
            self._state_msg = "未选择同步目标：请先勾选学生机"
            self._sync_btn(False)
            self._refresh_stat()
            return
        self._drain_pending()
        self._capture_failed = False
        self._cap_ready = False
        self._drag_held = 0
        self._sync_held = set()      # 当前按下的按键（结束/停止同步时补发 mup）
        self._cap_start_ts = time.time()
        self._auto_hide = True
        self._last_fail_msg = ""
        self._devs_info = None
        self._skip_info = None
        self._sent = 0
        self._evt_n = 0
        self._start_ts = time.time()
        self._last_evt_ts = 0.0
        self._cap_mode = ""
        self._state_msg = "正在启动键鼠采集…"
        self.syncing = True
        try:
            self.btn_fix_svc.setVisible(False)
        except Exception:
            pass
        self._sync_btn(True)
        # 先用 Qt 取教师屏幕尺寸发一份（不依赖教师机是否装了 xdotool）
        try:
            scr = QGuiApplication.primaryScreen().geometry()
            if scr.width() > 0 and scr.height() > 0:
                self._on_cap_size(scr.width(), scr.height())
        except Exception:
            pass
        self._enqueue_sync_mode(True)          # 先锁学生键鼠
        if InputCapture is None:
            self._state_msg = "缺少键鼠采集模块，可用下方应急手动发送"
            self._refresh_stat()
            return
        try:
            self.capture = InputCapture(self._on_batch, self._on_cap_state, self._on_cap_size)
            self.capture.start()
        except Exception as e:
            self.capture = None
            self._state_msg = "启动采集失败：%s" % e
        self._refresh_stat()
        self._notify_win_ops()

    def _release_held_sync_buttons(self):
        """结束同步前，把采集流里仍处于按下状态的鼠标键补发抬起。"""
        try:
            held_btns = list(getattr(self, "_sync_held", ()) or ())
            self._sync_held = set()
            self._drag_held = 0
            if held_btns:
                self._push([{"t": "mup", "btn": b} for b in held_btns])
        except Exception:
            pass

    def stop_sync(self):
        cap, self.capture = self.capture, None
        was = self.syncing
        self.syncing = False
        self._cap_ready = False
        self._cap_start_ts = 0.0
        self._auto_hide = False
        self._drain_pending()
        if cap is not None:
            try:
                cap.stop()
            except Exception:
                pass
        if was or self.tokens:
            self._release_held_sync_buttons()
            self._push([{"t": "reset"}])
            self._enqueue_sync_mode(False)
        self._state_msg = "已停止键鼠同步，学生机键鼠已恢复"
        self._sync_btn(False)
        self._refresh_stat()
        self._notify_win_ops()

    def _notify_win_ops(self):
        """通知主窗口刷新左侧栏“正在进行”高亮（键鼠同步）。"""
        try:
            w = getattr(self, "_owner", None) or self.parent()
            if w is not None and hasattr(w, "_refresh_active_ops"):
                w._refresh_active_ops()
        except Exception:
            pass

    def _sync_btn(self, on):
        self.btn_sync.blockSignals(True)
        try:
            self.btn_sync.setChecked(bool(on))
            self.btn_sync.setText("⏹ 停止键鼠同步" if on else "▶ 开始键鼠同步")
            self.btn_sync.setObjectName("dangerBtn" if on else "primaryBtn")
            try:
                self.btn_sync.style().unpolish(self.btn_sync)
                self.btn_sync.style().polish(self.btn_sync)
            except Exception:
                pass
        finally:
            self.btn_sync.blockSignals(False)

    def _refresh_stat(self):
        # 1.0.7：面板显示中且未开始同步时，同步目标实时跟随主窗口勾选（全选/改选立即更新）
        if not self.syncing:
            try:
                if self.isVisible():
                    self._pull_selection()
            except Exception:
                pass
        # 启动看门狗：2.5 秒内采集线程既没报可用也没报错（例如 X 连接/服务握手卡住），
        # 按启动失败处理并立刻恢复学生键鼠，不让界面一直停在“正在启动键鼠采集…”。
        if (self.syncing and not self._cap_ready and self._cap_start_ts
                and time.time() - self._cap_start_ts > 2.5 and not self._capture_failed):
            self._capture_failed = True
            self._state_msg = ("采集启动超时：教师机键鼠采集无响应。Wayland 桌面请确认 "
                               "labprotect-inputcap 服务正常运行（可点下方「重启采集服务」，"
                               "或终端执行 sudo systemctl restart labprotect-inputcap）")
            self._last_fail_msg = "采集启动超时 采集服务 Wayland"
        # 采集器启动失败（缺 xinput / 非 X11 / 服务未运行 / 超时）→ 自动停止并恢复学生键鼠
        if self.syncing and self._capture_failed:
            self._capture_failed = False
            self._stop_after_fail()
            return
        # 采集已就绪：开始同步后自动收回窗口，不遮挡教师操作（再次从菜单打开可查看/停止）
        if self.syncing and self._cap_ready and self._auto_hide:
            self._auto_hide = False
            try:
                if self.isVisible():
                    self.hide()
            except Exception:
                pass
        hint = ""
        if self.syncing and self._evt_n == 0 and self._start_ts \
                and time.time() - self._start_ts > 4:
            # 采集服务每秒上报的运行计数：读设备几次/多少字节/生成几个事件
            stat_txt = ""
            try:
                st = getattr(self.capture, "capstat", None) if self.capture is not None else None
                if isinstance(st, dict):
                    ins = []
                    for k in sorted((st.get("in") or {}).keys()):
                        v = (st.get("in") or {}).get(k) or [0, 0]
                        ins.append("%s 读%s次/%s字节" % (k, v[0] if len(v) > 0 else 0,
                                                       v[1] if len(v) > 1 else 0))
                    stat_txt = ("；服务读数：%s，生成事件 %s，客户端 %s"
                                % ("、".join(ins) if ins else "未读取设备",
                                   st.get("out", 0), st.get("clients", 0)))
            except Exception:
                stat_txt = ""
            if self._devs_info is not None:
                names = []
                for d in (self._devs_info or [])[:4]:
                    kk = {"mouse": "鼠标", "keyboard": "键盘",
                          "touch": "触摸"}.get(d.get("k"), "设备")
                    names.append("%s %s" % (kk, str(d.get("n") or d.get("p") or "")[:26]))
                if names:
                    busy = ["%s %s" % (d.get("p") or "", str(d.get("n") or "")[:20])
                            for d in (self._devs_info or []) if d.get("g") == "busy"]
                    if busy:
                        hint = ("  ⚠ 键鼠设备被其它程序独占（Grab）：%s——采集服务读不到事件。"
                                "请用 sudo fuser -v /dev/input/%s 查占用者并停掉它"
                                "（可先试 sudo systemctl stop ukui-input-gather）%s"
                                % ("、".join(busy),
                                   str((self._devs_info or [{}])[0].get("p") or "eventX"),
                                   stat_txt))
                    else:
                        hint = ("  ⚠ 采集服务已识别：%s，但还没收到键鼠事件%s；"
                                "请确认操作的正是这些设备，或重启采集服务："
                                "sudo systemctl restart labprotect-inputcap"
                                % ("、".join(names), stat_txt))
                else:
                    why = "、".join(
                        "%s（%s）" % (str(s.get("n") or s.get("p") or "?")[:18],
                                      str(s.get("why") or "未识别"))
                        for s in (self._skip_info or [])[:3])
                    hint = ("  ⚠ 采集服务已连上，但没有识别到鼠标/键盘设备（%s）。"
                            "请确认键鼠已接好并重启采集服务："
                            "sudo systemctl restart labprotect-inputcap"
                            % (why or "没有扫描到输入设备"))
            else:
                hint = ("  ⚠ 还没收到键鼠事件：请确认教师机键鼠采集正常（Wayland 桌面由"
                        " labprotect-inputcap 服务提供，X11 需安装 xinput；"
                        "sudo systemctl restart labprotect-inputcap 可重启采集服务）")
        n_tgt = len(self.tokens) if self.tokens else 0
        extra = ("    目标：%d 台" % n_tgt) if n_tgt else ""
        self.status.setText("状态：%s    已同步事件：%d%s%s"
                            % (self._state_msg, self._evt_n, extra, hint))

    def _stop_after_fail(self):
        msg = self._state_msg
        self.stop_sync()
        self._state_msg = msg
        # 采集不可用时把窗口亮出来给老师看原因（并提供“重启采集服务”按钮）
        try:
            if not self.isVisible():
                self.show()
            self.raise_()
            self.activateWindow()
        except Exception:
            pass
        try:
            relevant = any(k in (self._last_fail_msg or msg)
                           for k in ("采集服务", "套接字", "Wayland", "超时", "握手", "断开"))
            self.btn_fix_svc.setVisible(bool(relevant))
        except Exception:
            pass
        self.status.setText("状态：%s" % msg)

    # ---------- 应急手动发送（兜底） ----------
    def send_event(self, spec):
        kind, val = spec
        if kind == "click":
            x, y = _local_cursor_pos()
            self._push([{"t": "cursor", "w": self._screen[0], "h": self._screen[1]}])
            if val == "dbl":
                # 学生端按下/抬起各一次即一次点击；双击下发两组（间隔很短 X 识别为双击）
                self._push([{"t": "mdown", "btn": "1", "x": x, "y": y},
                            {"t": "mup", "btn": "1", "x": x, "y": y},
                            {"t": "mdown", "btn": "1", "x": x, "y": y},
                            {"t": "mup", "btn": "1", "x": x, "y": y}])
            else:
                self._push([{"t": "mdown", "btn": val, "x": x, "y": y},
                            {"t": "mup", "btn": val, "x": x, "y": y}])
        else:
            self._push([{"t": "key", "key": val}])
        self._state_msg = "已发送 %s" % val
        self._refresh_stat()

    def send_text(self):
        txt = self.text.toPlainText()
        if not txt:
            return QMessageBox.warning(self, "提示", "请输入要同步的文字")
        events = []
        lines = txt.split("\n")
        for i, line in enumerate(lines):
            if line:
                events.append({"t": "type", "text": line})
            if i < len(lines) - 1:
                events.append({"t": "key", "key": "Return"})
        self._push(events)
        self._state_msg = "已同步输入 %d 字" % len(txt)
        self._refresh_stat()

    def reset(self):
        """结束同步：停采集、清事件流、恢复学生键鼠。"""
        cap, self.capture = self.capture, None
        self.syncing = False
        self._cap_ready = False
        self._cap_start_ts = 0.0
        self._auto_hide = False
        self._drain_pending()
        if cap is not None:
            try:
                cap.stop()
            except Exception:
                pass
        if cap is not None or self.tokens:
            try:
                self._post("/api/input_clear", ({"tokens": self.tokens} if self.tokens
                                                else {"room": self._room()}))
            except Exception:
                pass
            self._release_held_sync_buttons()
            self._push([{"t": "reset"}])
            self._enqueue_sync_mode(False)
        else:
            self._release_held_sync_buttons()
        self._state_msg = "已结束同步，学生机键鼠已恢复"
        self._sync_btn(False)
        self._refresh_stat()
        self._notify_win_ops()

    def closeEvent(self, e):
        try:
            if self.syncing or self.capture is not None:
                self.stop_sync()
        except Exception:
            pass
        try:
            self._ui_timer.stop()
            self._flush_timer.stop()
        except Exception:
            pass
        super().closeEvent(e)


# ==================== 实时监控（画面墙） ====================
# 课堂管理软件的第一屏就该是"看得见学生"，而不是一堆列表和按钮。
TILE_MIN_W = 236          # 常规卡片最小宽度（机器少、要看清内容时）
CM_W = 210              # 班级模型面板展开宽度
CM_W_FOLD = 40          # 收起后的窄条宽度
TILE_INFO_W = 220         # 卡片宽度到这条线以上，才放得下"勾选框+机器名+状态+时间"完整一行
TILE_TIGHT_W = 140        # 紧凑卡片理想宽度：50 台要塞进 1366/1440 宽的一屏，只能这么小
TILE_TIGHT_FLOOR = 132    # 一屏优先时的兜底下限：为了"一眼看全班"允许再瘦 6%，低于此宁可滚动
TILE_HARD_MIN_W = 118     # 再小就看不出是屏幕了，低于这个宁可滚动
TILE_MAX_W = 480          # 卡片最大宽度：机器少时别把一张图撑满整屏
MAX_COLS = 14             # 列数上限（50 台一屏需要 10~12 列）
# 行高按"勾选框 18px + 上下内边距"实测得出：18px 的框比 16px 时整条信息行高 3px，
# 这两个常量必须跟 LiveTile 的真实高度一致，否则 _auto_cols 会把最后一行算到视口外。
ROW_H_NORMAL = 36         # 常规卡片底部信息行（勾选框 + 机器名 + 状态）
ROW_H_TIGHT = 30          # 紧凑模式：只留一行字，同样要装得下 18px 勾选框
WALL_TICK_MS = 1200       # 画面墙状态刷新间隔（学生机 1.5 秒采一帧，够用）
WALL_WORKERS = 16         # 拉画面并发线程数：50 台一轮 50 个请求，16 路并行约 0.3 秒拉完
MON_NO_FRAME_GRACE = 8    # 这么久没画面的机器不再反复请求，省得离线机器拖慢整轮


def _ago(ts):
    """ts 是帧的毫秒时间戳（老数据可能是秒，这里兼容两种）。

    注意：毫秒时间戳约 1.8e12，超过 32 位有符号整数上限。若它经过
    pyqtSignal(..., int) 传递会被截断成负数，time.time() - 负数 会算出
    “65351970 分前”这种天文数字且每秒都在涨。这里除了把信号参数改成
    object，也把明显非法的时间戳（<=0 / 2001 年以前 / 未来时间）判为无效。
    """
    if not ts:
        return ""
    try:
        v = float(ts)
    except Exception:
        return ""
    if v <= 0:
        return ""
    sec = v / 1000.0 if v > 1e11 else v
    if sec < 1e9 or sec > time.time() + 86400:
        return ""
    gap = int(max(0, time.time() - sec))
    if gap <= 3:
        return "实时"
    if gap < 60:
        return "%d 秒前" % gap
    return "%d 分前" % (gap // 60)


class _NameLabel(QLabel):
    """机器名：单击也能选这台（1.0.5 起与卡片/画面一致：普通=单选，Ctrl=切换，Shift=连选）。"""

    clicked = pyqtSignal(int)      # 携带修饰键（Ctrl/Shift）

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit(int(e.modifiers()))
            e.accept()
            return
        super().mousePressEvent(e)


class _PicLabel(QLabel):
    """画面区：单击选中这台，双击放大。"""

    clicked = pyqtSignal(int)      # 携带修饰键（Ctrl/Shift）
    dbl = pyqtSignal()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit(int(e.modifiers()))
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.dbl.emit()
        super().mouseDoubleClickEvent(e)


class LiveTile(QFrame):
    """画面墙上的一个学生机格子：缩略图 + 勾选框 + 机器名 + 在线状态。"""

    check_changed = pyqtSignal(str, bool)
    enlarge = pyqtSignal(str)
    quick = pyqtSignal(str, str)      # (动作, token)：右键快捷操作
    tile_clicked = pyqtSignal(str, int)   # (token, 修饰键)：卡片单击选择

    def __init__(self, token, name, room, parent=None):
        super().__init__(parent)
        self.token = token
        self.name = name
        self.room = room
        self.ts = 0
        self._src = None
        self._raw = None          # 原始 QImage：窗口缩放时从原图重缩，不会越缩越糊
        self._compact = False
        self._local = False       # 管理端所在电脑（与学生端互斥，不可勾选/控制）
        self._sleeping = False
        self._stale = 0           # 连续几轮没拉到画面，用来给离线机器退避
        self._retry_after = 0.0   # 这台在此时刻前不再重试
        self.setObjectName("liveTile")
        self.setMinimumWidth(TILE_HARD_MIN_W)
        # 垂直方向固定：高度由画面区的 16:9 决定，否则一屏机器少时卡片会被拉成大方块
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        self._v = QVBoxLayout(self)
        v = self._v
        v.setContentsMargins(5, 5, 5, 4)
        v.setSpacing(4)

        self.pic = _PicLabel("暂无画面")
        self.pic.setObjectName("livePic")
        self.pic.setAlignment(Qt.AlignCenter)
        self.pic.setFixedHeight(130)      # 由 _apply_tile_sizes() 按卡片宽度重算
        self.pic.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.pic.setCursor(Qt.PointingHandCursor)
        self.pic.setToolTip("单击选中这台机器，双击放大查看实时画面")
        self.pic.dbl.connect(lambda: self.enlarge.emit(self.token))
        self.pic.clicked.connect(
            lambda mods: None if self._local else self.tile_clicked.emit(self.token, mods))
        v.addWidget(self.pic, 1)

        self._row = QHBoxLayout()
        row = self._row
        row.setSpacing(5)
        self.cb = QCheckBox()
        self.cb.setToolTip("勾选后，下方按钮的批量操作会作用到这台机器")
        self.cb.stateChanged.connect(
            lambda _s: self.check_changed.emit(self.token, self.cb.isChecked()))
        row.addWidget(self.cb)

        self.title = _NameLabel(name)
        self.title.setObjectName("liveName")
        self.title.setToolTip("单击只选这台（再点取消）；Ctrl+单击加选/减选；Shift+单击连选；也可点左侧小方框")
        self.title.setCursor(Qt.PointingHandCursor)
        self.title.clicked.connect(
            lambda mods: None if self._local else self.tile_clicked.emit(self.token, mods))
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.title, 1)

        self.hand = QLabel("举手")
        self.hand.setObjectName("liveHand")
        self.hand.setToolTip("这名学生点了浮动工具栏的「举手」")
        # 卡片窄时"举手"两字会被压成看不清的细条，给一个最小宽度
        self.hand.setMinimumWidth(30)
        self.hand.setAlignment(Qt.AlignCenter)
        self.hand.setVisible(False)
        row.addWidget(self.hand)

        self.dot = QLabel("●")
        self.dot.setObjectName("liveDot")
        row.addWidget(self.dot)

        self.age = QLabel("")
        self.age.setObjectName("liveAge")
        row.addWidget(self.age)
        v.addLayout(row)

    def set_compact(self, on):
        """一格只有 150px 宽时收紧排版：字号变小、只剩机器名，把高度让给画面。

        50 台一屏时每个格子本来就看不全，多留 14px 给画面比多显示一个"实时"更有用；
        状态点和时间不丢，移到鼠标悬停提示里。
        """
        on = bool(on)
        if on == self._compact:
            return
        self._compact = on
        self._v.setContentsMargins(3, 3, 3, 2)
        self._v.setSpacing(2)
        self._row.setSpacing(3)
        # 50 台一屏时格子小，但机器名是老师认机器的唯一线索，压到 9px 就没法读；
        # 11px 在 150px 宽的格子里仍能完整显示 "LAB-PC-50"
        self.title.setStyleSheet(
            "font-size:11px;" if on else "")
        self.dot.setVisible(not on)
        self.age.setVisible(not on)
        # 这里不再覆盖 indicator 样式：局部样式表会盖掉全局的对勾图片，
        # 导致 50 台紧凑模式下勾选框又变成空白（老师点不到）
        self.cb.setStyleSheet("QCheckBox{spacing:0px;}" if on else "")
        self.setToolTip(("" if not on else
                         "%s（%s）— 右键可放大/转播/锁定" % (self.name, self.room or "未分组")))
        # 非紧凑模式只要 200 就够放完整信息行；设成 236 会在 8 列（232px）时
        # 把最小宽度顶出列宽，整面墙冒出横向滚动条
        self.setMinimumWidth(TILE_HARD_MIN_W if on else 200)

    def show_broadcast_cover(self, on, targeted=True):
        """广播期间遮住缩略图（保留机器名/勾选状态，恢复后自动回显最后一帧）。

        targeted=False：本次广播没勾选这台机器，虽然画面墙同样冻结，但要区分
        “广播中”和“未选入广播”，避免老师以为它也在播。
        """
        if on:
            self.pic.setPixmap(QPixmap())
            self.pic.setText("广播中 · 画面已暂停" if targeted
                             else "画面已暂停 · 未选入广播")
            self.age.setText("")
        else:
            if self._raw is not None:
                self.pic.setText("")
                self._apply()
            else:
                self.pic.setText("暂无画面")

    def set_online(self, online, sleeping=False, local=False):
        """更新卡片状态：在线 / 休眠中（可唤醒）/ 离线 / 管理端本机（不可控制）。"""
        self._local = bool(local)
        self._sleeping = bool(sleeping) and not self._local
        if self._local:
            off, tip, off_tile = "0", "管理端本机（与学生端互斥，不受控）", "0"
        elif self._sleeping:
            off, tip, off_tile = "2", "休眠中（点远程开机或移动鼠标可唤醒）", "0"
        elif online:
            off, tip, off_tile = "0", "在线", "0"
        else:
            off, tip, off_tile = "1", "离线", "1"
        self.dot.setProperty("off", off)
        self.dot.setToolTip(tip)
        self.dot.style().unpolish(self.dot)
        self.dot.style().polish(self.dot)
        self.setProperty("offline", off_tile)
        self.setProperty("sleeping", "1" if self._sleeping else "0")
        self.setProperty("local", "1" if self._local else "0")
        self.style().unpolish(self)
        self.style().polish(self)
        # 本机不能作为学生机被勾选控制：隐藏勾选框并强制取消选中
        if self._local:
            self.cb.blockSignals(True)
            self.cb.setChecked(False)
            self.cb.blockSignals(False)
            self.setProperty("checked", "0")
        self.cb.setVisible(not self._local)
        self.cb.setEnabled(not self._local)
        self.cb.setToolTip("管理端所在电脑（与学生端互斥）：只做管理端，不作为学生机控制"
                           if self._local else
                           "勾选后，下方按钮的批量操作会作用到这台机器")
        self.title.setCursor(Qt.ArrowCursor if self._local else Qt.PointingHandCursor)
        self.title.setToolTip("管理端本机（与学生端互斥）" if self._local else
                              "单击只选这台（再点取消）；Ctrl+单击加选/减选；Shift+单击连选")
        if self._local:
            self.style().unpolish(self)
            self.style().polish(self)

    def mousePressEvent(self, e):
        """卡片空白处单击也选中这台（画面/名字/小方框之外的卡片区域）。"""
        if e.button() == Qt.LeftButton:
            if not self._local:
                self.tile_clicked.emit(self.token, int(e.modifiers()))
            e.accept()
            return
        super().mousePressEvent(e)

    def set_checked(self, on):
        if self._local:
            on = False
        self.cb.blockSignals(True)
        self.cb.setChecked(bool(on))
        self.cb.blockSignals(False)
        self.setProperty("checked", "1" if on else "0")
        self.style().unpolish(self)
        self.style().polish(self)

    def set_handup(self, on):
        """举手角标：只在状态变化时动，避免每 5 秒重绘一次。"""
        on = bool(on)
        if getattr(self, "_hand_on", None) == on:
            return
        self._hand_on = on
        self.hand.setVisible(on)

    def set_frame(self, data, ts=0):
        """data 可以是已缩放好的 QImage（画面墙走这条，解码在子线程做），
        也可以是原始 JPEG 字节（单台查看等零散场景用）。"""
        if data is None:
            return
        if isinstance(data, (bytes, bytearray)):
            pm = QPixmap()
            if not pm.loadFromData(bytes(data)):
                return
            self._raw = pm.toImage()     # 单张图不大，留着以便窗口缩放时重缩
            self._src = pm
            self.ts = int(ts) if ts and ts > 0 else int(time.time() * 1000)
            self._stale = 0
            self.pic.setText("")
            self._apply()
            return
        img = data                       # QImage（子线程解码好的原图）
        pm = QPixmap.fromImage(img)
        if pm.isNull():
            return
        self._raw = img                  # QImage 是隐式共享的，存一份几乎不占内存
        self._src = pm
        self.ts = int(ts) if ts and ts > 0 else int(time.time() * 1000)
        self._stale = 0
        self.pic.setText("")
        self._apply()

    def _apply(self):
        if self._raw is not None and not self._raw.isNull():
            size = self.pic.size()
            if size.width() > 8 and size.height() > 8:
                self.pic.setPixmap(QPixmap.fromImage(
                    self._raw.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
                return
        if not self._src:
            return
        self.pic.setPixmap(self._src.scaled(self.pic.size(), Qt.KeepAspectRatio,
                                            Qt.SmoothTransformation))

    def update_age(self):
        if not self._src:
            self.age.setText("")
            if not self.pic.text():
                self.pic.setText("暂无画面")
            return
        txt = _ago(self.ts)
        if self._compact:
            self.setToolTip("%s（%s）— %s，右键可放大/转播/锁定"
                            % (self.name, self.room or "未分组", txt))
        else:
            self.age.setText(txt)

    def contextMenuEvent(self, e):
        """右键：课堂里最常用的几个动作，不用先跑去底部找按钮。"""
        m = QMenu(self)
        m.addAction("放大查看", lambda: self.enlarge.emit(self.token))
        m.addAction("转播这台给全班", lambda: self.quick.emit("live", self.token))
        m.addSeparator()
        if self.cb.isChecked():
            m.addAction("取消勾选", lambda: self.cb.setChecked(False))
        else:
            m.addAction("勾选这台", lambda: self.cb.setChecked(True))
        m.addAction("锁定屏幕", lambda: self.quick.emit("lock", self.token))
        m.addAction("解除锁定", lambda: self.quick.emit("unlock", self.token))
        m.exec_(e.globalPos())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._apply()


class FrameFetcher(QThread):
    """后台拉画面：常驻线程池，每台机器最多一个在飞请求。

    50 台一屏时一轮就是 50 个请求。老实现是"交一批、等这批全部回来"，
    只要有一台机器卡到 3 秒超时，整轮都跟着停 —— 一间教室卡住，画面墙
    就变成幻灯片。现在改成自由流：谁先回来先画谁，卡住的只影响它自己；
    同一台机器的上一张还没回来时不重复排队，避免慢机器把队列堆满。
    """

    # 第三个参数是本地取帧毫秒时间戳（约 1.8e12），必须用 object 传 Python int：
    # 若写成 int，Qt 会按 32 位有符号整数截断成负数，卡片上就出现
    # “65351970 分前”且随时间一直增长（老版本现场报错就是这个）。
    got = pyqtSignal(str, object, object)    # token, QImage, 本地取帧毫秒时间戳
    meta = pyqtSignal(object)                # meta 字典
    failed = pyqtSignal(str)                 # 这台这次没拿到画面

    def __init__(self, parent=None):
        super().__init__(parent)
        self._q = queue.Queue(maxsize=4000)
        self._lock = threading.Lock()
        self._inflight = set()
        self._stop = False
        self._want_meta = threading.Event()
        self._workers = []

    # ---- 外部接口 ----
    def submit(self, jobs):
        """jobs: 需要拉取的 token 列表，只是排进队列，不阻塞界面。"""
        for tk in jobs:
            try:
                self._q.put_nowait(tk)
            except queue.Full:
                return

    def request_meta(self):
        self._want_meta.set()

    def stop(self):
        self._stop = True
        self._want_meta.set()

    # ---- 线程 ----
    def run(self):
        for i in range(WALL_WORKERS):
            t = threading.Thread(target=self._worker, daemon=True,
                                 name="wall-fetch-%d" % i)
            t.start()
            self._workers.append(t)
        next_meta = 0.0
        while not self._stop:
            now = time.time()
            if self._want_meta.is_set() and now >= next_meta:
                self._want_meta.clear()
                next_meta = now + 0.2          # 界面连点刷新时别把服务端问穿
                d = self._fetch_meta()
                if d is not None and not self._stop:
                    self.meta.emit(d)
            self.msleep(40)

    def _worker(self):
        while not self._stop:
            try:
                tk = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            with self._lock:
                if tk in self._inflight:
                    continue                    # 上一张还没回来，跳过这次
                self._inflight.add(tk)
            try:
                img, ts = self._get(tk)
            except Exception:
                img, ts = None, 0
            finally:
                with self._lock:
                    self._inflight.discard(tk)
            if self._stop:
                return
            if img is None:
                self.failed.emit(tk)
            else:
                self.got.emit(tk, img, ts)

    @staticmethod
    def _fetch_meta():
        try:
            r = requests.get(f"{BASE}/api/monitor_meta",
                             headers=signed_headers("/api/monitor_meta", "get"),
                             timeout=4)
            if r.status_code != 200:
                return None
            d = r.json()
            return d if isinstance(d, dict) else None
        except Exception:
            return None

    @staticmethod
    def _get(token):
        """取一张缩略图并在**子线程**里解码成 QImage。

        QPixmap 只能在 GUI 线程创建，QImage 可以跨线程；
        解码 50 张 JPEG 放主线程会把界面拖住，所以这里全在 worker 里做完。
        """
        h = signed_headers("/api/monitor", "get")
        r = requests.get(f"{BASE}/api/monitor", params={"token": token},
                         headers=h, timeout=4)
        if r.status_code != 200 or len(r.content) < 100:
            return None, 0
        img = QImage.fromData(r.content, "JPG")
        if img.isNull():
            return None, 0
        return img, int(time.time() * 1000)



class RcSender(QThread):
    """把教师端鼠标/键盘事件按机器 token 批量推给服务端（不阻塞界面）。"""

    def __init__(self, token):
        super().__init__()
        self.token = token
        self.q = queue.Queue()
        self.on = True
        self.last_err = ""        # 最近一次控制指令发送结果（空=正常，非空=错误原因）

    def push(self, ev):
        if self.on:
            try:
                self.q.put_nowait(ev)
            except Exception:
                pass

    def stop(self):
        self.on = False

    def run(self):
        while self.on or not self.q.empty():
            try:
                first = self.q.get(timeout=0.05)
            except queue.Empty:
                continue
            batch = [first]
            # 15ms 内的事件合并一批发，既保证手感又避免每个鼠标移动都建连接
            end = time.time() + 0.015
            while len(batch) < 40 and time.time() < end:
                try:
                    batch.append(self.q.get_nowait())
                except queue.Empty:
                    break
            try:
                r = requests.post(f"{BASE}/api/input_push",
                                  json={"token": self.token, "events": batch},
                                  headers=signed_headers("/api/input_push", "post"),
                                  timeout=3)
                if r.status_code >= 400:
                    self.last_err = "HTTP %d" % r.status_code
                else:
                    self.last_err = ""
            except Exception as e:
                self.last_err = "网络异常(%s)" % e.__class__.__name__


# Qt 键值 → xdotool 键名（常用控制键）
_QT_KEY_XDO = {
    Qt.Key_Escape: "Escape", Qt.Key_Tab: "Tab", Qt.Key_Backtab: "shift+Tab",
    Qt.Key_Backspace: "BackSpace", Qt.Key_Return: "Return", Qt.Key_Enter: "KP_Enter",
    Qt.Key_Delete: "Delete", Qt.Key_Insert: "Insert", Qt.Key_Home: "Home",
    Qt.Key_End: "End", Qt.Key_PageUp: "Page_Up", Qt.Key_PageDown: "Page_Down",
    Qt.Key_Left: "Left", Qt.Key_Right: "Right", Qt.Key_Up: "Up", Qt.Key_Down: "Down",
    Qt.Key_Space: "space",
}
for _i in range(1, 13):
    _k = getattr(Qt, "Key_F%d" % _i, None)
    if _k is not None:
        _QT_KEY_XDO[_k] = "F%d" % _i
_QT_PUNCT_XDO = {}
for _attr, _xname in [
    ("Key_Plus", "plus"), ("Key_Minus", "minus"), ("Key_Equal", "equal"),
    ("Key_Comma", "comma"), ("Key_Period", "period"), ("Key_Slash", "slash"),
    ("Key_Backslash", "backslash"), ("Key_Semicolon", "semicolon"),
    ("Key_Apostrophe", "apostrophe"), ("Key_BracketLeft", "bracketleft"),
    ("Key_BracketRight", "bracketright"), ("Key_QuoteLeft", "grave"),
    ("Key_Underscore", "underscore"), ("Key_Exclam", "exclam"),
    ("Key_At", "at"), ("Key_NumberSign", "numbersign"), ("Key_Dollar", "dollar"),
    ("Key_Percent", "percent"), ("Key_AsciiCircum", "asciicircum"),
    ("Key_Ampersand", "ampersand"), ("Key_Asterisk", "asterisk"),
    ("Key_ParenLeft", "parenleft"), ("Key_ParenRight", "parenright"),
]:
    _q = getattr(Qt, _attr, None)
    if _q is not None:
        _QT_PUNCT_XDO[_q] = _xname


class SingleViewDialog(QDialog):
    """双击学生机画面进入：实时看画面 + 直接用鼠标/键盘远程控制这台学生机。

    远程控制窗口：不再在底部堆关机/重启/锁屏按钮，而是把老师在
    窗口里的鼠标（移动/左中右键/双击/拖拽/滚轮）和键盘（快捷键/普通输入/
    中文输入法上屏）按画面坐标映射后，通过 per-token 输入通道发给学生机，
    由学生端 xdotool 回放。窗口的关闭/全屏用窗口按钮和 F11，不占用远端按键。
    """

    def __init__(self, token, title="", parent=None):
        super().__init__(parent)
        self.token = token
        self.title_text = title or token[:8]
        self.setWindowTitle("远程控制 - " + self.title_text)
        self.setObjectName("rcView")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_InputMethodEnabled, True)
        # 绝不透明：外面一圈必须是纯黑（旧界面在 compositor 下透出桌面，看着很难受）
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        pal = self.palette()
        pal.setColor(QPalette.Window, QColor("#000000"))
        self.setPalette(pal)
        self.setStyleSheet(
            "#rcView { background:#000000; color:#E5E6EB; }")
        self.setAutoFillBackground(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._shown_once = False

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.pic = QLabel("正在连接学生机…")
        self.pic.setAlignment(Qt.AlignCenter)
        # QLabel 显示 pixmap 默认是“水平靠左、垂直居中”；学生机与教师机屏幕比例不同时
        # （如学生 4:3 / 教师 16:9）画面两侧有黑边，靠左显示会让实际画面与 _map_pos 按
        # “居中黑边”换算的坐标错开上百像素——点标题栏关闭/最大化/最小化按钮全落空，
        # 按住标题栏拖动也拖不动窗口。对齐必须和坐标换算一致：居中。
        self.pic.setStyleSheet("background:#000000;color:#C9CDD4;border:none;")
        self.pic.setMinimumSize(1, 1)
        self.pic.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.pic.setMouseTracking(True)
        self.pic.installEventFilter(self)
        v.addWidget(self.pic, 1)

        # 不再绘制底部黑色悬浮控制条：它会遮住学生机画面底部（任务栏/按钮/输入区域），
        # 影响远程操作。退出方式改为快捷键：F11 切换全屏（窗口化后可用标题栏关闭），
        # Esc 直接关闭远程控制。self.tip 仅保留为内部状态文字（不显示，供排错/自检读取）。
        self.tip = QLabel("正在连接…", self)
        self.tip.hide()

        self._raw = None          # 原始 QPixmap：窗口尺寸变化时从原图重缩，不糊
        self._last_body = b""
        self._last_ok = 0.0
        self._etag = ""           # 毫秒级 ETag：没新帧就 304，不重复下载整张图
        self._rc_dims = (0, 0)    # 已告知学生端的画布尺寸
        self._last_move = 0.0
        self._last_mapped = None  # 最近一次有效画面坐标（鼠标在窗口外松开时兜底发 mup）
        self._btn_down = 0        # 当前按下的鼠标键计数（拖动窗口/框选时保持按住状态）
        self._held_btns = set()   # 当前按下的按键名（关闭/重置时补发 mup）
        self._rc = RcSender(token)
        self._rc.start()
        # 进画面即进入控制：先清掉这台机器控制流里上次残留的事件（服务端只清
        # 事件、不重置 seq），避免一进来就回放旧事件；随后鼠标/键盘直接生效。
        try:
            requests.post(f"{BASE}/api/input_clear", json={"token": token},
                          headers=signed_headers("/api/input_clear", "post"),
                          timeout=2)
        except Exception:
            pass

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.fetch)
        self.timer.start(95)
        self.fetch()

    def _set_tip(self, txt):
        """状态文字；若控制指令发送失败（HTTP 错误/断网）一并显示，方便现场定位。"""
        le = getattr(self._rc, "last_err", "")
        if le:
            txt = txt + "   ⚠ 控制指令发送失败：%s（请确认学生机在线、管理端已登录）" % le
        self.tip.setText(txt)

    # ---- 画面 ----
    def fetch(self):
        try:
            # 每次带 hd=1：服务端记下 5 秒有效期，学生机按原生分辨率 / JPEG 92 / 10fps 采集
            hdr = signed_headers("/api/monitor", "get")
            if self._etag:
                hdr["If-None-Match"] = self._etag
            r = requests.get(f"{BASE}/api/monitor",
                             params={"token": self.token, "hd": 1},
                             headers=hdr, timeout=5)
            if r.status_code == 304:
                self._set_tip("远程控制中 · 原生超清画面（约 10 帧/秒）")
                return
            if r.status_code == 200 and len(r.content) > 100:
                self._etag = r.headers.get("ETag", "")
                if r.content != self._last_body:
                    pm = QPixmap()
                    if pm.loadFromData(r.content):
                        self._raw = pm
                        self._last_body = r.content
                        self._last_ok = time.time()
                        self._sync_canvas_size()
                        self._apply()
                self._set_tip("远程控制中 · 原生超清画面（约 10 帧/秒）")
                return
            if r.status_code == 404:
                self._set_tip(f"这台机器还没上传画面（学生机未装 {APP_VER} 客户端，或屏幕已锁）")
            else:
                self._set_tip("取画面失败（HTTP %s）" % r.status_code)
        except Exception as e:
            self._set_tip("取画面失败：%s" % e.__class__.__name__)

    def _sync_canvas_size(self):
        if self._raw is None or self._raw.isNull():
            return
        dims = (self._raw.width(), self._raw.height())
        if dims != self._rc_dims:
            self._rc_dims = dims
            self._rc.push({"t": "cursor", "w": dims[0], "h": dims[1]})

    def _apply(self):
        if self._raw is not None and not self._raw.isNull():
            size = self.pic.size()
            if size.width() > 8 and size.height() > 8:
                self.pic.setPixmap(self._raw.scaled(size, Qt.KeepAspectRatio,
                                                    Qt.SmoothTransformation))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._apply()

    # ---- 坐标映射 ----
    def _map_pos(self, pos, clamp=False):
        """窗口内坐标 → 学生机画面坐标。

        self.pic 显示的是按比例缩放并居中的学生画面（setAlignment(AlignCenter)）：
        学生机和教师机屏幕比例不同时会上下或左右留黑边（ox/oy），必须扣掉黑边再
        换算；clamp=True 用于拖动/松手：鼠标拖到黑边或窗口外时夹到画面边缘，
        不能返回 None 导致丢失 mup 把学生机鼠标键“卡住”。
        """
        lw, lh = self.pic.width(), self.pic.height()
        if lw < 8 or lh < 8:
            return None
        if self._raw is None or self._raw.isNull():
            # 还没拿到第一帧时也允许控制：按画面区 1:1 发给学生机（学生端
            # 知道自己屏幕尺寸，有 cursor 尺寸会再按比例换算），
            # 不再出现“进了画面点了半天没反应”。
            iw, ih = lw, lh
        else:
            iw, ih = self._raw.width(), self._raw.height()
        if iw <= 0 or ih <= 0:
            return None
        scale = min(lw / float(iw), lh / float(ih))
        dw, dh = iw * scale, ih * scale
        ox, oy = (lw - dw) / 2.0, (lh - dh) / 2.0
        x, y = float(pos.x()), float(pos.y())
        if x < ox or y < oy or x > ox + dw or y > oy + dh:
            if not clamp:
                return None
            x = max(ox, min(x, ox + dw - 0.01))
            y = max(oy, min(y, oy + dh - 0.01))
        rx = int((x - ox) / scale)
        ry = int((y - oy) / scale)
        return max(0, min(rx, iw - 1)), max(0, min(ry, ih - 1))

    @staticmethod
    def _btn_name(button):
        return {Qt.LeftButton: "1", Qt.MiddleButton: "2", Qt.RightButton: "3"}.get(button, "1")

    def eventFilter(self, obj, ev):
        if obj is self.pic:
            t = ev.type()
            if t == QEvent.MouseMove:
                now = time.time()
                # 按住拖动（拖窗口/框选/拖滚动条）时提高采样频率（~100Hz），
                # 空闲移动 50Hz 足够；拖动轨迹点由学生端逐条带真实间隔回放，
                # 窗口管理器才能识别为“按住拖动窗口”而不是一次单击。
                gap = 0.01 if getattr(self, "_btn_down", 0) > 0 else 0.02
                if now - self._last_move >= gap:
                    xy = self._map_pos(ev.pos(), clamp=(self._btn_down > 0))
                    if xy:
                        self._last_move = now
                        self._last_mapped = xy
                        self._rc.push({"t": "move", "x": xy[0], "y": xy[1]})
                return True
            if t in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
                xy = self._map_pos(ev.pos())
                if xy:
                    # 点一下画面就确保本窗口拿到键盘焦点（否则按键事件发给主窗口）
                    try:
                        self.activateWindow()
                        self.raise_()
                    except Exception:
                        pass
                    self.setFocus()
                    self._last_move = 0.0      # 按下后的第一下移动立刻发，不被节流吞掉
                    self._last_mapped = xy
                    self._btn_down += 1
                    self._held_btns.add(self._btn_name(ev.button()))
                    self._rc.push({"t": "mdown", "x": xy[0], "y": xy[1],
                                   "btn": self._btn_name(ev.button())})
                return True
            if t == QEvent.MouseButtonRelease:
                # 松开必须发 mup：鼠标拖到窗口外/黑边松开时，按当前位置换算可能是 None，
                # 用最近一次画面坐标兜底（clamp），否则学生机鼠标键一直按着，
                # 之后点窗口按钮、拖窗口全部失效。
                xy = self._map_pos(ev.pos(), clamp=True) or self._last_mapped
                try:
                    self._btn_down = max(0, self._btn_down - 1)
                except Exception:
                    self._btn_down = 0
                if xy:
                    self._last_mapped = xy
                    self._held_btns.discard(self._btn_name(ev.button()))
                    self._rc.push({"t": "mup", "x": xy[0], "y": xy[1],
                                   "btn": self._btn_name(ev.button())})
                return True
            if t == QEvent.Wheel:
                d = ev.angleDelta().y()
                if d:
                    notches = int(d / 120) or (1 if d > 0 else -1)
                    self._rc.push({"t": "wheel", "delta": notches})
                return True
        return super().eventFilter(obj, ev)

    # ---- 键盘 ----
    @staticmethod
    def _key_name(key, ev):
        if Qt.Key_A <= key <= Qt.Key_Z:
            return chr(key).lower()
        if Qt.Key_0 <= key <= Qt.Key_9:
            return chr(key)
        return _QT_PUNCT_XDO.get(key)

    def keyPressEvent(self, e):
        key = e.key()
        mods = e.modifiers()
        if key == Qt.Key_F11 and mods == Qt.NoModifier:
            self._toggle_full()
            return
        if key == Qt.Key_Escape and mods == Qt.NoModifier:
            # 没有底部控制条后，Esc 直接退出远程控制（F11 先切回窗口模式也可点标题栏关闭）
            self.reject()
            return
        prefix = ""
        if mods & Qt.ControlModifier:
            prefix += "ctrl+"
        if mods & Qt.AltModifier:
            prefix += "alt+"
        if mods & Qt.ShiftModifier:
            prefix += "shift+"
        if mods & Qt.MetaModifier:
            prefix += "super+"
        if key in _QT_KEY_XDO:
            self._rc.push({"t": "key", "key": prefix + _QT_KEY_XDO[key]})
            return
        if mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            name = self._key_name(key, e)
            if name:
                self._rc.push({"t": "key", "key": prefix + name})
            return
        txt = e.text()
        if txt and txt.isprintable():
            self._rc.push({"t": "type", "text": txt})

    def keyReleaseEvent(self, e):
        # 快捷键用 key 组合事件一次完成；普通字符用 type，无需单独回放抬键
        e.accept()

    def inputMethodEvent(self, e):
        txt = e.commitString()
        if txt:
            self._rc.push({"t": "type", "text": txt})
        e.accept()

    def _toggle_full(self):
        if self.isFullScreen():
            self.showNormal()
            self.resize(1600, 940)
        else:
            self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        self._apply()

    def showEvent(self, e):
        super().showEvent(e)
        # 默认直接全屏，不留桌面边缘；外部必须纯黑不透明
        if not self._shown_once:
            self._shown_once = True
            self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        self._apply()

    def _cleanup_remote(self):
        """停掉取画面定时器/控制发送线程并清空该机控制流（幂等）。

        点「关闭控制」走的是 reject()，不会触发 closeEvent；旧代码只在
        closeEvent 里停线程，导致点按钮关掉窗口后 95ms 取画面和 RcSender
        仍在后台跑、输入流也不清空。这里统一收尾，close/reject 都会调用。
        """
        if getattr(self, "_remote_closed", False):
            return
        self._remote_closed = True
        try:
            self.timer.stop()
        except Exception:
            pass
        # 关闭/退出远控时若鼠标键仍按着（按住拖窗口时按 Esc/关窗/断网），
        # 必须先补发 mup，否则学生机鼠标键卡在按下状态（KWin 会冻结指针焦点）。
        try:
            held = list(getattr(self, "_held_btns", ()) or ())
            if held:
                xy = self._last_mapped or (0, 0)
                for b in held:
                    self._rc.push({"t": "mup", "x": xy[0], "y": xy[1], "btn": b})
                self._held_btns.clear()
                self._btn_down = 0
                # 给 RcSender 线程一点时间把抬起事件取走并发出（15ms 合并一批）
                time.sleep(0.08)
        except Exception:
            pass
        try:
            self._rc.stop()
            self._rc.wait(800)
        except Exception:
            pass
        try:
            requests.post(f"{BASE}/api/input_clear", json={"token": self.token},
                          headers=signed_headers("/api/input_clear", "post"), timeout=3)
        except Exception:
            pass

    def reject(self):
        self._cleanup_remote()
        super().reject()

    def closeEvent(self, e):
        self._cleanup_remote()
        super().closeEvent(e)


class MonitorWall(QWidget):
    """实时画面墙：管理端默认首页，一屏看全班。

    50 台的规模下这里有三条硬约束，代码围绕它们组织：
    1. 一个班 50 台一轮 50 个请求，必须并发且互不拖累（FrameFetcher 自由流）；
    2. 界面线程不能做网络、不能解码 JPEG（全在子线程做），否则拖动窗口就卡；
    3. 格子要小到能一屏装下全班，所以卡片有"紧凑模式"，只留画面和机器名。
    """

    selection_changed = pyqtSignal(str, bool)
    enlarge = pyqtSignal(str)
    quick = pyqtSignal(str, str)
    group_changed = pyqtSignal()      # 切换分组（主窗口据此自动勾选组员）
    make_group = pyqtSignal()         # 用当前勾选的机器建分组
    manage_groups = pyqtSignal()      # 管理分组（改名/删除）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tiles = {}
        self._rows = []
        self._sig = None
        self._cols = 0
        self._tile_w = TILE_MIN_W
        self._tile_h = 130
        self._paused = False
        self._bc_paused = False        # 屏幕广播期间冻结画面墙
        self._bc_targets = set()       # 本次广播勾选的学生机 token（空=旧版整房广播）
        self._pause_synced = False
        self._groups = []              # [{"name": .., "tokens": [..]}, ..]
        self._band = None              # 框选用的橡皮筋
        self._band_origin = None
        self._band_dragged = False
        self._band_add = False         # Ctrl+拖动 = 框选追加到现有勾选
        self._click_anchor = None      # Shift 连选的起点（上次单击的卡片）
        self._fps = 0.0
        self._fps_n = 0
        self._fps_t = time.time()
        self._stat_t = 0.0
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._relayout)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("功能室:"))
        self.room_cb = QComboBox()
        self.room_cb.setMinimumWidth(120)
        self.room_cb.currentTextChanged.connect(lambda _t: self.rebuild())
        top.addWidget(self.room_cb)

        top.addWidget(QLabel("每行:"))
        self.cols_cb = QComboBox()
        # "自动"会尽量把全班摆进一屏；其余档位是老师手动指定的列数
        for t in ("自动", "4 台", "5 台", "6 台", "8 台", "10 台", "12 台"):
            self.cols_cb.addItem(t)
        self.cols_cb.currentIndexChanged.connect(lambda _i: self.rebuild())
        top.addWidget(self.cols_cb)

        top.addWidget(QLabel("分组:"))
        self.group_cb = QComboBox()
        self.group_cb.setMinimumWidth(104)
        self.group_cb.setToolTip(
            "选择机器分组：画面墙只显示该组并自动勾选组员，接着点左侧/下方按钮即可对整组操作")
        self.group_cb.addItem("全部")
        self.group_cb.currentTextChanged.connect(lambda _t: self._on_group_pick())
        top.addWidget(self.group_cb)
        self.mk_group_btn = QPushButton("建分组")
        self.mk_group_btn.setMinimumHeight(28)
        self.mk_group_btn.setCursor(Qt.PointingHandCursor)
        self.mk_group_btn.setToolTip("把当前勾选的机器保存为一个分组（可命名）")
        self.mk_group_btn.clicked.connect(lambda: self.make_group.emit())
        top.addWidget(self.mk_group_btn)
        self.mg_group_btn = QPushButton("管理")
        self.mg_group_btn.setMinimumHeight(28)
        self.mg_group_btn.setCursor(Qt.PointingHandCursor)
        self.mg_group_btn.setToolTip("重命名 / 删除 / 选中分组")
        self.mg_group_btn.clicked.connect(lambda: self.manage_groups.emit())
        top.addWidget(self.mg_group_btn)

        self.stat = QLabel("")
        self.stat.setObjectName("wallStat")
        top.addWidget(self.stat)
        top.addStretch()

        self.pause_btn = QPushButton("暂停画面")
        self.pause_btn.setCheckable(True)
        self.pause_btn.setMinimumHeight(30)
        self.pause_btn.setToolTip(
            "暂停后学生机停止截屏（省电省带宽），锁屏/关机等管理功能不受影响")
        self.pause_btn.toggled.connect(self.toggle_pause)
        top.addWidget(self.pause_btn)
        v.addLayout(top)

        # 屏幕广播期间的横幅：老师一眼知道墙为什么不动了
        self.bc_banner = QLabel("● 正在屏幕广播：实时画面已暂停，停止广播后自动恢复")
        self.bc_banner.setStyleSheet(
            "background:#FFF7E8;color:#B45309;border:1px solid #F5D5A0;"
            "border-radius:6px;padding:6px 10px;font-weight:600;")
        self.bc_banner.setVisible(False)
        v.addWidget(self.bc_banner)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        # 允许被压矮：窗口拉到最小尺寸时，让出空间给下面的按钮行，
        # 否则最后一行按钮会被顶到窗口外（截图里就被切掉半行字）。
        self.scroll.setMinimumHeight(140)
        # 滚动时刷新"哪些格子可见"，可见性决定要不要给这台机器拉画面
        self.scroll.verticalScrollBar().valueChanged.connect(
            lambda _v: self.frames_tick())
        self.holder = QWidget()
        self.grid = QGridLayout(self.holder)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.scroll.setWidget(self.holder)
        # 勾选交互（对齐极域/资源管理器习惯，1.0.5）：
        #   单击卡片 = 只选这一台（再点一次取消）；Ctrl+单击 = 加选/减选；
        #   Shift+单击 = 连续连选；空白拖动 = 框选；点空白 = 取消全部勾选；
        #   全选 / 全不选 / 反选走右侧“选择”按钮。
        self.holder.installEventFilter(self)
        v.addWidget(self.scroll, 1)

        self.fetcher = FrameFetcher(self)
        self.fetcher.got.connect(self._on_frame)
        self.fetcher.meta.connect(self._on_meta)
        self.fetcher.failed.connect(self._on_failed)
        self.fetcher.start()

    # ---- 数据 ----
    def set_rows(self, rows):
        self._rows = list(rows or [])
        rooms = sorted({r.get("room") or "未分组" for r in self._rows})
        cur = self.room_cb.currentText()
        self.room_cb.blockSignals(True)
        self.room_cb.clear()
        self.room_cb.addItem("全部")
        self.room_cb.addItems(rooms)
        self.room_cb.setCurrentText(cur if cur in rooms + ["全部"] else "全部")
        self.room_cb.blockSignals(False)

        sig = (self.room_cb.currentText(), self.group_cb.currentText(),
               tuple((r["token"], r["hostname"], r.get("room", ""), bool(r["online"]),
                      bool(r.get("sleeping")), bool(r.get("local")))
                     for r in self._rows))
        if sig == self._sig:
            return
        self._sig = sig
        self.rebuild()

    def _visible_rows(self):
        room = self.room_cb.currentText() or "全部"
        rows = self._rows
        if room not in ("", "全部"):
            rows = [r for r in rows if (r.get("room") or "未分组") == room]
        gname = self.group_cb.currentText() if hasattr(self, "group_cb") else "全部"
        if gname and gname != "全部":
            toks = set(self._group_tokens(gname))
            rows = [r for r in rows if r["token"] in toks]
        return rows

    # ---- 分组 ----
    def set_groups(self, groups, select=None):
        """更新分组下拉（groups = [{"name","tokens"}]）。

        内容没变时不动画面墙（主窗口会定期同步，避免每几秒重排一次）；
        select 指定要选中的组名（新建分组后直接切过去）。
        """
        norm = []
        for i, g in enumerate(groups or []):
            if not isinstance(g, dict):
                continue
            nm = str(g.get("name") or ("第 %d 组" % (i + 1)))
            norm.append({"name": nm,
                         "tokens": [str(t) for t in (g.get("tokens") or []) if t]})
        cur = self.group_cb.currentText() or "全部"
        if select is not None:
            cur = select
        names = ["全部"] + [g["name"] for g in norm]
        want = cur if cur in names else "全部"
        if norm == self._groups and select is None and self.group_cb.currentText() == want:
            return
        self._groups = norm
        self.group_cb.blockSignals(True)
        self.group_cb.clear()
        self.group_cb.addItems(names)
        self.group_cb.setCurrentText(want)
        self.group_cb.blockSignals(False)
        self._sig = None
        self.rebuild()

    def _group_tokens(self, name):
        for g in self._groups:
            if g["name"] == name:
                return list(g["tokens"])
        return []

    def current_group(self):
        """当前选中的分组：(组名, token 列表)；选“全部”时返回 (None, [])。"""
        name = self.group_cb.currentText() if hasattr(self, "group_cb") else "全部"
        if not name or name == "全部":
            return None, []
        return name, self._group_tokens(name)

    def _on_group_pick(self):
        # 先按分组过滤重排画面墙，主窗口收到 group_changed 后自动勾选组员
        self._sig = None
        self.rebuild()
        self.group_changed.emit()

    def rebuild(self):
        rows = self._visible_rows()
        alive = {r["token"] for r in rows}

        for tk in list(self.tiles):
            if tk not in alive:
                tile = self.tiles.pop(tk)
                self.grid.removeWidget(tile)
                tile.setParent(None)
                tile.deleteLater()

        while self.grid.count():
            del_it = self.grid.takeAt(0)
            del del_it

        idx = self.cols_cb.currentIndex()
        if idx == 0:
            cols = self._auto_cols(len(rows))
        else:
            cols = {1: 4, 2: 5, 3: 6, 4: 8, 5: 10, 6: 12}.get(idx, 4)
        cols = max(1, min(cols, MAX_COLS))
        self._cols = cols

        for i, r in enumerate(rows):
            tk = r["token"]
            tile = self.tiles.get(tk)
            if tile is None:
                tile = LiveTile(tk, r["hostname"], r.get("room", ""), self.holder)
                tile.check_changed.connect(self.selection_changed)
                tile.tile_clicked.connect(self._on_tile_clicked)
                tile.enlarge.connect(self.enlarge)
                tile.quick.connect(self.quick)
                self.tiles[tk] = tile
            tile.set_online(bool(r["online"]), sleeping=bool(r.get("sleeping")),
                            local=bool(r.get("local")))
            tile.show_broadcast_cover(self._bc_paused,
                                      targeted=(not self._bc_targets or tk in self._bc_targets))
            self.grid.addWidget(tile, i // cols, i % cols)

        for c in range(cols):
            self.grid.setColumnStretch(c, 1)
        last_row = (len(rows) + cols - 1) // cols
        for r_ in range(last_row):
            self.grid.setRowStretch(r_, 0)
        self.grid.setRowStretch(last_row, 1)     # 最后一行之后吃掉剩余高度，卡片不会被拉高
        self._apply_tile_sizes()
        self._update_stat()

    def _auto_cols(self, n):
        """自动列数：优先把全班"一屏摆下"，摆不下再用最密的列数滚动。

        老师的诉求是"一眼看全班"，所以先按高度试：从 1 列往上加，找到第一个
        能让 n 台全部落进视口的列数。50 台在 1920 宽的屏幕上会得到 10 列 5 行，
        正好一屏；1366 的机器算不出就退化成 8 列滚动，至少不糊。
        """
        n = max(1, n)
        vp = self.scroll.viewport()
        avail_w = max(TILE_HARD_MIN_W, vp.width() or TILE_HARD_MIN_W)
        avail_h = max(200, vp.height() or 400)
        gap = self.grid.spacing() or 6

        best_fit = 0
        for c in range(1, MAX_COLS + 1):
            w = (avail_w - gap * (c - 1)) / c
            if w > TILE_MAX_W:
                continue                   # 机器少时别把一张图撑满整屏
            if w < TILE_TIGHT_FLOOR:
                break                      # 再往右每格就小得看不懂了
            rows = (n + c - 1) // c
            # 紧凑判断必须和 _apply_tile_sizes 一致，否则算出来的行高对不上
            row_h = ROW_H_TIGHT if w < TILE_INFO_W else ROW_H_NORMAL
            # 卡片高度也要按 _apply_tile_sizes 的真实算法算：行数少时它会纵向拉伸，
            # 这里若还用 16:9 的估值，就会算漏一行、把最后一排顶出视口。
            # 画面区实际宽度要比列宽少掉卡片内边距与边框（常规 12px / 紧凑 8px），
            # 按真实宽度算 16:9 高度，缩略图才能正好铺满、不留上下边
            pad = 8 if w < TILE_INFO_W else 12
            h169 = max(60, int((w - pad) * 9 / 16))
            # 画面区固定 16:9（与学生机屏幕一致）：以前允许拉高到 1.55 倍，结果
            # 图片按比例居中后上下露出深色底，在瓦片里形成一圈黑框，已去掉
            pic_h = h169
            # 每格总高 = 画面 + 底部信息行；+2 是取整余量
            if rows * (pic_h + row_h) + gap * (rows - 1) <= avail_h + 2:
                best_fit = c               # 第一个能一屏放下的列数，格子最大最好认
                break

        if best_fit:
            return best_fit

        # 一屏放不下（教师机分辨率低）：仍然守住可辨认的格宽下限，
        # 宁可让老师滚两下，也别把格子压到看不出"有没有在动"。
        c_fit = int((avail_w + gap) // (TILE_TIGHT_W + gap))
        return max(1, min(c_fit or 1, MAX_COLS))

    def _apply_tile_sizes(self):
        """按当前列数把每张卡片算成 16:9，一屏多少台都不会忽高忽低。

        两处容易踩的坑：
        · 卡片最小宽度在常规/紧凑两种模式差一倍，格宽一旦小于常规下限（236）
          就必须切紧凑，否则最小宽度反把列撑爆、整面墙出现横向滚动条；
        · 画面区必须与学生机屏幕同为 16:9。以前行数少时把它纵向拉伸到 1.55 倍
          “把屏幕用起来”，但缩略图是按比例居中的，上下就露出一截深色底，
          看起来像套了个黑框（3.1.55 反馈）。现在固定 16:9，没有黑边也不裁画面。
        """
        if not self.tiles:
            return
        vp = self.scroll.viewport()
        avail = vp.width() or TILE_MIN_W
        avail_h = vp.height() or 400
        cols = self._cols or 1
        gap = self.grid.spacing() or 6
        rows = max(1, (len(self.tiles) + cols - 1) // cols)
        w = max(TILE_HARD_MIN_W, int((avail - gap * (cols - 1)) / cols))
        compact = w < TILE_INFO_W
        row_h = ROW_H_TIGHT if compact else ROW_H_NORMAL
        pad = 8 if compact else 12    # 卡片左右内边距 + 边框，画面宽度 = 列宽 - pad
        h169 = max(60, int((w - pad) * 9 / 16))
        h = h169                      # 画面区固定 16:9，不再纵向拉伸（避免上下黑边）
        self._tile_w, self._tile_h = w, h
        for tile in self.tiles.values():
            tile.set_compact(compact)
            if tile.pic.height() != h:
                tile.pic.setFixedHeight(h)
            tile._apply()

    def _update_stat(self):
        rows = self._visible_rows()
        # 只有真正关机/失联才算离线：休眠中的机器计入“在线”（状态列会显示休眠中）
        online = sum(1 for r in rows if r.get("online") or r.get("sleeping"))
        has = sum(1 for r in rows
                  if self.tiles.get(r["token"]) and self.tiles[r["token"]]._src)
        txt = "%d/%d 在线 · %d 有画面" % (online, len(rows), has)
        if self._fps >= 0.5:
            txt += " · %.0f 帧/秒" % self._fps
        self.stat.setText(txt)

    def _visible_tokens(self):
        """当前视口里（上下各留半格余量）的机器：不在屏幕上的格子不用拉图。"""
        vp = self.scroll.viewport()
        if not self.tiles:
            return set()
        try:
            top = vp.rect().top() - self._tile_h // 2
            bottom = vp.rect().bottom() + self._tile_h // 2
            out = set()
            for tk, tile in self.tiles.items():
                y = tile.mapTo(vp, QPoint(0, 0)).y()
                if y + tile.height() >= top and y <= bottom:
                    out.add(tk)
            return out
        except Exception:
            return set(self.tiles)

    # ---- 刷新 ----
    def frames_tick(self):
        """心跳：问后台线程要不要拿新状态，顺手刷新"几秒前/帧率"这些文字。

        这里一行业务请求都不发（都交给 FrameFetcher 的线程），50 台时界面不会因为
        网络抖动而卡住。
        """
        if self._paused or self._bc_paused or not self.tiles or not self.isVisible():
            return
        win = self.window()
        if win is not None and win.isMinimized():
            return          # 老师把窗口最小化时不必再拉图

        now = time.time()
        if now - self._fps_t >= 2.0:
            self._fps = self._fps_n / (now - self._fps_t)
            self._fps_n = 0
            self._fps_t = now
            self._update_stat()
        elif now - self._stat_t >= 0.5:
            # 50 帧是陆续回来的，状态栏跟着小步更新，别让它停在"有画面 0 台"
            self._stat_t = now
            self._update_stat()
        for tile in self.tiles.values():
            tile.update_age()
        self.fetcher.request_meta()

    def _on_meta(self, d):
        """拿到全班帧时间戳：有更新的机器才排进拉取队列。"""
        tsmap = d.get("ts_ms") or {}
        if not tsmap:      # 连的是 3.1.3 及更早的服务端，只有秒级 ts
            tsmap = {k: int(v) * 1000 for k, v in (d.get("ts") or {}).items()}
        if self._bc_paused:
            return          # 屏幕广播期间不拉画面：避免与学生端全屏广播互相嵌套
        # 第一次拿到状态时同步「暂停画面」按钮：老师上次关的监控，重启后不该显示成开着
        if not self._pause_synced:
            self._pause_synced = True
            paused = not bool(d.get("on", True))
            if paused != self._paused:
                self._paused = paused
                self.pause_btn.blockSignals(True)
                self.pause_btn.setChecked(paused)
                self.pause_btn.blockSignals(False)
                self.pause_btn.setText("继续画面" if paused else "暂停画面")
        if self._paused:
            return
        vis = self._visible_tokens()
        now = time.time()
        jobs = []
        for tk, tile in self.tiles.items():
            ts = int(tsmap.get(tk, 0) or 0)
            if ts > tile.ts:
                tile._stale = 0
                # 这一台刚取失败过就先歇几秒，别每轮都去撞它、拖慢其它机器
                if tk in vis and now >= tile._retry_after:
                    jobs.append(tk)
            else:
                tile._stale += 1
        if jobs:
            self.fetcher.submit(jobs)

    def _on_frame(self, token, img, ts):
        tile = self.tiles.get(token)
        if tile is None:
            return
        tile._retry_after = 0.0
        tile.set_frame(img, ts)
        tile.update_age()          # 帧一到就把"实时"标上，别等下一次心跳
        self._fps_n += 1

    def _on_failed(self, token):
        tile = self.tiles.get(token)
        if tile is None:
            return
        tile._stale += 1
        if tile._stale >= 2:
            tile._retry_after = time.time() + MON_NO_FRAME_GRACE

    # ---- 勾选 ----
    def set_handups(self, tokens):
        """整体刷新举手标记（tokens 是举手机器的集合）。"""
        tokens = set(tokens or ())
        for tk, tile in self.tiles.items():
            tile.set_handup(tk in tokens)

    def set_checked(self, token, on):
        tile = self.tiles.get(token)
        if tile is not None:
            tile.set_checked(on)

    def apply_checks(self, checked):
        for tk, tile in self.tiles.items():
            tile.set_checked(tk in checked)

    def _selectable_tiles(self):
        """可被勾选控制的卡片：排除管理端本机（与学生端互斥）。"""
        return {tk: t for tk, t in self.tiles.items()
                if not getattr(t, "_local", False)}

    def select_all(self, on=True):
        for tk, tile in self.tiles.items():
            if getattr(tile, "_local", False):
                tile.set_checked(False)
                continue
            tile.set_checked(on)
            self.selection_changed.emit(tk, on)

    def set_selection(self, tokens):
        """当前墙上显示的格子中，tokens 里的勾上、其余取消（逐个同步主窗口）。"""
        tokens = set(tokens or ())
        for tk, tile in self.tiles.items():
            if getattr(tile, "_local", False):
                tile.set_checked(False)
                self.selection_changed.emit(tk, False)
                continue
            on = tk in tokens
            tile.set_checked(on)
            self.selection_changed.emit(tk, on)

    def select_all_visible(self):
        """选中当前显示的全部机器（不含管理端本机）；工具栏“全选”/快捷键用。"""
        self.set_selection(list(self._selectable_tiles().keys()))

    def select_rect(self, rect, additive=False):
        """框选：只勾选与矩形相交的格子（additive=True 时保留原勾选、追加）。返回选中 token 列表。"""
        rect = rect.normalized()
        hits = [tk for tk, t in self._selectable_tiles().items()
                if not t.geometry().isEmpty() and t.geometry().intersects(rect)]
        if additive:
            keep = list(self.selected())
            merged = [tk for tk in self._selectable_tiles() if tk in hits or tk in keep]
            self.set_selection(merged)
            return hits
        self.set_selection(hits)
        return hits

    def _on_tile_clicked(self, token, modifiers):
        """单击卡片/机器名/画面：对齐极域·Windows 资源管理器的勾选逻辑（1.0.5）。

        - 普通单击：只选中这一台（取消其它）；如果当前已经“仅选了它”，再点则取消；
        - Ctrl+单击：切换这一台（加选/减选，不影响其它）；
        - Shift+单击：从上次单击的卡片到当前卡片，按网格顺序连续选中。
        小方框（勾选框）仍是独立开关，方便习惯勾框的老师多选。
        """
        t = self.tiles.get(token)
        if t is None or getattr(t, "_local", False):
            return
        ctrl = bool(modifiers & Qt.ControlModifier)
        shift = bool(modifiers & Qt.ShiftModifier)
        order = [tk for tk in self.tiles
                 if not getattr(self.tiles[tk], "_local", False)]
        if shift and token in order and self._click_anchor in order:
            a, b = order.index(self._click_anchor), order.index(token)
            self.set_selection(order[min(a, b):max(a, b) + 1])
            return
        if ctrl:
            on = token not in self.selected()
            t.set_checked(on)
            self.selection_changed.emit(token, on)
            self._click_anchor = token
            return
        if self.selected() == [token]:
            self.set_selection([])
        else:
            self.set_selection([token])
        self._click_anchor = token

    def selected(self):
        return [tk for tk, t in self._selectable_tiles().items() if t.cb.isChecked()]

    # ---- 空白点击取消勾选 / 鼠标拖动框选 ----
    def eventFilter(self, obj, ev):
        if obj is self.holder:
            try:
                t = ev.type()
                if t == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                    # childAt(pos) 为 None 才是真正的空白（卡片与卡片内部的点击不触发）
                    if self.holder.childAt(ev.pos()) is None:
                        self._band_origin = QPoint(ev.pos())
                        self._band_dragged = False
                        self._band_add = bool(ev.modifiers() & Qt.ControlModifier)
                        ev.accept()
                        return True
                elif t == QEvent.MouseMove and self._band_origin is not None:
                    if (QPoint(ev.pos()) - self._band_origin).manhattanLength() >= 4:
                        self._band_dragged = True
                        if self._band is None:
                            self._band = QRubberBand(QRubberBand.Rectangle, self.holder)
                            self._band.setStyleSheet(
                                "background: rgba(46,124,246,0.14);"
                                "border: 1px solid #2E7CF6;")
                        self._band.setGeometry(
                            QRect(self._band_origin, ev.pos()).normalized())
                        self._band.show()
                        self._band.raise_()
                    ev.accept()
                    return True
                elif (t == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton
                      and self._band_origin is not None):
                    origin = self._band_origin
                    dragged = self._band_dragged
                    additive = self._band_add
                    self._band_origin = None
                    self._band_dragged = False
                    self._band_add = False
                    if self._band is not None:
                        self._band.hide()
                    if dragged:
                        self.select_rect(QRect(origin, ev.pos()), additive=additive)
                    else:
                        # 1.0.5：点空白 = 取消全部勾选（以前是“全选”，误点一下就全选了）
                        self.set_selection([])
                        self._click_anchor = None
                    ev.accept()
                    return True
            except Exception:
                pass
        return super().eventFilter(obj, ev)

    # ---- 暂停 ----
    def toggle_pause(self, on):
        self._paused = bool(on)
        self.pause_btn.setText("继续画面" if on else "暂停画面")
        try:
            requests.post(f"{BASE}/api/monitor_switch", json={"on": not on},
                          headers=signed_headers("/api/monitor_switch", "post"),
                          timeout=5)
        except Exception:
            pass

    def set_broadcast_paused(self, on, targets=None):
        """屏幕广播期间冻结画面墙：停拉帧、遮住缩略图、顶部显示提示条。

        广播抓的是老师整屏；墙上如果还在刷新学生画面（学生正全屏看广播），
        老师屏幕 → 广播 → 学生屏幕 → 画面墙 → 老师屏幕 会无限嵌套成
        「镜中镜」（现场照片就是这种效果）。广播开始即冻结，停止后恢复。
        targets：本次广播勾选的学生机 token 列表；用于提示条写出台数，并在
        未勾选的格子上标“未选入广播”（1.0.4）。
        """
        on = bool(on)
        if on:
            self._bc_targets = set(targets or [])
            if self._bc_targets:
                self.bc_banner.setText(
                    "● 正在屏幕广播：只向勾选的 %d 台学生机播放，实时画面已暂停，停止广播后自动恢复"
                    % len(self._bc_targets))
            else:
                self.bc_banner.setText("● 正在屏幕广播：实时画面已暂停，停止广播后自动恢复")
        else:
            self._bc_targets = set()
        if self._bc_paused == on:
            return
        self._bc_paused = on
        self.bc_banner.setVisible(on)
        try:
            self.pause_btn.setEnabled(not on)
        except Exception:
            pass
        for tk, tile in self.tiles.items():
            tile.show_broadcast_cover(on,
                                      targeted=(not self._bc_targets or tk in self._bc_targets))
        if not on:
            QTimer.singleShot(80, self.frames_tick)

    def _relayout(self):
        if self.cols_cb.currentIndex() != 0:
            self._apply_tile_sizes()
            return
        cols = self._auto_cols(len(self.tiles))
        if cols != self._cols:
            self.rebuild()
        else:
            self._apply_tile_sizes()

    def showEvent(self, e):
        """第一次显示时视口尺寸才算得准。

        构造期就 rebuild 的话视口还是默认小尺寸，列数会算成 4 列 ——
        50 台的班一打开就是四列长龙往下滚。显示完成后按真实尺寸重排一次。
        """
        super().showEvent(e)
        QTimer.singleShot(0, self._relayout)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # 拖窗口时会连发几十个 resize，攒 180ms 再重排一次，避免一路闪
        self._resize_timer.start(180)

    def stop(self):
        try:
            self._resize_timer.stop()
        except Exception:
            pass
        try:
            if self._band is not None:
                self._band.hide()
                self._band.deleteLater()
                self._band = None
        except Exception:
            pass
        try:
            self.fetcher.stop()
            self.fetcher.wait(4000)      # 等当前这批请求收尾，别让线程被强杀
        except Exception:
            pass


class MonitorDialog(QDialog):
    """监控终端：实时查看选中机器屏幕（2 秒刷新）"""
    def __init__(self, tokens, parent=None):
        super().__init__(parent)
        self.tokens = tokens
        self.setWindowTitle(f"监控终端 - {len(tokens)} 台")
        self.resize(1000, 640)
        v = QVBoxLayout(self)
        self.labels = {}
        grid = QGridLayout()
        cols = 3
        for i, t in enumerate(tokens):
            lab = QLabel("加载中...")
            lab.setMinimumSize(300, 190)
            lab.setAlignment(Qt.AlignCenter)
            lab.setStyleSheet("border:1px solid #888;background:#000;color:#fff")
            self.labels[t] = lab
            grid.addWidget(lab, i // cols, i % cols)
        w = QWidget(); w.setLayout(grid)
        v.addWidget(w)
        self.timer = QTimer()
        self.timer.timeout.connect(self.refresh)
        self.timer.start(2000)
        self.refresh()

    def refresh(self):
        for t, lab in self.labels.items():
            try:
                r = requests.get(f"{BASE}/api/monitor", params={"token": t},
                                 headers=signed_headers("/api/monitor", "get"),
                                 timeout=5)
                if r.status_code == 200:
                    pm = QPixmap()
                    pm.loadFromData(r.content, "JPG")
                    lab.setPixmap(pm.scaled(lab.size(), Qt.KeepAspectRatio,
                                            Qt.SmoothTransformation))
            except Exception:
                pass


class AssetsDialog(QDialog):
    """资产管理：左机器列表 + 右详情面板。

    原来的实现有两个坑，直接导致"点进去啥也没有"：
      1. 服务端 /api/assets 已经把 data 解析成 dict 了，这里又 json.loads 一次，
         对 dict 调用会抛 TypeError，整个对话框建不起来；
      2. 任何一条脏数据都会让 load() 抛异常，而它在 __init__ 里同步调用，
         结果就是点了没反应。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("资产管理")
        self.resize(980, 620)
        self._rows = []
        v = QVBoxLayout(self)
        v.setSpacing(10)

        self.kpi = {}
        kbox, self.kpi = kpi_row([
            ("n", KpiCard("已采集", "0 台", "学生机上报的硬件与软件清单", "#2E7CF6")),
            ("last", KpiCard("最近采集", "—", "最新一台的上报时间", "#1D2129")),
            ("os", KpiCard("系统版本", "—", "最常见的那一种", "#00A65A")),
            ("apps", KpiCard("软件条目", "—", "共收录多少个程序", "#FF7D00")),
        ])
        v.addWidget(kbox)

        body = QHBoxLayout()
        body.setSpacing(10)
        lp, lb = panel("机器列表", "选一台看详情")
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["机器", "功能室", "采集时间"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        th = self.table.horizontalHeader()
        th.setSectionResizeMode(0, QHeaderView.Stretch)
        th.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        th.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._show_detail)
        lb.addWidget(self.table, 1)
        body.addWidget(lp, 5)

        rp, rb = panel("机器详情", "")
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setStyleSheet(
            "QTextEdit { border:none; background:transparent; font-size:12px; }")
        rb.addWidget(self.detail, 1)
        body.addWidget(rp, 5)
        v.addLayout(body, 1)

        bt = QHBoxLayout()
        self.stat = QLabel("")
        self.stat.setObjectName("auditTip")
        bt.addWidget(self.stat)
        bt.addStretch()
        b = QPushButton("重新采集")
        b.setToolTip("让勾选的机器重新上报一次硬件与软件清单")
        b.clicked.connect(self._recollect)
        bt.addWidget(b)
        b = QPushButton("刷新")
        b.clicked.connect(self.load)
        bt.addWidget(b)
        b = QPushButton("关闭")
        b.clicked.connect(self.accept)
        bt.addWidget(b)
        v.addLayout(bt)

        self.load()

    # ---- 数据 ----
    def load(self):
        try:
            rows = self.parent().api("get", "/api/assets").json()
        except Exception as e:
            rows = []
            self.stat.setText("读取失败：%s" % e)
        if not isinstance(rows, list):
            rows = []
        clean = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            d = r.get("data")
            # 服务端可能给 dict（已经解析过），也可能是 JSON 字符串（老版本）
            if isinstance(d, str):
                try:
                    d = json.loads(d or "{}")
                except Exception:
                    d = {}
            if not isinstance(d, dict):
                d = {}
            clean.append({
                "token": r.get("token") or "",
                "hostname": r.get("hostname") or (r.get("token") or "")[:8],
                "room": r.get("room") or "未分组",
                "ts": float(r.get("ts") or 0),
                "data": d,
            })
        clean.sort(key=lambda x: -x["ts"])
        self._rows = clean

        self.table.setRowCount(len(clean))
        for i, r in enumerate(clean):
            self.table.setItem(i, 0, QTableWidgetItem(r["hostname"]))
            it = QTableWidgetItem(r["room"])
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 1, it)
            it = QTableWidgetItem(
                time.strftime("%m-%d %H:%M", time.localtime(r["ts"])) if r["ts"] else "—")
            it.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, 2, it)

        # 概览
        osk = {}
        apps_n = 0
        for r in clean:
            o = (r["data"].get("os") or "未知").strip()
            osk[o] = osk.get(o, 0) + 1
            a = r["data"].get("apps") or ""
            apps_n = max(apps_n, len([x for x in a.split("、") if x.strip()]))
        self.kpi["n"].set_value("%d 台" % len(clean), "学生机上报的硬件与软件清单")
        self.kpi["last"].set_value(
            time.strftime("%m-%d %H:%M", time.localtime(clean[0]["ts"])) if clean else "—",
            "最新一台的上报时间")
        self.kpi["os"].set_value(
            (max(osk.items(), key=lambda x: x[1])[0] if osk else "—")[:14],
            "%d 种系统" % len(osk) if osk else "还没有数据")
        self.kpi["apps"].set_value("%d" % apps_n if apps_n else "—", "单个机器最多收录")

        if clean:
            self.table.selectRow(0)
            self._show_detail()
            self.stat.setText("共 %d 台机器上报过资产" % len(clean))
        else:
            self.detail.setHtml(
                "<p style='color:#86909C;line-height:180%;'>还没有机器上报资产。<br><br>"
                "在监控视图勾选机器后，点左栏「系统操作 → 资产采集」，"
                "学生机会把 CPU、内存、磁盘、已装软件清单传回来，这里就能看到。</p>")
            self.stat.setText("暂无资产数据")
            self._blank = True

    def _show_detail(self):
        r = self.table.currentRow()
        if r < 0 or r >= len(self._rows):
            return
        x = self._rows[r]
        d = x["data"]
        import html as _html

        def fmt(v):
            return str(v) if v not in (None, "", []) else "—"

        def esc(v):
            return _html.escape(fmt(v)).replace("\n", "<br>")

        def row(label, val):
            if val in (None, "", [], {}):
                return ""
            return ("<tr><td style='color:#86909C;white-space:nowrap;vertical-align:top;'>%s</td>"
                    "<td>%s</td></tr>" % (_html.escape(label), esc(val)))

        def section(title, rows_html):
            if not rows_html:
                return ""
            return ("<div style='margin-top:10px;color:#1557C0;font-size:12px;font-weight:600;'>"
                    "%s</div><table cellspacing='0' cellpadding='4' "
                    "style='font-size:12px;color:#4E5969;'>%s</table>"
                    % (_html.escape(title), rows_html))

        # 兼容旧版客户端上报的字段
        os_txt = d.get("os") or d.get("os_name") or "—"
        if d.get("kernel"):
            os_txt = "%s（内核 %s / %s）" % (os_txt, d.get("kernel"), fmt(d.get("arch")))
        cpu_txt = d.get("cpu") or "—"
        if d.get("cpu_cores") or d.get("cpu_threads"):
            cpu_txt += "（%s 核 / %s 线程%s）" % (
                fmt(d.get("cpu_cores")), fmt(d.get("cpu_threads")),
                ("，最高 %s MHz" % d.get("cpu_max_mhz")) if d.get("cpu_max_mhz") else "")
        mem_txt = d.get("mem") or "—"
        if d.get("mem_detail"):
            mem_txt = "%s（%s）" % (mem_txt, d.get("mem_detail"))
        disks_txt = d.get("disk") or "—"
        if isinstance(d.get("disks"), list) and d.get("disks"):
            disks_txt = "\n".join(
                " · ".join(str(y) for y in (
                    it.get("name"), it.get("size"), it.get("model"), it.get("serial"),
                    ("挂载 " + it["mount"]) if it.get("mount") else "",
                    "机械盘" if str(it.get("rota")) == "1" else "固态盘") if y)
                for it in d.get("disks") if isinstance(it, dict))
        elif isinstance(d.get("disk"), str):
            disks_txt = d.get("disk")

        sec1 = "".join([
            row("操作系统", os_txt),
            row("主机名", d.get("hostname")),
            row("IP 地址", d.get("ip")),
            row("MAC 地址", d.get("mac")),
            row("序列号", d.get("serial")),
            row("厂商 / 型号", " ".join(x for x in (d.get("vendor"), d.get("product")) if x)),
            row("主板", d.get("board")),
            row("BIOS / 固件", " ".join(x for x in (d.get("bios"), d.get("bios_date")) if x)),
            row("启动方式", d.get("boot_mode")),
            row("运行时间", d.get("uptime")),
            row("时区 / 时间", d.get("timezone")),
        ])
        sec2 = "".join([
            row("处理器", cpu_txt),
            row("内存", mem_txt),
            row("交换分区", d.get("swap")),
            row("磁盘", disks_txt),
            row("根分区用量", d.get("root_disk")),
            row("显卡", d.get("gpu")),
            row("显示设备", d.get("display")),
            row("电池", d.get("battery")),
        ])
        net_lines = []
        for n in (d.get("net") or []):
            if not isinstance(n, dict):
                continue
            net_lines.append("%s：%s %s %s" % (
                n.get("name") or "网卡", n.get("ip") or "无IP", n.get("mac") or "",
                ("%s Mbps" % n.get("speed")) if n.get("speed") else ""))
        sec3 = "".join([
            row("默认网卡", d.get("default_iface")),
            row("网卡列表", "\n".join(net_lines) if net_lines else d.get("net_ifaces")),
            row("已装软件包", d.get("packages")),
            row("常用软件", d.get("key_soft")),
        ])
        apps = d.get("apps") or ""
        app_list = [a for a in apps.split("、") if a.strip()]
        sec4 = ("<div style='margin-top:10px;color:#86909C;font-size:12px;'>"
                "已装桌面程序（%d 个）</div>"
                "<div style='color:#4E5969;font-size:12px;line-height:180%%;'>%s</div>"
                % (len(app_list), _html.escape("、".join(app_list) if app_list else "—")))
        html = (
            "<div style='font-size:13px;color:#1D2129;font-weight:600;margin-bottom:6px;'>"
            "%s　<span style='color:#86909C;font-weight:400;'>%s · %s</span></div>"
            % (_html.escape(x["hostname"]), _html.escape(x["room"]),
               time.strftime("%Y-%m-%d %H:%M", time.localtime(x["ts"])) if x["ts"] else "—")
            + section("基本信息", sec1)
            + section("硬件信息", sec2)
            + section("网络与软件", sec3)
            + sec4
        )
        self.detail.setHtml(html)

    def _recollect(self):
        p = self.parent()
        try:
            p.assets_collect()
        except Exception as e:
            QMessageBox.warning(self, "采集", "下发失败：%s" % e)


def _parse_ipv4(text):
    """把点分 IPv4 解析成 4 个整数；不合法返回 None。"""
    parts = str(text or "").strip().split(".")
    if len(parts) != 4:
        return None
    nums = []
    for p in parts:
        if not p.isdigit() or len(p) > 3:
            return None
        n = int(p)
        if n < 0 or n > 255:
            return None
        nums.append(n)
    return nums


def classify_offline_clean(rows, now=None, days=7):
    """把机器分成“可清理的长期离线”和“近期离线/休眠/在线”。

    谨慎清理：学生机只是关机、重启或休眠也会显示离线/休眠中；
    误删记录会让该生暂时脱离管理（备注/分组丢失、需开机重新注册）。
    所以默认只把离线超过 days 天的旧记录列为可清理，休眠中/在线一律不碰。
    返回 (old_offline, recent_offline, protected_count)。
    """
    now = time.time() if now is None else float(now)
    cutoff = now - float(days) * 86400.0
    old, recent = [], []
    protected = 0
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("token"):
            continue
        if r.get("local") or r.get("sleeping") or r.get("online"):
            protected += 1
            continue
        if r.get("state") == "sleeping":
            protected += 1
            continue
        ts = r.get("last_seen")
        try:
            ts = float(ts or 0)
        except Exception:
            ts = 0.0
        if ts <= 0:
            ts = float(r.get("offline_at") or 0)
        if ts > 0 and ts < cutoff:
            old.append(r)
        else:
            recent.append(r)
    return old, recent, protected


def plan_static_ips(base_ip, count):
    """批量静态 IP 规划：从起始 IP 开始按顺序为 count 台机器分配不同地址。

    每台学生机拿到的 IP 都不一样（以前所有机器被配成同一个 IP，直接地址冲突）。
    返回 IP 字符串列表；不合法时抛 ValueError（界面会提示原因）。
    """
    nums = _parse_ipv4(base_ip)
    if nums is None:
        raise ValueError("起始 IP 格式不正确，应形如 192.168.1.101")
    try:
        count = int(count)
    except Exception:
        count = 0
    if count <= 0:
        raise ValueError("没有勾选要配置的学生机")
    if nums[3] == 0:
        raise ValueError("起始 IP 最后一段不能是 0（网络地址）")
    if nums[3] + count - 1 > 254:
        raise ValueError("从 %s 开始不够分配 %d 台（最后一段最大到 .254），请改起始 IP 或分批配置"
                         % (base_ip, count))
    return ["%d.%d.%d.%d" % (nums[0], nums[1], nums[2], nums[3] + i)
            for i in range(count)]


class IPDialog(QDialog):
    """远程配置学生机 IP。

    多数机房由路由器/交换机 DHCP 自动分配地址即可，不需要动这里；
    只有确实需要给学生机固定 IP 时才用。批量静态配置时会把起始 IP 按机器顺序递增，
    每台学生机分到不同的 IP，避免“所有机器一个 IP 全部断网”。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("远程 IP 配置 —— 学生机网络地址")
        self.resize(560, 470)
        v = QVBoxLayout(self)
        v.setSpacing(8)

        tip = QLabel(
            "用途说明：\n"
            "· 一般机房不需要改这里：学生机默认用 DHCP 自动获取 IP（由路由器/交换机分配）。\n"
            "· 只有需要学生机固定 IP（如按固定 IP 连接指定服务器/做端口映射）时才用本功能。\n"
            "· 静态批量配置会从「起始 IP」开始按机器名顺序自动递增，逐台下发不同 IP，"
            "不会把多台机器配成同一个地址。\n"
            "· 下发后学生机网络会短暂重连，IP 变化时管理端可能短暂离线，随后自动重新上线。")
        tip.setWordWrap(True)
        tip.setObjectName("auditTip")
        v.addWidget(tip)

        f = QFormLayout()
        self.iface = QLineEdit("")
        self.iface.setPlaceholderText("留空 = 自动识别当前在用的有线连接（推荐）")
        self.iface.setToolTip("nmcli 连接名（如「有线连接 1」）。留空时学生端会自动找当前默认路由对应的连接。")
        f.addRow("连接名(nmcli)：", self.iface)
        self.dhcp = QCheckBox("DHCP 自动获取（推荐；勾选后下面静态地址不用填）")
        self.dhcp.setChecked(True)
        self.dhcp.toggled.connect(self._update_preview)
        f.addRow("", self.dhcp)
        self.ip = QLineEdit("192.168.1.101")
        self.ip.setToolTip("批量配置时的第 1 台学生机 IP；后面的机器自动 +1（.102、.103…）")
        self.ip.textChanged.connect(self._update_preview)
        f.addRow("起始 IP：", self.ip)
        self.mask = QSpinBox()
        self.mask.setRange(8, 32)
        self.mask.setValue(24)
        self.mask.setToolTip("子网掩码位数，常用 24（即 255.255.255.0）")
        f.addRow("掩码位数：", self.mask)
        self.gw = QLineEdit("192.168.1.1")
        self.gw.setToolTip("网关（通常是路由器/三层交换机地址）")
        f.addRow("网关：", self.gw)
        self.dns = QLineEdit("114.114.114.114")
        self.dns.setToolTip("DNS 服务器，可留空；多个用空格分隔")
        f.addRow("DNS：", self.dns)
        v.addLayout(f)

        self.preview = QLabel("")
        self.preview.setWordWrap(True)
        self.preview.setStyleSheet("color:#1557C0; font-weight:600;")
        v.addWidget(self.preview)

        hb = QHBoxLayout()
        hb.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        self.btn_send = QPushButton("下发配置")
        self.btn_send.setMinimumHeight(32)
        self.btn_send.clicked.connect(self._send)
        hb.addWidget(b_cancel)
        hb.addWidget(self.btn_send)
        v.addLayout(hb)

        self._tokens = self._ordered_tokens()
        self._update_preview()

    def _ordered_tokens(self):
        p = self.parent()
        try:
            toks = list(p.selected_tokens())
        except Exception:
            return []
        names = {r.get("token"): str(r.get("hostname") or "")
                 for r in (getattr(p, "_rows_cache", None) or []) if isinstance(r, dict)}
        toks.sort(key=lambda t: (names.get(t, ""), t))
        return toks

    def _update_preview(self, *_a):
        """实时显示这次配置会怎么分配地址。"""
        n = len(self._tokens)
        if self.dhcp.isChecked():
            for w in (self.ip, self.gw, self.dns, self.mask):
                w.setEnabled(False)
            txt = ("将把 %d 台学生机全部改为 DHCP 自动获取（每台各自向路由器拿地址，不会冲突）"
                   % n) if n else "请先关闭本窗口，勾选要配置的学生机，再点「IP配置」"
        else:
            for w in (self.ip, self.gw, self.dns, self.mask):
                w.setEnabled(True)
            if n <= 0:
                txt = "请先关闭本窗口，勾选要配置的学生机，再点「IP配置」"
            else:
                try:
                    ips = plan_static_ips(self.ip.text(), n)
                    txt = ("将给 %d 台学生机分配 %d 个不同 IP：%s ~ %s（逐台递增，不会重复）"
                           % (n, len(ips), ips[0], ips[-1]))
                except ValueError as e:
                    txt = "⚠ " + str(e)
        self.preview.setText(txt)

    def _send(self):
        p = self.parent()
        toks = self._ordered_tokens()
        if not toks:
            return QMessageBox.warning(self, "IP配置",
                                       "请先关闭本窗口，在列表或画面墙勾选要配置的学生机。")
        iface = self.iface.text().strip()
        if self.dhcp.isChecked():
            payload = {"iface": iface, "dhcp": True}
            try:
                r = p.api("post", "/api/enqueue",
                          json={"tokens": toks, "action": "set_ip", "payload": payload})
                if getattr(r, "status_code", 200) not in (200, None):
                    raise RuntimeError(str(getattr(r, "text", ""))[:160])
            except Exception as e:
                return QMessageBox.warning(self, "配置下发失败", str(e))
            p.log_event("IP配置：%d 台改为 DHCP 自动获取" % len(toks))
            QMessageBox.information(
                self, "IP配置已下发",
                "已向 %d 台学生机下发 DHCP 自动获取。\n\n"
                "学生机网络会重连一次；如果 IP 变了，管理端列表会在几秒内自动更新。" % len(toks))
            self.accept()
            return
        if _parse_ipv4(self.ip.text()) is None:
            return QMessageBox.warning(self, "起始 IP 不正确",
                                       "请填写完整的 IPv4 地址，例如 192.168.1.101（不要只写 192.168.1.）")
        for label, val, required in (("网关", self.gw.text().strip(), False),
                                     ("DNS", self.dns.text().strip(), False)):
            if not val:
                continue
            vals = val.split() if label == "DNS" else [val]
            if any(_parse_ipv4(x) is None for x in vals):
                return QMessageBox.warning(self, "%s 格式不正确" % label,
                                           "%s 应形如 192.168.1.1" % label)
        try:
            ips = plan_static_ips(self.ip.text(), len(toks))
        except ValueError as e:
            return QMessageBox.warning(self, "IP 分配失败", str(e))
        names = {r.get("token"): str(r.get("hostname") or r.get("token", "")[:8])
                 for r in (getattr(p, "_rows_cache", None) or []) if isinstance(r, dict)}
        ok_n = 0
        fails = []
        lines = []
        for tk, ip in zip(toks, ips):
            payload = {"iface": iface, "ip": ip, "mask": str(self.mask.value()),
                       "gw": self.gw.text().strip(), "dns": self.dns.text().strip(),
                       "dhcp": False}
            try:
                r = p.api("post", "/api/enqueue",
                          json={"tokens": [tk], "action": "set_ip", "payload": payload})
                if getattr(r, "status_code", 200) not in (200, None):
                    raise RuntimeError(str(getattr(r, "text", ""))[:120])
                ok_n += 1
                lines.append("%s → %s" % (names.get(tk, tk[:8]), ip))
            except Exception as e:
                fails.append("%s：%s" % (names.get(tk, tk[:8]), e))
        p.log_event("IP配置：%d/%d 台已下发静态 IP（%s ~ %s）"
                    % (ok_n, len(toks), ips[0], ips[-1]));
        try:
            self._last_assignments = list(zip(toks, ips))
        except Exception:
            pass
        msg = ("已向 %d/%d 台学生机下发静态 IP（每台不同）：\n%s"
               % (ok_n, len(toks), "\n".join(lines[:12])
                  + ("\n…" if len(lines) > 12 else "")))
        if fails:
            msg += "\n\n以下机器下发失败：\n" + "\n".join(fails[:6])
        QMessageBox.information(self, "IP配置已下发", msg)
        self.accept()


class BaselinesDialog(QDialog):
    """还原点管理：查看/恢复到历史还原点，或清空还原点释放空间。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("还原点管理 —— 操作说明与历史还原点")
        self.resize(620, 520)
        v = QVBoxLayout(self)
        v.setSpacing(8)
        tip = QLabel(
            "操作说明（什么是还原点）：\n"
            "· 还原点 = 学生机某个时刻的系统 + 桌面的完整备份；开机还原/一键还原就是回到这个时刻。\n"
            "· 日常上课只需用「一键冻结」保存当前状态并开启还原保护、「一键还原」回到还原点；"
            "一般不需要进这里。\n"
            "· 本窗口用于：查看每台学生机已有的历史还原点；把勾选的机器恢复到指定历史还原点"
            "（会重启并丢弃该点之后的改动，需管理密码）；清空全部还原点并解除冻结以释放磁盘空间"
            "（清空后需重新点「一键冻结」）。\n"
            "· 恢复前请确认勾选的是正确机器；还原点 ID 形如 20261102-120000。")
        tip.setWordWrap(True)
        tip.setObjectName("auditTip")
        v.addWidget(tip)

        row = QHBoxLayout()
        row.addWidget(QLabel("还原点 ID："))
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("例如 20261102-120000（从下方查询结果中复制）")
        row.addWidget(self.edit, 1)
        bq = QPushButton("查询现有还原点")
        bq.setToolTip("向勾选的学生机查询已有还原点列表（结果显示在下方）")
        bq.clicked.connect(self.query_baselines)
        row.addWidget(bq)
        v.addLayout(row)

        b = QPushButton("一键还原（恢复到当前还原点）")
        b.setToolTip("把勾选学生机恢复到当前冻结的还原点；会重启并丢弃冻结之后的改动（需管理密码）")
        b.clicked.connect(lambda: self.parent().do_restore())
        v.addWidget(b)
        b = QPushButton("恢复选中机器到该历史还原点")
        b.setToolTip("把勾选学生机恢复到上面填写的历史还原点；会重启并丢弃该点之后的改动（需管理密码）")
        b.clicked.connect(self._restore)
        v.addWidget(b)
        rb = QPushButton("清空还原点并解除冻结（释放磁盘空间）")
        rb.setToolTip("删除勾选学生机的全部还原点并解除冻结；清理后需重新点「一键冻结」")
        rb.clicked.connect(self._reset_baselines)
        v.addWidget(rb)
        v.addWidget(QLabel("勾选机器当前还原点："))
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("点击「查询现有还原点」查看；首次打开会自动查询一次")
        v.addWidget(self.log, 1)
        try:
            self.parent().push("list_baselines", {}, dangerous=False)
            QTimer.singleShot(3000, self.load_results)
        except Exception:
            pass

    def query_baselines(self):
        try:
            self.parent().push("list_baselines", {}, dangerous=False)
        except Exception:
            pass
        self.log.setPlainText("正在查询勾选学生机的还原点…")
        QTimer.singleShot(3000, self.load_results)

    def load_results(self):
        try:
            rows = self.parent().api("post", "/api/reports_recent", json={"action": "list_baselines"}).json()
            self.log.setPlainText("\n".join(f"{r['token'][:8]}: {r['result']}" for r in rows))
        except Exception:
            pass

    def _restore(self):
        bid = self.edit.text().strip()
        if not bid:
            return QMessageBox.information(
                self, "还原点", "请先在上方填写还原点 ID（可从勾选机器查询结果中复制），再点恢复。")
        if QMessageBox.question(
                self, "恢复到还原点",
                "将把勾选学生机恢复到还原点 %s：\n"
                "· 学生机会重启，该还原点之后保存的改动会被丢弃；\n"
                "· 不会删除其它还原点；\n"
                "· 操作需要管理密码确认。\n\n确定恢复吗？" % bid) != QMessageBox.Yes:
            return
        self.parent().push("restore", {"bid": bid}, action_name=f"恢复到还原点 {bid}")

    def _reset_baselines(self):
        if QMessageBox.question(
                self, "清空还原点",
                "将删除勾选学生机上的全部还原点并解除冻结，腾出磁盘空间。\n"
                "清理后学生机不再受还原保护，需要重新点「一键冻结」建立新还原点。\n"
                "若还原点因磁盘空间不足而失败，请先在该学生机 /etc/labprotect.exclude 里"
                "排除虚拟机磁盘等大目录，再重新冻结。\n\n确定清空吗？") != QMessageBox.Yes:
            return
        self.parent().push("reset_baseline", {}, action_name="清空还原点")


# ==================== 工作台（视图页）通用组件 ====================
# 每个功能页都是"顶部概览条 + 多面板主体 + 底部操作条"，信息铺满整屏；
# 我们之前是"一句说明 + 一个表格 + 三个按钮"，看起来就空。这几个组件专门治这个。

class KpiCard(QFrame):
    """概览条里的一格：一个大数字 + 标签 + 可选副标题。

    "已交卷 46 人""平均分 78"这类信息都摆在最显眼的顶部，
    老师扫一眼就知道当前状态，不用去数表格。
    """

    def __init__(self, label, value="—", hint="", accent="#2E7CF6", parent=None):
        super().__init__(parent)
        self.setObjectName("kpiCard")
        self._accent = accent
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        self.lb_title = QLabel(label)
        self.lb_title.setObjectName("kpiLabel")
        self.lb_value = QLabel(value)
        self.lb_value.setObjectName("kpiValue")
        self.lb_hint = QLabel(hint)
        self.lb_hint.setObjectName("kpiHint")
        lay.addWidget(self.lb_title)
        lay.addWidget(self.lb_value)
        lay.addWidget(self.lb_hint)
        self.setStyleSheet(
            "#kpiCard { background:#FFFFFF; border:1px solid #E5E6EB;"
            " border-radius:8px; }"
            "#kpiLabel { color:#86909C; font-size:12px; }"
            "#kpiValue { color:%s; font-size:22px; font-weight:600; }"
            "#kpiHint  { color:#A9B0BB; font-size:11px; }" % accent)

    def set_value(self, value, hint=None):
        self.lb_value.setText(str(value))
        if hint is not None:
            self.lb_hint.setText(hint)


def kpi_row(cards):
    """把若干 KpiCard 排成一行，返回 (容器, {key: card})。"""
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    made = {}
    for key, card in cards:
        lay.addWidget(card, 1)
        made[key] = card
    return box, made


def panel(title, sub="", right=None):
    """带标题的白色卡片面板，返回 (frame, 内容布局)。

    主体区一律用它包：省得每个页面各写一套边框和留白，也保证视觉一致。
    """
    frame = QFrame()
    frame.setObjectName("workPanel")
    frame.setStyleSheet(
        "#workPanel { background:#FFFFFF; border:1px solid #E5E6EB; border-radius:8px; }")
    outer = QVBoxLayout(frame)
    outer.setContentsMargins(14, 10, 14, 12)
    outer.setSpacing(8)
    head = QHBoxLayout()
    head.setSpacing(8)
    t = QLabel(title)
    t.setStyleSheet("color:#1D2129; font-size:13px; font-weight:600;")
    head.addWidget(t)
    if sub:
        s = QLabel(sub)
        s.setStyleSheet("color:#86909C; font-size:12px;")
        head.addWidget(s)
    head.addStretch()
    if right is not None:
        head.addWidget(right)
    outer.addLayout(head)
    body = QVBoxLayout()
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(6)
    outer.addLayout(body, 1)
    return frame, body


class EmptyState(QWidget):
    """空态引导：一句在做什么 + 一个明确的下一步按钮。

    页面没数据时留一整片白，是"简陋"最直接的来源；这里至少告诉老师
    "现在没有东西，你可以点这里开始"。
    """

    def __init__(self, title, desc="", btn_text="", on_click=None, parent=None):
        super().__init__(parent)
        self._btn = None
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 20, 20, 20)
        v.setSpacing(6)
        v.addStretch()
        self.lb_icon = QLabel("◎")
        self.lb_icon.setAlignment(Qt.AlignCenter)
        self.lb_icon.setStyleSheet("color:#C9CDD4; font-size:34px;")
        v.addWidget(self.lb_icon)
        self.lb_title = QLabel(title)
        self.lb_title.setAlignment(Qt.AlignCenter)
        self.lb_title.setStyleSheet("color:#4E5969; font-size:14px; font-weight:600;")
        v.addWidget(self.lb_title)
        self.lb_desc = QLabel(desc)
        self.lb_desc.setAlignment(Qt.AlignCenter)
        self.lb_desc.setWordWrap(True)
        self.lb_desc.setStyleSheet("color:#86909C; font-size:12px;")
        v.addWidget(self.lb_desc)
        if btn_text:
            row = QHBoxLayout()
            row.addStretch()
            b = QPushButton(btn_text)
            b.setObjectName("primaryBtn")
            b.setCursor(Qt.PointingHandCursor)
            if on_click:
                b.clicked.connect(on_click)
            row.addWidget(b)
            row.addStretch()
            v.addSpacing(6)
            v.addLayout(row)
            self._btn = b
        v.addStretch()

    def set_text(self, title=None, desc=None):
        if title is not None:
            self.lb_title.setText(title)
        if desc is not None:
            self.lb_desc.setText(desc)


class RateBars(QWidget):
    """逐题正确率条形图（自绘）。

    成绩页会按题号列出正确率，老师一眼看出哪道题全班都错。
    表格里塞数字看不出来，必须画成条。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []          # [(no, rate 0~1, right_text)]
        self.setMinimumHeight(80)

    def set_data(self, items):
        self._items = list(items or [])
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        if not self._items:
            p.setPen(QColor("#A9B0BB"))
            f = QFont()
            f.setPointSize(10)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignCenter, "暂无答题数据")
            p.end()
            return
        f = QFont()
        f.setPointSize(9)
        p.setFont(f)
        fm = QFontMetrics(f)
        label_w = max(fm.width(str(it[0])) for it in self._items) + 12
        right_w = max(fm.width(str(it[2])) for it in self._items) + 10
        row_h = 26
        bar_x = label_w + 8
        bar_w = max(40, w - bar_x - right_w - 16)
        for i, (no, rate, right) in enumerate(self._items):
            y = i * row_h + 6
            if y > h:
                break
            p.setPen(QColor("#4E5969"))
            p.drawText(QRect(0, y, label_w, row_h - 6), Qt.AlignVCenter | Qt.AlignRight, str(no))
            # 底槽
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#F2F3F5"))
            p.drawRoundedRect(QRectF(bar_x, y + 5, bar_w, 10), 5, 5)
            # 实际值：低于 60% 标红，老师要盯的就是这些
            rate = max(0.0, min(1.0, float(rate)))
            col = QColor("#F53F3F") if rate < 0.6 else (
                QColor("#FF7D00") if rate < 0.85 else QColor("#00B42A"))
            p.setBrush(col)
            p.drawRoundedRect(QRectF(bar_x, y + 5, max(3.0, bar_w * rate), 10), 5, 5)
            p.setPen(QColor("#4E5969"))
            p.drawText(QRect(bar_x + bar_w + 6, y, right_w, row_h - 6),
                       Qt.AlignVCenter | Qt.AlignLeft, str(right))
        p.end()


class Badge(QLabel):
    """状态徽章：圆角小色块，用于"已接受/待处理/缺席"这类状态。"""

    COLORS = {
        "ok": ("#E8F7EE", "#00A65A"),
        "warn": ("#FFF3E0", "#D25F00"),
        "bad": ("#FEECEC", "#D93026"),
        "info": ("#EAF2FE", "#2E7CF6"),
        "idle": ("#F2F3F5", "#86909C"),
    }

    def __init__(self, text="", kind="idle", parent=None):
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignCenter)
        self.set_kind(text, kind)

    def set_kind(self, text, kind="idle"):
        bg, fg = self.COLORS.get(kind, self.COLORS["idle"])
        self.setText(text)
        self.setStyleSheet(
            "QLabel { background:%s; color:%s; border-radius:9px;"
            " padding:1px 8px; font-size:11px; }" % (bg, fg))


TEACHER_BAR_QSS = """
#tBar { background: rgba(29, 33, 41, 235); border-radius: 0 0 10px 10px; }
#tBarGrip { color: #C9CDD4; font-size: 11px; padding: 2px 6px 2px 8px; background: transparent; border-radius: 4px; }
#tBarGrip:hover { color: #FFFFFF; background: rgba(255, 255, 255, 30); }
#tBarDot { color: #00B42A; font-size: 13px; padding-left: 2px; background: transparent; }
#tBarName { color: #E5E6EB; font-size: 12px; padding-right: 6px; background: transparent; }
#tBarSel { color: #A9B0BB; font-size: 12px; padding: 0 8px; background: transparent; }
QPushButton#tBarBtn {
    background: transparent;
    color: #E5E6EB;
    border: none;
    border-radius: 6px;
    padding: 5px 12px;
    font-size: 12px;
}
QPushButton#tBarBtn:hover { background: rgba(46, 124, 246, 210); color: #FFFFFF; }
QPushButton#tBarBtn:pressed { background: rgba(21, 87, 192, 230); }
QPushButton#tBarBtn:disabled { color: #86909C; }
QPushButton#tBarFold {
    background: transparent;
    color: #86909C;
    border: none;
    font-size: 13px;
    padding: 0 10px;
}
QPushButton#tBarFold:hover { color: #FFFFFF; }
/* 必须把 min-height / border-radius / padding 全部显式写死，并覆盖四角圆角：
   主窗口 STYLE 里有全局 QPushButton { min-height:20px; border-radius:6px; padding:6px 14px; }，
   会级联作用到独立顶层窗口 TeacherBar 的 #tBarTab 上（setFixedSize(66,6) 被撑成 66x20、
   上面两角还被染成 6px 圆角），于是收起黑条被顶到标题栏下面、只露出半截。
   这里全部重置为与学生端 3.1.110 黑条完全一致的 66x6 贴顶样式。 */
QPushButton#tBarTab {
    background: rgba(29, 33, 41, 235);
    border: none;
    border-top-left-radius: 0px;
    border-top-right-radius: 0px;
    border-bottom-left-radius: 4px;
    border-bottom-right-radius: 4px;
    margin: 0px;
    padding: 0px;
    min-width: 66px;
    max-width: 66px;
    min-height: 6px;
    max-height: 6px;
}
QPushButton#tBarTab:hover {
    background: rgba(46, 124, 246, 245);
    border: none;
    border-top-left-radius: 0px;
    border-top-right-radius: 0px;
    border-bottom-left-radius: 4px;
    border-bottom-right-radius: 4px;
    padding: 0px;
}
"""


# ---------- 报告表格：资源用量格式化 ----------
def _fmt_mem(r):
    """内存用量："6.2/15.6G 40%"；旧版客户端未上报时显示 —。"""
    try:
        used, total = r.get("mem_used_mb"), r.get("mem_total_mb")
        if used is None or not total:
            return "—"
        u, t = float(used), float(total)
        pct = r.get("mem_pct")
        pct = int(round(u * 100.0 / t)) if pct is None else int(float(pct))
        return "%.1f/%.1fG %d%%" % (u / 1024.0, t / 1024.0, pct)
    except Exception:
        return "—"


def _fmt_disk(r):
    """硬盘用量："24/100G 24%"。"""
    try:
        used, total = r.get("disk_used_gb"), r.get("disk_total_gb")
        if used is None or not total:
            return "—"
        u, t = float(used), float(total)
        pct = r.get("disk_pct")
        pct = int(round(u * 100.0 / t)) if pct is None else int(float(pct))
        return "%.0f/%.0fG %d%%" % (u, t, pct)
    except Exception:
        return "—"


def _fmt_net(r):
    """带宽 + 实时网速："1000M · 12K/s"（网速是上行+下行合计）。"""
    mbps, kbps = r.get("net_mbps"), r.get("net_kbps")
    if mbps in (None, "", 0) and kbps is None:
        return "—"
    parts = []
    try:
        if mbps not in (None, "", 0):
            v = float(mbps)
            parts.append(("%dM" % int(v)) if v < 10000 else ("%.1fG" % (v / 1000.0)))
        if kbps is not None:
            k = max(0.0, float(kbps))
            parts.append("%.1fM/s" % (k / 1024.0) if k >= 1024 else "%dK/s" % int(round(k)))
    except Exception:
        pass
    return " · ".join(parts) if parts else "—"


def _usage_pct(r, key_pct, used_key, total_key):
    try:
        if r.get(key_pct) not in (None, ""):
            return float(r[key_pct])
        u, t = float(r.get(used_key) or 0), float(r.get(total_key) or 0)
        return u * 100.0 / t if t else 0.0
    except Exception:
        return 0.0


class CheckHeaderView(QHeaderView):
    """报告表格表头：第 0 列自绘“全选”复选框（不再显示“选择”文字，列更窄）。"""

    toggle_all = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._all_state = Qt.Unchecked
        self.setSectionsClickable(True)

    def set_all_state(self, state):
        if state != self._all_state:
            self._all_state = state
            self.viewport().update()

    def all_state(self):
        return self._all_state

    @staticmethod
    def _check_rect(rect):
        size = 18
        return QRect(rect.center().x() - size // 2, rect.center().y() - size // 2, size, size)

    def paintEvent(self, e):
        # QHeaderView.paintSection 是 C++ 内部虚函数，PyQt5 不会回调到 Python，
        # 所以改为在 paintEvent 里等表头画完，再在第 0 列正中补画全选复选框。
        super().paintEvent(e)
        try:
            x = self.sectionViewportPosition(0)
            w = self.sectionSize(0)
            if w <= 0 or x > self.viewport().width() or x + w <= 0:
                return
            rect = QRect(x, 0, w, self.viewport().height())
            painter = QPainter(self.viewport())
            self._paint_check(painter, rect)
            painter.end()
        except Exception:
            pass

    def _paint_check(self, painter, rect):
        r = self._check_rect(rect)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        checked = self._all_state == Qt.Checked
        partial = self._all_state == Qt.PartiallyChecked
        painter.setPen(QPen(QColor("#2E7CF6" if (checked or partial) else "#A9B0BB"), 1))
        painter.setBrush(QBrush(QColor("#2E7CF6" if (checked or partial) else "#FFFFFF")))
        painter.drawRoundedRect(r, 3, 3)
        if checked:
            pm = getattr(CheckHeaderView, "_pm", None)
            if pm is None:
                try:
                    pm = QPixmap(_ensure_check_png())
                except Exception:
                    pm = QPixmap()
                CheckHeaderView._pm = pm
            if pm is not None and not pm.isNull():
                painter.drawPixmap(r.adjusted(1, 1, -1, -1), pm)
            else:
                painter.setPen(QPen(QColor("#FFFFFF"), 2))
                painter.drawLine(r.left() + 4, r.center().y(),
                                 r.center().x() - 1, r.bottom() - 5)
                painter.drawLine(r.center().x() - 1, r.bottom() - 5,
                                 r.right() - 4, r.top() + 4)
        elif partial:
            painter.setPen(QPen(QColor("#FFFFFF"), 2))
            painter.drawLine(r.left() + 4, r.center().y(), r.right() - 4, r.center().y())
        painter.restore()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            x = self.sectionViewportPosition(0)
            w = self.sectionSize(0)
            if x <= e.pos().x() < x + w:
                self.toggle_all.emit()
                e.accept()
                return
        super().mousePressEvent(e)


class CheckTableWidget(QTableWidget):
    """报告表格：在“选择”列按下/按住拖动可快速批量勾选或取消多行。"""

    def __init__(self, rows, cols, parent=None):
        super().__init__(rows, cols, parent)
        self._drag_val = None       # None=未拖动；True/False=本次拖动统一设成的勾选值
        self._drag_seen = set()
        self._drag_last = 0

    def _apply_row(self, row, on):
        it = self.item(row, COL_CHECK)
        if it is None or not (it.flags() & Qt.ItemIsUserCheckable):
            return
        want = Qt.Checked if on else Qt.Unchecked
        if it.checkState() != want:
            it.setCheckState(want)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            idx = self.indexAt(e.pos())
            it = self.item(idx.row(), COL_CHECK) if idx.isValid() else None
            if (idx.isValid() and idx.column() == COL_CHECK
                    and it is not None and (it.flags() & Qt.ItemIsUserCheckable)):
                self._drag_val = it.checkState() != Qt.Checked
                self._drag_seen = {idx.row()}
                self._drag_last = idx.row()
                self._apply_row(idx.row(), self._drag_val)
                e.accept()
                return
        self._drag_val = None
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_val is not None and (e.buttons() & Qt.LeftButton):
            idx = self.indexAt(e.pos())
            if idx.isValid():
                row = idx.row()
                last = self._drag_last
                # 鼠标移动事件可能“跳行”（拖得快时 0→2 没有 1）：
                # 把上一行到当前行之间的行都补齐，批量选择才不会漏
                step = 1 if row >= last else -1
                for r in range(last, row + step, step):
                    if r not in self._drag_seen:
                        self._drag_seen.add(r)
                        self._apply_row(r, self._drag_val)
                self._drag_last = row
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag_val is not None:
            self._drag_val = None
            self._drag_seen = set()
            self._drag_last = 0
            e.accept()
            return
        super().mouseReleaseEvent(e)


class TeacherBar(QWidget):
    """教师端顶部浮动工具栏（对标学生端顶部呼出条）。

    交互：
      · 平时收起在屏幕顶部正中，只露出一条很窄的细黑条（不显示文字、不遮挡操作）；
      · 鼠标移到黑条/屏幕上沿中间自动向下展开整条工具栏；
      · 鼠标离开约 0.45 秒自动收起成细黑条，不遮挡操作；
      · 主要入口：返回监控视图、文件分发、文件收集、考试和白板、远程命令。
    在全屏远程控制学生机时也能呼出：点「返回监控视图」直接关闭远程控制窗口
    回到监控画面墙；主窗口收起来后点其它命令只执行命令/弹它自己的窗口，
    不会把主窗口弹出来（1.0.6）；要回主窗口点顶部细黑条、「返回监控视图」
    或右键“打开主窗口”。
    窗口无 parent，避免被主窗口的模态对话框挡住。
    """

    def __init__(self, win):
        super().__init__(None)
        self.win = win
        self.folded = False
        self._closing = False
        self._active_menu = None
        self._modal_seen = False       # 上一拍是否弹着对话框/菜单
        self._modal_grace_until = 0.0  # 对话框刚关掉后的宽限截止时间（不马上收起）
        self._bar_dlgs = []            # 悬浮栏菜单打开的非模态窗口（不挡悬浮栏）
        self.setWindowTitle("课堂管理系统")
        try:
            # X11BypassWindowManagerHint：不出现在任务栏/Alt+Tab/窗口预览（无感）
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                                | Qt.Tool | Qt.X11BypassWindowManagerHint)
        except Exception:
            pass
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # 统一图标（与主窗口/学生端一致，不用 Qt 默认图标）
        try:
            _ip = _window_icon_path()
            if os.path.isfile(_ip):
                self.setWindowIcon(QIcon(_ip))
        except Exception:
            pass
        self.setStyleSheet(TEACHER_BAR_QSS)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.body = QWidget()
        self.body.setObjectName("tBar")
        h = QHBoxLayout(self.body)
        h.setContentsMargins(2, 4, 4, 4)
        h.setSpacing(2)

        # 左右拖动把手：顶部悬浮栏会盖住下面窗口的工具栏/按钮，按住这里左右拖走即可
        # 不用盲文字符 ⠿：部分麒麟机器字体缺该字形会显示空白，改用中文「↔ 拖动」
        self.grip = QLabel("↔ 拖动")
        self.grip.setObjectName("tBarGrip")
        self.grip.setToolTip("按住左右拖动悬浮菜单（拖到哪就记住哪，避免挡住底下的按钮）")
        h.addWidget(self.grip)

        self.dot = QLabel("●")
        self.dot.setObjectName("tBarDot")
        self.dot.setToolTip("管理端运行中")
        h.addWidget(self.dot)

        try:
            import socket as _socket
            name = _socket.gethostname()
        except Exception:
            name = "教师端"
        self.name = QLabel(name)
        self.name.setObjectName("tBarName")
        self.name.setToolTip("课堂管理端 · 顶部课堂工具栏（按住可左右拖动；点顶部收起后的细黑条或「返回监控视图」打开主窗口）")
        h.addWidget(self.name)

        self.b_monitor = self._btn("返回监控视图", "退出远程控制/其它视图，回到监控画面墙",
                                   self.on_return_monitor)
        self.b_dist = self._btn("文件分发", "把文件下发给勾选的学生机", self.on_send_file)
        self.b_coll = self._btn("文件收集", "让学生端弹出提交窗口，收作业到教师机",
                                self.on_collect_homework)
        self.b_exam = self._btn("考试和白板 ▾", "答题卡考试 / 查看成绩 / 共享白板",
                                self.on_exam_menu)
        self.b_remote = self._btn("远程命令 ▾", "远程控制 / 关机 / 重启 / 锁屏 / 黑屏 / 禁声 / 发消息",
                                  self.on_remote_menu)
        for b in (self.b_monitor, self.b_dist, self.b_coll, self.b_exam, self.b_remote):
            h.addWidget(b)

        self.sel_lb = QLabel("已选 0 台")
        self.sel_lb.setObjectName("tBarSel")
        h.addWidget(self.sel_lb)

        self.fold = QPushButton("⌃")
        self.fold.setObjectName("tBarFold")
        self.fold.setToolTip("收起工具栏（鼠标移开后也会自动收起）")
        self.fold.setCursor(Qt.PointingHandCursor)
        self.fold.clicked.connect(self.collapse)
        h.addWidget(self.fold)

        outer.addWidget(self.body, 0, Qt.AlignHCenter)

        # 收起后贴在屏幕顶部正中的细黑条：不显示文字、很窄不挡内容；
        # 鼠标移上去（或点一下）立即向下展开整条工具栏。
        self.tab = QPushButton("")
        self.tab.setObjectName("tBarTab")
        self.tab.setFixedSize(66, 6)
        self.tab.setCursor(Qt.PointingHandCursor)
        self.tab.setToolTip("鼠标移到黑条上即可展开工具栏；按住左右拖动可移动位置；右键可退出管理端")
        self.tab.clicked.connect(self.on_tab_clicked)
        outer.addWidget(self.tab, 0, Qt.AlignHCenter)

        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.timeout.connect(self._auto_fold)

        # 左右可拖动：默认居中，拖到哪就记住哪（下次启动仍在那儿）
        self._center_x = self._load_center_x()
        self._dragging = False
        self._drag_pressed = False
        self._drag_start_x = 0
        self._drag_center0 = 0.0
        for w in (self.body, self.grip, self.dot, self.name, self.sel_lb, self.tab):
            try:
                w.installEventFilter(self)
            except Exception:
                pass
        for w in (self.grip, self.dot, self.name, self.sel_lb, self.tab):
            try:
                w.setCursor(Qt.OpenHandCursor)
            except Exception:
                pass

        self._apply_fold()
        QTimer.singleShot(3000, self._auto_fold)

        # 已选台数显示（读主窗口勾选集合，不发网络请求）
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.tick()
        # 全局鼠标位置轮询：移到屏幕上沿中间即呼出，离开工具栏即收起
        self._cursor_timer = QTimer(self)
        self._cursor_timer.timeout.connect(self._poll_cursor)
        self._cursor_timer.start(180)

    def _btn(self, text, tip, cb):
        b = QPushButton(text)
        b.setObjectName("tBarBtn")
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(cb)
        return b

    # ---- 顶部放置（默认居中，可左右拖动后记住位置） ----
    @staticmethod
    def _pos_file():
        return os.environ.get("LABPROTECT_TEACHERBAR_POS") or os.path.join(
            os.path.expanduser("~"), ".config", "labprotect", "teacherbar_pos.json")

    def _load_center_x(self):
        try:
            with open(self._pos_file(), encoding="utf-8") as f:
                v = json.load(f).get("center_x")
                return float(v) if v is not None else None
        except Exception:
            return None

    def _save_center_x(self):
        try:
            p = self._pos_file()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"center_x": self._center_x}, f)
        except Exception:
            pass

    def _clamp_center(self, c):
        # 用整屏 geometry（不用 availableGeometry）：UKUI 顶部面板高度会把
        # availableGeometry().top() 顶到 30~48px，细黑条就离屏幕上沿很远。
        scr = QApplication.primaryScreen().geometry()
        w = max(1, self.width())
        min_c = scr.left() + w / 2.0
        max_c = scr.right() + 1 - w / 2.0
        if min_c > max_c:
            return scr.left() + scr.width() / 2.0
        return max(min_c, min(float(c), max_c))

    def _drag_to(self, center):
        try:
            scr = QApplication.primaryScreen().geometry()
            self._center_x = self._clamp_center(center)
            self.move(int(round(self._center_x - self.width() / 2.0)), scr.top())
        except Exception:
            pass

    def _place(self):
        try:
            # 整屏 geometry：scr.top() 即屏幕顶边 0，细黑条/展开工具栏都紧贴屏幕边缘
            scr = QApplication.primaryScreen().geometry()
            self.adjustSize()
            c = self._center_x
            if c is None:
                c = scr.left() + scr.width() / 2.0
            self._center_x = self._clamp_center(c)
            self.move(int(round(self._center_x - self.width() / 2.0)), scr.top())
        except Exception:
            self.move(200, 0)

    def eventFilter(self, obj, ev):
        """按住把手/机器名/空白处/小柄左右拖动工具栏（不影响功能按钮点击）。"""
        if obj in (self.body, getattr(self, "grip", None), self.dot,
                   self.name, self.sel_lb, self.tab):
            try:
                t = ev.type()
                if t == QEvent.ContextMenu:
                    self._show_bar_menu(ev.globalPos())
                    return True
                if t == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                    self._drag_pressed = True
                    self._dragging = False
                    self._drag_start_x = int(ev.globalPos().x())
                    self._drag_center0 = self.x() + self.width() / 2.0
                    try:
                        self._leave_timer.stop()
                    except Exception:
                        pass
                    return obj is not self.tab
                if t == QEvent.MouseMove and getattr(self, "_drag_pressed", False):
                    dx = int(ev.globalPos().x()) - self._drag_start_x
                    if not self._dragging:
                        if abs(dx) < 6:
                            return obj is not self.tab
                        self._dragging = True
                    self._drag_to(self._drag_center0 + dx)
                    return True
                if t == QEvent.MouseButtonRelease and getattr(self, "_drag_pressed", False):
                    self._drag_pressed = False
                    was = self._dragging
                    self._dragging = False
                    if was:
                        try:
                            self._save_center_x()
                        except Exception:
                            pass
                        try:
                            self.tab.setDown(False)
                        except Exception:
                            pass
                        return True
                    # 1.0.6：展开状态下点名称/已选台数/空白处不再弹主窗口——
                    # 老师把主窗口收起来就是为了专心用悬浮栏，误触就弹回来很干扰。
                    # 要打开主窗口：点顶部收起后的细黑条、点“返回监控视图”，或右键选“打开主窗口”。
                    return False
            except Exception:
                pass
        return super().eventFilter(obj, ev)

    def _apply_fold(self):
        self.body.setVisible(not self.folded)
        self.tab.setVisible(self.folded)
        self._place()

    def on_tab_clicked(self):
        """点顶部悬浮条小柄：展开工具栏；主窗口若收起来了同时重新打开主窗口。"""
        self.expand()
        if not self.win.isVisible():
            self._ensure_main()

    def _bar_menu(self):
        m = QMenu(self)
        m.addAction("打开主窗口", self._ensure_main)
        m.addSeparator()
        m.addAction("退出管理端…", lambda: self.win.force_quit(confirm=True))
        return m

    def _dialog_closed_grace(self, sec=4.0):
        """对话框/菜单刚关掉：立刻给一个宽限期，避免悬浮栏马上收起让按钮点不到。"""
        self._modal_seen = False
        try:
            self._leave_timer.stop()
        except Exception:
            pass
        self._modal_grace_until = time.time() + sec

    def _dialog_busy(self):
        """悬浮栏打开的非模态窗口还在显示：悬浮栏保持展开可继续点其它菜单。"""
        for d in list(getattr(self, "_bar_dlgs", []) or []):
            try:
                if d is not None and d.isVisible():
                    return True
            except Exception:
                pass
        return False

    def _close_bar_dlgs(self):
        """关掉上一个由悬浮栏菜单打开的非模态窗口（误击“文件收集”后改点别的菜单时用）。"""
        dlgs = list(getattr(self, "_bar_dlgs", []) or [])
        self._bar_dlgs = []
        for d in dlgs:
            try:
                if d is not None and d.isVisible():
                    d.reject()
            except Exception:
                pass
            try:
                if d is not None:
                    d.deleteLater()
            except Exception:
                pass

    def _track_dialog(self, d):
        """登记悬浮栏打开的非模态窗口；关掉后清掉引用并给 4 秒宽限。"""
        if d is None:
            return None
        try:
            if not d.isVisible():
                return None
        except Exception:
            return None
        lst = getattr(self, "_bar_dlgs", None)
        if lst is None:
            lst = []
            self._bar_dlgs = lst
        if d in lst:
            return d
        lst.append(d)

        def _finished(*_a):
            try:
                if d in self._bar_dlgs:
                    self._bar_dlgs.remove(d)
            except Exception:
                pass
            self._dialog_closed_grace()
            try:
                d.deleteLater()
            except Exception:
                pass

        try:
            d.finished.connect(_finished)
        except Exception:
            pass
        return d

    def _show_bar_menu(self, gpos):
        try:
            self._bar_menu().exec_(gpos)
        except Exception:
            pass
        finally:
            self._dialog_closed_grace()

    def expand(self):
        if not self.folded:
            return
        self.folded = False
        self._apply_fold()
        self.raise_()

    def collapse(self):
        if self.folded:
            return
        self.folded = True
        self._apply_fold()

    def _auto_fold(self):
        """鼠标离开后收起；弹着对话框/菜单时不收，避免把操作入口藏掉。"""
        if (self.folded or self._closing or getattr(self, "_dragging", False)
                or getattr(self, "_drag_pressed", False)):
            return
        if time.time() < getattr(self, "_modal_grace_until", 0.0):
            return
        if (QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None
                or self._dialog_busy()):
            return
        try:
            if self.frameGeometry().adjusted(-16, -10, 16, 18).contains(QCursor.pos()):
                return
        except Exception:
            pass
        self.collapse()

    def _poll_cursor(self):
        if (self._closing or getattr(self, "_dragging", False)
                or getattr(self, "_drag_pressed", False)):
            return
        try:
            scr = QApplication.primaryScreen().geometry()
            pos = QCursor.pos()
            modal = (QApplication.activeModalWidget() is not None
                     or QApplication.activePopupWidget() is not None
                     or self._dialog_busy())
            if modal:
                # 弹着对话框/菜单：保持展开，并记住“刚弹过”
                self._modal_seen = True
                self._leave_timer.stop()
                return
            if getattr(self, "_modal_seen", False):
                # 对话框/菜单刚关掉：给 4 秒宽限再自动收起。
                # 之前取消“文件收集”后 0.45 秒悬浮栏就缩成小柄，老师再点“文件分发”
                # 时按钮已经不在原处 → 现场表现为“点错后其它按钮都点不了”。
                self._modal_seen = False
                self._leave_timer.stop()
                self._modal_grace_until = time.time() + 4.0
            if self.folded:
                # 鼠标移到细黑条上（命中区放宽 12px）或屏幕最上沿对应位置 → 向下呼出
                # （工具栏被拖到左右两边后，热区跟着黑条位置走，不再固定在屏幕正中）
                kind = ""
                try:
                    if self.tab.isVisible():
                        g = self.tab.geometry()
                        tr = QRect(self.x() + g.x(), self.y() + g.y(),
                                   g.width(), g.height()).adjusted(-12, 0, 12, 12)
                        if tr.contains(pos):
                            kind = "tab"
                except Exception:
                    pass
                if not kind:
                    cx = self.x() + self.width() // 2
                    half = max(160, self.width() // 2 + 60)
                    if pos.y() <= 8 and abs(pos.x() - cx) <= half:
                        kind = "top"
                if kind:
                    self.expand()
                return
            if time.time() < getattr(self, "_modal_grace_until", 0.0):
                self._leave_timer.stop()
                return
            if self.frameGeometry().adjusted(-16, -10, 16, 18).contains(pos):
                self._leave_timer.stop()
            elif not self._leave_timer.isActive():
                self._leave_timer.start(450)
        except Exception:
            pass

    def enterEvent(self, e):
        self.expand()
        super().enterEvent(e)

    def leaveEvent(self, e):
        if (QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None
                and not self._dialog_busy()):
            self._leave_timer.start(450)
        super().leaveEvent(e)

    # ---- 状态 ----
    def tick(self):
        try:
            # 上传完成等链式打开的新窗口（主窗口挂到 _last_bar_dialog）也纳入“不收起”跟踪
            if hasattr(self.win, "_last_bar_dialog"):
                self._track_dialog(getattr(self.win, "_last_bar_dialog"))
        except Exception:
            pass
        try:
            n = len(getattr(self.win, "_checked", set()) or set())
            self.sel_lb.setText("已选 %d 台" % n)
            self.sel_lb.setToolTip("当前勾选的学生机台数（在监控视图里勾选）")
        except Exception:
            pass

    # ---- 退出全屏远程控制 / 激活主窗口 ----
    def _close_single(self):
        """关闭正在全屏显示的远程控制窗口（如果有）。"""
        d = getattr(self.win, "_single_dlg", None)
        if d is not None:
            try:
                if d.isVisible():
                    d.close()
            except Exception:
                pass
        w = QApplication.activeModalWidget()
        if w is not None and w is not self.win and type(w).__name__ == "SingleViewDialog":
            try:
                w.reject()
            except Exception:
                pass

    def _ensure_main(self):
        """从悬浮条调起主窗口：直接最大化铺满桌面（顶部不留空）并激活。"""
        self._close_single()
        win = self.win
        try:
            if not win.isVisible() or win.isMinimized():
                # 从悬浮条唤起的页面必须全屏/最大化：顶部贴屏幕顶，不留桌面空隙
                win.showMaximized()
            elif not win.isMaximized():
                # 之前是普通窗口时，也从悬浮条调起时直接铺满
                win.showMaximized()
            win.raise_()
            win.activateWindow()
        except Exception:
            pass

    # ---- 功能动作 ----
    def _main_shown(self):
        """主窗口是否正显示着（没有收起到悬浮条）。"""
        try:
            w = self.win
            return bool(w.isVisible() and not w.isMinimized())
        except Exception:
            return True

    def _present_bar_dialog(self, d):
        """悬浮栏打开的非模态窗口：主窗口收起时让它独立成顶层窗口显示到最前。

        1.0.6：主窗口收起到悬浮条后，点悬浮栏里的命令只执行命令/弹它自己的窗口，
        不能把主窗口又拉起来（老师正拿悬浮栏上课，主窗口一弹就挡住学生画面/操作）。
        对话框原本 parent=主窗口；主窗口隐藏时把它从主窗口分离并重新 show 一次，
        这样在任务栏有独立入口、不会被隐藏的父窗口带着沉下去。
        """
        if d is None:
            return None
        try:
            if not self._main_shown():
                d.setParent(None, Qt.Window)
                d.setWindowFlag(Qt.Window, True)
                d.show()
            d.raise_()
            try:
                d.activateWindow()
            except Exception:
                pass
        except Exception:
            pass
        return d

    def on_return_monitor(self):
        """回到监控画面墙：退出远程控制窗口并激活主窗口、切到监控视图。

        这是悬浮栏里唯一“主动把主窗口调出来”的命令（其余命令只执行不弹主窗口）。
        """
        self._ensure_main()
        try:
            self.win._top_goto_monitor()
        except Exception:
            pass
        self.collapse()

    def on_send_file(self):
        self._close_bar_dlgs()
        try:
            dlg = self.win.send_file(nonmodal=True)
            dlg = dlg if dlg is not None else getattr(self.win, "_last_bar_dialog", None)
            self._track_dialog(self._present_bar_dialog(dlg))
        except Exception as e:
            QMessageBox.warning(self.win, "文件分发", "打开文件分发失败：%s" % e)
        finally:
            # 上传/分发对话框取消或关闭后给宽限，能马上改点“文件收集”等
            self._dialog_closed_grace()

    def on_collect_homework(self):
        self._close_bar_dlgs()
        try:
            dlg = self.win.collect_homework(nonmodal=True)
            dlg = dlg if dlg is not None else getattr(self.win, "_last_bar_dialog", None)
            self._track_dialog(self._present_bar_dialog(dlg))
        except Exception as e:
            QMessageBox.warning(self.win, "文件收集", "打开文件收集失败：%s" % e)
        finally:
            self._dialog_closed_grace()

    def build_exam_menu(self):
        m = QMenu(self)
        m.addAction("答题卡考试", lambda: self._after_menu("exam_paper"))
        m.addAction("查看成绩", lambda: self._after_menu("exam_result"))
        m.addSeparator()
        m.addAction("共享白板", lambda: self._after_menu("whiteboard"))
        m.addAction("结束白板", lambda: self._after_menu("board_stop"))
        return m

    def build_remote_menu(self):
        m = QMenu(self)
        m.addAction("远程控制选中机器", lambda: self._after_menu("_top_remote_control"))
        m.addAction("发送消息…", lambda: self._after_menu("send_msg"))
        m.addSeparator()
        m.addAction("远程开机", lambda: self._after_menu("do_wake"))
        m.addAction("批量关机", lambda: self._after_menu("do_shutdown"))
        m.addAction("批量重启", lambda: self._after_menu("do_reboot"))
        m.addAction("一键还原", lambda: self._after_menu("do_restore"))
        m.addAction("锁屏", lambda: self._after_menu("lock_sel"))
        m.addAction("解除锁定 / 黑屏", lambda: self._after_menu("unlock_sel"))
        m.addAction("黑屏静默", lambda: self._after_menu("black_sel"))
        m.addAction("禁止发声", lambda: self._after_menu("mute_sel"))
        m.addAction("恢复声音", lambda: self._after_menu("unmute_sel"))
        m.addSeparator()
        m.addAction("键鼠同步…", lambda: self._after_menu("open_sync"))
        m.addAction("结束键鼠同步", lambda: self._after_menu("end_key_sync"))
        m.addAction("批量打开软件…", lambda: self._after_menu("launch_app"))
        m.addAction("批量打开网页…", lambda: self._after_menu("open_url"))
        m.addAction("远程关闭软件", lambda: self._after_menu("close_software_sel"))
        return m

    def _after_menu(self, fn_name):
        # 1.0.6：不再先 _ensure_main()——主窗口收起时执行命令不再把主界面弹出来。
        # 需要弹窗的命令（发消息/打开网页等）自己弹窗，由 _present_bar_dialog 保证可见。
        self._close_bar_dlgs()
        fn = getattr(self.win, fn_name, None)
        if fn is not None:
            try:
                dlg = None
                if fn_name in ("send_msg", "open_url"):
                    # 这两项弹的是可停留编辑的窗口：非模态打开，悬浮栏不锁死
                    try:
                        dlg = fn(nonmodal=True)
                    except TypeError:
                        dlg = fn()
                else:
                    dlg = fn()
                if fn_name in ("send_msg", "open_url"):
                    dlg = dlg if dlg is not None else getattr(self.win, "_last_bar_dialog", None)
                    self._track_dialog(self._present_bar_dialog(dlg))
                elif fn_name == "open_sync":
                    # 1.0.7：键鼠同步控制台也是非模态常驻窗口，主窗口收起时独立呈现
                    d = dlg if dlg is not None else getattr(self.win, "_sync", None)
                    self._present_bar_dialog(d)
            except Exception as e:
                QMessageBox.warning(self.win, "操作失败", "%s" % e)
            finally:
                self._dialog_closed_grace()

    def _popup(self, menu, btn):
        self._active_menu = menu
        try:
            menu.exec_(btn.mapToGlobal(btn.rect().bottomLeft()))
        except Exception:
            pass
        finally:
            self._active_menu = None
            self._dialog_closed_grace()

    def on_exam_menu(self):
        self._popup(self.build_exam_menu(), self.b_exam)

    def on_remote_menu(self):
        self._popup(self.build_remote_menu(), self.b_remote)

    def shutdown(self):
        self._closing = True
        try:
            self.timer.stop()
            self._cursor_timer.stop()
            self._leave_timer.stop()
        except Exception:
            pass
        self.close()

    # ---- 防止被误关（由主窗口关闭/shutdown 或系统关机/注销时才允许关闭） ----
    def closeEvent(self, e):
        if not self._closing and not _session_ending():
            e.ignore()
            return
        super().closeEvent(e)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("课堂管理端 v%s — 银河麒麟/兆芯" % APP_VER)
        # 默认给足空间，同时设置最小尺寸：小于该尺寸时控件会被压到重叠，
        # 这是之前"按钮行互相压叠、表头文字被切"的根因。
        self.resize(1280, 860)
        self.setMinimumSize(1060, 660)
        # 勾选状态由这里统一维护：之前每次刷新表格都按"在线即勾选"重写，
        # 老师好不容易挑好的机器 3 秒后就被冲掉了。
        self._checked = set()
        self._known = set()
        self._syncing = False
        self._local_tokens = set()      # 管理端所在电脑上的客户端（与学生端互斥，不参与控制）
        self._side_btns = {}            # 左侧栏按钮：标签 -> QPushButton（正在进行时深色高亮）
        self._op_lock = False           # 批量锁定进行中
        self._op_black = False          # 黑屏静默进行中
        self._op_mute = False           # 禁止发声进行中
        self._board_on = False          # 共享白板进行中
        self._live_on = False           # 学生画面转播进行中
        self._allow_close = False       # 点关闭默认收回顶部悬浮条；只有明确退出才真正关闭
        self._pen = None                # 屏幕笔窗口
        self._groups = []               # 机器分组 [{"name","tokens"}]
        self._groups_ts = 0.0
        # 这些状态必须在最早初始化：QTabWidget 一建好就会触发 resizeEvent，
        # 那时若 _cm_folded 还没定义，resizeEvent 里访问它就会抛异常，
        # 表现是整个窗口构造中途断掉、退出时 QThread 报 "Destroyed while running"。
        self._cm_folded = False
        self._cm_auto = False
        self._cm_sig = None
        # 广播线程句柄一律先置 None：以前没广播过就点「停止广播」会走
        # getattr(self._bc, ...) 的第一参数求值，直接 AttributeError 把进程带崩。
        self._bc = None
        self._bc_frames = 0
        self._bc_fps = 0.0
        self._bc_ts = time.time()

        tabs = QTabWidget()
        self.tabs = tabs
        # 用一层带底色的容器包住标签栏：否则标签右侧的空白区没有背景，
        # 在麒麟桌面上会渲染成一条黑边。
        holder = QWidget()
        holder.setObjectName("rootHolder")
        holder.setStyleSheet("#rootHolder { background: #f5f5f7; }")
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(10, 8, 10, 10)
        hl.setSpacing(0)
        # ---- 主体：左（标签页） + 右常驻快捷面板 ----
        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(8)
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(0)
        left_col.addWidget(tabs, 1)
        body_row.addLayout(left_col, 1)

        right = QWidget()
        right.setObjectName("rightDock")
        right.setFixedWidth(238)
        self.right_dock = right
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)
        r_t = QLabel("快捷控制")
        r_t.setObjectName("rightTitle")
        rv.addWidget(r_t)

        qgrid = QGridLayout()
        qgrid.setSpacing(6)

        def quick_btn(text, cb, tip, row, col):
            b = QPushButton(text)
            b.setObjectName("rightQuickBtn")
            b.setToolTip(tip)
            b.setMinimumHeight(32)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(cb)
            qgrid.addWidget(b, row, col)
            return b

        quick_btn("黑屏肃静", self.quick_black, "让学生机黑屏静默（先勾选机器）", 0, 0)
        quick_btn("解除黑屏", self.quick_unlock, "解除黑屏 / 锁屏覆盖层", 0, 1)
        quick_btn("禁用键鼠", self.input_block_sel, "禁止学生操作本机键鼠（老师远程控制仍可用）", 1, 0)
        quick_btn("解除禁用", self.input_unblock_sel, "恢复学生机键盘鼠标", 1, 1)
        quick_btn("自动连接", self.auto_select_online, "自动勾选当前所有在线机器", 2, 0)
        self.b_class_mgr = quick_btn("管理班级 ▾", self._class_menu,
                                     "导入/导出名单、分组讨论、清理离线记录", 2, 1)
        # 批量打开软件 / 推送网页：常驻右侧顶部，任何视图一眼可见
        quick_btn("打开软件", self.launch_app,
                  "让勾选的机器同时启动指定软件（窗口自动最大化；浏览器 / WPS / LibreOffice 等）", 3, 0)
        quick_btn("打开网页", self.open_url,
                  "批量打开网页：保存多条网址，选一条/多条后在勾选的学生机远程打开（浏览器窗口自动最大化）或在本教师机本地打开", 3, 1)
        rv.addLayout(qgrid)

        self.r_tabs = QTabWidget()
        self.r_tabs.setObjectName("rightTabs")
        self.r_tabs.setDocumentMode(True)

        # 事件页（原底部事件区移到右侧常驻）
        self.ev_panel = QWidget()
        self.ev_panel.setObjectName("eventPanel")
        ev = QVBoxLayout(self.ev_panel)
        ev.setContentsMargins(6, 6, 6, 6)
        ev.setSpacing(4)
        ehead = QHBoxLayout()
        ehead.setSpacing(4)
        e_t = QLabel("系统事件")
        e_t.setObjectName("cmTitle")
        ehead.addWidget(e_t)
        ehead.addStretch()
        self.ev_hide_btn = QPushButton("清空")
        self.ev_hide_btn.setObjectName("linkBtn")
        self.ev_hide_btn.setFixedHeight(22)
        self.ev_hide_btn.setCursor(Qt.PointingHandCursor)
        ehead.addWidget(self.ev_hide_btn)
        ev.addLayout(ehead)
        self.ev_text = QTextEdit()
        self.ev_text.setObjectName("evText")
        self.ev_text.setReadOnly(True)
        self.ev_text.setMinimumHeight(80)
        self.ev_text.setPlaceholderText("这里会显示机器上下线、操作下发结果与系统事件")
        self.ev_hide_btn.clicked.connect(self._clear_events)
        ev.addWidget(self.ev_text, 1)
        self.r_tabs.addTab(self.ev_panel, "事件")

        # 消息页：学生举手 / 留言
        mw = QWidget()
        ml = QVBoxLayout(mw)
        ml.setContentsMargins(6, 6, 6, 6)
        ml.setSpacing(4)
        mh = QHBoxLayout()
        mh.setSpacing(4)
        m_t = QLabel("学生留言 / 举手")
        m_t.setObjectName("cmTitle")
        mh.addWidget(m_t)
        mh.addStretch()
        b_clr = QPushButton("清空")
        b_clr.setObjectName("linkBtn")
        b_clr.setFixedHeight(22)
        b_clr.setCursor(Qt.PointingHandCursor)
        b_clr.clicked.connect(self._clear_msgs)
        mh.addWidget(b_clr)
        ml.addLayout(mh)
        self.msg_text = QTextEdit()
        self.msg_text.setObjectName("evText")
        self.msg_text.setReadOnly(True)
        self.msg_text.setPlaceholderText("学生的举手、留言会出现在这里")
        ml.addWidget(self.msg_text, 1)
        self.r_tabs.addTab(mw, "消息")

        # 班级页：原班级模型树移到这里，常驻右侧
        self.r_class_tab = QWidget()
        self.r_class_layout = QVBoxLayout(self.r_class_tab)
        self.r_class_layout.setContentsMargins(0, 0, 0, 0)
        self.r_class_layout.setSpacing(0)
        self.r_tabs.addTab(self.r_class_tab, "班级")
        self.r_tabs.currentChanged.connect(self._right_tab_changed)
        rv.addWidget(self.r_tabs, 1)

        self._msg_unread = 0
        body_row.addWidget(right, 0)
        hl.addLayout(body_row, 1)

        self.setCentralWidget(holder)

        # ======== 实时监控（默认第一屏） ========
        w0 = QWidget()
        tabs.addTab(w0, "监控视图")
        h0 = QHBoxLayout(w0)
        h0.setContentsMargins(0, 4, 0, 0)
        h0.setSpacing(8)

        # ---- 左侧常驻功能栏 ----
        # 课堂软件的常见布局是"功能在左、画面在右"，
        # 学生画面因此能占满整个右侧，50 台一屏也放得下。
        side = QWidget()
        side.setObjectName("sideBar")
        side.setFixedWidth(196)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(8)

        # 当前正在进行的操作（深色提示条 + 对应按钮深色高亮，提醒老师在干什么）
        self.side_active_lbl = QLabel("")
        self.side_active_lbl.setObjectName("sideActiveBanner")
        self.side_active_lbl.setWordWrap(True)
        self.side_active_lbl.setToolTip("左侧栏中深色高亮的按钮正在执行中；再次点击对应「停止/解除」按钮即可结束")
        self.side_active_lbl.setVisible(False)
        sv.addWidget(self.side_active_lbl)

        def side_group(title, items, cols=1, collapsed=False):
            """一个功能分组。collapsed=True 时默认收起，点标题展开。

            功能组变多后七组纵向排下来超过一屏高度，必须收起一部分——
            常用组默认展开，用到才点的组默认收起，一眼能看到关键功能。
            """
            box = QWidget()
            box.setObjectName("sideGroupBox")
            bv = QVBoxLayout(box)
            bv.setContentsMargins(9, 5, 9, 7)
            bv.setSpacing(4)

            hdr = QPushButton(title + ("   +" if collapsed else "   -"))
            hdr.setObjectName("sideGroupBtn")
            hdr.setCursor(Qt.PointingHandCursor)
            hdr.setCheckable(True)
            hdr.setChecked(not collapsed)
            bv.addWidget(hdr)

            content = QWidget()
            bv.addWidget(content)
            bv2 = QVBoxLayout(content)
            bv2.setContentsMargins(0, 0, 0, 0)
            bv2.setSpacing(4)
            content.setVisible(not collapsed)

            def _toggle(on, _c=content, _h=hdr, _t=title):
                _c.setVisible(on)
                _h.setText(_t + ("   -" if on else "   +"))
            hdr.toggled.connect(_toggle)

            bv = bv2
            if cols <= 1:
                for label, cb, tip in items:
                    b = QPushButton(label)
                    b.setObjectName("sideBtn")
                    b.setMinimumHeight(30)
                    b.setCursor(Qt.PointingHandCursor)
                    b.setToolTip(tip)
                    b.clicked.connect(cb)
                    self._side_btns[label] = b
                    bv.addWidget(b)
            else:
                # 两列排布：像"全选/全不选/反选/更多功能"这种短按钮，
                # 单列要占四行高度，两列两行就够，给下面的功能组腾空间
                for i in range(0, len(items), cols):
                    row = QHBoxLayout()
                    row.setSpacing(4)
                    for label, cb, tip in items[i:i + cols]:
                        b = QPushButton(label)
                        b.setObjectName("sideBtn")
                        b.setMinimumHeight(30)
                        b.setCursor(Qt.PointingHandCursor)
                        b.setToolTip(tip)
                        b.clicked.connect(cb)
                        self._side_btns[label] = b
                        row.addWidget(b)
                    bv.addLayout(row)
            sv.addWidget(box)

        side_group("教学演示", [
            ("广播本机屏幕", self.bc_start, "把老师屏幕投给勾选的学生机"),
            ("停止广播", self.bc_stop, "结束本机屏幕广播"),
            ("转播学生画面", self.live_start, "只勾 1 台：把那个学生的操作播给全班"),
            ("停止转播", self.live_stop, "结束学生画面转播"),
            ("放大大图", self.live_view, "放大查看勾选那台的实时画面，并可直接用鼠标键盘远程控制"),
            ("屏幕笔批注", self.open_screenpen, "在整屏上画圈标注，广播时学生能看到"),
            ("监控画面墙", self._top_goto_monitor, "切回监控视图：看全班实时画面，双击画面进入远程控制"),
            ("键鼠同步", self.open_sync, "开始后：教师机鼠标移动/点击/滚轮/键盘打字实时同步到勾选的学生机（学生机键鼠暂时锁定）；同步窗口自动收回，结束请用「远程命令 → 结束键鼠同步」"),
        ])
        side_group("课堂管理", [
            ("批量锁定", self.lock_sel, "锁定勾选机器的屏幕与键鼠"),
            ("解除锁定", self.unlock_sel, "解除锁定或黑屏（两者共用一个覆盖层）"),
            ("黑屏静默", self.black_sel, "让学生机黑屏但可继续听讲（不锁键鼠）"),
            ("禁止发声", self.mute_sel, "静音勾选的机器，防止戴耳机听歌"),
            ("恢复声音", self.unmute_sel, "取消静音"),
            ("发送消息", self.send_msg, "给学生机弹一条文字提示"),
        ])
        side_group("系统操作", [
            ("远程开机", self.do_wake, "网络唤醒（WoL）勾选的机器（需 BIOS/网卡开启 WoL 且为软关机状态）"),
            ("批量关机", self.do_shutdown, "关闭勾选的机器"),
            ("批量重启", self.do_reboot, "重启勾选的机器"),
            ("一键解冻", self.do_unfreeze, "一键解冻（解除冻结）：学生机立即重启，之后不再自动还原（装软件/维护用）；装完重新点「一键冻结」"),
            ("一键冻结", self.do_freeze, "锁定当前状态，重启后自动恢复"),
        ])
        # 装机/装软件单独一组：开学装机、临时加装软件都在这儿，
        # 之前收进「更多」菜单，老师反馈"功能不见了"。
        side_group("安装与更新", [
            ("批量安装软件", self.goto_install,
             "上传 deb 或按包名安装到勾选的机器（装完自动存还原点）"),
            ("批量更新软件", self.goto_update,
             "把已装软件升到软件源最新版，或做一次系统整体更新"),
            ("批量卸载软件", self.goto_remove,
             "从勾选的机器上卸载指定软件包"),
        ])
        side_group("选择", [
            ("全选", lambda: self.wall.select_all(True), "勾选当前功能室的全部机器"),
            ("全不选", lambda: self.wall.select_all(False), "取消全部勾选"),
            ("反选", self.wall_invert, "已勾选的取消、未勾选的勾上"),
            ("更多", self.goto_machines, "切到机器管理页：文件分发、USB、IP 配置等"),
        ], cols=2)
        side_group("考试与白板", [
            ("答题卡考试", self.exam_paper, "编辑试卷（选择/判断/填空问答）并下发，客观题自动判分"),
            ("查看成绩", self.exam_result, "看交卷情况、得分与逐题对错"),
            ("共享白板", self.whiteboard, "老师画，学生机全屏同步；不锁键鼠"),
            ("结束白板", self.board_stop, "关闭学生端的白板窗口"),
        ])
        side_group("课堂互动", [
            ("发起签到", self.do_signin, "学生端弹出签到窗口，点了就算到课"),
            ("课堂调查", self.do_survey, "发一道选择题，实时看各选项人数"),
            ("抢答竞赛", self.do_quiz, "学生端出现抢答按钮，按抢答先后排名"),
            ("分组讨论", self.make_groups, "把勾选机器均分成若干小组，按组批量操作"),
            ("查看结果", self.show_interact_result, "查看签到名单 / 调查统计 / 抢答排名"),
        ])
        side_group("课堂管控", [
            ("打开软件", self.launch_app, "让勾选的机器同时启动指定软件，打开的窗口自动最大化（浏览器 / WPS / LibreOffice 等）"),
            ("打开网页", self.open_url, "批量打开网页：可保存多条网址，选择后在勾选的学生机远程打开（浏览器窗口自动最大化）或本地打开"),
            ("关闭软件", self.close_software_sel, "关闭勾选机器上正在运行的软件（系统桌面和本软件不受影响）"),
            ("网页限制", self.web_block, "禁止访问指定网站（写 hosts，不影响其它网络功能）"),
            ("程序限制", self.app_block, "禁止运行指定程序（每 3 秒清理运行中的进程）"),
            ("网络影院", self.cinema, "把视频推给勾选的机器并全屏播放"),
            ("文件分发", self.send_file, "选文件下发给勾选的学生机"),
            ("文件收集", self.collect_homework, "让学生端弹出提交窗口，勾选文件上传到教师机"),
            ("禁止学生消息", lambda: self.student_msg_switch(False), "学生端“消息”按钮置灰，不能给老师发消息"),
            ("允许学生消息", lambda: self.student_msg_switch(True), "恢复学生端消息功能"),
        ], cols=2)
        sv.addStretch()

        # 功能组变多后，小窗口下左栏会超出高度，套滚动区避免挤掉下面的内容
        side_scroll = QScrollArea()
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QScrollArea.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side_scroll.setFixedWidth(202)
        side_scroll.setWidget(side)
        self._side_scroll = side_scroll
        h0.addWidget(side_scroll)

        self.wall = MonitorWall()
        self.wall.selection_changed.connect(self._wall_toggled)
        self.wall.enlarge.connect(self.show_single)
        self.wall.quick.connect(self._tile_action)
        self.wall.group_changed.connect(self._on_wall_group_changed)
        self.wall.make_group.connect(self.create_group)
        self.wall.manage_groups.connect(self.manage_groups)
        h0.addWidget(self.wall, 1)

        # ---- 班级模型：主界面右侧的班级树（功能室 → 学生） ----
        # 画面墙是"看"，这里是"找"：一个班里 50 台时，用树按功能室快速定位某台。
        self.cm_panel = QWidget()
        self._cm_embedded = True
        cm = self.cm_panel
        cm.setObjectName("classModel")
        cv = QVBoxLayout(cm)
        cv.setContentsMargins(8, 6, 8, 8)
        cv.setSpacing(6)
        cm_head = QHBoxLayout()
        cm_head.setSpacing(4)
        self.cm_title = QLabel("班级模型")
        self.cm_title.setObjectName("cmTitle")
        cm_head.addWidget(self.cm_title, 1)
        self.cm_toggle = QPushButton("»")
        self.cm_toggle.setObjectName("cmToggle")
        self.cm_toggle.setFixedSize(20, 20)
        self.cm_toggle.setCursor(Qt.PointingHandCursor)
        self.cm_toggle.setToolTip("收起班级模型")
        self.cm_toggle.clicked.connect(self.toggle_class_model)
        self.cm_toggle.setVisible(False)
        cm_head.addWidget(self.cm_toggle)
        cv.addLayout(cm_head)
        self.cm_tree = QTreeWidget()
        self.cm_tree.setObjectName("cmTree")
        self.cm_tree.setHeaderHidden(True)
        self.cm_tree.setIndentation(12)
        self.cm_tree.setToolTip("按功能室分组的机器树，双击某台可放大大图")
        self.cm_tree.itemDoubleClicked.connect(self._cm_double)
        cv.addWidget(self.cm_tree, 1)
        self.r_class_layout.addWidget(cm)

        # ======== 机器管理 ========
        w = QWidget()
        tabs.addTab(w, "报告视图")
        v = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("功能室:"))
        self.room_filter = QComboBox()
        self.room_filter.currentTextChanged.connect(lambda _: self.refresh())
        top.addWidget(self.room_filter)
        top.addStretch()
        self.grp_btn = QPushButton("分组讨论")
        self.grp_btn.setMinimumHeight(28)
        self.grp_btn.setCursor(Qt.PointingHandCursor)
        self.grp_btn.setToolTip("把勾选的机器分成若干小组，便于按组批量操作")
        self.grp_btn.clicked.connect(self.make_groups)
        top.addWidget(self.grp_btn)
        self.roster_imp = QPushButton("导入名单")
        self.roster_imp.setMinimumHeight(28)
        self.roster_imp.setCursor(Qt.PointingHandCursor)
        self.roster_imp.setToolTip("按主机名批量设置功能室与备注（CSV，可用 Excel 编辑）")
        self.roster_imp.clicked.connect(self.import_roster)
        top.addWidget(self.roster_imp)
        self.roster_exp = QPushButton("导出名单")
        self.roster_exp.setMinimumHeight(28)
        self.roster_exp.setCursor(Qt.PointingHandCursor)
        self.roster_exp.setToolTip("把当前机器清单导出成 CSV")
        self.roster_exp.clicked.connect(self.export_roster)
        top.addWidget(self.roster_exp)
        self.clean_btn = QPushButton("清理离线记录")
        self.clean_btn.setMinimumHeight(28)
        self.clean_btn.setCursor(Qt.PointingHandCursor)
        self.clean_btn.setToolTip(
            "谨慎操作：只建议清理已换机/报废/重装留下的旧记录。\n"
            "学生机只是关机/休眠也会显示离线/休眠中，误删会让该生暂时脱离管理（需下次开机重新注册，备注/分组可能丢失）。\n"
            "默认只清理离线超过 7 天的机器，清理前会再次确认。")
        self.clean_btn.clicked.connect(self.do_clean_offline)
        top.addWidget(self.clean_btn)
        v.addLayout(top)

        self.table = CheckTableWidget(0, TABLE_COLS)
        self.check_header = CheckHeaderView(self.table)
        self.table.setHorizontalHeader(self.check_header)
        self.table.setHorizontalHeaderLabels(
            ["", "机器名", "IP", "MAC", "功能室", "系统", "状态", "冻结",
             "锁屏", "USB", "内存", "硬盘", "带宽/网速", "备注"])
        self.check_header.setToolTip(
            "全选 / 取消全选当前列表（半选=只勾了部分）；也可在“选择”列按住鼠标拖动批量勾选")
        self.check_header.toggle_all.connect(self.toggle_all_checked)
        # 逐列定宽 + 给每列最小宽度，窗口变窄时出现横向滚动条，
        # 而不是把表头文字挤成"机""IP"这种残缺样子。
        # 第 0 列只有全选/行勾选框（表头文字去掉、列宽缩到 36），不再留一块没用的空白。
        self.table.setStyleSheet("QTableWidget { font-size: 12px; }")
        _cols = [34, 90, 98, 130, 60, 92, 48, 62, 62, 62, 116, 96, 110, 80]
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.verticalHeader().setVisible(False)
        hh = self.check_header
        hh.setMinimumSectionSize(36)
        hh.setStretchLastSection(True)
        for _i, _w in enumerate(_cols):
            self.table.setColumnWidth(_i, _w)
            hh.setSectionResizeMode(_i, QHeaderView.Interactive)
        hh.setSectionResizeMode(COL_NOTE, QHeaderView.Stretch)
        self.table.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
        self.table.setWordWrap(False)
        self.table.itemChanged.connect(self._on_table_item_changed)
        v.addWidget(self.table, 1)

        # 操作按钮区：整体固定高度 + 每个按钮最小高度。
        # 不做这两点时，窗口一变小 Qt 就会压缩按钮高度，导致上下两行文字压在一起
        # （也就是之前截图上"按钮行重叠、文字被切"的原因）。
        btnbar = QWidget()
        btnv = QVBoxLayout(btnbar)
        btnv.setContentsMargins(0, 2, 0, 0)
        btnv.setSpacing(6)

        def add_row(items):
            row = QHBoxLayout()
            row.setSpacing(6)
            for item in items:
                label, cb = item[0], item[1]
                tip = item[2] if len(item) >= 3 else ""
                b = QPushButton(label)
                b.setMinimumHeight(34)
                b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                b.setCursor(Qt.PointingHandCursor)
                if tip:
                    b.setToolTip(tip)
                b.clicked.connect(cb)
                row.addWidget(b)
            btnv.addLayout(row)

        add_row([("一键冻结", self.do_freeze), ("解冻", self.do_unfreeze),
                 ("一键还原", self.do_restore), ("全部锁屏", self.lock_sel),
                 ("解除锁屏", self.unlock_sel)])
        add_row([("批量开机", self.do_wake), ("批量关机", self.do_shutdown),
                 ("批量重启", self.do_reboot), ("禁用USB存储", self.usb_off),
                 ("启用USB存储", self.usb_on), ("发消息", self.send_msg),
                 ("文件分发", self.send_file), ("设置分组", self.set_room)])
        add_row([("监控终端", self.monitor), ("键鼠同步", self.open_sync),
                 ("网页限制", self.web_block), ("程序限制", self.app_block),
                 ("网络影院", self.cinema), ("考试模式", self.exam_on)])
        # 画面广播：教师自己讲 / 把某个同学的操作过程播给全班
        add_row([("广播本机屏幕", self.bc_start), ("停止广播", self.bc_stop),
                 ("转播此机画面", self.live_start), ("停止转播", self.live_stop),
                 ("预览画面", self.preview_shown)])
        add_row([("退出考试", self.exam_off),
                 ("打开软件", self.launch_app), ("打开网页", self.open_url),
                 ("收作业", self.collect_homework), ("查看作业", self.view_homework)])
        add_row([
            ("资产采集", self.assets_collect,
             "采集勾选学生机的硬件/系统/网络/软件清单，稍后在「资产管理」查看"),
            ("资产管理", self.assets_view,
             "查看每台学生机上报的完整资产信息（CPU/内存/磁盘/显卡/网卡/系统/软件等）"),
            ("IP配置", self.ip_cfg,
             "远程配置学生机 IP：多数机房保持 DHCP 自动获取即可；需要固定 IP 时按起始 IP 逐台递增分配不同地址，不会冲突"),
            ("还原点", self.baselines,
             "查看/恢复到历史还原点，或清空还原点释放磁盘（弹窗内有详细操作说明）"),
            ("创建还原点", self.make_bp,
             "把勾选学生机当前状态另存为新还原点，不改变冻结状态；会占用一份磁盘空间，只想清除改动请用「一键冻结」"),
            ("安装模式(解冻+装)", self.demo_mode,
             "安装软件/批量装机时用：先解冻并重启学生机，装完后必须重新勾选机器点「一键冻结」保存为新还原点"),
        ])
        btnbar.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        v.addWidget(btnbar, 0)

        # ======== 策略 / 文件提交 / 答题卡 / 抢答 / 白板 ========
        self._build_extra_views(tabs)
        tabs.currentChanged.connect(self._on_view_changed)

        # ======== 批量装机 ========
        w2 = QWidget()
        tabs.addTab(w2, "批量装机")
        v2 = QVBoxLayout(w2)
        v2.setContentsMargins(0, 0, 0, 0)
        v2.setSpacing(10)

        # 概览条：一眼看到"要装给谁、有多少包、上次干了什么"
        self.inst_kpi = {}
        kbox, self.inst_kpi = kpi_row([
            ("sel", KpiCard("目标机器", "0 台", "在监控视图勾选后回来", "#2E7CF6")),
            ("pkgs", KpiCard("已上传安装包", "0 个", "deb 与分发包", "#1D2129")),
            ("last", KpiCard("上次操作", "—", "装/更新/卸载都在事件区留痕", "#FF7D00")),
            ("safe", KpiCard("还原点保护", "自动", "装完自动存还原点，重启不丢", "#00A65A")),
        ])
        v2.addWidget(kbox)

        note = QLabel("装/更新/卸载后会自动保存为新还原点，学生机重启后软件依然在，不会被还原清掉。"
                      "每一步都需要管理密码二次确认。")
        note.setWordWrap(True)
        note.setObjectName("auditTip")
        v2.addWidget(note)

        # ---- ① 批量安装 ----
        p1, b1v = panel("① 批量安装新软件", "离线 deb 最稳；能上网也可按包名在线装")
        r1 = QHBoxLayout()
        r1.setSpacing(8)
        self.btn_upload = QPushButton("上传 deb 包…")
        self.btn_upload.setCursor(Qt.PointingHandCursor)
        self.btn_upload.clicked.connect(lambda: self.upload("pkg"))
        r1.addWidget(self.btn_upload)
        r1.addWidget(QLabel("或选已上传的包"))
        self.pkg_combo = QComboBox()
        self.pkg_combo.setMinimumWidth(260)
        self.pkg_combo.setMaximumWidth(420)
        r1.addWidget(self.pkg_combo)
        r1.addStretch()
        ib = QPushButton("装到选中机器")
        ib.setObjectName("primaryBtn")
        ib.setCursor(Qt.PointingHandCursor)
        ib.clicked.connect(self.install_pkg)
        r1.addWidget(ib)
        b1v.addLayout(r1)
        r2 = QHBoxLayout()
        r2.setSpacing(8)
        r2.addWidget(QLabel("在线安装"))
        self.apt_edit = QLineEdit()
        self.apt_edit.setPlaceholderText("包名空格隔开，如: vlc gimp chromium")
        r2.addWidget(self.apt_edit, 1)
        ab = QPushButton("apt 批量安装")
        ab.setCursor(Qt.PointingHandCursor)
        ab.clicked.connect(self.install_apt)
        r2.addWidget(ab)
        b1v.addLayout(r2)
        v2.addWidget(p1)

        # ---- ② 批量更新 ----
        p2, b2v = panel("② 批量更新已装软件", "升到软件源最新版")
        r3 = QHBoxLayout()
        r3.setSpacing(8)
        self.upg_edit = QLineEdit()
        self.upg_edit.setPlaceholderText("要更新的包名，空格隔开，如: vlc chromium firefox")
        r3.addWidget(self.upg_edit, 1)
        ub = QPushButton("批量更新")
        ub.setCursor(Qt.PointingHandCursor)
        ub.clicked.connect(self.upgrade)
        r3.addWidget(ub)
        b2v.addLayout(r3)
        v2.addWidget(p2)

        # ---- ③ 批量卸载 ----
        p3, b3v = panel("③ 批量卸载软件", "误卸系统组件会麻烦，注意包名")
        r4 = QHBoxLayout()
        r4.setSpacing(8)
        self.rm_edit = QLineEdit()
        self.rm_edit.setPlaceholderText("要卸载的包名，空格隔开，如: vlc gimp")
        r4.addWidget(self.rm_edit, 1)
        rb = QPushButton("批量卸载")
        rb.setObjectName("dangerBtn")
        rb.setCursor(Qt.PointingHandCursor)
        rb.clicked.connect(self.uninstall)
        r4.addWidget(rb)
        b3v.addLayout(r4)
        v2.addWidget(p3)

        # ---- ④ 系统整体更新 ----
        p4, b4v = panel("④ 系统整体更新", "升级系统所有包，完成后机器自动重启")
        r5 = QHBoxLayout()
        r5.setSpacing(8)
        self.upd_chk = QCheckBox("同时更新系统版本 (apt dist-upgrade)")
        r5.addWidget(self.upd_chk)
        r5.addStretch()
        sb2 = QPushButton("向选中机器批量更新系统")
        sb2.setCursor(Qt.PointingHandCursor)
        sb2.clicked.connect(self.system_update)
        r5.addWidget(sb2)
        b4v.addLayout(r5)
        v2.addWidget(p4)

        # ---- 撤场 ----
        p5, b5v = panel("撤场：卸载学生端本身", "机房搬迁或换系统时才用")
        r6 = QHBoxLayout()
        r6.setSpacing(8)
        cb2 = QPushButton("远程卸载选中机器上的还原客户端")
        cb2.setObjectName("dangerBtn")
        cb2.setCursor(Qt.PointingHandCursor)
        cb2.clicked.connect(self.uninstall_client)
        r6.addWidget(cb2)
        r6.addWidget(QLabel("学生机本地卸载同样需要管理密码：sudo labprotect-uninstall"))
        r6.addStretch()
        b5v.addLayout(r6)
        v2.addWidget(p5)

        v2.addStretch()

        # ======== 定时任务 ========
        w3 = QWidget()
        tabs.addTab(w3, "定时还原")
        v3 = QVBoxLayout(w3)
        g3 = QGroupBox("添加定时任务")
        gf = QFormLayout(g3)
        self.sched_time = QTimeEdit(QTime(22, 0))
        self.sched_time.setDisplayFormat("HH:mm")
        self.sched_days = QHBoxLayout()
        self.sched_days.setContentsMargins(0, 0, 0, 0)
        self.sched_days.setSpacing(16)
        self.day_checks = []
        for name, i in [("一", 0), ("二", 1), ("三", 2), ("四", 3), ("五", 4), ("六", 5), ("日", 6)]:
            c = QCheckBox(name)
            c.setMinimumWidth(42)
            self.day_checks.append(c)
            self.sched_days.addWidget(c)
        self.sched_days.addStretch()   # 不加会在整行被拉开，七个框散得到处都是
        dayw = QWidget()
        dayw.setLayout(self.sched_days)
        self.sched_room = QComboBox()
        self.sched_room.addItem("*")
        self.sched_action = QComboBox()
        for label, act in [("还原并重启", "restore"), ("关机", "shutdown"), ("锁屏", "lock_screen")]:
            self.sched_action.addItem(label, act)
        addb = QPushButton("添加定时任务")
        addb.clicked.connect(self.add_schedule)
        gf.addRow("时间:", self.sched_time)
        gf.addRow("星期:", dayw)
        gf.addRow("范围(功能室,*=全部):", self.sched_room)
        gf.addRow("动作:", self.sched_action)
        gf.addRow("", addb)
        v3.addWidget(g3)
        self.sched_table = QTableWidget(0, 5)
        self.sched_table.setHorizontalHeaderLabels(["时间", "星期", "范围", "动作", ""])
        self.sched_table.verticalHeader().setVisible(False)
        for _i, _w in enumerate((100, 190, 140, 140)):
            self.sched_table.setColumnWidth(_i, _w)
        self.sched_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        v3.addWidget(self.sched_table)

        # ======== 日志 ========
        # 之前这里只有一个 QPlainTextEdit，而且从来没有被填过 ——
        # 老师点进来只看到一片空白，以为"运行日志没记录"。
        # 现在接上 /api/logs（系统事件）与 /api/audit（安全审计），带筛选和搜索。
        w4 = QWidget()
        tabs.addTab(w4, "运行日志")
        v4 = QVBoxLayout(w4)
        v4.setContentsMargins(0, 0, 0, 0)
        v4.setSpacing(8)

        self.log_kpi = {}
        kbox, self.log_kpi = kpi_row([
            ("total", KpiCard("日志条数", "0", "最近 300 条系统事件", "#2E7CF6")),
            ("fail", KpiCard("其中失败", "0", "下发失败/鉴权拒绝等", "#D93026")),
            ("last", KpiCard("最近一条", "—", "最新事件时间", "#1D2129")),
            ("auto", KpiCard("自动刷新", "10 秒", "进入本页时启动", "#00A65A")),
        ])
        v4.addWidget(kbox)

        lbar = QHBoxLayout()
        lbar.setSpacing(8)
        lbar.addWidget(QLabel("范围"))
        self.log_scope = QComboBox()
        self.log_scope.addItems(["系统事件 + 安全审计", "只看系统事件", "只看安全审计"])
        self.log_scope.currentIndexChanged.connect(lambda _i: self.refresh_logs())
        lbar.addWidget(self.log_scope)
        lbar.addWidget(QLabel("只看"))
        self.log_level = QComboBox()
        self.log_level.addItems(["全部", "仅失败/异常", "仅成功类"])
        self.log_level.currentIndexChanged.connect(lambda _i: self.refresh_logs())
        lbar.addWidget(self.log_level)
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("搜索关键词，如 机器名 / 操作名")
        self.log_search.setClearButtonEnabled(True)
        self.log_search.textChanged.connect(lambda _t: self.refresh_logs())
        lbar.addWidget(self.log_search, 1)
        b = QPushButton("刷新")
        b.clicked.connect(self.refresh_logs)
        lbar.addWidget(b)
        b = QPushButton("导出")
        b.clicked.connect(self.export_logs)
        lbar.addWidget(b)
        b = QPushButton("清屏")
        b.setToolTip("只清空当前显示，不动服务器上的记录")
        b.clicked.connect(lambda: self.log_table.setRowCount(0))
        lbar.addWidget(b)
        v4.addLayout(lbar)

        self.log_table = QTableWidget(0, 3)
        self.log_table.setHorizontalHeaderLabels(["时间", "类别", "内容"])
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.log_table.setAlternatingRowColors(True)
        self.log_table.setSelectionBehavior(QTableWidget.SelectRows)
        lh = self.log_table.horizontalHeader()
        lh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        lh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        lh.setSectionResizeMode(2, QHeaderView.Stretch)
        self.log_table.setColumnWidth(1, 90)
        v4.addWidget(self.log_table, 1)

        self.log_stat = QLabel("正在加载…")
        self.log_stat.setObjectName("auditTip")
        v4.addWidget(self.log_stat)

        # 供别处兼容：以前用 log_view.appendPlainText 的地方改为写日志表
        self.log_view = self.log_table

        # ======== 安全审计 ========
        w6 = QWidget()
        tabs.addTab(w6, "安全审计")
        v6 = QVBoxLayout(w6)
        tip = QLabel("记录所有登录、鉴权失败、高危操作、非法请求。"
                     "「本机」= 管理端界面自己的操作；学生机或其他人访问会显示真实 IP。")
        tip.setObjectName("auditTip")
        v6.addWidget(tip)
        self.audit_table = QTableWidget(0, 4)
        self.audit_table.setHorizontalHeaderLabels(["时间", "来源", "事件", "详情"])
        self.audit_table.setColumnWidth(0, 150)
        self.audit_table.setColumnWidth(1, 130)
        self.audit_table.setColumnWidth(2, 160)
        self.audit_table.setColumnWidth(3, 420)
        # 行号列在麒麟主题下会渲染成一个黑方块（就是截图左上那个），直接隐藏
        self.audit_table.verticalHeader().setVisible(False)
        self.audit_table.setCornerButtonEnabled(False)
        v6.addWidget(self.audit_table)
        hb6 = QHBoxLayout()
        b6 = QPushButton("刷新审计日志")
        b6.clicked.connect(self.refresh_audit)
        hb6.addWidget(b6)
        hb6.addStretch()
        v6.addLayout(hb6)

        # ======== 设置 ========
        # 设置页内容较多：套一层滚动区，窗口压到最小高度时也不会互相叠压
        w5_host = QWidget()
        tabs.addTab(w5_host, "设置")
        v5_host = QVBoxLayout(w5_host)
        v5_host.setContentsMargins(0, 0, 0, 0)
        scroll5 = QScrollArea()
        scroll5.setWidgetResizable(True)
        scroll5.setFrameShape(QScrollArea.NoFrame)
        w5 = QWidget()
        scroll5.setWidget(w5)
        v5_host.addWidget(scroll5)
        v5 = QVBoxLayout(w5)
        v5.setContentsMargins(12, 10, 12, 10)
        g5 = QGroupBox("修改管理员密码")
        f5 = QFormLayout(g5)
        self.old_pw = QLineEdit(); self.old_pw.setEchoMode(QLineEdit.Password)
        self.new_pw = QLineEdit(); self.new_pw.setEchoMode(QLineEdit.Password)
        self.new_pw2 = QLineEdit(); self.new_pw2.setEchoMode(QLineEdit.Password)
        f5.addRow("原密码:", self.old_pw)
        f5.addRow("新密码:", self.new_pw)
        f5.addRow("确认新密码:", self.new_pw2)
        b5 = QPushButton("修改密码")
        b5.clicked.connect(self.change_pw)
        f5.addRow("", b5)

        g6 = QGroupBox("客户端安装密钥（学生机注册需此密钥）")
        f6 = QFormLayout(g6)
        self.secret_edit = QLineEdit()
        self.secret_edit.setReadOnly(True)
        f6.addRow("当前密钥:", self.secret_edit)
        hb6b = QHBoxLayout()
        b_show = QPushButton("显示")
        b_show.clicked.connect(self.load_secret)
        b_copy = QPushButton("复制")
        b_copy.clicked.connect(lambda: QApplication.clipboard().setText(self.secret_edit.text()))
        b_reset = QPushButton("重置密钥（所有机器需重装）")
        b_reset.clicked.connect(self.reset_secret)
        hb6b.addWidget(b_show); hb6b.addWidget(b_copy); hb6b.addWidget(b_reset)
        f6.addRow("", hb6b)
        v5.addWidget(g6)
        v5.addWidget(g5)
        v5.addWidget(QLabel(
            "安全说明：\n"
            "1. 客户端 agent 以 root systemd 服务常驻，学生普通账户无法停止/修改；\n"
            "2. 解冻、还原、关机等危险操作均需管理员密码二次确认；\n"
            "3. 通信服务端口建议用防火墙只放行教师机网段。\n"))
        hb_lic = QHBoxLayout()
        b_lic = QPushButton("查看《软件使用许可及免责协议》")
        b_lic.setToolTip("查看软件使用许可（保护协议）与使用须知/免责说明全文")
        b_lic.clicked.connect(lambda: show_license_dialog(self))
        hb_lic.addWidget(b_lic)
        b_tp = QPushButton("查看开源组件与许可声明")
        b_tp.setToolTip("查看随包附带的第三方开源组件清单、许可证与版权声明")
        b_tp.clicked.connect(lambda: show_third_party_dialog(self))
        hb_lic.addWidget(b_tp)
        b_about = QPushButton("关于本软件")
        b_about.setToolTip("查看版本、开发者吴丁丁及联系方式、开源许可")
        b_about.clicked.connect(lambda: show_about_dialog(self))
        hb_lic.addWidget(b_about)
        hb_lic.addStretch()
        v5.addLayout(hb_lic)
        # 客户端部署：地址与免密接入开关，装完客户端 deb 自动生效
        g7 = QGroupBox("客户端部署（学生机装完客户端包会自动找过来，无需手填）")
        f7 = QFormLayout(g7)
        # 本机地址：只读显示，多网卡（有线+无线）时右侧「选择网卡」可切换
        self._net_ips = []
        self.net_addr = QLineEdit()
        self.net_addr.setReadOnly(True)
        self.net_url_lb = QLabel("—")
        self.net_url_lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.net_iface_btn = QPushButton("选择网卡")
        self.net_iface_btn.setMinimumHeight(30)
        self.net_iface_btn.setVisible(False)
        self.net_iface_btn.clicked.connect(self.pick_iface)
        row_addr = QHBoxLayout()
        row_addr.setContentsMargins(0, 0, 0, 0)
        row_addr.addWidget(self.net_addr, 1)
        row_addr.addWidget(self.net_iface_btn)
        self.room_default = QLineEdit()
        self.room_default.setPlaceholderText("机房1")
        self.auto_install_cb = QCheckBox("允许学生机免密码自动接入（部署完成后可关闭）")
        self.auto_install_cb.setChecked(True)
        self.auto_install_cb.stateChanged.connect(self.save_auto_install)
        f7.addRow("本机地址:", row_addr)
        f7.addRow("学生机连:", self.net_url_lb)
        f7.addRow("默认功能室:", self.room_default)
        f7.addRow("", self.auto_install_cb)
        hb7 = QHBoxLayout()
        b_refresh_net = QPushButton("刷新")
        b_refresh_net.clicked.connect(self.load_net_info)
        b_copy_net = QPushButton("复制内部安装命令")
        b_copy_net.clicked.connect(self.copy_install_cmd)
        hb7.addWidget(b_refresh_net)
        hb7.addWidget(b_copy_net)
        f7.addRow("", hb7)
        v5.addWidget(g7)
        v5.addWidget(QLabel(
            "客户端部署说明：\n"
            "1. 把「课堂客户端」deb 拷到学生机双击安装即可，地址与密钥已自动获取；\n"
            "2. 「允许免密码自动接入」只对校园内网生效，学生机无需输入管理密码；\n"
            "3. 全部机器部署完成后建议关闭此开关，防止外来电脑自行注册。\n"))
        fold_tip = QLabel(
            "退出说明：点窗口右上角关闭不会退出程序 —— 主窗口会收回到屏幕顶部的悬浮条，\n"
            "继续管控学生机；点顶部悬浮条即可重新打开主窗口。需要彻底退出请点下面的「退出管理端」。")
        fold_tip.setObjectName("hintCard")
        fold_tip.setWordWrap(True)
        v5.addWidget(fold_tip)
        hb_exit = QHBoxLayout()
        b_exit = QPushButton("退出管理端")
        b_exit.setObjectName("dangerBtn")
        b_exit.setToolTip("彻底退出课堂管理端；教学期间建议只点关闭，收回到顶部悬浮条继续运行")
        b_exit.clicked.connect(lambda: self.force_quit(confirm=True))
        hb_exit.addWidget(b_exit)
        hb_exit.addStretch()
        v5.addLayout(hb_exit)
        v5.addStretch()

        self.load_timer = QTimer()
        self.load_timer.timeout.connect(self.refresh)
        self.load_timer.start(3000)
        self.sched_timer = QTimer()
        self.sched_timer.timeout.connect(self.check_schedules)
        self.sched_timer.start(20000)
        self._fired = {}
        self.load_net_info()
        self.refresh()
        self.refresh_combos()
        self.refresh_audit()
        self.audit_timer = QTimer()
        self.audit_timer.timeout.connect(self.refresh_audit)
        self.audit_timer.start(10000)
        # 画面墙独立节拍：比机器列表快（1.2 秒），只在监控页可见时发请求
        self.wall_timer = QTimer()
        self.wall_timer.timeout.connect(self.wall.frames_tick)
        self.wall_timer.start(WALL_TICK_MS)
        # ---- 顶部标签收敛：常用 7 视图 + 设置留在标签栏 ----
        # 12 个标签在 1366 屏上会挤成一团，且教学视图与运维功能混在一起没有层次。
        # 运维四项收进右上角"更多"，需要时再展开，切走自动收起。
        # 批量装机不在收起的名单里：装/更新/卸载软件是开学季高频操作，
        # 之前跟着运维四项一起收进「更多」，老师反馈"功能不见了"。
        self._extra_tabs = {}
        for _i in range(tabs.count()):
            if tabs.tabText(_i) == "批量装机":
                self.install_idx = _i
                break
        for _nm in ("定时还原", "运行日志", "安全审计"):
            for _i in range(tabs.count()):
                if tabs.tabText(_i) == _nm:
                    self._extra_tabs[_nm] = _i
                    tabs.setTabVisible(_i, False)
                    break
        self._more_btn = QPushButton("更多")
        self._more_btn.setObjectName("moreBtn")
        self._more_btn.setCursor(Qt.PointingHandCursor)
        self._more_btn.setMinimumHeight(26)
        self._more_btn.setToolTip("批量装机 / 定时还原 / 运行日志 / 安全审计 / 关于本软件")
        self._more_btn.clicked.connect(self._show_more_menu)
        tabs.setCornerWidget(self._more_btn, Qt.TopRightCorner)

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.setCurrentIndex(0)     # 默认进来就是监控视图

        # ---- 状态栏 ----
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.sb_conn = QLabel("● 已连接管理服务")
        self.sb_conn.setObjectName("sbConn")
        sb.addWidget(self.sb_conn)
        self.sb_bc = QLabel(getattr(self, "_pending_bc_text", ""))
        self.sb_bc.setObjectName("sbItem")
        if getattr(self, "_pending_bc_text", ""):
            self.sb_bc.setStyleSheet("color:#CB2634; font-weight:600;")
        sb.addWidget(self.sb_bc)
        # 当前视图名不在这里重复显示（标签栏已经高亮了），改为显示功能室
        self.sb_view = QLabel("")
        self.sb_view.setObjectName("sbItem")
        sb.addWidget(self.sb_view)
        sb.addPermanentWidget(QLabel("v%s" % APP_VER))
        # 已选/在线台数：原顶部工具栏已并入左侧菜单，统计收进状态栏
        self.sb_sel = QLabel(getattr(self, "_sel_summary_text", ""))
        self.sb_sel.setObjectName("sbItem")
        sb.addPermanentWidget(self.sb_sel)
        # 在线数：只在状态栏留一个简短数字，画面墙顶部已有完整统计
        self.sb_online = QLabel("")
        self.sb_online.setObjectName("sbItem")
        sb.addPermanentWidget(self.sb_online)
        self._update_top_sel()
        # 状态栏晚于第一次 refresh 创建，这里用缓存补一次，
        # 否则刚打开的两三秒里"在线 N 台"是空的，看起来像没连上
        self._cm_sig = None
        self.refresh_class_model(getattr(self, "_rows_cache", []) or [])
        # 学生举手与留言：轮询放在管理端，学生端只管上报
        self._hand_seen = set()
        self._msg_since = 0.0
        self.stu_timer = QTimer()
        self.stu_timer.timeout.connect(self.poll_students)
        self.stu_timer.start(5000)
        self._last_events = []
        self.ev_timer = QTimer()
        self.ev_timer.timeout.connect(self.refresh_events)
        self.ev_timer.start(8000)
        self.refresh_events()
        # 文件提交视图自动刷新 + 上传进度（1.2 秒；只在窗口可见、提交视图可见时拉全量）
        self._sub_seen_max = None
        self.sub_live_timer = QTimer(self)
        self.sub_live_timer.timeout.connect(self._sub_live_tick)
        self.sub_live_timer.start(1200)
        # 答题卡 / 抢答竞赛 / 策略视图：停留在该页时自动刷新
        # （以前只在切页时拉一次：发了题还停在空态、学生抢答/交卷后要切走再切回来才更新）
        self.view_live_timer = QTimer(self)
        self.view_live_timer.timeout.connect(self._view_live_tick)
        self.view_live_timer.start(1000)
        # 顶部浮动工具栏（对标学生端顶部呼出条）：返回监控视图 / 文件分发 / 文件收集 / 考试和白板 / 远程命令
        self.teacher_bar = None
        # 会话失效重新登录状态（见 api()/_relogin_session()）
        self._relogin_active = False
        self._relogin_cancelled = False
        self._paused_timers = []
        QTimer.singleShot(500, self._start_teacher_bar)

    # ---------- 基础 ----------
    _POLL_TIMERS = ("load_timer", "sched_timer", "audit_timer", "wall_timer",
                    "stu_timer", "ev_timer", "sub_live_timer", "view_live_timer",
                    "_log_timer", "exam_timer", "_board_timer")

    def _pause_polling(self):
        """弹重新登录框前暂停各轮询定时器，避免嵌套事件循环里继续打接口又弹框。"""
        if not hasattr(self, "_paused_timers"):
            self._paused_timers = []
        for nm in self._POLL_TIMERS:
            t = getattr(self, nm, None)
            if t is None:
                continue
            try:
                if t.isActive():
                    ms = t.interval()
                    t.stop()
                    self._paused_timers.append((t, ms))
            except Exception:
                pass

    def _resume_polling(self):
        for item in getattr(self, "_paused_timers", []) or []:
            try:
                t, ms = item
                t.start(ms)
            except Exception:
                pass
        self._paused_timers = []

    def _quit_after_logout(self):
        """会话过期且老师取消重新登录：安静关闭管理端（不再反复弹窗）。"""
        if getattr(self, "_closing_win", False):
            return
        try:
            self.log_event("登录状态已过期且未重新登录，管理端退出")
        except Exception:
            pass
        try:
            self.force_quit(confirm=False)
        except Exception:
            pass

    def _relogin_session(self):
        """弹出一次重新登录窗；成功返回 True 并更新全局会话令牌。

        多个定时器同时收到 401 时，只有第一次会打开登录框：
          - 登录框是模态的，打开前暂停各轮询定时器；
          - 嵌套期间若还有请求进来（_relogin_active），api() 直接抛 SessionExpired；
          - 登录成功由 LoginDialog 写回 SESSION["token"]，原请求自动重试一次；
          - 点取消/关闭：标记已取消并安排关闭主窗口，避免无限弹窗。
        """
        if getattr(self, "_relogin_active", False):
            return False
        if getattr(self, "_relogin_cancelled", False):
            return False
        self._relogin_active = True
        self._pause_polling()
        ok = False
        try:
            dlg = LoginDialog()
            try:
                dlg.setWindowTitle("课堂管理端 - 重新登录")
                dlg.err.setText("登录状态已过期，请重新输入管理员密码")
                if hasattr(dlg, "pw"):
                    dlg.pw.setFocus()
            except Exception:
                pass
            if dlg.exec_() == QDialog.Accepted and SESSION.get("token"):
                ok = True
        except Exception:
            ok = False
        finally:
            self._relogin_active = False
            self._resume_polling()
        if ok:
            try:
                self._set_conn(True)
            except Exception:
                pass
            return True
        self._relogin_cancelled = True
        try:
            from PyQt5.QtCore import QTimer as _QT
            _QT.singleShot(0, self._quit_after_logout)
        except Exception:
            pass
        return False

    def api(self, method, path, **kw):
        """带会话自动续登的请求封装。

        会话失效（401）时不再每次弹“登录状态已过期”警告框（之前 3 秒一次的
        刷新定时器会让它点完确定又立刻弹、永远点不完）：改为只弹出一次登录框，
        重新输入管理员密码后自动重试本次请求；取消则关闭主窗口。
        """
        if getattr(self, "_relogin_cancelled", False) or getattr(self, "_relogin_active", False):
            raise SessionExpired("会话已失效，正在重新登录")

        def _once():
            hdr = dict(kw.get("headers", {}) or {})
            hdr.update(signed_headers(path, method))
            args = dict(kw)
            args.pop("headers", None)
            return getattr(requests, method)(f"{BASE}{path}", headers=hdr,
                                              timeout=20, **args)

        r = _once()
        if r.status_code == 401 and "/api/login" not in path and "/api/logout" not in path:
            if self._relogin_session():
                r = _once()
            else:
                raise SessionExpired("登录已取消")
            if r.status_code == 401:
                self._relogin_cancelled = True
                try:
                    from PyQt5.QtCore import QTimer as _QT
                    _QT.singleShot(0, self._quit_after_logout)
                except Exception:
                    pass
                raise SessionExpired("重新登录后会话仍无效")
        return r

    def _set_conn(self, up):
        """状态栏连接点按真实结果变色，不能永远显示绿色。"""
        if not hasattr(self, "sb_conn"):
            return
        self.sb_conn.setProperty("down", "0" if up else "1")
        self.sb_conn.setText("● 已连接管理服务" if up else "● 管理服务无响应")
        self.sb_conn.style().unpolish(self.sb_conn)
        self.sb_conn.style().polish(self.sb_conn)

    def refresh(self):
        try:
            rows = self.api("get", "/api/machines").json()
        except Exception:
            self._set_conn(False)
            return
        self._set_conn(True)
        # 装在教师机本机的客户端（为验证装过）标出来，并且它不会出现在广播/监控采集里
        for _r in rows:
            if _r.get("local") and "本机" not in str(_r.get("hostname", "")):
                _r["hostname"] = str(_r.get("hostname", "")) + "（本机）"
        # 画面墙用全量数据（它自己带功能室筛选），列表页才按下拉过滤
        self.wall.set_rows(rows)
        # 机器分组（8 秒同步一次即可；建组/改名/删除后立即刷新）
        try:
            if time.time() - float(getattr(self, "_groups_ts", 0) or 0) > 8:
                self._reload_groups()
        except Exception:
            pass
        self._rows_cache = rows
        self.refresh_class_model(rows)
        rooms = sorted({r.get("room") or "未分组" for r in rows})
        cur = self.room_filter.currentText()
        self.room_filter.blockSignals(True)
        self.room_filter.clear(); self.room_filter.addItem("全部")
        self.room_filter.addItems(rooms)
        self.room_filter.setCurrentText(cur if cur in rooms + ["全部"] else "全部")
        self.room_filter.blockSignals(False)
        if cur and cur != "全部":
            rows = [r for r in rows if (r.get("room") or "未分组") == cur]

        # 勾选状态：新出现的在线机器默认勾上，之后完全尊重老师自己的勾选。
        # （以前每次刷新都按"在线即勾选"重写，刚挑好的机器 3 秒就被冲掉）
        # 机器短暂离线（重启/网络抖动）时绝不能清掉老师的勾选：冻结/解冻后学生机
        # 本来就会重启，刷新周期里被误判离线就把勾选冲没了，点操作又提示
        # “请先勾选机器”（3.1.77 现场反馈）。离线机器也允许勾选（批量开机等）。
        self._local_tokens = {r["token"] for r in (self._rows_cache or [])
                              if r.get("local") and r.get("token")}
        for r in rows:
            tk = r["token"]
            if r.get("local"):
                # 管理端本机与学生端互斥：绝不加入勾选集合
                self._checked.discard(tk)
                continue
            if tk not in self._known:
                self._known.add(tk)
                if r["online"]:
                    self._checked.add(tk)
        # 只清理已经不存在的机器（清理离线记录/换机残留），避免选中幽灵 token
        valid_all = {r["token"] for r in (self._rows_cache or []) if r.get("token")}
        self._checked &= valid_all
        self._checked -= self._local_tokens

        self._syncing = True
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            # 用文字而不是 emoji：麒麟默认没装彩色 emoji 字体，
            # emoji 会渲染成方框，反而更乱。
            is_local = bool(r.get("local"))
            is_sleep = bool(r.get("sleeping"))
            state_text = ("本机" if is_local else
                          ("休眠中" if is_sleep else
                           ("在线" if r["online"] else "离线")))
            items = ["", r["hostname"], r["ip"], r.get("mac", ""), r.get("room", ""),
                     r["os_info"] or "",
                     state_text,
                     "已冻结" if r["frozen"] else "未冻结",
                     "已锁屏" if r["locked"] else "—",
                     "已禁用" if r["usb_blocked"] else "—",
                     _fmt_mem(r), _fmt_disk(r), _fmt_net(r),
                     r["note"] or ""]
            for j, val in enumerate(items):
                it = QTableWidgetItem(str(val))
                if j == COL_CHECK:
                    if is_local:
                        # 本机只做管理端，不允许当学生机勾选/下发控制指令
                        it.setFlags(Qt.ItemIsEnabled)
                        it.setCheckState(Qt.Unchecked)
                        it.setToolTip("管理端所在电脑（与学生端互斥）：\n"
                                      "不接收禁用键鼠/键鼠同步/关机等学生端控制，也不能勾选操作。")
                    else:
                        it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                        it.setCheckState(Qt.Checked if r["token"] in self._checked
                                         else Qt.Unchecked)
                    it.setTextAlignment(Qt.AlignCenter)
                elif j == COL_IP:
                    # 回环/空地址说明这台机器没报上局域网 IP：可能是学生机与管理端
                    # 同机、旧版本客户端，或是验证脚本留下的记录。标灰并解释清楚，
                    # 别让老师以为"网络坏了"。
                    if not val or r.get("ip_loopback"):
                        it.setForeground(QBrush(QColor("#a0a0a5")))
                        it.setToolTip("这台机器没有上报局域网地址（127 开头是本机回环）。\n"
                                      "常见原因：学生机与管理端装在同一台机器、客户端版本过旧、\n"
                                      "或者是测试脚本留下的记录。学生机正常联网上线后会自动更新。")
                    if not val:
                        it.setText("—")
                elif j == COL_STATE:
                    if is_local:
                        it.setForeground(QBrush(QColor("#2E7CF6")))
                        it.setToolTip("管理端本机（与学生端互斥）")
                    elif is_sleep:
                        it.setForeground(QBrush(QColor("#FF7D00")))
                        it.setToolTip("机器处于休眠/待机：不算离线；点「远程开机」可网络唤醒，\n"
                                      "或直接动一下学生机鼠标/键盘即可唤醒。")
                    else:
                        it.setForeground(QBrush(QColor("#1a9c3f" if r["online"] else "#8e8e93")))
                    it.setTextAlignment(Qt.AlignCenter)
                elif j == COL_FROZEN:
                    it.setForeground(QBrush(QColor("#007aff" if r["frozen"] else "#8e8e93")))
                    it.setTextAlignment(Qt.AlignCenter)
                elif j in (COL_LOCKED, COL_USB):
                    if val != "—":
                        it.setForeground(QBrush(QColor("#007aff")))
                    it.setTextAlignment(Qt.AlignCenter)
                elif j in (COL_MEM, COL_DISK):
                    it.setTextAlignment(Qt.AlignCenter)
                    if j == COL_MEM:
                        pct = _usage_pct(r, "mem_pct", "mem_used_mb", "mem_total_mb")
                        tip = "内存：%s（已用 / 总量 占比）" % val
                    else:
                        pct = _usage_pct(r, "disk_pct", "disk_used_gb", "disk_total_gb")
                        tip = "硬盘（根分区）：%s（已用 / 总量 占比）" % val
                    if val != "—":
                        it.setToolTip(tip)
                        if pct >= 85:
                            it.setForeground(QBrush(QColor("#D93026")))
                        elif pct >= 70:
                            it.setForeground(QBrush(QColor("#FF7D00")))
                elif j == COL_NET:
                    it.setTextAlignment(Qt.AlignCenter)
                    if val != "—":
                        it.setToolTip("链路带宽 · 当前实时网速（上行+下行，约 5 秒刷新）")
                self.table.setItem(i, j, it)
            self.table.item(i, 0).setData(Qt.UserRole, r["token"])
        self.table.blockSignals(False)
        self._syncing = False
        self.wall.apply_checks(self._checked)
        # 广播/转播状态跟着刷新，老师随时能看到"还在播"
        self._update_bc_badge()
        self._update_top_sel()
        self._refresh_active_ops()
        # 装机页的"目标机器 N 台"也要跟着勾选变，否则老师不知道自己装给谁
        self.refresh_install_kpi()

    def selected_tokens(self):
        """当前勾选的机器 token。

        以全局勾选集合 self._checked 为准（状态栏“已选 N 台”就是它），再并入
        表格里当前勾着的行。这样在画面墙勾选、或切了功能室过滤导致勾选行不在
        表格里、或机器短暂离线时，不会出现“明明勾了却提示请先勾选机器”。
        """
        checked = set(getattr(self, "_checked", set()) or set())
        for i in range(self.table.rowCount()):
            it = self.table.item(i, 0)
            if it is not None and it.checkState() == Qt.Checked:
                tk = it.data(Qt.UserRole)
                if tk:
                    checked.add(tk)
        valid = {r["token"] for r in (getattr(self, "_rows_cache", []) or [])
                 if r.get("token")}
        local = set(getattr(self, "_local_tokens", set()) or set())
        local |= {r["token"] for r in (getattr(self, "_rows_cache", []) or [])
                  if r.get("local") and r.get("token")}
        if valid:
            checked &= valid
        checked -= local          # 管理端本机与学生端互斥：绝不作为控制目标
        out, seen = [], set()
        for i in range(self.table.rowCount()):
            it = self.table.item(i, 0)
            tk = it.data(Qt.UserRole) if it is not None else None
            if tk in checked and tk not in seen:
                out.append(tk)
                seen.add(tk)
        for tk in sorted(checked):
            if tk not in seen:
                out.append(tk)
                seen.add(tk)
        return out

    # ---------- 实时监控（画面墙） ----------
    def _wall_toggled(self, token, on):
        """画面墙上勾选/取消 → 同步到列表页与全局勾选集合。"""
        if token in getattr(self, "_local_tokens", set()):
            # 管理端本机不可勾选
            self.wall.set_checked(token, False)
            return
        if on:
            self._checked.add(token)
        else:
            self._checked.discard(token)
        self._set_table_check(token, on)
        self._update_top_sel()

    def _set_table_check(self, token, on):
        for i in range(self.table.rowCount()):
            it = self.table.item(i, COL_CHECK)
            if it and it.data(Qt.UserRole) == token:
                prev = self._syncing
                self._syncing = True
                self.table.blockSignals(True)
                it.setCheckState(Qt.Checked if on else Qt.Unchecked)
                self.table.blockSignals(False)
                self._syncing = prev
                break

    def _on_table_item_changed(self, it):
        """列表页勾选 → 同步到画面墙。"""
        if self._syncing or it.column() != COL_CHECK:
            return
        tok = it.data(Qt.UserRole)
        if not tok:
            return
        on = it.checkState() == Qt.Checked
        if on:
            self._checked.add(tok)
        else:
            self._checked.discard(tok)
        self.wall.set_checked(tok, on)
        self._update_top_sel()

    def wall_invert(self):
        for tk, tile in list(self.wall.tiles.items()):
            on = not tile.cb.isChecked()
            tile.set_checked(on)
            self.wall.selection_changed.emit(tk, on)

    def live_view(self):
        toks = self.selected_tokens()
        if not toks:
            return QMessageBox.information(
                self, "提示", "先勾选一台机器，也可以直接双击画面墙上的画面放大")
        self.show_single(toks[0])

    def _bc_active(self):
        bc = getattr(self, "_bc", None)
        return bool(bc and bc.isRunning())

    def _bc_guard(self):
        """屏幕广播进行中：禁止打开实时画面（老师画面和学生画面会互相嵌套）。"""
        if not self._bc_active():
            return False
        QMessageBox.information(
            self, "正在屏幕广播",
            "屏幕广播进行中，实时画面已暂停（否则老师屏幕和广播画面会互相嵌套成"
            "\u201c镜中镜\u201d）。\n\n请先点「停止广播」，再查看学生实时画面。")
        return True

    def _start_teacher_bar(self):
        """延迟拉起顶部浮动工具栏（主窗口显示后再出现，避免抢焦点）。"""
        try:
            if getattr(self, "_closing_win", False) or not self.isVisible():
                return
            if getattr(self, "teacher_bar", None) is None:
                self.teacher_bar = TeacherBar(self)
            self.teacher_bar.show()
            self.teacher_bar.raise_()
        except Exception as e:
            try:
                _record_exception("启动顶部浮动工具栏失败", traceback.format_exc())
            except Exception:
                pass
            self.log_event("顶部浮动工具栏启动失败：%s" % e)

    def _close_teacher_bar(self):
        tb = getattr(self, "teacher_bar", None)
        if tb is not None:
            try:
                tb.shutdown()
            except Exception:
                pass
            self.teacher_bar = None

    def show_single(self, token):
        if self._bc_guard():
            return
        name = ""
        for i in range(self.table.rowCount()):
            it = self.table.item(i, COL_CHECK)
            if it and it.data(Qt.UserRole) == token:
                name = self.table.item(i, COL_NAME).text()
                break
        # 远程控制窗口改为非模态：打开时主窗口与顶部浮动工具栏仍可操作，
        # 工具栏的「返回监控视图」或底部控制条都能随时退出。
        old = getattr(self, "_single_dlg", None)
        if old is not None:
            try:
                if old.isVisible():
                    old.close()
            except Exception:
                pass
        dlg = SingleViewDialog(token, name, self)
        try:
            dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        except Exception:
            pass
        self._single_dlg = dlg
        try:
            dlg.finished.connect(lambda _r=0, _d=dlg: self._forget_single(_d))
        except Exception:
            pass
        dlg.show()

    def _forget_single(self, dlg=None):
        try:
            if dlg is not None and getattr(self, "_single_dlg", None) is dlg:
                self._single_dlg = None
        except Exception:
            pass

    def goto_machines(self):
        self.tabs.setCurrentIndex(1)

    def goto_install(self, _checked=False):
        """打开"批量装机"页（现在已经是常驻标签，左栏按钮也指向它）。"""
        idx = getattr(self, "install_idx", None)
        if idx is not None:
            self.tabs.setCurrentIndex(idx)

    def goto_update(self, _checked=False):
        self.goto_install()
        self.log_event("已打开「批量装机」，看第 ② 节：批量更新已装软件")

    def goto_remove(self, _checked=False):
        self.goto_install()
        self.log_event("已打开「批量装机」，看第 ③ 节：批量卸载软件")

    def refresh_install_kpi(self):
        """批量装机页的概览条：目标台数 / 已上传包数。"""
        kp = getattr(self, "inst_kpi", None)
        if not kp:
            return
        try:
            n = len(self._checked)
        except Exception:
            n = 0
        kp["sel"].set_value("%d 台" % n, "在监控视图勾选后回来" if n else "还没勾选机器")
        try:
            kp["pkgs"].set_value("%d 个" % self.pkg_combo.count(), "deb 与分发包")
        except Exception:
            pass

    def _tile_action(self, kind, token):
        """画面墙右键的快捷操作：只作用这一台，不动老师已勾选的其它机器。"""
        if kind in ("lock", "unlock"):
            action = "lock_screen" if kind == "lock" else "unlock_screen"
            try:
                self.api("post", "/api/enqueue",
                         json={"tokens": [token], "action": action, "payload": {}})
            except Exception:
                return
            QTimer.singleShot(900, self.refresh)
            return
        if kind == "live":
            if self._bc_guard():
                return
            room = "机房1"
            for r in getattr(self.wall, "_rows", []):
                if r.get("token") == token:
                    room = r.get("room") or "机房1"
                    break
            try:
                rsp = self.api("post", "/api/live_start",
                               json={"token": token, "room": room}).json()
            except Exception:
                return
            if not rsp.get("ok"):
                return QMessageBox.warning(self, "转播失败", rsp.get("error", "未知原因"))
            self._update_bc_badge()
            QTimer.singleShot(600, self._update_bc_badge)

    def _show_more_menu(self):
        """右上角"更多"：运维类页面的入口。"""
        m = QMenu(self)
        for name in ("定时还原", "运行日志", "安全审计"):
            act = m.addAction(name)
            act.triggered.connect(lambda _c=False, n=name: self._goto_extra(n))
        m.addSeparator()
        # 左侧栏「系统操作」里的一键还原挪到这里（该位置换成更常用的「一键解冻」）
        m.addAction("一键还原（恢复勾选机器到还原点）", self.do_restore)
        m.addSeparator()
        m.addAction("关于本软件…", lambda: show_about_dialog(self))
        m.exec_(self._more_btn.mapToGlobal(self._more_btn.rect().bottomLeft()))

    def _goto_extra(self, name):
        idx = self._extra_tabs.get(name)
        if idx is None:
            return
        self.tabs.setTabVisible(idx, True)
        self.tabs.setCurrentIndex(idx)

    def _collapse_extra(self, keep=-1):
        """离开运维页后重新收起，保持顶部只有 8 个常用标签。"""
        for i in self._extra_tabs.values():
            if i != keep and self.tabs.isTabVisible(i):
                self.tabs.setTabVisible(i, False)

    def _on_tab_changed(self, idx):
        self._collapse_extra(keep=idx)
        if idx == 0:      # 切回监控页立即刷一帧，不用等下一个节拍
            QTimer.singleShot(60, self.wall.frames_tick)
        # 切到日志页立刻拉一次：这一页的数据只在进入时加载，
        # 否则老师看到的是上次留下的旧内容（或者干脆空白）
        if self.tabs.tabText(idx) == "运行日志":
            QTimer.singleShot(30, self.refresh_logs)
            # 停在这页时每 10 秒自动跟一次，离开就停
            if not getattr(self, "_log_timer", None):
                self._log_timer = QTimer(self)
                self._log_timer.setInterval(10000)
                self._log_timer.timeout.connect(self.refresh_logs)
            self._log_timer.start()
        elif getattr(self, "_log_timer", None):
            self._log_timer.stop()
        # 视图名在标签栏已经高亮，状态栏不再重复；
        # 这里只在切到运维页时给一句提示，让老师知道临时页会收起来
        if hasattr(self, "sb_view"):
            vis = [self.tabs.tabText(i) for i in range(self.tabs.count())
                   if self.tabs.isTabVisible(i)]
            self.sb_view.setText("共 %d 个视图" % len(vis))

    # ---------- 班级模型 ----------
    def refresh_class_model(self, rows):
        """把机器列表灌进班级树。数据没变就不重建，避免每 3 秒闪一下。"""
        if not hasattr(self, "cm_tree"):
            return
        sig = tuple((r.get("token"), r.get("hostname"), r.get("room"), bool(r.get("online")),
                     bool(r.get("sleeping")), bool(r.get("local"))) for r in rows)
        if getattr(self, "_cm_sig", None) == sig:
            if hasattr(self, "sb_online"):
                online = sum(1 for r in rows if r.get("online") or r.get("sleeping"))
                self.sb_online.setText("%d/%d 在线" % (online, len(rows)))
            return
        self._cm_sig = sig
        self.cm_tree.clear()
        groups = {}
        for r in rows:
            groups.setdefault(r.get("room") or "未分组", []).append(r)
        for room in sorted(groups):
            top = QTreeWidgetItem(["%s（%d）" % (room, len(groups[room]))])
            top.setFlags(top.flags() & ~Qt.ItemIsSelectable)
            _f = top.font(0)
            _f.setBold(True)
            top.setFont(0, _f)
            top.setForeground(0, QBrush(QColor("#86909C")))
            self.cm_tree.addTopLevelItem(top)
            for r in sorted(groups[room], key=lambda x: str(x.get("hostname") or "")):
                on = bool(r.get("online"))
                slp = bool(r.get("sleeping"))
                loc = bool(r.get("local"))
                if loc:
                    mark, col, st_txt = "■", "#2E7CF6", "管理端本机"
                elif slp:
                    mark, col, st_txt = "◐", "#FF7D00", "休眠中（可唤醒）"
                elif on:
                    mark, col, st_txt = "●", "#00B42A", "在线"
                else:
                    mark, col, st_txt = "○", "#C9CDD4", "离线"
                it = QTreeWidgetItem(["%s %s" % (mark, r.get("hostname") or "")])
                it.setData(0, Qt.UserRole, r.get("token"))
                it.setForeground(0, QBrush(QColor(col)))
                it.setToolTip(0, "%s\n%s\n%s" % (r.get("hostname") or "",
                                                  r.get("ip") or "无 IP", st_txt))
                top.addChild(it)
            top.setExpanded(True)
        if hasattr(self, "sb_online"):
            online = sum(1 for r in rows if r.get("online") or r.get("sleeping"))
            self.sb_online.setText("%d/%d 在线" % (online, len(rows)))

    def toggle_class_model(self, force=None):
        """折叠班级模型；嵌入右侧常驻面板后只切换树的显示，不影响宽度。"""
        fold = (not getattr(self, "_cm_folded", False)) if force is None else bool(force)
        self._cm_folded = fold
        if getattr(self, "_cm_embedded", False):
            self.cm_tree.setVisible(not fold)
            self.cm_title.setText("班级" if fold else "班级模型")
            return
        if fold:
            self.cm_panel.setFixedWidth(CM_W_FOLD)
            self.cm_tree.setVisible(False)
            self.cm_title.setText("班级")
            self.cm_title.setWordWrap(True)
            self.cm_toggle.setText("«")
            self.cm_toggle.setToolTip("展开班级模型")
        else:
            self.cm_panel.setFixedWidth(CM_W)
            self.cm_tree.setVisible(True)
            self.cm_title.setText("班级模型")
            self.cm_toggle.setText("»")
            self.cm_toggle.setToolTip("收起班级模型，把宽度让给画面墙")

    def resizeEvent(self, e):
        """按窗口宽度调整信息密度：窄屏先让位给画面墙。"""
        super().resizeEvent(e)
        if not hasattr(self, "cm_panel"):
            return
        w = self.width()
        if not getattr(self, "_cm_embedded", False):
            # 宽度不够时自动收起班级模型；再次变宽自动展开（老师手动收起过的不动）
            if w < 1400 and not getattr(self, "_cm_folded", False):
                self.toggle_class_model(True)
                self._cm_auto = True
            elif w >= 1480 and getattr(self, "_cm_folded", False) and getattr(self, "_cm_auto", False):
                self.toggle_class_model(False)
                self._cm_auto = False
        # 窄屏左栏收窄（按钮文字仍放得下），把宽度让给画面墙
        if hasattr(self, "_side_scroll"):
            narrow = w < 1150
            want = 176 if narrow else 202
            if self._side_scroll.width() != want:
                self._side_scroll.setFixedWidth(want)
        if hasattr(self, "right_dock"):
            want = 220 if w < 1150 else 238
            if self.right_dock.width() != want:
                self.right_dock.setFixedWidth(want)

    def _cm_double(self, item, _col):
        tk = item.data(0, Qt.UserRole)
        if tk:
            self.show_single(tk)

    # ---------- 事件与消息 ----------
    LOG_FAIL_WORDS = ("失败", "错误", "异常", "拒绝", "失败", "超时", "无法", "错误")

    def _collect_logs(self):
        """把系统事件与安全审计合成一条时间线：[(ts, kind, text)]。"""
        out = []
        scope = self.log_scope.currentIndex() if hasattr(self, "log_scope") else 0
        if scope in (0, 1):
            try:
                rows = self.api("get", "/api/logs").json() or []
            except Exception:
                rows = []
            for r in rows:
                msg = (r.get("msg") or "").strip()
                if msg:
                    out.append((float(r.get("ts") or 0), "系统", msg))
        if scope in (0, 2):
            try:
                rows = self.api("get", "/api/audit").json() or []
            except Exception:
                rows = []
            for r in rows:
                ev = (r.get("event") or "").strip()
                dt = (r.get("detail") or "").strip()
                ip = r.get("ip") or ""
                text = ev + ("：" + dt if dt else "")
                if ip and ip not in ("127.0.0.1", "::1"):
                    text += "　[%s]" % ip
                if text.strip():
                    out.append((float(r.get("ts") or 0), "审计", text.strip()))
        out.sort(key=lambda x: -x[0])
        return out

    def refresh_logs(self):
        """填运行日志表。之前这个页面是空壳：建了文本框却从没往里写过东西。"""
        if not hasattr(self, "log_table"):
            return
        rows = self._collect_logs()
        level = self.log_level.currentIndex() if hasattr(self, "log_level") else 0
        kw = (self.log_search.text() or "").strip().lower() if hasattr(self, "log_search") else ""

        def is_fail(t):
            return any(w in t for w in ("失败", "错误", "异常", "拒绝", "超时", "无法"))

        if level == 1:
            rows = [r for r in rows if is_fail(r[2])]
        elif level == 2:
            rows = [r for r in rows if not is_fail(r[2])]
        if kw:
            rows = [r for r in rows if kw in r[2].lower() or kw in r[1].lower()]

        self.log_table.setRowCount(len(rows))
        for i, (ts, kind, text) in enumerate(rows):
            it = QTableWidgetItem(time.strftime("%m-%d %H:%M:%S", time.localtime(ts)))
            self.log_table.setItem(i, 0, it)
            k = QTableWidgetItem(kind)
            k.setTextAlignment(Qt.AlignCenter)
            k.setForeground(QBrush(QColor("#2E7CF6" if kind == "系统" else "#86909C")))
            self.log_table.setItem(i, 1, k)
            m = QTableWidgetItem(text)
            if is_fail(text):
                m.setForeground(QBrush(QColor("#D93026")))
            self.log_table.setItem(i, 2, m)

        total = len(rows)
        fails = sum(1 for r in rows if is_fail(r[2]))
        self.log_kpi["total"].set_value(str(total), "最近 300 条系统事件")
        self.log_kpi["fail"].set_value(str(fails), "下发失败/鉴权拒绝等")
        self.log_kpi["last"].set_value(
            time.strftime("%H:%M:%S", time.localtime(rows[0][0])) if rows else "—",
            "最新事件时间")
        self.log_stat.setText(
            "显示 %d 条 · 更新于 %s" % (total, time.strftime("%H:%M:%S"))
            if rows else "没有符合条件的日志。若刚启动，等 10 秒后自动刷新。")

    def export_logs(self):
        rows = []
        for i in range(self.log_table.rowCount()):
            rows.append([self.log_table.item(i, c).text() if self.log_table.item(i, c) else ""
                         for c in range(3)])
        if not rows:
            return QMessageBox.information(self, "导出日志", "当前没有可导出的日志。")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出运行日志",
            os.path.join(export_dir(), "运行日志_%s.csv" % time.strftime("%Y%m%d-%H%M")),
            "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write("时间,类别,内容\n")
                for r in rows:
                    f.write(",".join('"%s"' % str(x).replace('"', '""') for x in r) + "\n")
            QMessageBox.information(self, "导出日志", "已导出 %d 条。\n%s" % (len(rows), path))
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))

    def refresh_events(self):
        """拉最近的系统日志，拼成一条时间线显示在底部。"""
        if not hasattr(self, "ev_text"):
            return
        try:
            rows = self.api("get", "/api/logs").json() or []
        except Exception:
            return
        now = time.time()
        entries = []      # (ts, msg, is_local)
        for r in rows[:40]:
            msg = (r.get("msg") or "").strip()
            if msg:
                entries.append((float(r.get("ts") or 0), msg, False))
        # 本地即时提示（log_event）保留 10 分钟，不被服务端日志刷新冲掉
        locals_ = [(ts, m) for ts, m in (getattr(self, "_local_events", []) or [])
                   if now - ts < 600 and str(m).strip()]
        self._local_events = locals_
        for ts, m in locals_:
            entries.append((ts, str(m).strip(), True))
        entries.sort(key=lambda x: x[0], reverse=True)
        parts = []
        for t, msg, is_local in entries[:40]:
            ts = time.strftime("%H:%M %S", time.localtime(t))
            msg = (msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
            if is_local:
                color = "#2E7CF6"
            else:
                # 失败/异常类消息用红橙色顶出来，其余保持中性
                color = "#F53F3F" if any(k in msg for k in ("失败", "错误", "异常", "拒绝")) else "#1D2129"
            parts.append('<div style="margin:0 0 2px 0;">'
                         '<span style="color:#86909C;">%s</span>'
                         '<span style="color:%s;">&nbsp;&nbsp;%s</span></div>'
                         % (ts, color, msg))
        html = "".join(parts) or '<div style="color:#86909C;">暂无事件</div>'
        if html != getattr(self, "_ev_html", ""):
            self._ev_html = html
            self.ev_text.setHtml(html)
            self.ev_text.verticalScrollBar().setValue(0)   # 最新的在最上面

    def poll_students(self):
        """拉学生的举手与留言。

        举手：画到对应卡片上（红色"举手"角标），并在事件区提示一次；
        留言：进事件区，老师可直接用左栏「发送消息」回复。
        """
        try:
            d = self.api("get", "/api/handups").json()
            items = d.get("items") or []
            toks = {x.get("token") for x in items if x.get("token")}
            if hasattr(self, "wall"):
                self.wall.set_handups(toks)
            new = toks - self._hand_seen
            for x in items:
                if x.get("token") in new:
                    who = x.get("hostname") or "学生机"
                    self.log_event("%s 举手了" % who)
                    self._add_msg_line("%s 举手了" % who)
            gone = self._hand_seen - toks
            self._hand_seen = toks
            if gone and not toks:
                self.log_event("举手已全部处理")
        except Exception:
            pass

        try:
            d = self.api("get", "/api/student_msgs",
                         params={"since": self._msg_since}).json()
            for m in (d.get("items") or []):
                who = m.get("hostname") or "学生机"
                txt = (m.get("text") or "")[:80]
                self.log_event("%s 留言：%s" % (who, txt))
                self._add_msg_line("%s 留言：%s" % (who, txt))
                self._msg_since = max(self._msg_since, float(m.get("ts") or 0))
        except Exception:
            pass

    def toggle_events(self):
        vis = not self.ev_text.isVisible()
        self.ev_text.setVisible(vis)
        self.ev_hide_btn.setText("收起" if vis else "展开")

    def log_event(self, msg):
        """本地即时反馈：下发操作后先写一行，不必等服务端日志回来。

        同时记入 _local_events 并保留 10 分钟：右侧事件栏每 8 秒会从服务端
        /api/logs 重刷一次，如果只往 QTextEdit 里 append，本地提示（如
        “收到新提交”）会被服务端日志直接冲掉。
        """
        if hasattr(self, "ev_text"):
            stamp = time.strftime("%H:%M %S")
            safe = str(msg).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            self.ev_text.append(
                '<div style="margin:0 0 2px 0;">'
                '<span style="color:#86909C;">%s</span>'
                '<span style="color:#2E7CF6;">&nbsp;&nbsp;%s</span></div>' % (stamp, safe))
            try:
                lst = getattr(self, "_local_events", None)
                if lst is None:
                    lst = []
                    self._local_events = lst
                lst.append((time.time(), str(msg)))
                if len(lst) > 60:
                    del lst[:-60]
            except Exception:
                pass

    def _clear_events(self):
        if hasattr(self, "ev_text"):
            self.ev_text.clear()
        self._local_events = []
        self._ev_html = ""

    def _fold_to_bar(self):
        """点关闭不退出：主窗口隐藏，收到屏幕顶部悬浮条；点悬浮条恢复主窗口。"""
        self.hide()
        tb = getattr(self, "teacher_bar", None)
        if tb is None or getattr(tb, "_closing", False):
            self.teacher_bar = TeacherBar(self)
            tb = self.teacher_bar
        try:
            tb.show()
            tb.raise_()
        except Exception:
            pass
        try:
            self.log_event("主窗口已收回到顶部悬浮条（点悬浮条可重新打开主窗口；要退出请到「设置」点「退出管理端」）")
        except Exception:
            pass

    def force_quit(self, confirm=True):
        """真正退出管理端（设置页按钮 / 悬浮条右键 / 会话失效）。"""
        if confirm:
            if QMessageBox.question(
                    self, "退出管理端",
                    "确定要退出课堂管理端吗？\n\n"
                    "退出后将停止本机的管理服务，不再管控学生机；\n"
                    "教学期间建议只点窗口关闭：主窗口会收回到屏幕顶部悬浮条继续运行，\n"
                    "点悬浮条即可重新打开主窗口。\n\n确定退出吗？") != QMessageBox.Yes:
                return False
        self._allow_close = True
        self._closing_win = True
        try:
            self._close_teacher_bar()
        except Exception:
            pass
        try:
            self.wall.stop()
        except Exception:
            pass
        try:
            self._pause_polling()
        except Exception:
            pass
        try:
            self.close()
        except Exception:
            pass
        try:
            inst = QApplication.instance()
            if inst is not None:
                inst.quit()
        except Exception:
            pass
        return True

    def closeEvent(self, e):
        if _session_ending():
            # 系统关机/重启/注销/保存会话：直接放行，
            # 不能把关闭拦下来收回悬浮条（否则 UKUI 会提示“manager.py取消了本次操作”）
            self._allow_close = True
            self._closing_win = True
        if not getattr(self, "_allow_close", False):
            # 不允许点关闭直接关掉：收回到顶部悬浮条，点悬浮条还能重新打开
            e.ignore()
            try:
                self._fold_to_bar()
            except Exception:
                pass
            return
        self._closing_win = True
        try:
            self._close_teacher_bar()
        except Exception:
            pass
        try:
            self.wall.stop()
        except Exception:
            pass
        super().closeEvent(e)

    def confirm_dangerous(self, action):
        """高危操作二次密码确认"""
        d = PwDialog(action)
        if d.exec_() != QDialog.Accepted:
            return None
        return d.pw

    def push(self, action, payload=None, dangerous=False, action_name=None):
        tokens = self.selected_tokens()
        if not tokens:
            QMessageBox.warning(self, "提示", "请先勾选机器（勾选框在“选择”列）")
            return False
        payload = dict(payload or {})
        if dangerous or action in DANGEROUS:
            pw = self.confirm_dangerous(action_name or action)
            if pw is None:
                return False
            payload["auth"] = make_hash(pw)
        try:
            r = self.api("post", "/api/enqueue", json={"tokens": tokens, "action": action,
                                                       "payload": payload})
            if getattr(r, "status_code", 200) not in (200, None):
                try:
                    msg = (r.json() or {}).get("error") or r.text[:160]
                except Exception:
                    msg = str(getattr(r, "text", ""))[:160]
                QMessageBox.warning(self, "下发失败", msg)
                return False
        except Exception as e:
            QMessageBox.warning(self, "下发失败", str(e))
            return False
        QMessageBox.information(self, "已下发",
                                "%s 已发送到 %d 台机器" % (action_name or action, len(tokens)))
        return True

    # ---------- 左侧栏：正在进行中的操作深色提示 ----------
    def _screenpen_active(self):
        pen = getattr(self, "_pen", None)
        try:
            return bool(pen is not None and pen.isVisible())
        except Exception:
            return False

    def _active_op_labels(self):
        ops = []
        if self._bc_active():
            ops.append("广播本机屏幕")
        if getattr(self, "_live_on", False):
            ops.append("转播学生画面")
        if self._screenpen_active():
            ops.append("屏幕笔批注")
        sp = getattr(self, "_sync", None)
        if sp is not None and getattr(sp, "syncing", False):
            ops.append("键鼠同步")
        if getattr(self, "_board_on", False):
            ops.append("共享白板")
        if getattr(self, "_op_lock", False):
            ops.append("批量锁定")
        if getattr(self, "_op_black", False):
            ops.append("黑屏静默")
        if getattr(self, "_op_mute", False):
            ops.append("禁止发声")
        return ops

    def _refresh_active_ops(self):
        """左侧栏正在进行的操作：对应按钮深色高亮 + 顶部深色提示条。"""
        try:
            ops = self._active_op_labels()
            for label, btn in getattr(self, "_side_btns", {}).items():
                want = "1" if label in ops else "0"
                if str(btn.property("active") or "0") != want:
                    btn.setProperty("active", want)
                    try:
                        btn.style().unpolish(btn)
                        btn.style().polish(btn)
                    except Exception:
                        pass
            lbl = getattr(self, "side_active_lbl", None)
            if lbl is not None:
                if ops:
                    lbl.setText("正在进行：" + "、".join(ops))
                    lbl.setVisible(True)
                else:
                    lbl.setVisible(False)
        except Exception:
            pass

    # ---------- 操作 ----------
    def do_clean_offline(self):
        """谨慎清理离线记录：默认只清离线超过 7 天的旧记录，休眠/在线不删。

        学生机只是关机/重启也会显示离线，直接“全部清理”会让正常在用的学生机
        暂时脱离管理（记录/备注/分组丢失，要等下次开机重新注册才回来）。
        """
        rows = list(getattr(self, "_rows_cache", []) or [])
        old, recent, protected = classify_offline_clean(rows, days=7)
        if not old and not recent:
            return QMessageBox.information(
                self, "清理离线记录",
                "当前没有可清理的离线记录。\n"
                "（休眠中的机器不算离线，不会被删除；在线机器也不受影响。）")
        dlg = QDialog(self)
        dlg.setWindowTitle("清理离线记录（谨慎操作）")
        dlg.resize(560, 430)
        v = QVBoxLayout(dlg)
        v.setSpacing(10)
        tip = QLabel(
            "⚠ 谨慎操作：清理会永久删除这些机器的记录（备注、分组关系、历史指令）。\n"
            "· 学生机只是关机/休眠也会显示离线/休眠中；误删后该学生会暂时脱离管理，"
            "要等下次开机联网重新注册才回到列表。\n"
            "· 在线机器、休眠中的机器不会被删除。\n"
            "· 不确定时请选「只清理离线超过 7 天的旧记录」。")
        tip.setWordWrap(True)
        tip.setStyleSheet("background:#FFF7E8; border:1px solid #FFD591; border-radius:6px; padding:8px;")
        v.addWidget(tip)
        rb_old = QRadioButton(
            "只清理离线超过 7 天的旧记录（推荐，%d 台）" % len(old))
        rb_all = QRadioButton(
            "清理全部离线记录（%d 台，含 7 天内刚关机的机器，谨慎）" % (len(old) + len(recent)))
        rb_old.setChecked(bool(old))
        if not old:
            rb_all.setChecked(True)
        v.addWidget(rb_old)
        v.addWidget(rb_all)
        if recent:
            names = "、".join(str(r.get("hostname") or r.get("token", "")[:8])
                              for r in recent[:8])
            lb_recent = QLabel("近期离线（不建议清理）：%s%s"
                               % (names, " 等 %d 台" % len(recent) if len(recent) > 8 else ""))
            lb_recent.setWordWrap(True)
            lb_recent.setStyleSheet("color:#86909C; font-size:12px;")
            v.addWidget(lb_recent)
        lb_confirm = QLabel("选择“清理全部离线记录”时，请在下框输入「清理」以确认：")
        ed_confirm = QLineEdit()
        ed_confirm.setPlaceholderText("输入：清理")
        v.addWidget(lb_confirm)
        v.addWidget(ed_confirm)

        def _sync():
            all_mode = rb_all.isChecked()
            ed_confirm.setEnabled(all_mode)
            lb_confirm.setVisible(all_mode)
            ed_confirm.setVisible(all_mode)
        rb_old.toggled.connect(lambda _c: _sync())
        rb_all.toggled.connect(lambda _c: _sync())
        _sync()

        hb = QHBoxLayout()
        hb.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        b_go = QPushButton("开始清理")
        b_go.setMinimumHeight(30)
        hb.addWidget(b_cancel)
        hb.addWidget(b_go)
        v.addLayout(hb)

        chosen = {"tokens": [], "all": False}

        def _go():
            if rb_old.isChecked():
                toks = [r["token"] for r in old]
                if not toks:
                    QMessageBox.information(dlg, "清理离线记录",
                                            "没有离线超过 7 天的记录，无需清理。")
                    return
                chosen.update(tokens=toks, all=False)
                dlg.accept()
                return
            toks = [r["token"] for r in old] + [r["token"] for r in recent]
            if ed_confirm.text().strip() != "清理":
                QMessageBox.warning(dlg, "需要确认",
                                    "清理全部离线记录可能让学生机暂时脱离管理；\n"
                                    "请在下框完整输入「清理」再点开始清理。")
                ed_confirm.setFocus()
                return
            chosen.update(tokens=toks, all=True)
            dlg.accept()
        b_go.clicked.connect(_go)
        if dlg.exec_() != QDialog.Accepted or not chosen["tokens"]:
            return
        # 明确只删除界面上确认过的这些 token；服务端还会再校验在线/休眠/离线时长
        body = {"tokens": chosen["tokens"],
                "min_offline_seconds": 0 if chosen["all"] else 7 * 86400}
        try:
            r = requests.post(f"{BASE}/api/machine_del", json=body,
                              headers=signed_headers("/api/machine_del", "post"),
                              timeout=10)
            d = r.json()
        except Exception as e:
            return QMessageBox.warning(self, "清理失败", f"无法连接管理端服务：{e}")
        if not d.get("ok"):
            return QMessageBox.warning(self, "清理失败", d.get("error", "未知错误"))
        skipped = d.get("skipped_recent", 0) + d.get("skipped_online", 0) + d.get("skipped_sleeping", 0)
        QMessageBox.information(
            self, "清理完成",
            "已删除 %d 条离线记录。%s"
            % (d.get("deleted", 0),
               ("\n另有 %d 台因在线/休眠/未到离线时长被保留。" % skipped) if skipped else ""))
        self.log_event("清理离线记录：删除 %d 台" % d.get("deleted", 0))
        self._known.clear()
        self.refresh()

    def do_freeze(self):
        if QMessageBox.question(
                self, "一键冻结",
                "冻结 = 把「现在这一刻的系统状态」冻住：\n"
                "· 学生机只增量保存变化过的文件，通常 1~5 秒完成并自动重启；\n"
                "· 全新机器第一次冻结会立即重启，整机还原点在后台低优先级建立，"
                "不影响开机和使用（建立期间请勿断电）；\n"
                "· 以后每次重启/一键还原都会回到现在这个状态，冻结之后的改动会被丢弃；\n"
                "· 不会再用上一次冻结的旧还原点覆盖当前系统；\n"
                "· 若事件栏提示“磁盘空间不足”，请在该学生机 /etc/labprotect.exclude 里\n"
                "  排除虚拟机磁盘等大目录（每行一个路径，如 /data/.ecoengine/vm）后重试。\n\n"
                "确定冻结勾选的机器吗？") != QMessageBox.Yes:
            return
        self.push("freeze", {}, action_name="一键冻结")

    def do_unfreeze(self):
        if QMessageBox.question(
                self, "一键解冻",
                "解冻（解除冻结）后：学生机会立即重启，重启后不再自动还原，可安装软件或做维护。\n"
                "（原来的还原点会保留；装完/维护完请重新勾选这些机器点「一键冻结」，\n"
                "以当时的状态建立新还原点并重新开启还原保护。）\n\n"
                "确定解冻勾选的机器吗？") != QMessageBox.Yes:
            return
        self.push("unfreeze", {}, action_name="一键解冻")

    def do_restore(self):
        self.push("restore", {}, action_name="一键还原")

    def do_wake(self):
        """远程开机：通过服务端发送 Wake-on-LAN 魔术包唤醒勾选机器（含离线）。"""
        tokens = self.selected_tokens()
        if not tokens:
            return QMessageBox.warning(self, "提示", "请先勾选要开机的机器（离线机器也可勾选）")
        QMessageBox.information(
            self, "远程开机说明",
            "将通过局域网对勾选的机器发送网络唤醒包（Wake-on-LAN）。\n\n"
            "适用状态：\n"
            "① 学生机处于休眠/睡眠（不关机就算在线，列表显示“休眠中”）；\n"
            "② 学生机是“软关机”状态、电源未完全断开。\n\n"
            "请先确认：\n"
            "· 学生机 BIOS/网卡已开启 WoL（Wake on LAN）；\n"
            "· 教师机与学生机在同一局域网（同网段或允许广播）。\n\n"
            "机器需先在线注册过一次，服务端才知道其 MAC 地址。")
        try:
            r = self.api("post", "/api/wake", json={"tokens": tokens})
            d = r.json()
        except Exception as e:
            return QMessageBox.critical(self, "唤醒失败", f"请求失败: {e}")
        if not d.get("ok"):
            return QMessageBox.warning(self, "唤醒结果", d.get("error", "未知错误"))
        QMessageBox.information(self, "远程开机",
                                f"已向 {d.get('sent', 0)}/{d.get('total', 0)} 台机器广播唤醒包。\n"
                                "休眠中的机器唤醒后约 5~15 秒恢复在线；关机机器约 10~30 秒开机上线。\n"
                                "若未唤醒，请确认该学生机 BIOS/网卡已开启 WoL。\n"
                                "（部分旧机器已把 USB 键鼠唤醒关闭时，可直接动一下鼠标/键盘唤醒。）")

    # ---------- 顶部教学工具栏 / 右侧常驻快捷面板 ----------
    def _top_bc_toggle(self, _checked=False):
        if self._bc_active():
            self.bc_stop()
        else:
            self.bc_start()
        self._sync_topbar_state()

    def _row_room_of(self, token):
        row = self._row_of_token(token)
        if row is None:
            return ""
        it = self.table.item(row, ROOM_COL)
        return it.text() if it else ""

    def _top_live_toggle(self, _checked=False):
        if self._bc_guard():
            self._sync_topbar_state()
            return
        live = self._live_sources()
        toks = self.selected_tokens()
        if live and (not toks or any(self._row_room_of(t) in live for t in toks)):
            self.live_stop()
        else:
            self.live_start()
        self._sync_topbar_state()

    def _top_goto_monitor(self):
        self.tabs.setCurrentIndex(0)
        try:
            self.wall.setFocus()
        except Exception:
            pass

    def _top_remote_control(self):
        toks = self.selected_tokens()
        if len(toks) != 1:
            return QMessageBox.warning(self, "提示", "请只勾选 1 台学生机，再点远程控制。")
        self.show_single(toks[0])

    def _top_remote_menu(self):
        btn = self.sender()
        m = QMenu(self)
        m.addAction("远程控制选中机器", self._top_remote_control)
        m.addAction("发送消息…", self.send_msg)
        m.addAction("文件分发…", self.send_file)
        m.addSeparator()
        m.addAction("远程开机", self.do_wake)
        m.addAction("批量关机", self.do_shutdown)
        m.addAction("批量重启", self.do_reboot)
        m.addAction("一键还原", self.do_restore)
        m.addAction("锁屏", self.lock_sel)
        m.addAction("解除锁定 / 黑屏", self.unlock_sel)
        m.addAction("黑屏静默", self.black_sel)
        m.addAction("禁止发声", self.mute_sel)
        m.addAction("恢复声音", self.unmute_sel)
        m.addAction("远程关闭软件", self.close_software_sel)
        if isinstance(btn, QWidget):
            m.exec_(btn.mapToGlobal(btn.rect().bottomLeft()))

    def _sync_topbar_state(self):
        if not hasattr(self, "top_b_bc"):
            return
        bc_on = self._bc_active()
        self.top_b_bc.setChecked(bc_on)
        self.top_b_bc.setText("停止广播" if bc_on else "屏幕广播")
        try:
            live = bool(self._live_sources())
        except Exception:
            live = False
        self.top_b_live.setChecked(live)
        self.top_b_live.setText("停止演示" if live else "学生演示")

    def _update_top_sel(self):
        """已选/在线台数显示在状态栏（顶部工具栏已并入左侧菜单）。"""
        rows = getattr(self, "_rows_cache", []) or []
        # 只有真正关机才算离线：休眠中计为在线（列表状态列显示“休眠中”）
        online = sum(1 for r in rows if r.get("online") or r.get("sleeping"))
        sel_n = len(getattr(self, "_checked", set())
                    - set(getattr(self, "_local_tokens", set()) or set()))
        txt = ("已选 %d 台 · 在线 %d/%d" % (sel_n, online, len(rows)))
        self._sel_summary_text = txt
        if hasattr(self, "sb_sel"):
            self.sb_sel.setText(txt)
        if hasattr(self, "top_sel_lbl"):
            self.top_sel_lbl.setText(txt)
        self._update_head_check()

    def _update_head_check(self):
        """根据当前表格行的勾选情况刷新表头全选复选框（全选/半选/未选）。"""
        hh = getattr(self, "check_header", None)
        if hh is None or not hasattr(self, "table"):
            return
        n = 0
        checked = 0
        for i in range(self.table.rowCount()):
            it = self.table.item(i, COL_CHECK)
            if it is None or not (it.flags() & Qt.ItemIsUserCheckable):
                continue
            n += 1
            if it.checkState() == Qt.Checked:
                checked += 1
        if n == 0 or checked == 0:
            hh.set_all_state(Qt.Unchecked)
        elif checked == n:
            hh.set_all_state(Qt.Checked)
        else:
            hh.set_all_state(Qt.PartiallyChecked)

    def _set_all_rows_checked(self, on):
        """勾选/取消当前列表（表格当前显示的行）的全部机器。"""
        prev = self._syncing
        self._syncing = True
        self.table.blockSignals(True)
        for i in range(self.table.rowCount()):
            it = self.table.item(i, COL_CHECK)
            if it is None or not (it.flags() & Qt.ItemIsUserCheckable):
                continue
            it.setCheckState(Qt.Checked if on else Qt.Unchecked)
            tk = it.data(Qt.UserRole)
            if tk and tk not in getattr(self, "_local_tokens", set()):
                if on:
                    self._checked.add(tk)
                else:
                    self._checked.discard(tk)
        self.table.blockSignals(False)
        self._syncing = prev
        if hasattr(self, "wall"):
            self.wall.apply_checks(self._checked)
        self._update_top_sel()

    def toggle_all_checked(self):
        """表头全选框：当前未全选→全选；已全选→全部取消。"""
        rows_ok = [self.table.item(i, COL_CHECK)
                   for i in range(self.table.rowCount())
                   if self.table.item(i, COL_CHECK) is not None
                   and (self.table.item(i, COL_CHECK).flags() & Qt.ItemIsUserCheckable)]
        n = len(rows_ok)
        if n == 0:
            return
        checked = sum(1 for it in rows_ok if it.checkState() == Qt.Checked)
        self._set_all_rows_checked(checked < n)

    def _sync_table_checks(self):
        """把全局勾选集合同步到报告表格各行（不触发 itemChanged 递归）。"""
        prev = self._syncing
        self._syncing = True
        self.table.blockSignals(True)
        for i in range(self.table.rowCount()):
            it = self.table.item(i, COL_CHECK)
            if it is None:
                continue
            it.setCheckState(Qt.Checked if it.data(Qt.UserRole) in self._checked
                             else Qt.Unchecked)
        self.table.blockSignals(False)
        self._syncing = prev

    # ---------- 机器分组（监控视图） ----------
    def _reload_groups(self, select=None):
        """从服务端拉取分组并更新监控视图的分组下拉。"""
        self._groups_ts = time.time()
        try:
            d = self.api("get", "/api/groups").json()
        except Exception:
            return
        if not isinstance(d, dict) or not isinstance(d.get("groups"), list):
            return
        groups = []
        for i, g in enumerate(d.get("groups") or []):
            if isinstance(g, dict):
                nm = str(g.get("name") or ("第 %d 组" % (i + 1)))
                tk = [str(x) for x in (g.get("tokens") or []) if x]
            elif isinstance(g, list):
                nm = "第 %d 组" % (i + 1)
                tk = [str(x) for x in g if x]
            else:
                continue
            groups.append({"name": nm, "tokens": tk})
        self._groups = groups
        self.wall.set_groups(groups, select=select)

    def _post_groups(self, groups):
        """保存分组到服务端并刷新下拉。成功返回 True。"""
        try:
            r = self.api("post", "/api/groups", json={"groups": groups}).json()
        except Exception as e:
            QMessageBox.warning(self, "分组保存失败", str(e))
            return False
        if not isinstance(r, dict) or not r.get("ok"):
            QMessageBox.warning(
                self, "分组保存失败",
                str((r or {}).get("error") or "管理端服务返回异常"))
            return False
        self._groups = [{"name": g["name"], "tokens": list(g["tokens"])} for g in groups]
        self._groups_ts = time.time()
        self.wall.set_groups(self._groups)
        return True

    def _on_wall_group_changed(self):
        """监控视图切换分组：选某个分组时自动勾选组员，直接点按钮即可对整组操作。"""
        name, toks = self.wall.current_group()
        if not name:
            self.wall.apply_checks(self._checked)
            self._sync_table_checks()
            self._update_top_sel()
            return
        local = set(getattr(self, "_local_tokens", set()) or set())
        toks = [t for t in toks if t not in local]
        self._checked = set(toks)
        self.wall.apply_checks(self._checked)
        self._sync_table_checks()
        self._update_top_sel()
        self.log_event("已选择分组「%s」：%d 台" % (name, len(toks)))

    def create_group(self):
        """把当前勾选的机器保存为一个命名分组（监控视图「建分组」）。"""
        toks = self.selected_tokens()
        if not toks:
            return QMessageBox.information(
                self, "建分组",
                "请先勾选要分组的机器（画面墙卡片或报告列表里勾选），再点「建分组」。")
        default = "第 %d 组" % (len(getattr(self, "_groups", []) or []) + 1)
        name, ok = QInputDialog.getText(
            self, "建分组",
            "分组名称（把当前勾选的 %d 台机器保存为此分组）：" % len(toks),
            text=default)
        if not ok:
            return
        name = str(name or "").strip()[:30]
        if not name:
            return QMessageBox.warning(self, "建分组", "分组名称不能为空")
        groups = [dict(g) for g in (getattr(self, "_groups", []) or [])
                  if g.get("name") != name]
        groups.append({"name": name, "tokens": list(toks)})
        if not self._post_groups(groups):
            return
        self.wall.set_groups(self._groups, select=name)
        self._on_wall_group_changed()
        self.log_event("已建分组「%s」：%d 台" % (name, len(toks)))

    def manage_groups(self):
        """管理分组：查看/选中/重命名/删除。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("管理分组")
        dlg.resize(620, 380)
        v = QVBoxLayout(dlg)
        tip = QLabel("分组保存在管理端：在监控视图勾选机器后点「建分组」即可保存；"
                     "在「分组」下拉里选某个组，画面墙只显示该组并自动勾选，直接对整组操作。")
        tip.setWordWrap(True)
        tip.setObjectName("auditTip")
        v.addWidget(tip)
        tb = QTableWidget(0, 4)
        tb.setHorizontalHeaderLabels(["分组", "台数", "成员", "操作"])
        tb.verticalHeader().setVisible(False)
        tb.setEditTriggers(QTableWidget.NoEditTriggers)
        tb.setColumnWidth(0, 110)
        tb.setColumnWidth(1, 50)
        tb.setColumnWidth(2, 260)
        tb.horizontalHeader().setStretchLastSection(True)
        v.addWidget(tb, 1)
        state = {"groups": [{"name": g["name"], "tokens": list(g["tokens"])}
                            for g in (getattr(self, "_groups", []) or [])]}

        def hosts(tokens):
            names = {r.get("token"): r.get("hostname")
                     for r in (getattr(self, "_rows_cache", []) or [])}
            return "、".join(str(names.get(t) or t[:8]) for t in tokens)

        def build():
            groups = state["groups"]
            tb.setRowCount(len(groups))
            for i, g in enumerate(groups):
                tb.setItem(i, 0, QTableWidgetItem(g["name"]))
                tb.setItem(i, 1, QTableWidgetItem(str(len(g["tokens"]))))
                tb.setItem(i, 2, QTableWidgetItem(hosts(g["tokens"])))
                w = QWidget()
                hl = QHBoxLayout(w)
                hl.setContentsMargins(2, 0, 2, 0)
                hl.setSpacing(4)
                b1 = QPushButton("选中")
                b1.clicked.connect(lambda _c=False, idx=i: pick(idx))
                b2 = QPushButton("改名")
                b2.clicked.connect(lambda _c=False, idx=i: rename(idx))
                b3 = QPushButton("删除")
                b3.clicked.connect(lambda _c=False, idx=i: remove(idx))
                for b in (b1, b2, b3):
                    b.setMinimumHeight(24)
                    b.setCursor(Qt.PointingHandCursor)
                    hl.addWidget(b)
                tb.setCellWidget(i, 3, w)

        def pick(idx):
            if idx < len(state["groups"]):
                name = state["groups"][idx]["name"]
                self.wall.set_groups(self._groups, select=name)
                self.wall._on_group_pick()
                dlg.accept()

        def rename(idx):
            g = state["groups"][idx]
            nm, ok = QInputDialog.getText(dlg, "重命名分组", "新的分组名称：", text=g["name"])
            if not ok:
                return
            nm = str(nm or "").strip()[:30]
            if not nm:
                return
            if any(k != idx and x["name"] == nm for k, x in enumerate(state["groups"])):
                return QMessageBox.warning(dlg, "重命名", "已有同名分组：%s" % nm)
            state["groups"][idx]["name"] = nm
            if self._post_groups(state["groups"]):
                build()

        def remove(idx):
            g = state["groups"][idx]
            if QMessageBox.question(
                    dlg, "删除分组",
                    "确定删除分组「%s」吗？（机器本身不受影响）" % g["name"]) != QMessageBox.Yes:
                return
            del state["groups"][idx]
            if self._post_groups(state["groups"]):
                build()

        build()
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(dlg.accept)
        row.addWidget(close)
        v.addLayout(row)
        dlg.exec_()

    def quick_push(self, action, payload=None, name=None):
        """右侧常驻面板用的即时控制：不弹“已下发”确认框，只写事件栏。"""
        tokens = self.selected_tokens()
        if not tokens:
            QMessageBox.warning(self, "提示",
                                "请先勾选要操作的学生机（画面墙卡片左上角，或列表“选择”列）。")
            return False
        try:
            r = self.api("post", "/api/enqueue",
                         json={"tokens": tokens, "action": action,
                               "payload": dict(payload or {})})
            if getattr(r, "status_code", 200) != 200:
                QMessageBox.warning(self, "下发失败", str(getattr(r, "text", ""))[:160])
                return False
        except Exception as e:
            QMessageBox.warning(self, "下发失败", str(e))
            return False
        self.log_event("%s 已下发到 %d 台" % (name or action, len(tokens)))
        return True

    def quick_black(self):
        self.quick_push("black_screen", {}, "黑屏静默")

    def quick_unlock(self):
        self.quick_push("unlock_screen", {}, "解除黑屏")

    def input_block_sel(self):
        self.quick_push("input_block", {}, "禁用键鼠")

    def input_unblock_sel(self):
        self.quick_push("input_unblock", {}, "解除键鼠禁用")

    def auto_select_online(self):
        """自动连接：把当前在线机器全部勾上（已离线的自动去掉）。"""
        rows = [r for r in (getattr(self, "_rows_cache", []) or [])
                if r.get("online") and r.get("token") and not r.get("local")]
        self.wall.select_all(False)
        on = set(r["token"] for r in rows)
        for tk, tile in self.wall.tiles.items():
            if tk in on:
                tile.set_checked(True)
                self.wall.selection_changed.emit(tk, True)
        self._checked = set(on)
        self._update_top_sel()
        self.log_event("自动连接：已勾选 %d 台在线机器" % len(on))

    def student_msg_switch(self, on):
        """教师端开关：允许/禁止学生发消息（学生端“消息”按钮随之可用/置灰）。"""
        try:
            r = self.api("post", "/api/student_msg_switch", json={"on": bool(on)})
            d = r.json() if hasattr(r, "json") else {}
            if not d.get("ok"):
                return QMessageBox.warning(self, "失败", d.get("error", "设置失败"))
        except Exception as e:
            return QMessageBox.warning(self, "失败", str(e))
        self.log_event("学生消息：" + ("已允许" if on else "已禁止"))
        QMessageBox.information(self, "学生消息",
                                "已允许学生给老师发消息。" if on else "已禁止学生发消息。")

    def _class_menu(self):
        btn = self.sender()
        m = QMenu(self)
        m.addAction("导入名单（CSV）…", self.import_roster)
        m.addAction("导出名单（CSV）…", self.export_roster)
        m.addAction("分组讨论…", self.make_groups)
        m.addSeparator()
        m.addAction("清理离线记录…", self.do_clean_offline)
        if isinstance(btn, QWidget):
            m.exec_(btn.mapToGlobal(btn.rect().bottomLeft()))

    # ---------- 右侧「消息」页签 ----------
    def _add_msg_line(self, text):
        if not hasattr(self, "msg_text"):
            return
        stamp = time.strftime("%H:%M %S")
        safe = str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self.msg_text.append(
            '<div style="margin:0 0 3px 0;">'
            '<span style="color:#86909C;">%s</span>'
            '<span style="color:#1D2129;">&nbsp;&nbsp;%s</span></div>' % (stamp, safe))
        if hasattr(self, "r_tabs") and self.r_tabs.currentIndex() != 1:
            self._msg_unread = getattr(self, "_msg_unread", 0) + 1
            self.r_tabs.setTabText(1, "消息(%d)" % self._msg_unread)

    def _clear_msgs(self):
        if hasattr(self, "msg_text"):
            self.msg_text.clear()
        self._msg_unread = 0
        if hasattr(self, "r_tabs"):
            self.r_tabs.setTabText(1, "消息")

    def _right_tab_changed(self, idx):
        if idx == 1:
            self._msg_unread = 0
            self.r_tabs.setTabText(1, "消息")

    def do_shutdown(self):
        """批量关机：课堂高频操作，不需要管理密码。"""
        self.push("shutdown", {}, action_name="远程关机", dangerous=False)

    def do_reboot(self):
        """批量重启：不需要管理密码。"""
        self.push("reboot", {}, action_name="远程重启", dangerous=False)

    def close_software_sel(self):
        """远程关闭软件：只弹一句确认提示（不需要密码），确认后关闭学生机正在运行的软件。

        学生端会跳过本软件自身/辅助窗口与系统桌面组件，避免误杀导致掉线或桌面异常；
        确认后只写事件记录，不再弹第二个“已下发”框，点一次确认即可。
        """
        tokens = self.selected_tokens()
        if not tokens:
            QMessageBox.warning(self, "提示",
                                "请先勾选要操作的学生机（画面墙卡片左上角，或列表“选择”列）。")
            return
        if QMessageBox.question(
                self, "远程关闭软件",
                "将关闭所选 %d 台学生机上正在运行的软件（系统桌面和本软件不受影响），确定吗？"
                % len(tokens)) != QMessageBox.Yes:
            return
        try:
            r = self.api("post", "/api/enqueue",
                         json={"tokens": tokens, "action": "close_software",
                               "payload": {}})
            if getattr(r, "status_code", 200) != 200:
                QMessageBox.warning(self, "下发失败",
                                    str(getattr(r, "text", ""))[:160])
                return
        except Exception as e:
            QMessageBox.warning(self, "下发失败", str(e))
            return
        self.log_event("远程关闭软件 已下发到 %d 台" % len(tokens))
        try:
            self.statusBar().showMessage("远程关闭软件：已下发到 %d 台学生机" % len(tokens), 5000)
        except Exception:
            pass

    def lock_sel(self):
        if self.push("lock_screen", {}):
            self._op_lock = True
            self._op_black = False
            self._refresh_active_ops()

    def black_sel(self):
        """黑屏静默：学生机全黑但仍可操作，讲课时用。解除走 unlock_sel（同一个覆盖层）。"""
        if self.push("black_screen", {}):
            self._op_black = True
            self._op_lock = False
            self._refresh_active_ops()

    def mute_sel(self):
        """禁止发声：课堂里最常见的就是学生戴耳机放音乐。"""
        if self.push("mute_off", {}, action_name="禁止发声"):
            self._op_mute = True
            self._refresh_active_ops()

    def unmute_sel(self):
        if self.push("mute_on", {}, action_name="恢复声音"):
            self._op_mute = False
            self._refresh_active_ops()

    def unlock_sel(self):
        if self.push("unlock_screen", {}):
            self._op_lock = False
            self._op_black = False
            self._refresh_active_ops()

    def usb_off(self):
        self.push("usb_off", {})

    def usb_on(self):
        self.push("usb_on", {})

    def send_msg(self, nonmodal=False):
        """发消息：先弹成块编辑器（可选范围、有预览和常用短语），再统一下发。"""
        sel = self.selected_tokens()
        try:
            machines = self.api("get", "/api/machines").json() or []
        except Exception:
            machines = []
        online = [m.get("token") for m in machines
                  if m.get("online") and m.get("token") and m.get("ip") != "127.0.0.1"]
        d = MessageDialog(len(sel), len(online), self)

        def _finish_send():
            tokens = sel if d.scope() == 0 else online
            if not tokens:
                return QMessageBox.warning(self, "提示", "没有可发送的对象。")
            try:
                self.api("post", "/api/enqueue",
                         json={"tokens": tokens, "action": "message",
                               "payload": {"text": d.text}})
            except Exception as e:
                return QMessageBox.warning(self, "发送失败", str(e))
            self.log_event("消息已发送到 %d 台：%s" % (len(tokens), d.text[:24]))

        if nonmodal:
            d.setModal(False)
            d.setWindowModality(Qt.NonModal)
            d.setAttribute(Qt.WA_DeleteOnClose, True)
            d.accepted.connect(_finish_send)
            d.show()
            d.raise_()
            try:
                d.activateWindow()
            except Exception:
                pass
            self._last_bar_dialog = d
            return d
        if d.exec_() != QDialog.Accepted:
            return None
        _finish_send()
        return None

    def send_file(self, nonmodal=False):
        """文件分发：一屏选文件直接发，不用先上传再从下拉框里挑。

        nonmodal=True（顶部悬浮栏菜单调用）：窗口用 show() 非模态打开并返回，
        不锁住悬浮栏，误击后可直接改点「文件收集」等其它菜单。
        """
        try:
            files = self.api("get", "/api/files").json() or []
        except Exception as e:
            return QMessageBox.warning(self, "文件分发", "读取文件列表失败：%s" % e)
        sel = self.selected_tokens()
        if not files:
            # 一个文件都没有时别直接报错，直接把上传对话框递到手上
            if nonmodal:
                up = UploadDialog("file", self)
                up.setModal(False)
                up.setWindowModality(Qt.NonModal)
                up.setAttribute(Qt.WA_DeleteOnClose, True)

                def _after_upload():
                    # 上传完成（accept）后再进入“选文件分发”窗口；同样非模态
                    try:
                        self._last_bar_dialog = self.send_file(nonmodal=True)
                    except Exception:
                        pass
                    try:
                        self._last_bar_dialog = getattr(self, "_last_bar_dialog", None)
                    except Exception:
                        pass

                up.accepted.connect(_after_upload)
                up.show()
                up.raise_()
                try:
                    up.activateWindow()
                except Exception:
                    pass
                self._last_bar_dialog = up
                return up
            UploadDialog("file", self).exec_()
            try:
                files = self.api("get", "/api/files").json() or []
            except Exception:
                files = []
            if not files:
                return
        if not sel:
            return QMessageBox.warning(self, "文件分发", "请先勾选要接收文件的学生机。")
        d = DistDialog(files, len(sel), self)

        def _finish_send(picked):
            try:
                self.api("post", "/api/enqueue",
                         json={"tokens": sel, "action": "receive_file",
                               "payload": {"name": picked}})
                self.log_event("文件已分发：%s → %d 台" % (picked, len(sel)))
            except Exception as e:
                QMessageBox.warning(self, "文件分发", "发送失败：%s" % e)

        if nonmodal:
            d.setModal(False)
            d.setWindowModality(Qt.NonModal)
            d.setAttribute(Qt.WA_DeleteOnClose, True)

            def _accepted():
                if getattr(d, "picked", ""):
                    _finish_send(d.picked)

            d.accepted.connect(_accepted)
            d.show()
            d.raise_()
            try:
                d.activateWindow()
            except Exception:
                pass
            self._last_bar_dialog = d
            return d
        if d.exec_() != QDialog.Accepted or not d.picked:
            return None
        _finish_send(d.picked)
        return None


    # ==================== 七视图页 ====================
    # 视图划分：监控/报告/策略/文件提交/答题卡/抢答竞赛/共享白板。
    # 监控视图=画面墙，报告视图=机器明细，其余五个在这里构建。
    # 每个视图只在切到它时刷新（currentChanged），避免后台每 3 秒发一堆请求。

    def _mk_table(self, headers, widths=None):
        tb = QTableWidget(0, len(headers))
        tb.setHorizontalHeaderLabels(headers)
        tb.verticalHeader().setVisible(False)
        tb.setEditTriggers(QTableWidget.NoEditTriggers)
        tb.setSelectionBehavior(QTableWidget.SelectRows)
        tb.setAlternatingRowColors(True)
        tb.horizontalHeader().setStretchLastSection(True)
        for i, wd in enumerate(widths or []):
            tb.setColumnWidth(i, wd)
        return tb

    def _build_extra_views(self, tabs):
        """构建策略 / 文件提交 / 答题卡 / 抢答竞赛 / 共享白板 五个视图。"""
        # ---------- 策略视图 ----------
        w = QWidget()
        w.setObjectName("viewPolicy")
        tabs.addTab(w, "策略视图")
        v = QVBoxLayout(w)
        tip = QLabel("策略视图：查看并更改学生机的上网与应用策略。"
                     "策略只作用于勾选的机器；解除时留空直接点解除。")
        tip.setObjectName("auditTip")
        v.addWidget(tip)

        body = QHBoxLayout()
        left = QVBoxLayout()
        left.setSpacing(6)

        _sec = QLabel("网页限制")
        _sec.setObjectName("formSec")
        left.addWidget(_sec)
        left.addWidget(QLabel("每行一个域名，不带 http://"))
        self.pol_sites = QPlainTextEdit()
        self.pol_sites.setPlaceholderText("game.qq.com\ndouyin.com")
        self.pol_sites.setFixedHeight(84)
        self.pol_sites.setMaximumWidth(520)
        left.addWidget(self.pol_sites)
        r1 = QHBoxLayout()
        b = QPushButton("下发网页限制")
        b.clicked.connect(self._pol_web_on)
        r1.addWidget(b)
        b = QPushButton("解除网页限制")
        b.clicked.connect(lambda: self.push("web_unblock", {}))
        r1.addWidget(b)
        r1.addStretch()
        left.addLayout(r1)

        _sec = QLabel("程序限制")
        _sec.setObjectName("formSec")
        left.addWidget(_sec)
        left.addWidget(QLabel("每行一个进程名，如 qq、wechat"))
        self.pol_apps = QPlainTextEdit()
        self.pol_apps.setPlaceholderText("qq\nwechat")
        self.pol_apps.setFixedHeight(76)
        self.pol_apps.setMaximumWidth(520)
        left.addWidget(self.pol_apps)
        r2 = QHBoxLayout()
        b = QPushButton("下发程序限制")
        b.clicked.connect(self._pol_app_on)
        r2.addWidget(b)
        b = QPushButton("解除程序限制")
        b.clicked.connect(lambda: self.push("app_unblock", {}))
        r2.addWidget(b)
        r2.addStretch()
        left.addLayout(r2)

        _sec = QLabel("USB 存储")
        _sec.setObjectName("formSec")
        left.addWidget(_sec)
        r3 = QHBoxLayout()
        b = QPushButton("禁用 USB 存储")
        b.clicked.connect(lambda: self.push("usb_off", {}))
        r3.addWidget(b)
        b = QPushButton("启用 USB 存储")
        b.clicked.connect(lambda: self.push("usb_on", {}))
        r3.addWidget(b)
        r3.addStretch()
        left.addLayout(r3)

        # 功能边界说明：这句话能挡掉最常见的误用（以为它等于断网）
        hint = QLabel(
            "说明：网页限制只挡上面列出的域名，程序限制只结束名单里的进程，"
            "都不会影响学生机与管理端的通信。\n"
            "需要让学生完全静下来时，用「批量锁定」或「黑屏静默」，不要指望这两项。")
        hint.setObjectName("hintCard")
        hint.setWordWrap(True)
        hint.setMaximumWidth(520)
        left.addWidget(hint)
        left.addStretch()
        body.addLayout(left, 1)

        right = QVBoxLayout()
        right.addWidget(QLabel("最近的策略操作"))
        self.pol_table = self._mk_table(["时间", "机器", "策略", "详情"], [140, 130, 110])
        right.addWidget(self.pol_table, 1)
        rr = QHBoxLayout()
        b = QPushButton("刷新")
        b.clicked.connect(self.refresh_policy)
        rr.addWidget(b)
        rr.addStretch()
        right.addLayout(rr)
        body.addLayout(right, 1)
        v.addLayout(body, 1)

        # ---------- 文件提交视图 ----------
        # 文件收集页是左列表 + 右详情 + 交/未交统计，老师能直接看出谁没交
        w = QWidget()
        w.setObjectName("viewSubmit")
        tabs.addTab(w, "文件提交视图")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)

        self.sub_kpi = {}
        kbox, self.sub_kpi = kpi_row([
            ("files", KpiCard("已收文件", "0 份", "双击一行直接下载", "#2E7CF6")),
            ("students", KpiCard("已交学生", "0 台", "按机器去重统计", "#00A65A")),
            ("size", KpiCard("总大小", "0 KB", "含所有附件", "#1D2129")),
            ("recent", KpiCard("最近提交", "—", "学生提交时间", "#FF7D00")),
        ])
        v.addWidget(kbox)

        # 上传中进度面板：学生端正在上传时实时显示（老师不用等传完才看到列表多一行）
        self.sub_up_panel = QWidget()
        self.sub_up_panel.setObjectName("subUpPanel")
        self.sub_up_panel.setVisible(False)
        self.sub_up_layout = QVBoxLayout(self.sub_up_panel)
        self.sub_up_layout.setContentsMargins(10, 6, 10, 6)
        self.sub_up_layout.setSpacing(3)
        self._sub_up_rows = {}
        v.addWidget(self.sub_up_panel)

        self.sub_stack = QStackedWidget()
        v.addWidget(self.sub_stack, 1)
        self.sub_empty = EmptyState(
            "还没有学生提交文件",
            "在学生端浮动工具栏点「交作业」，或在这里下发一次「文件收集」任务，\n"
            "学生提交后会实时出现在这个列表里。",
            "下发文件收集任务", self.do_collect)
        self.sub_stack.addWidget(self.sub_empty)

        body = QWidget()
        hb = QHBoxLayout(body)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(10)

        list_panel, list_box = panel("提交列表", "双击下载")
        self.sub_table = self._mk_table(["主机", "功能室", "文件名", "大小", "提交时间"],
                                        [130, 100, 300, 84])
        self.sub_table.doubleClicked.connect(lambda _i: self._sub_download())
        self.sub_table.itemSelectionChanged.connect(self._sub_detail)
        list_box.addWidget(self.sub_table, 1)
        hb.addWidget(list_panel, 7)

        det_panel, det_box = panel("文件详情", "")
        self.sub_detail = QLabel("在上表选一行，这里显示文件位置与操作。")
        self.sub_detail.setWordWrap(True)
        self.sub_detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.sub_detail.setStyleSheet("color:#4E5969; font-size:12px; line-height:170%;")
        det_box.addWidget(self.sub_detail)
        self.sub_btn_dl = QPushButton("下载这个文件")
        self.sub_btn_dl.clicked.connect(self._sub_download)
        det_box.addWidget(self.sub_btn_dl)
        self.sub_btn_open = QPushButton("打开所在文件夹")
        self.sub_btn_open.clicked.connect(self._sub_open_dir)
        det_box.addWidget(self.sub_btn_open)
        self.sub_btn_open_root = QPushButton("打开学生提交文件夹")
        self.sub_btn_open_root.setToolTip("打开教师机桌面「课堂管理系统 / 学生提交」，所有学生上交的作业都在这里")
        self.sub_btn_open_root.clicked.connect(self._sub_open_root)
        det_box.addWidget(self.sub_btn_open_root)
        det_box.addSpacing(8)
        # 交/未交统计：靠这个提醒"还有 12 台没交"
        self.sub_miss = QLabel("")
        self.sub_miss.setWordWrap(True)
        self.sub_miss.setStyleSheet("color:#86909C; font-size:12px; line-height:170%;")
        det_box.addWidget(self.sub_miss)
        det_box.addStretch()
        hb.addWidget(det_panel, 4)
        self.sub_stack.addWidget(body)

        row = QHBoxLayout()
        row.setSpacing(8)
        b = QPushButton("刷新")
        b.clicked.connect(self._sub_force_refresh)
        row.addWidget(b)
        b = QPushButton("下发文件收集")
        b.setObjectName("primaryBtn")
        b.clicked.connect(self.do_collect)
        row.addWidget(b)
        b = QPushButton("下载选中")
        b.clicked.connect(self._sub_download)
        row.addWidget(b)
        b = QPushButton("清空已收文件")
        b.setObjectName("dangerBtn")
        b.clicked.connect(self._sub_clear)
        row.addWidget(b)
        row.addStretch()
        self.sub_stat = QLabel("")
        self.sub_stat.setObjectName("auditTip")
        row.addWidget(self.sub_stat)
        v.addLayout(row)

        # ---------- 答题卡视图 ----------
        # 考试页是"顶部概览 + 逐题正确率 + 得分榜"，一屏看完考试状态；
        # 之前我们只有一个空表格，没开考时整页全白，看着像功能没做。
        w = QWidget()
        w.setObjectName("viewExam")
        tabs.addTab(w, "答题卡视图")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)

        self.exam_kpi = {}
        kbox, self.exam_kpi = kpi_row([
            ("paper", KpiCard("当前试卷", "未开始", "还没有下发考试", "#1D2129")),
            ("count", KpiCard("已交卷", "0 人", "交卷后自动判分", "#2E7CF6")),
            ("avg", KpiCard("平均分", "—", "满分 —", "#00A65A")),
            ("time", KpiCard("剩余时间", "—", "开始后计时", "#FF7D00")),
        ])
        v.addWidget(kbox)

        self.exam_stack = QStackedWidget()
        v.addWidget(self.exam_stack, 1)

        # 空态：没考试时给一条明确的路，而不是一片白
        self.exam_empty = EmptyState(
            "还没有进行中的考试",
            "编辑一份试卷（选择 / 判断 / 填空 / 简答），设好分值和答题时间，\n"
            "一键下发到全班；学生交卷后客观题自动判分，这里会显示逐题正确率和得分榜。",
            "编辑试卷并开始考试", self.exam_paper)
        self.exam_stack.addWidget(self.exam_empty)

        # 主体：左逐题正确率，右得分榜
        body = QWidget()
        hb = QHBoxLayout(body)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(10)

        bars_panel, bars_box = panel("逐题正确率", "红色表示该题多数人答错，需要重讲")
        self.exam_bars = RateBars()
        sb = QScrollArea()
        sb.setWidgetResizable(True)
        sb.setFrameShape(QFrame.NoFrame)
        sb.setWidget(self.exam_bars)
        bars_box.addWidget(sb, 1)
        hb.addWidget(bars_panel, 4)

        rank_panel, rank_box = panel("得分榜", "")
        self.exam_table = self._mk_table(["名次", "机器", "得分", "正确率", "逐题"],
                                         [56, 150, 92, 76])
        self.exam_table.doubleClicked.connect(lambda _i: self.exam_result())
        rank_box.addWidget(self.exam_table, 1)
        hb.addWidget(rank_panel, 6)
        self.exam_stack.addWidget(body)

        # 底部操作条
        op = QHBoxLayout()
        op.setSpacing(8)
        b = QPushButton("编辑试卷并开始考试")
        b.setObjectName("primaryBtn")
        b.clicked.connect(self.exam_paper)
        op.addWidget(b)
        b = QPushButton("查看答题详情")
        b.clicked.connect(self.exam_result)
        op.addWidget(b)
        b = QPushButton("导出成绩")
        b.clicked.connect(self.exam_export)
        op.addWidget(b)
        b = QPushButton("结束考试")
        b.setObjectName("dangerBtn")
        b.clicked.connect(self.exam_stop)
        op.addWidget(b)
        b = QPushButton("刷新")
        b.clicked.connect(self.refresh_exam)
        op.addWidget(b)
        op.addStretch()
        self.exam_stat = QLabel("尚未发起考试")
        self.exam_stat.setObjectName("auditTip")
        op.addWidget(self.exam_stat)
        v.addLayout(op)

        # 考试剩余时间每秒走一格，老师不用自己算
        self._exam_rows = []
        self._exam_deadline = 0
        self.exam_timer = QTimer(self)
        self.exam_timer.setInterval(1000)
        self.exam_timer.timeout.connect(self._tick_exam)
        self.exam_timer.start()

        # ---------- 抢答竞赛视图 ----------
        # 抢答页是"题面大卡片 + 计时 + 实时榜单"，抢答时老师要能一眼看到谁先按的
        w = QWidget()
        w.setObjectName("viewQuiz")
        tabs.addTab(w, "抢答竞赛视图")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)

        self.quiz_kpi = {}
        kbox, self.quiz_kpi = kpi_row([
            ("kind", KpiCard("当前活动", "未开始", "签到 / 调查 / 抢答", "#1D2129")),
            ("joined", KpiCard("已应答", "0 台", "按提交先后排序", "#2E7CF6")),
            ("first", KpiCard("第一名", "—", "抢答最快的那台", "#00A65A")),
            ("left", KpiCard("剩余时间", "—", "开始后计时", "#FF7D00")),
        ])
        v.addWidget(kbox)

        self.quiz_stack = QStackedWidget()
        v.addWidget(self.quiz_stack, 1)
        self.quiz_empty = EmptyState(
            "还没有发起课堂互动",
            "签到看谁到了、课堂调查收全班观点、抢答竞赛比谁手快。\n"
            "发起后这里会显示题面、计时和实时应答榜单。",
            "发起抢答竞赛", self.do_quiz)
        self.quiz_stack.addWidget(self.quiz_empty)

        body = QWidget()
        hb = QHBoxLayout(body)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(10)

        # 左：题面卡（大字题干 + 选项 + 类型徽章）
        q_panel, q_box = panel("题面", "")
        self.quiz_kind_badge = Badge("未开始", "idle")
        q_box.addWidget(self.quiz_kind_badge, 0, Qt.AlignLeft)
        self.quiz_title = QLabel("—")
        self.quiz_title.setWordWrap(True)
        self.quiz_title.setStyleSheet(
            "color:#1D2129; font-size:17px; font-weight:600; line-height:160%;")
        q_box.addWidget(self.quiz_title)
        self.quiz_opts = QLabel("")
        self.quiz_opts.setWordWrap(True)
        self.quiz_opts.setStyleSheet("color:#4E5969; font-size:13px; line-height:180%;")
        q_box.addWidget(self.quiz_opts)
        # 调查/选择题的选项分布：光看名字列表看不出倾向，必须画成条
        self.quiz_dist = RateBars()
        self.quiz_dist.setVisible(False)
        q_box.addWidget(self.quiz_dist, 1)
        q_box.addStretch()
        self.quiz_tip = QLabel("")
        self.quiz_tip.setWordWrap(True)
        self.quiz_tip.setStyleSheet("color:#86909C; font-size:12px;")
        q_box.addWidget(self.quiz_tip)
        hb.addWidget(q_panel, 5)

        # 右：实时榜单
        r_panel, r_box = panel("实时应答", "按提交时间排序，第一名带奖章")
        self.quiz_table = self._mk_table(["名次", "机器", "作答", "时间"], [56, 140, 150, 92])
        r_box.addWidget(self.quiz_table, 1)
        hb.addWidget(r_panel, 5)
        self.quiz_stack.addWidget(body)

        row = QHBoxLayout()
        row.setSpacing(8)
        for label, cb, primary in (("发起签到", self.do_signin, False),
                                   ("课堂调查", self.do_survey, False),
                                   ("抢答竞赛", self.do_quiz, True)):
            b = QPushButton(label)
            if primary:
                b.setObjectName("primaryBtn")
            b.clicked.connect(cb)
            row.addWidget(b)
        b = QPushButton("刷新")
        b.clicked.connect(self.refresh_interact)
        row.addWidget(b)
        row.addStretch()
        self.quiz_stat = QLabel("尚未发起互动")
        self.quiz_stat.setObjectName("auditTip")
        row.addWidget(self.quiz_stat)
        v.addLayout(row)

        # ---------- 共享白板视图 ----------
        w = QWidget()
        w.setObjectName("viewBoard")
        tabs.addTab(w, "共享白板视图")
        v = QVBoxLayout(w)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        for name, col in (("红", "#F53F3F"), ("蓝", "#2E7CF6"),
                          ("黑", "#1D2129"), ("绿", "#00B42A")):
            b = QPushButton(name)
            b.setFixedWidth(44)
            b.clicked.connect(lambda _c=False, x=col: self._board_color(x))
            bar.addWidget(b)
        self.board_tool = QComboBox()
        for txt, code in (("画笔", "pen"), ("直线", "line"), ("矩形", "rect"),
                          ("椭圆", "ellipse"), ("箭头", "arrow"),
                          ("文字", "text"), ("橡皮", "erase")):
            self.board_tool.addItem(txt, code)
        self.board_tool.currentIndexChanged.connect(self._board_tool_change)
        bar.addWidget(self.board_tool)
        bar.addWidget(QLabel("粗细"))
        self.board_w = QComboBox()
        self.board_w.addItems(["2", "3", "5", "8"])
        self.board_w.setCurrentText("3")
        self.board_w.currentTextChanged.connect(self._board_width)
        bar.addWidget(self.board_w)
        b = QPushButton("清空白板")
        b.clicked.connect(self._board_clear)
        bar.addWidget(b)
        self.board_share_btn = QPushButton("开始共享到学生机")
        self.board_share_btn.setCheckable(True)
        self.board_share_btn.toggled.connect(self._board_toggle_share)
        bar.addWidget(self.board_share_btn)
        bar.addStretch()
        v.addLayout(bar)

        self.board_canvas = BoardCanvas(self)
        v.addWidget(self.board_canvas, 1)
        hint = QLabel("学生机收到后会全屏显示这块白板；你在这里画，那边同步出现。"
                      "不锁键鼠，学生可以继续操作自己的机器。")
        hint.setObjectName("auditTip")
        v.addWidget(hint)

        self._board_shared = False
        self.board_canvas.on_stroke_end = self._board_push
        # 80ms 推送一拍 + 学生端长轮询：笔迹跟手，不再等 300ms 定时器
        self._board_timer = QTimer(self)
        self._board_timer.timeout.connect(self._board_push)
        self._board_timer.start(80)

    # ---- 策略视图动作 ----
    def _pol_web_on(self):
        sites = [x.strip() for x in self.pol_sites.toPlainText().splitlines() if x.strip()]
        if not sites:
            QMessageBox.information(self, "网页限制", "请先填写要禁止的域名（每行一个）。")
            return
        self.push("web_block", {"sites": sites})

    def _pol_app_on(self):
        apps = [x.strip() for x in self.pol_apps.toPlainText().splitlines() if x.strip()]
        if not apps:
            QMessageBox.information(self, "程序限制", "请先填写要禁止的进程名（每行一个）。")
            return
        self.push("app_block", {"apps": apps})

    def refresh_policy(self, silent=False):
        try:
            rows = self.api("get", "/api/audit").json() or []
        except Exception:
            return
        keep = []
        for r in rows:
            ev = str(r.get("event") or "")
            det = str(r.get("detail") or "")
            if any(k in ev + det for k in ("网页", "程序", "USB", "U盘", "策略")):
                keep.append(r)
        sig = tuple((r.get("ts"), r.get("ip"), r.get("event"), r.get("detail")) for r in keep)
        if silent and sig == getattr(self, "_policy_sig", None):
            return
        self._policy_sig = sig
        self.pol_table.setRowCount(len(keep))
        for i, r in enumerate(keep):
            self.pol_table.setItem(i, 0, QTableWidgetItem(
                time.strftime("%m-%d %H:%M:%S", time.localtime(r.get("ts", 0)))))
            self.pol_table.setItem(i, 1, QTableWidgetItem(str(r.get("ip") or "")))
            self.pol_table.setItem(i, 2, QTableWidgetItem(str(r.get("event") or "")))
            self.pol_table.setItem(i, 3, QTableWidgetItem(str(r.get("detail") or "")))

    # ---- 文件提交视图动作 ----
    def _sub_force_refresh(self):
        self._sub_sig = None
        self._sub_machines_cache = None
        self.refresh_submissions(force=True)
        self._refresh_upload_progress()

    def refresh_submissions(self, silent=False, force=False):
        """拉取提交列表并刷新界面。

        silent=True 供定时器自动调用：数据没变时不重建表格（不闪、不丢选中）；
        有新提交时高亮新行并写事件提示——以前只在切到本视图或点「刷新」时才拉，
        学生交了文件老师不点一下界面就永远看不到。
        """
        try:
            rows = self.api("get", "/api/submissions").json() or []
        except Exception:
            if not silent:
                self.sub_stat.setText("读取失败：连不上管理端服务")
            return
        ids = [r.get("id") for r in rows if r.get("id") is not None]
        max_id = max(ids) if ids else 0
        sig = (len(rows), max_id, sum(int(r.get("size") or 0) for r in rows))
        if silent and not force and sig == getattr(self, "_sub_sig", None):
            return
        self._sub_sig = sig

        # 记录重建前的选中行与滚动位置，刷新后恢复
        cur_id = None
        r0 = self.sub_table.currentRow()
        if r0 >= 0:
            it0 = self.sub_table.item(r0, 2)
            if it0 is not None:
                cur_id = it0.data(Qt.UserRole)
        try:
            scroll_v = self.sub_table.verticalScrollBar().value()
        except Exception:
            scroll_v = 0

        self._sub_rows = rows

        # 新提交检测：首次加载只记基准；之后新出现的 id 高亮并写事件
        known = getattr(self, "_sub_known_ids", None)
        known_now = set(ids)
        new_ids = set()
        if known is None:
            self._sub_known_ids = set(known_now)
        else:
            new_ids = known_now - known
            if new_ids:
                now_ts = time.time()
                d = getattr(self, "_sub_new_ids", {}) or {}
                for i in new_ids:
                    d[i] = now_ts
                self._sub_new_ids = d
                for r in rows:
                    if r.get("id") in new_ids:
                        self.log_event("收到新提交：%s · %s（%.1f KB）" % (
                            r.get("hostname") or "学生机",
                            r.get("filename") or "",
                            int(r.get("size") or 0) / 1024.0))
            self._sub_known_ids = set(known_now)
        seen = getattr(self, "_sub_seen_max", None)
        self._sub_seen_max = max_id if seen is None else max(int(seen), max_id)

        if new_ids:
            self.sub_stat.setText("共 %d 份提交 · 新增 %d 份（已高亮）" % (len(rows), len(new_ids)))
        else:
            self.sub_stat.setText("共 %d 份提交" % len(rows))
        self.sub_stack.setCurrentIndex(1 if rows else 0)

        # 概览条：份数 / 提交人数 / 总大小 / 最近一次
        who = []
        total_sz = 0
        latest = 0
        for r in rows:
            h = r.get("hostname") or ""
            if h and h not in who:
                who.append(h)
            total_sz += int(r.get("size") or 0)
            latest = max(latest, int(r.get("uploaded_at") or 0))
        self.sub_kpi["files"].set_value("%d 份" % len(rows), "双击一行直接下载")
        self.sub_kpi["students"].set_value("%d 台" % len(who), "按机器去重统计")
        self.sub_kpi["size"].set_value(
            "%.1f MB" % (total_sz / 1048576.0) if total_sz >= 1048576
            else "%.0f KB" % (total_sz / 1024.0), "含所有附件")
        self.sub_kpi["recent"].set_value(
            time.strftime("%m-%d %H:%M", time.localtime(latest)) if latest else "—",
            "最近一次提交")

        # 新行高亮：90 秒内保持浅绿底色，过期自动恢复
        now_h = time.time()
        new_map = getattr(self, "_sub_new_ids", {}) or {}
        for k in [k for k, ts in new_map.items() if now_h - ts > 90]:
            new_map.pop(k, None)

        self.sub_table.blockSignals(True)
        self.sub_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            rid = r.get("id")
            is_new = rid in new_map
            vals = [
                str(r.get("hostname") or ""),
                str(r.get("room") or ""),
                ("【新】" if is_new else "") + str(r.get("filename") or ""),
                None,
                time.strftime("%m-%d %H:%M", time.localtime(r.get("uploaded_at") or 0)),
            ]
            sz = int(r.get("size") or 0)
            vals[3] = ("%.1f KB" % (sz / 1024.0) if sz < 1048576
                       else "%.1f MB" % (sz / 1048576.0))
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if c == 2:
                    item.setData(Qt.UserRole, rid)
                if is_new:
                    item.setBackground(QBrush(QColor("#E8F8EF")))
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                self.sub_table.setItem(i, c, item)
        # 恢复之前选中的行，避免自动刷新时右侧详情/下载目标跳走
        if cur_id is not None:
            for i, r in enumerate(rows):
                if r.get("id") == cur_id:
                    self.sub_table.selectRow(i)
                    break
        self.sub_table.blockSignals(False)
        try:
            self.sub_table.verticalScrollBar().setValue(scroll_v)
        except Exception:
            pass

        # 未交名单：拿全班机器列表对比（缓存 5 秒，自动刷新不必每次都拉机器表）
        now = time.time()
        mc = getattr(self, "_sub_machines_cache", None)
        if mc and now - mc[0] < 5.0:
            machines = mc[1]
        else:
            try:
                machines = self.api("get", "/api/machines").json() or []
            except Exception:
                machines = []
            self._sub_machines_cache = (now, machines)
        names = [m.get("hostname") or "" for m in machines if m.get("hostname")]
        miss = [n for n in names if n not in who]
        if names:
            self.sub_miss.setText(
                "<b>提交情况</b><br>已交 %d 台 / 全班 %d 台<br>"
                "<span style='color:#D93026;'>未交 %d 台</span>%s"
                % (len(who), len(names), len(miss),
                   ("：" + "、".join(miss[:12]) + ("…" if len(miss) > 12 else "")) if miss else ""))
        else:
            self.sub_miss.setText("<b>提交情况</b><br>已交 %d 台" % len(who))
        self._sub_detail()

    def _refresh_upload_progress(self):
        """显示“正在上传”面板：数据来自服务端实时记录的上传字节数。"""
        if not hasattr(self, "sub_up_panel"):
            return
        try:
            items = self.api("get", "/api/submit_progress").json() or []
        except Exception:
            items = []
        if not isinstance(items, list):
            items = []
        items = [x for x in items if isinstance(x, dict)]
        rows = getattr(self, "_sub_up_rows", None)
        if rows is None:
            rows = {}
            self._sub_up_rows = rows
        if not items:
            for key in list(rows.keys()):
                w = rows.pop(key)
                try:
                    w["box"].setParent(None)
                    w["box"].deleteLater()
                except Exception:
                    pass
            if self.sub_up_panel.isVisible():
                self.sub_up_panel.setVisible(False)
            return
        keys = set()
        for it in items:
            key = "%s|%s" % (it.get("token"), it.get("filename"))
            keys.add(key)
            host = it.get("hostname") or "学生机"
            room = it.get("room") or ""
            fname = it.get("filename") or ""
            total = int(it.get("total") or 0)
            done = int(it.get("done") or 0)
            pct = max(0, min(100, int(it.get("percent") or 0)))
            text = "%s%s 正在上传：%s   %d%%（%.1f / %.1f MB）" % (
                host, ("（%s）" % room) if room else "", fname, pct,
                done / 1048576.0, total / 1048576.0)
            w = rows.get(key)
            if not w:
                box = QWidget()
                bl = QVBoxLayout(box)
                bl.setContentsMargins(0, 0, 0, 2)
                bl.setSpacing(2)
                lb = QLabel(text)
                lb.setStyleSheet("color:#1557C0; font-size:12px; font-weight:600;")
                pb = QProgressBar()
                pb.setRange(0, 100)
                pb.setValue(pct)
                pb.setFixedHeight(14)
                pb.setTextVisible(False)
                bl.addWidget(lb)
                bl.addWidget(pb)
                self.sub_up_layout.addWidget(box)
                rows[key] = {"box": box, "lb": lb, "pb": pb}
            else:
                w["lb"].setText(text)
                w["pb"].setValue(pct)
        for key in list(rows.keys()):
            if key not in keys:
                w = rows.pop(key)
                try:
                    w["box"].setParent(None)
                    w["box"].deleteLater()
                except Exception:
                    pass
        if not self.sub_up_panel.isVisible():
            self.sub_up_panel.setVisible(True)

    def _sub_live_tick(self):
        """全局定时器：在文件提交视图时自动刷新列表 + 上传进度；在别的页也提醒新提交。"""
        if not self.isVisible():
            return
        try:
            w = self.tabs.currentWidget()
            is_sub = bool(w is not None and w.objectName() == "viewSubmit")
        except Exception:
            is_sub = False
        if is_sub:
            self.refresh_submissions(silent=True)
            self._refresh_upload_progress()
            return
        self._sub_live_n = getattr(self, "_sub_live_n", 0) + 1
        if self._sub_live_n % 2:
            return
        try:
            d = self.api("get", "/api/submissions_latest").json() or {}
        except Exception:
            return
        if not isinstance(d, dict):
            return
        try:
            mx = int(d.get("max_id") or 0)
        except Exception:
            return
        if getattr(self, "_sub_seen_max", None) is None:
            self._sub_seen_max = mx
            return
        if mx > int(self._sub_seen_max or 0):
            self._sub_seen_max = mx
            self._sub_known_ids = None      # 切到视图时重新建立基准，不重复高亮
            self.log_event("有新的学生提交（最新编号 #%d），切到「文件提交视图」查看" % mx)

    def _sub_detail(self):
        """右侧详情：把选中那行摊开，避免老师下载前还要去猜文件在哪。"""
        r = self.sub_table.currentRow()
        if r < 0 or r >= len(getattr(self, "_sub_rows", [])):
            self.sub_detail.setText("在上表选一行，这里显示文件位置与操作。")
            return
        x = self._sub_rows[r]
        sz = int(x.get("size") or 0)
        path = str(x.get("path") or "")
        folder = os.path.dirname(path) if path else ""
        self.sub_detail.setText(
            "<b>%s</b><br>"
            "<span style='color:#86909C;'>来源机器</span>　%s<br>"
            "<span style='color:#86909C;'>功能室　　</span>　%s<br>"
            "<span style='color:#86909C;'>文件大小</span>　%s<br>"
            "<span style='color:#86909C;'>提交时间</span>　%s<br>"
            "<span style='color:#86909C;'>存放位置</span>　%s"
            % (x.get("filename") or "(未命名)",
               x.get("hostname") or "—",
               x.get("room") or "—",
               "%.1f MB" % (sz / 1048576.0) if sz >= 1048576 else "%.1f KB" % (sz / 1024.0),
               time.strftime("%Y-%m-%d %H:%M:%S",
                             time.localtime(x.get("uploaded_at") or 0)),
               folder or "—"))

    def _sub_open_dir(self):
        """打开文件所在目录：老师改作业往往要批量看，不是一个个下载。"""
        r = self.sub_table.currentRow()
        if r < 0 or r >= len(getattr(self, "_sub_rows", [])):
            return QMessageBox.information(self, "打开文件夹", "请先在上表选中一份提交。")
        sid = self._sub_rows[r].get("id")
        try:
            d = self.api("get", "/api/submissions").json() or []
        except Exception:
            d = []
        path = ""
        for x in d:
            if x.get("id") == sid:
                path = str(x.get("path") or x.get("saved_path") or "")
                break
        folder = os.path.dirname(path) if path else ""
        if not folder or not os.path.isdir(folder):
            return QMessageBox.information(
                self, "打开文件夹",
                "服务端没有记录这份文件的存放路径。\n请用「下载选中」保存到你指定的位置。")
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _sub_open_root(self):
        """打开学生提交总文件夹（教师机桌面「课堂管理系统 / 学生提交」）。"""
        d = ""
        try:
            r = self.api("get", "/api/submissions_dir").json() or {}
            d = str(r.get("dir") or "")
        except Exception:
            d = ""
        if not d or not os.path.isdir(d):
            d = os.path.join(export_dir(), "学生提交")
            try:
                os.makedirs(d, exist_ok=True)
            except Exception:
                pass
        if not d or not os.path.isdir(d):
            return QMessageBox.information(self, "打开文件夹", "提交文件夹尚未创建（还没有学生提交文件）。")
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def _sub_download(self):
        r = self.sub_table.currentRow()
        if r < 0:
            QMessageBox.information(self, "下载", "请先选中一份提交。")
            return
        it = self.sub_table.item(r, 2)
        sid = it.data(Qt.UserRole) if it else None
        if not sid:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "保存文件",
            os.path.join(export_dir(), it.text() or "submission.bin"))
        if not path:
            return
        try:
            resp = self.api("get", "/api/download_submission", params={"id": sid})
            with open(path, "wb") as f:
                f.write(resp.content)
        except Exception as e:
            QMessageBox.warning(self, "下载失败", str(e))
            return
        QMessageBox.information(self, "已保存", path)

    def _sub_clear(self):
        if QMessageBox.question(self, "清空已收文件",
                                "确定清空服务器上的提交记录与文件？\n"
                                "（学生机上的原件不受影响）") != QMessageBox.Yes:
            return
        try:
            self.api("post", "/api/submit_clear", json={})
        except Exception as e:
            QMessageBox.warning(self, "清空失败", str(e))
            return
        self.refresh_submissions()

    # ---- 答题卡视图动作 ----
    def refresh_exam(self, silent=False):
        try:
            r = self.api("get", "/api/exam_result").json()
        except Exception:
            if not silent:
                self.exam_stat.setText("读取失败：连不上管理端服务")
            return
        rows = r.get("rows") or []
        qs = r.get("questions") or []
        total = r.get("total") or 0
        # 数据签名：不含 started（倒计时由 _tick_exam 每秒本地走），
        # 数据没变时自动刷新不重建控件，避免表格闪动/丢失选择
        sig = json.dumps({"paper": r.get("paper") or "", "title": r.get("title") or "",
                          "total": total, "questions": qs, "rows": rows},
                         sort_keys=True, ensure_ascii=False, default=str)
        if silent and sig == getattr(self, "_exam_sig", None):
            started0 = r.get("started") or 0
            secs0 = int(r.get("seconds") or 0)
            self._exam_deadline = (started0 + secs0) if (started0 and secs0) else 0
            self._tick_exam()
            return
        self._exam_sig = sig
        self._exam_rows = rows

        if not r.get("paper"):
            # 没开考：概览条归零 + 显示空态引导，而不是留一整片白
            self.exam_stat.setText("尚未发起考试")
            self.exam_stack.setCurrentIndex(0)
            self._exam_deadline = 0
            self.exam_kpi["paper"].set_value("未开始", "还没有下发考试")
            self.exam_kpi["count"].set_value("0 人", "交卷后自动判分")
            self.exam_kpi["avg"].set_value("—", "满分 —")
            self.exam_kpi["time"].set_value("—", "开始后计时")
            self.exam_table.setRowCount(0)
            self.exam_bars.set_data([])
            return

        self.exam_stack.setCurrentIndex(1)
        title = r.get("title") or "考试"
        self.exam_stat.setText("%s　已交卷 %d 人　满分 %s" % (title, len(rows), total))

        # 剩余时间：服务端给 started + seconds，本地每秒递减
        started = r.get("started") or 0
        secs = int(r.get("seconds") or 0)
        self._exam_deadline = (started + secs) if (started and secs) else 0
        self._tick_exam()

        scores = [float(x.get("score") or 0) for x in rows]
        avg = (sum(scores) / len(scores)) if scores else 0.0
        full = float(total or 0) or 1.0
        self.exam_kpi["paper"].set_value(title[:12], "%d 道题 · 满分 %s" % (len(qs), total))
        self.exam_kpi["count"].set_value("%d 人" % len(rows),
                                        "最高 %s 分" % (int(max(scores)) if scores else 0))
        self.exam_kpi["avg"].set_value("%.1f" % avg,
                                       "平均正确率 %.0f%%" % (avg / full * 100.0))

        # 逐题正确率：按题号聚合每题的答对人数 / 作答人数
        # questions 为空时（旧版服务端）就从交卷明细里反推题号，图表不能因为少个字段就空着
        if not qs:
            seen_no = []
            for x in rows:
                for d in (x.get("detail") or []):
                    if d.get("no") not in seen_no:
                        seen_no.append(d.get("no"))
            qs = [{"no": n, "score": 0, "title": ""} for n in seen_no]
        if qs:
            items = []
            for q in qs:
                no = q.get("no")
                done = correct = 0
                for x in rows:
                    for d in (x.get("detail") or []):
                        if d.get("no") == no:
                            if d.get("ok") is not None:
                                done += 1
                                if d.get("ok"):
                                    correct += 1
                            break
                rate = (correct / done) if done else 0.0
                items.append((no, rate, "%d/%d" % (correct, done) if done else "未答"))
            self.exam_bars.set_data(items)
        else:
            self.exam_bars.set_data([])

        # 得分榜：名次 / 机器 / 得分 / 正确率 / 逐题
        self.exam_table.setRowCount(len(rows))
        for i, x in enumerate(rows):
            self.exam_table.setItem(i, 0, QTableWidgetItem(str(i + 1)))
            self.exam_table.setItem(i, 1, QTableWidgetItem(str(x.get("hostname") or "")))
            it = QTableWidgetItem("%s / %s" % (x.get("score"), x.get("total")))
            it.setTextAlignment(Qt.AlignCenter)
            self.exam_table.setItem(i, 2, it)
            det = x.get("detail") or []
            okn = sum(1 for d in det if d.get("ok"))
            dn = sum(1 for d in det if d.get("ok") is not None)
            it = QTableWidgetItem("%.0f%%" % (okn * 100.0 / dn) if dn else "—")
            it.setTextAlignment(Qt.AlignCenter)
            self.exam_table.setItem(i, 3, it)
            marks = []
            for d in det:
                marks.append("✔" if d.get("ok") else ("✘" if d.get("ok") is False else "—"))
            self.exam_table.setItem(i, 4, QTableWidgetItem(" ".join(marks)))

    def _tick_exam(self):
        """每秒刷一次剩余时间；归零就把概览条标红，别等老师自己发现超时了。"""
        card = getattr(self, "exam_kpi", {}).get("time")
        if card is None:
            return
        dl = getattr(self, "_exam_deadline", 0)
        if not dl:
            return
        left = int(dl - time.time())
        if left <= 0:
            card.set_value("已结束", "答题时间到")
            card.lb_value.setStyleSheet("color:#D93026; font-size:22px; font-weight:600;")
            return
        m, s = divmod(left, 60)
        card.set_value("%d:%02d" % (m, s), "考试进行中")
        col = "#D93026" if left <= 60 else ("#FF7D00" if left <= 300 else "#1D2129")
        card.lb_value.setStyleSheet("color:%s; font-size:22px; font-weight:600;" % col)

    def exam_stop(self):
        if QMessageBox.question(
                self, "结束考试",
                "结束本次考试？\n\n学生端的答题界面会关闭，已交卷的成绩保留在榜上。") != QMessageBox.Yes:
            return
        try:
            r = self.api("post", "/api/exam_stop").json()
        except Exception as e:
            return QMessageBox.warning(self, "失败", "结束考试失败：%s" % e)
        # 让学生端把答题窗口关掉，否则他们会一直停在最后一题
        try:
            self.push("exam_close", {})
        except Exception:
            pass
        self.log_event("考试已结束：%s" % (r.get("title") or ""))
        self.refresh_exam()

    def exam_export(self):
        rows = getattr(self, "_exam_rows", [])
        if not rows:
            return QMessageBox.information(self, "导出成绩", "当前没有可导出的成绩。")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出成绩",
            os.path.join(export_dir(), "考试成绩_%s.csv" % time.strftime("%Y%m%d-%H%M")),
            "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write("名次,机器,得分,满分,正确率,逐题\n")
                for i, x in enumerate(rows):
                    det = x.get("detail") or []
                    okn = sum(1 for d in det if d.get("ok"))
                    dn = sum(1 for d in det if d.get("ok") is not None)
                    marks = " ".join("✔" if d.get("ok") else ("✘" if d.get("ok") is False else "—")
                                     for d in det)
                    f.write("%d,%s,%s,%s,%s,%s\n" % (
                        i + 1, x.get("hostname") or "", x.get("score"), x.get("total"),
                        ("%.0f%%" % (okn * 100.0 / dn)) if dn else "", marks))
            self.log_event("成绩已导出：%s" % path)
            QMessageBox.information(self, "导出成绩", "已导出 %d 条成绩。\n%s" % (len(rows), path))
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))

    # ---- 抢答竞赛视图动作 ----
    def refresh_interact(self, silent=False):
        try:
            r = self.api("get", "/api/interact_state").json()
        except Exception:
            if not silent:
                self.quiz_stat.setText("读取失败：连不上管理端服务")
            return
        kind = r.get("kind") or ""
        name = {"signin": "签到", "survey": "课堂调查", "quiz": "抢答竞赛"}.get(kind, "")
        replies = r.get("replies") or []
        # 签名：题干/选项/模式/标准答案/应答名单任一变化就重绘；只有倒计时在变时只更新时间
        sig = json.dumps({"kind": kind, "title": r.get("title") or "",
                          "options": r.get("options") or [],
                          "mode": r.get("mode") or "", "answer": r.get("answer") or "",
                          "replies": replies},
                         sort_keys=True, ensure_ascii=False, default=str)
        if silent and sig == getattr(self, "_interact_sig", None):
            self._update_quiz_clock(r)
            return
        self._interact_sig = sig
        if not kind:
            self.quiz_stat.setText("尚未发起互动")
            self.quiz_stack.setCurrentIndex(0)
            self.quiz_kpi["kind"].set_value("未开始", "签到 / 调查 / 抢答")
            self.quiz_kpi["joined"].set_value("0 台", "按提交先后排序")
            self.quiz_kpi["first"].set_value("—", "抢答最快的那台")
            self.quiz_kpi["left"].set_value("—", "开始后计时")
            self.quiz_table.setRowCount(0)
            return

        self.quiz_stack.setCurrentIndex(1)
        self.quiz_stat.setText("%s　%s　已应答 %d 台"
                               % (name, r.get("title") or "", len(replies)))

        # 题面卡
        self.quiz_kind_badge.set_kind(name, "info" if kind != "quiz" else "warn")
        self.quiz_title.setText(r.get("title") or "（无题面）")
        opts = r.get("options") or []
        if opts:
            lines = []
            for i, o in enumerate(opts):
                lines.append("%s. %s" % ("ABCDEFGH"[i] if i < 8 else str(i + 1), o))
            self.quiz_opts.setText("<br>".join(lines))
        else:
            self.quiz_opts.setText("")
        # 选项分布：把每个选项被选中的比例画出来（调查场景老师一眼看出全班倾向）
        if opts and replies:
            counts = {}
            for x in replies:
                a = str(x.get("answer") or "").strip()
                counts[a] = counts.get(a, 0) + 1
            total_r = len(replies)
            items = []
            for i, o in enumerate(opts):
                n = counts.get(str(o).strip(), 0)
                items.append(("%s" % ("ABCDEFGH"[i] if i < 8 else str(i + 1)),
                              n / float(total_r) if total_r else 0.0, "%d 人" % n))
            self.quiz_dist.set_data(items)
            self.quiz_dist.setVisible(True)
        else:
            self.quiz_dist.setVisible(False)
        self._update_quiz_clock(r)

        # 概览：应答台数 + 第一名（抢答场景老师最关心谁最快）
        self.quiz_kpi["kind"].set_value(name, r.get("title") or "—")
        self.quiz_kpi["joined"].set_value("%d 台" % len(replies),
                                          "%s" % ("全部到齐" if kind == "signin" and len(replies) >= 1 else "实时刷新"))
        if replies:
            self.quiz_kpi["first"].set_value(replies[0].get("hostname") or "—",
                                              "第 %d 位应答" % len(replies))
        else:
            self.quiz_kpi["first"].set_value("—", "还没有人应答")

        # 自动刷新有新应答时保留原选中行与滚动位置，老师盯着某台看不会被顶走
        cur_row = self.quiz_table.currentRow()
        try:
            scroll_v = self.quiz_table.verticalScrollBar().value()
        except Exception:
            scroll_v = 0
        self.quiz_table.blockSignals(True)
        self.quiz_table.setRowCount(len(replies))
        for i, x in enumerate(replies):
            it = QTableWidgetItem(("★ " if i == 0 else "  ") + str(x.get("seq", i + 1)))
            it.setTextAlignment(Qt.AlignCenter)
            self.quiz_table.setItem(i, 0, it)
            self.quiz_table.setItem(i, 1, QTableWidgetItem(str(x.get("hostname") or "")))
            self.quiz_table.setItem(i, 2, QTableWidgetItem(str(x.get("answer") or "")))
            self.quiz_table.setItem(i, 3, QTableWidgetItem(
                time.strftime("%H:%M:%S", time.localtime(x.get("ts") or 0))))
        if 0 <= cur_row < len(replies):
            self.quiz_table.selectRow(cur_row)
        self.quiz_table.blockSignals(False)
        try:
            self.quiz_table.verticalScrollBar().setValue(scroll_v)
        except Exception:
            pass

    def _update_quiz_clock(self, r):
        """只更新抢答/调查/签到的倒计时文字（不重绘榜单）。"""
        secs = int(r.get("seconds") or 0)
        started = r.get("started") or 0
        if secs and started:
            left = int(started + secs - time.time())
            self.quiz_tip.setText(
                "答题时间 %d 秒，%s" % (secs, "剩余 %d 秒" % left if left > 0 else "已到时间"))
            self.quiz_kpi["left"].set_value(
                "%d:%02d" % divmod(max(0, left), 60) if left > 0 else "已结束",
                "答题时间 %d 秒" % secs)
        else:
            self.quiz_tip.setText("这次活动没有设时间限制。")
            self.quiz_kpi["left"].set_value("不限时", "随到随答")

    # ---- 共享白板视图动作 ----
    def _board_color(self, c):
        self.board_canvas.color = QColor(c)

    def _board_tool_change(self, _i=0):
        try:
            self.board_canvas.tool = self.board_tool.currentData() or "pen"
        except Exception:
            pass

    def _board_width(self, t):
        try:
            self.board_canvas.pen_w = int(t)
        except Exception:
            pass

    def _board_clear(self):
        self.board_canvas.clear()
        try:
            self.api("post", "/api/board_push", json={"clear": True})
        except Exception:
            pass

    def _set_board_active(self, on):
        """通知服务端白板共享状态：学生端白板轮询到 active=false 会自动退出。"""
        try:
            self.api("post", "/api/board_active", json={"on": bool(on)})
        except Exception:
            pass

    def _board_toggle_share(self, on):
        self._board_shared = bool(on)
        self.board_share_btn.setText("停止共享" if on else "开始共享到学生机")
        if on:
            self._set_board_active(True)
        self.push("board_show" if on else "board_hide", {})
        if not on:
            self._set_board_active(False)

    def _board_push(self):
        if not self._board_shared:
            return
        try:
            pend = self.board_canvas.pending()
            if pend:
                self.api("post", "/api/board_push", json={"strokes": pend})
        except Exception:
            pass

    def _view_live_tick(self):
        """停留视图时自动刷新：答题卡（交卷自动上榜）/ 抢答竞赛（抢答自动刷新）/ 策略（操作记录）。

        只拉当前可见视图的数据，数据没变时不重绘控件；避免后台把所有接口打满。
        """
        if not self.isVisible():
            return
        try:
            w = self.tabs.currentWidget()
            name = w.objectName() if w is not None else ""
        except Exception:
            return
        if name == "viewExam":
            self.refresh_exam(silent=True)
        elif name == "viewQuiz":
            self.refresh_interact(silent=True)
        elif name == "viewPolicy":
            n = getattr(self, "_policy_live_n", 0) + 1
            self._policy_live_n = n
            if n % 2 == 0:
                self.refresh_policy(silent=True)

    def _on_view_changed(self, idx):
        """切到某个视图时才拉它的数据，避免后台定时刷新把网络打满。"""
        w = self.tabs.widget(idx)
        name = w.objectName() if w is not None else ""
        try:
            if name == "viewPolicy":
                self.refresh_policy()
            elif name == "viewSubmit":
                self.refresh_submissions()
                self._refresh_upload_progress()
            elif name == "viewExam":
                self.refresh_exam()
            elif name == "viewQuiz":
                self.refresh_interact()
        except Exception as e:
            # 这里以前是 except: pass —— 一旦 refresh 里出点小错，页面就停在空表上，
            # 老师在界面上看不出是"真的没数据"还是"加载失败"，只能来问"怎么空的"。
            self.log_event("打开「%s」时加载失败：%s" % (
                self.tabs.tabText(idx), e))
            try:
                self._record_exception("视图加载失败", traceback.format_exc())
            except Exception:
                pass

    # ---------- 答题卡 / 共享白板 ----------
    def exam_paper(self):
        """编辑试卷 → 设时长 → 下发，学生端弹出答题卡。"""
        dlg = PaperDialog(self, self.api)
        if dlg.exec_() != QDialog.Accepted:
            return
        mins, ok = QInputDialog.getInt(self, "开始考试", "考试时长（分钟）：", 10, 1, 180, 1)
        if not ok:
            return
        secs = mins * 60
        try:
            r = self.api("post", "/api/exam_start",
                         json={"paper_id": getattr(dlg, "paper_id", ""), "seconds": secs}).json()
        except Exception as e:
            QMessageBox.warning(self, "下发失败", str(e))
            return
        if not r.get("ok"):
            QMessageBox.warning(self, "下发失败", r.get("error", ""))
            return
        self.push("exam_paper", {"paper_id": getattr(dlg, "paper_id", ""), "seconds": secs})
        self.refresh_exam()
        QMessageBox.information(self, "已开始考试",
                                "学生端已弹出答题卡，%d 分钟内可作答。\n"
                                "学生交卷后点「查看成绩」看结果。" % mins)

    def exam_result(self):
        """查看成绩：谁交了、得多少分、每题对错（打开期间自动刷新，学生交卷自动上榜）。"""
        try:
            r = self.api("get", "/api/exam_result").json()
        except Exception:
            QMessageBox.warning(self, "读取失败", "连不上管理端服务。")
            return
        d = QDialog(self)
        d.resize(760, 500)
        v = QVBoxLayout(d)
        live_tip = QLabel("实时刷新中：学生交卷后这里会自动更新，不用关闭重开。")
        live_tip.setStyleSheet("color:#86909C;font-size:12px;")
        v.addWidget(live_tip)
        tb = QTableWidget(0, 4)
        tb.setHorizontalHeaderLabels(["名次", "机器", "得分", "逐题"])
        tb.horizontalHeader().setStretchLastSection(True)
        tb.verticalHeader().setVisible(False)
        tb.setEditTriggers(QTableWidget.NoEditTriggers)
        tb.setToolTip("双击某一行查看该学生的逐题作答（手写题以图片显示）")
        v.addWidget(tb, 1)
        b = QPushButton("关闭")
        b.clicked.connect(d.accept)
        v.addWidget(b)

        def _sig_of(cur):
            return json.dumps({"paper": cur.get("paper") or "",
                               "title": cur.get("title") or "",
                               "total": cur.get("total") or 0,
                               "rows": cur.get("rows") or []},
                              sort_keys=True, ensure_ascii=False, default=str)

        state = {"sig": _sig_of(r), "rows": r.get("rows") or []}

        def render(cur):
            rows2 = cur.get("rows") or []
            state["rows"] = rows2
            d.setWindowTitle("考试成绩 —— %s（%d 人交卷，满分 %s）"
                             % (cur.get("title") or "未开始", len(rows2),
                                cur.get("total") or 0))
            tb.setRowCount(len(rows2))
            for i, x in enumerate(rows2):
                tb.setItem(i, 0, QTableWidgetItem(str(i + 1)))
                tb.setItem(i, 1, QTableWidgetItem(str(x.get("hostname", ""))))
                tb.setItem(i, 2, QTableWidgetItem("%s / %s" % (x.get("score"), x.get("total"))))
                det = []
                for q in (x.get("detail") or []):
                    mark = "✔" if q.get("ok") else ("✘" if q.get("ok") is False else "—")
                    det.append("%s%s" % (q.get("no"), mark))
                tb.setItem(i, 3, QTableWidgetItem(" ".join(det)))

        def _detail(row, _c):
            rows_now = state.get("rows") or []
            if 0 <= row < len(rows_now):
                self._show_exam_row_detail(rows_now[row])

        tb.cellDoubleClicked.connect(_detail)
        render(r)
        timer = QTimer(d)
        timer.setInterval(1000)

        def tick():
            try:
                cur = self.api("get", "/api/exam_result").json()
            except Exception:
                return
            if not isinstance(cur, dict):
                return
            sg = _sig_of(cur)
            if sg == state["sig"]:
                return
            state["sig"] = sg
            render(cur)

        timer.timeout.connect(tick)
        timer.start()
        try:
            d.exec_()
        finally:
            timer.stop()
            timer.deleteLater()

    def _show_exam_row_detail(self, row):
        """查看单个学生的逐题作答；手写题 data:image 直接解码成图片显示。"""
        d = QDialog(self)
        d.setWindowTitle("逐题作答 — %s（%s / %s 分）"
                         % (row.get("hostname", ""), row.get("score"), row.get("total")))
        d.resize(640, 560)
        v = QVBoxLayout(d)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        body = QWidget()
        bv = QVBoxLayout(body)
        for q in (row.get("detail") or []):
            mark = "✔ 正确" if q.get("ok") else ("✘ 错误" if q.get("ok") is False else "— 待人工/未判")
            t = QLabel("第 %s 题  %s    我的作答：%s    标准答案：%s"
                       % (q.get("no"), mark, "" if str(q.get("mine", "")).startswith("data:image")
                          else q.get("mine", ""), q.get("right", "")))
            t.setWordWrap(True)
            t.setStyleSheet("font-size:13px;color:#1D2129;")
            bv.addWidget(t)
            mine = str(q.get("mine") or "")
            if mine.startswith("data:image/"):
                try:
                    raw = base64.b64decode(mine.split(",", 1)[1])
                    pm = QPixmap()
                    if pm.loadFromData(raw):
                        lab = QLabel()
                        lab.setPixmap(pm.scaledToWidth(560, Qt.SmoothTransformation))
                        bv.addWidget(lab)
                except Exception:
                    pass
        bv.addStretch()
        sc.setWidget(body)
        v.addWidget(sc, 1)
        b = QPushButton("关闭")
        b.clicked.connect(d.accept)
        v.addWidget(b)
        d.exec_()

    def _demo_quiz_student(self, token, name, dlg=None):
        """抢答演示题：把抢答成功的学生画面转播给同房间其他学生。"""
        if self._bc_guard():
            return
        if not token:
            return
        room = ""
        for r in (getattr(self, "_rows_cache", []) or []):
            if r.get("token") == token:
                room = r.get("room") or ""
                break
        if not room:
            room = self._row_room_of(token)
        if not room:
            return QMessageBox.warning(self, "演示失败", "找不到这台学生机的功能室。")
        try:
            res = self.api("post", "/api/live_start",
                           json={"token": token, "room": room}).json()
        except Exception as e:
            return QMessageBox.warning(self, "演示失败", str(e))
        if not res.get("ok"):
            return QMessageBox.warning(self, "演示失败", str(res.get("error", "未知错误")))
        self.log_event("抢答演示：%s → %s" % (name, room))
        self._update_bc_badge()
        if dlg is not None:
            try:
                dlg.accept()
            except Exception:
                pass
        QMessageBox.information(self, "抢答演示",
                                "正在把「%s」的画面演示给「%s」的其他学生。" % (name, room))

    def whiteboard(self):
        """共享白板：先让学生端打开窗口，再进入画布（学生端只读观看）。"""
        self._set_board_active(True)
        self._board_on = True
        self._refresh_active_ops()
        self.push("board_show", {})
        try:
            dlg = WhiteBoardDialog(self, self.api)
            dlg.exec_()
        except Exception:
            _record_exception("共享白板异常", traceback.format_exc())
        finally:
            self.push("board_hide", {})
            self._set_board_active(False)
            self._board_on = False
            self._update_bc_badge()
            self._refresh_active_ops()

    def board_stop(self):
        self.push("board_hide", {})
        self._set_board_active(False)
        self._board_on = False
        self._refresh_active_ops()

    # ---------- 课堂互动（签到 / 调查 / 抢答） ----------
    def open_screenpen(self):
        """屏幕笔：整屏透明批注层。

        广播教学是把教师桌面截屏发出去，所以这里的笔迹会同时出现在学生端，
        老师指着圈出来的地方讲，学生看得到。
        """
        try:
            import screenpen
            self._pen = screenpen.open_screenpen()
            try:
                self._pen.destroyed.connect(lambda *_: self._refresh_active_ops())
            except Exception:
                pass
            self.log_event("屏幕笔已打开（Esc 退出）")
            self._refresh_active_ops()
        except Exception as e:
            QMessageBox.warning(self, "无法打开屏幕笔", "%s: %s" % (e.__class__.__name__, e))

    def do_signin(self):
        """发起签到：学生端弹窗，点「我到了」即算到课。"""
        secs, ok = QInputDialog.getInt(
            self, "发起签到", "签到的有效时间（秒）：", 60, 10, 600, 10)
        if not ok:
            return
        if self.push("interact", {"kind": "signin", "title": "请签到",
                                  "options": [], "seconds": secs}):
            # 发题后当前页（抢答竞赛视图）立即刷新，不用切走再切回来
            self.refresh_interact()
        QMessageBox.information(
            self, "已发起签到",
            "学生机已弹出签到窗口，学生点「我到了」即可。\n\n"
            "点左栏「查看结果」可以看到谁签了、谁还没签。")

    def do_survey(self):
        """课堂调查：单选 / 多选 / 判断，倒计时到点学生端自动提交。"""
        title, ok = QInputDialog.getText(
            self, "课堂调查", "题目：", text="这道题你听懂了吗？")
        if not ok or not title.strip():
            return
        smode, ok = QInputDialog.getItem(
            self, "课堂调查 - 题型", "选择题型：",
            ["单选（点选项即提交）", "多选（勾选后点提交）", "判断（对/错）"], 0, False)
        if not ok:
            return
        mode = {"单选（点选项即提交）": "single",
                "多选（勾选后点提交）": "multi",
                "判断（对/错）": "judge"}.get(smode, "single")
        opts = []
        if mode == "judge":
            opts = ["对", "错"]
        else:
            body, ok = QInputDialog.getMultiLineText(
                self, "课堂调查 - 选项",
                "每行一个选项（2~6 个）：", "听懂了\n基本听懂\n没听懂")
            if not ok:
                return
            opts = [x.strip() for x in body.splitlines() if x.strip()][:8]
            if len(opts) < 2:
                QMessageBox.warning(self, "选项不完整", "至少要有两个选项。")
                return
        secs, ok = QInputDialog.getInt(
            self, "课堂调查", "答题时间（秒）：", 90, 10, 1800, 10)
        if not ok:
            return
        if self.push("interact", {"kind": "survey", "title": title.strip(),
                                  "options": opts, "seconds": secs, "mode": mode}):
            self.refresh_interact()
        QMessageBox.information(
            self, "已发起调查",
            "学生端已弹出%s，时间到未提交的会自动提交已选答案；\n"
            "点「查看结果」看实时统计。" % {"single": "单选", "multi": "多选",
                                          "judge": "判断题"}.get(mode, "调查"))

    def do_quiz(self):
        """抢答竞赛：口头抢答 / 输入答案 / 演示题。"""
        title, ok = QInputDialog.getText(
            self, "抢答竞赛", "题目（可以留空，口头出题）：")
        if not ok:
            return
        qmode, ok = QInputDialog.getItem(
            self, "抢答竞赛 - 题型", "选择题型：",
            ["口头抢答（先抢到先答）", "输入答案（自动判分）",
             "演示题（抢到后自动演示该学生）"], 0, False)
        if not ok:
            return
        mode = {"口头抢答（先抢到先答）": "oral",
                "输入答案（自动判分）": "input",
                "演示题（抢到后自动演示该学生）": "demo"}.get(qmode, "oral")
        correct = ""
        if mode == "input":
            correct, ok = QInputDialog.getText(
                self, "抢答竞赛 - 标准答案", "输入正确答案（用于自动判分，可留空）：")
            if not ok:
                return
            correct = correct.strip()
        secs, ok = QInputDialog.getInt(
            self, "抢答竞赛", "抢答时间（秒）：", 30, 5, 300, 5)
        if not ok:
            return
        if self.push("interact", {"kind": "quiz", "title": title.strip(),
                                  "options": [], "seconds": secs,
                                  "mode": mode, "answer": correct}):
            self.refresh_interact()
        tip = {"oral": "学生端出现「抢答」按钮，按先后排名。",
               "input": "学生端出现答案输入框，提交后可按标准答案自动判分。",
               "demo": "学生端出现「抢答」按钮，抢到后在结果窗口可一键演示该学生画面。"}.get(mode, "")
        QMessageBox.information(self, "已开始抢答", tip + "\n点「查看结果」看排名。")

    def show_interact_result(self):
        """查看签到名单 / 调查统计 / 抢答排名（打开期间自动刷新，学生有应答不用关掉重开）。"""
        try:
            r = self.api("get", "/api/interact_state").json()
        except Exception:
            QMessageBox.warning(self, "读取失败", "连不上管理端服务。")
            return
        kind = r.get("kind") or ""
        if not kind:
            QMessageBox.information(self, "暂无互动",
                                    "还没有发起过签到 / 调查 / 抢答。")
            return
        d = QDialog(self)
        d.resize(720, 520)
        v = QVBoxLayout(d)
        head = QLabel("")
        head.setStyleSheet("font-size:14px;font-weight:600;")
        head.setWordWrap(True)
        v.addWidget(head)
        stat_lb = QLabel("")
        stat_lb.setStyleSheet("color:#1557C0;font-weight:600;")
        stat_lb.setWordWrap(True)
        v.addWidget(stat_lb)
        live_tip = QLabel("实时刷新中：学生签到 / 作答 / 抢答后这里会自动更新，不用关闭重开。")
        live_tip.setStyleSheet("color:#86909C;font-size:12px;")
        v.addWidget(live_tip)
        tb = QTableWidget(0, 4)
        tb.setHorizontalHeaderLabels(["序号", "机器", "作答", "时间"])
        tb.horizontalHeader().setStretchLastSection(True)
        tb.verticalHeader().setVisible(False)
        tb.setEditTriggers(QTableWidget.NoEditTriggers)
        v.addWidget(tb, 1)
        demo_box = QWidget()
        demo_lay = QVBoxLayout(demo_box)
        demo_lay.setContentsMargins(0, 0, 0, 0)
        demo_btn = QPushButton("")
        demo_btn.setObjectName("primaryBtn")
        demo_lay.addWidget(demo_btn)
        v.addWidget(demo_box)
        b = QPushButton("关闭")
        b.clicked.connect(d.accept)
        v.addWidget(b)

        def _sig_of(cur):
            return json.dumps({"kind": cur.get("kind") or "",
                               "title": cur.get("title") or "",
                               "mode": cur.get("mode") or "",
                               "answer": cur.get("answer") or "",
                               "replies": cur.get("replies") or []},
                              sort_keys=True, ensure_ascii=False, default=str)

        state = {"sig": _sig_of(r)}

        def render(cur):
            kind2 = cur.get("kind") or ""
            name2 = {"signin": "签到", "survey": "课堂调查", "quiz": "抢答竞赛"}.get(kind2, "互动")
            replies2 = cur.get("replies") or []
            d.setWindowTitle("%s 结果（已应答 %d 台）" % (name2, len(replies2)))
            title2 = cur.get("title") or ""
            head.setText(title2)
            head.setVisible(bool(title2))
            qmode2 = cur.get("mode") or ""
            correct2 = (cur.get("answer") or "").strip()
            parts = []
            if kind2 == "survey":
                stat = {}
                for x in replies2:
                    a = str(x.get("answer") or "")
                    stat[a] = stat.get(a, 0) + 1
                lines = ["%s：%d 人" % (k, n) for k, n in stat.items()]
                parts.append("　".join(lines) or "还没有人作答")
            if kind2 == "quiz" and qmode2 == "input" and correct2:
                parts.append("标准答案：%s（按答案自动判分）" % correct2)
            if not parts:
                parts.append("已应答 %d 台（实时更新）" % len(replies2))
            stat_lb.setText("　｜　".join(parts))
            tb.setRowCount(len(replies2))
            for i, x in enumerate(replies2):
                tb.setItem(i, 0, QTableWidgetItem(str(x.get("seq", i + 1))))
                tb.setItem(i, 1, QTableWidgetItem(str(x.get("hostname", ""))))
                ans = str(x.get("answer", ""))
                if kind2 == "quiz" and qmode2 == "input" and correct2:
                    good = ans.strip().lower() == correct2.lower()
                    it = QTableWidgetItem(("✔ " if good else "✘ ") + ans)
                    it.setForeground(QBrush(QColor("#00A65A" if good else "#D93026")))
                    tb.setItem(i, 2, it)
                else:
                    tb.setItem(i, 2, QTableWidgetItem(ans))
                tb.setItem(i, 3, QTableWidgetItem(
                    time.strftime("%H:%M:%S", time.localtime(x.get("ts", 0)))))
            show_demo = bool(kind2 == "quiz" and qmode2 == "demo" and replies2)
            demo_box.setVisible(show_demo)
            if show_demo:
                first = replies2[0].get("token") or ""
                host = replies2[0].get("hostname") or "抢答学生"
                demo_btn.setText("演示抢答成功的学生：%s" % host)
                try:
                    demo_btn.clicked.disconnect()
                except Exception:
                    pass
                demo_btn.clicked.connect(
                    lambda _c=False, tk=first, nm=host: self._demo_quiz_student(tk, nm, d))

        render(r)
        timer = QTimer(d)
        timer.setInterval(1000)

        def tick():
            try:
                cur = self.api("get", "/api/interact_state").json()
            except Exception:
                return
            if not isinstance(cur, dict) or not (cur.get("kind") or ""):
                return
            sg = _sig_of(cur)
            if sg == state["sig"]:
                return
            state["sig"] = sg
            render(cur)

        timer.timeout.connect(tick)
        timer.start()
        try:
            d.exec_()
        finally:
            timer.stop()
            timer.deleteLater()

    # ---------- 分组讨论 ----------
    def make_groups(self):
        """把勾选的机器均分成若干组，并按组批量操作。

        分组用于"按组讨论/按组广播"；本系统没有实时语音，
        所以这里的价值是：分好组后可以一键选中某一组，再对该组下发锁屏/广播/消息。
        """
        toks = self.selected_tokens() if hasattr(self, "selected_tokens") else []
        if not toks:
            toks = [r["token"] for r in (getattr(self, "_rows_cache", []) or [])
                    if r.get("online")]
        if not toks:
            QMessageBox.information(self, "分组讨论", "没有可分组的学生机（先让机器上线或勾选）。")
            return
        n, ok = QInputDialog.getInt(
            self, "分组讨论", "把 %d 台机器分成几组？" % len(toks), 4, 2, 12, 1)
        if not ok:
            return
        groups = [[] for _ in range(n)]
        for i, t in enumerate(toks):
            groups[i % n].append(t)          # 轮转分配，人数尽量平均
        try:
            r = self.api("post", "/api/groups", json={"groups": groups}).json()
        except Exception as e:
            QMessageBox.warning(self, "分组失败", str(e))
            return
        if not r.get("ok"):
            QMessageBox.warning(self, "分组失败", r.get("error", ""))
            return
        self.log_event("已分为 %d 组，共 %d 台" % (r.get("groups", n), r.get("machines", len(toks))))
        self.show_groups()

    def show_groups(self):
        """查看分组结果，可一键选中某一组。"""
        try:
            d = self.api("get", "/api/groups").json()
        except Exception:
            QMessageBox.warning(self, "读取失败", "连不上管理端服务。")
            return
        groups = d.get("groups") or []
        dlg = QDialog(self)
        dlg.setWindowTitle("分组讨论")
        dlg.resize(620, 460)
        v = QVBoxLayout(dlg)
        if not groups:
            v.addWidget(QLabel("还没有分组。点「分组讨论」把勾选的机器分成几组。"))
        tb = QTableWidget(len(groups), 4)
        tb.setHorizontalHeaderLabels(["组", "人数", "成员", "操作"])
        tb.verticalHeader().setVisible(False)
        tb.setEditTriggers(QTableWidget.NoEditTriggers)
        tb.horizontalHeader().setStretchLastSection(True)
        tb.setColumnWidth(0, 50)
        tb.setColumnWidth(1, 60)
        tb.setColumnWidth(2, 380)
        self._group_rows = groups
        for i, g in enumerate(groups):
            tb.setItem(i, 0, QTableWidgetItem("第 %d 组" % g.get("index", i + 1)))
            tb.setItem(i, 1, QTableWidgetItem(str(len(g.get("tokens") or []))))
            tb.setItem(i, 2, QTableWidgetItem("、".join(g.get("hostnames") or [])))
            b = QPushButton("选中该组")
            b.clicked.connect(lambda _c=False, idx=i: self._select_group(idx, dlg))
            tb.setCellWidget(i, 3, b)
        v.addWidget(tb, 1)
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(dlg.accept)
        row.addWidget(close)
        v.addLayout(row)
        dlg.exec_()

    def _select_group(self, idx, dlg=None):
        groups = getattr(self, "_group_rows", [])
        if idx >= len(groups):
            return
        toks = set(groups[idx].get("tokens") or [])
        self._checked = toks
        if hasattr(self, "wall"):
            self.wall.apply_checks(toks)
        self.refresh()
        self.log_event("已选中第 %d 组（%d 台）" % (idx + 1, len(toks)))
        if dlg is not None:
            dlg.accept()

    # ---------- 学生名单 ----------
    def import_roster(self):
        """导入名单：主機名、功能室、备注（CSV/TSV，Excel 可直接另存为 CSV）。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "选择名单文件", "", "表格文件 (*.csv *.txt *.tsv);;所有文件 (*)")
        if not path:
            return
        rows, skip = [], 0
        try:
            raw = open(path, "rb").read()
            text = None
            for enc in ("utf-8-sig", "utf-8", "gbk"):
                try:
                    text = raw.decode(enc)
                    break
                except Exception:
                    continue
            if text is None:
                raise ValueError("无法识别文件编码")
            for i, line in enumerate(text.splitlines()):
                line = line.strip()
                if not line:
                    continue
                cells = [c.strip() for c in re.split(r"[,\t;]", line)]
                if i == 0 and cells and cells[0].lower() in (
                        "主机名", "hostname", "机器名", "计算机名"):
                    continue                       # 跳过表头
                if not cells or not cells[0]:
                    skip += 1
                    continue
                rows.append({"hostname": cells[0],
                             "room": cells[1] if len(cells) > 1 else "",
                             "note": cells[2] if len(cells) > 2 else ""})
        except Exception as e:
            QMessageBox.warning(self, "读取失败", "%s" % e)
            return
        if not rows:
            QMessageBox.information(self, "没有可导入的数据",
                                    "文件里没有解析到有效行。\n"
                                    "格式：主机名,功能室,备注（第一行可以是表头）")
            return
        try:
            r = self.api("post", "/api/machine_import", json={"rows": rows}).json()
        except Exception as e:
            QMessageBox.warning(self, "导入失败", str(e))
            return
        if not r.get("ok"):
            QMessageBox.warning(self, "导入失败", r.get("error", ""))
            return
        miss = r.get("missing") or []
        msg = "已更新 %d 台机器的信息。" % r.get("updated", 0)
        if miss:
            msg += "\n\n以下 %d 台在列表里找不到（可能还没开机注册）：\n%s" % (
                len(miss), "、".join(miss[:12]) + ("…" if len(miss) > 12 else ""))
        if skip:
            msg += "\n（跳过 %d 行空数据）" % skip
        QMessageBox.information(self, "导入完成", msg)
        self.log_event("导入名单：更新 %d 台" % r.get("updated", 0))
        self.refresh()

    def export_roster(self):
        """导出名单：把当前机器清单存成 CSV，方便 Excel 编辑后再导入。"""
        try:
            rows = self.api("get", "/api/machines").json() or []
        except Exception as e:
            QMessageBox.warning(self, "读取失败", str(e))
            return
        if not rows:
            QMessageBox.information(self, "没有可导出的机器", "当前还没有机器注册。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "保存名单",
            os.path.join(export_dir(), "机器名单-%s.csv" % time.strftime("%Y%m%d")),
            "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                f.write("主机名,功能室,备注,IP,MAC,系统\n")
                for r in rows:
                    f.write("%s,%s,%s,%s,%s,%s\n" % (
                        r.get("hostname") or "", r.get("room") or "",
                        (r.get("note") or "").replace(",", "，"),
                        r.get("ip") or "", r.get("mac") or "",
                        (r.get("os_info") or "").replace(",", "，")))
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))
            return
        QMessageBox.information(self, "已导出", path)

    def web_block(self):
        """网页限制：写 hosts 把域名指向 0.0.0.0，不影响其它网络功能。"""
        text, ok = QInputDialog.getMultiLineText(
            self, "网页限制",
            "要禁止访问的网站（每行一个，不要带 http://）。\n"
            "留空并点确定 = 解除限制。\n"
            "只对勾选的机器生效。\n\n"
            "示例：\n  game.qq.com\n  douyin.com", "")
        if not ok:
            return
        sites = [x.strip() for x in text.splitlines() if x.strip()]
        if not sites:
            self.push("web_unblock", {})
            return
        self.push("web_block", {"sites": sites})

    def app_block(self):
        """程序限制：禁止运行指定程序（按进程名匹配）。"""
        text, ok = QInputDialog.getMultiLineText(
            self, "程序限制",
            "禁止运行的程序（每行一个进程名，不区分大小写）。\n"
            "留空并点确定 = 解除限制。\n"
            "只对勾选的机器生效。\n\n"
            "示例：\n  qq\n  wechat\n  game.exe", "")
        if not ok:
            return
        apps = [x.strip() for x in text.splitlines() if x.strip()]
        if not apps:
            self.push("app_unblock", {})
            return
        self.push("app_block", {"apps": apps})

    def cinema(self):
        """网络影院：选影片 → 选观众 → 播放/停止。"""
        try:
            files = self.api("get", "/api/files").json() or []
        except Exception as e:
            return QMessageBox.warning(self, "网络影院", "读取文件列表失败：%s" % e)
        vids = [f for f in files
                if str(f.get("filename", "")).lower().endswith(
                    (".mp4", ".mkv", ".avi", ".wmv", ".mov", ".flv", ".ts", ".webm"))]
        sel = self.selected_tokens()
        try:
            machines = self.api("get", "/api/machines").json() or []
        except Exception:
            machines = []
        online = [m.get("token") for m in machines
                  if m.get("online") and m.get("token") and m.get("ip") != "127.0.0.1"]
        if not vids:
            UploadDialog("file", self).exec_()
            try:
                files = self.api("get", "/api/files").json() or []
            except Exception:
                files = []
            vids = [f for f in files
                    if str(f.get("filename", "")).lower().endswith(
                        (".mp4", ".mkv", ".avi", ".wmv", ".mov", ".flv", ".ts", ".webm"))]
            if not vids:
                return QMessageBox.information(
                    self, "网络影院",
                    "服务器上还没有视频文件。\n\n点「上传新影片」传一个 mp4/mkv/avi，"
                    "再回来播放即可。")
        d = CinemaDialog(vids, len(sel), len(online), self)
        if d.exec_() != QDialog.Accepted:
            return
        name, _t, stop = d.choice
        tokens = online if d.scope_all() else sel
        if not tokens:
            return QMessageBox.warning(self, "网络影院", "没有可播放的目标机器。")
        try:
            if stop:
                self.api("post", "/api/enqueue",
                         json={"tokens": tokens, "action": "cinema_stop",
                               "payload": {"file": name}})
                self.log_event("已通知 %d 台停止播放" % len(tokens))
            else:
                self.api("post", "/api/enqueue",
                         json={"tokens": tokens, "action": "cinema_play",
                               "payload": {"file": name}})
                self.log_event("影院播放：%s → %d 台" % (name, len(tokens)))
        except Exception as e:
            QMessageBox.warning(self, "网络影院", "下发失败：%s" % e)

    def set_room(self):
        rooms = [self.room_filter.itemText(i) for i in range(1, self.room_filter.count())]
        room, ok = QInputDialog.getItem(self, "设置分组", "选择/输入功能室名:",
                                        rooms + ["机房1", "语音室", "电子阅览室"], 0, True)
        if ok and room:
            self.push("set_room", {"room": room})

    def upload(self, kind):
        UploadDialog(kind, self).exec_()
        self.refresh_combos()

    def install_pkg(self):
        name = self.pkg_combo.currentText()
        if not name:
            QMessageBox.warning(self, "提示", "请先上传 deb 包")
            return
        self.push("software_deploy", {"op": "install_pkg", "name": name},
                  action_name="批量安装本地软件（自动保存还原点）")

    def install_apt(self):
        pkgs = self.apt_edit.text().strip()
        if pkgs:
            self.push("software_deploy", {"op": "install_apt", "packages": pkgs.split()},
                      action_name="批量安装软件（自动保存还原点）")

    def upgrade(self):
        pkgs = self.upg_edit.text().strip()
        if pkgs:
            self.push("software_deploy", {"op": "upgrade", "packages": pkgs.split()},
                      action_name="批量更新软件（自动保存还原点）")

    def uninstall(self):
        pkgs = self.rm_edit.text().strip()
        if pkgs:
            self.push("software_deploy", {"op": "uninstall", "packages": pkgs.split()},
                      action_name="批量卸载软件（自动保存还原点）")

    def uninstall_client(self):
        """远程卸载学生端本身（密码校验在客户端 exec 前完成）"""
        tokens = self.selected_tokens()
        if not tokens:
            QMessageBox.warning(self, "提示", "请先勾选机器（勾选框在“选择”列）")
            return
        if QMessageBox.question(
                self, "卸载学生端",
                f"确定要卸载 {len(tokens)} 台机器上的「课堂客户端」吗？\n\n"
                "卸载后这些机器将失去开机还原与教学管控，\n"
                "需要重新安装 deb 并运行 labprotect-setup 才能恢复。") != QMessageBox.Yes:
            return
        pw = self.confirm_dangerous("卸载学生端客户端")
        if pw is None:
            return
        self.api("post", "/api/enqueue",
                 json={"tokens": tokens, "action": "uninstall",
                       "payload": {"self": True, "auth": make_hash(pw)}})
        QMessageBox.information(self, "已下发",
                                f"卸载命令已发送到 {len(tokens)} 台机器（客户端会先校验密码）")

    def system_update(self):
        self.push("system_update",
                  {"dist_upgrade": self.upd_chk.isChecked()},
                  action_name="批量系统更新")

    # ---------- 教学管控 ----------
    def _sync_current_targets(self):
        """当前勾选的学生机：(tokens, names)。键鼠同步面板打开期间靠它实时跟随勾选（1.0.7）。"""
        toks = self.selected_tokens()
        names = []
        for t in toks:
            row = self._row_of_token(t)
            if row is not None:
                it = self.table.item(row, COL_NAME)
                if it is not None:
                    names.append(it.text())
        return toks, names

    def open_sync(self):
        """打开键鼠同步：把老师真实键鼠操作同步到勾选的学生机。

        返回正在使用的控制台窗口（供顶部悬浮栏在主窗口收起时把它独立呈现）。
        """
        # 正在同步中：点左侧栏/菜单「键鼠同步…」把收回的控制台重新调出来查看状态或停止
        sp0 = getattr(self, "_sync", None)
        if sp0 is not None and getattr(sp0, "syncing", False):
            try:
                sp0._auto_hide = False
                sp0.show()
                sp0.raise_()
                sp0.activateWindow()
            except Exception:
                pass
            return sp0
        toks, names = self._sync_current_targets()
        if not toks:
            QMessageBox.warning(
                self, "提示",
                "请先勾选要同步的学生机（可点右侧「自动连接」勾选全部在线机器）")
            return None
        self._sync = getattr(self, "_sync", None)
        if self._sync is None:
            self._sync = SyncPanel(self._sel_rooms(), self, tokens=toks,
                                   api=self.api, names=names)
        else:
            self._sync.set_targets(toks, names, api=self.api)
        self._sync.show()
        self._sync.raise_()
        try:
            self._sync.activateWindow()
        except Exception:
            pass
        return self._sync

    def end_key_sync(self):
        """远程命令 → 结束键鼠同步：停止采集并恢复学生机键鼠（同步窗口已自动收回时用）。"""
        sp = getattr(self, "_sync", None)
        if sp is None or not getattr(sp, "syncing", False):
            return QMessageBox.information(self, "键鼠同步", "当前没有进行中的键鼠同步。")
        targets = list(getattr(sp, "tokens", []) or [])
        sp.stop_sync()
        try:
            sp._state_msg = "已结束键鼠同步，学生机键鼠已恢复"
            sp.status.setText("状态：%s" % sp._state_msg)
        except Exception:
            pass
        try:
            self.log_event("远程命令：结束键鼠同步（%d 台学生机键鼠已恢复）" % len(targets))
        except Exception:
            pass
        try:
            self.statusBar().showMessage("已结束键鼠同步，学生机键鼠已恢复", 5000)
        except Exception:
            pass

    def fetch_installed_apps(self, tokens=None):
        """查询这批学生机上已安装的桌面软件清单。

        清单来自学生机扫描自己系统的 .desktop 应用（/usr/share/applications 等）
        后上报到管理端，不硬编码软件名；返回服务端汇总结果：
        {"total": 台数, "apps": [{"name","exec","have","missing":[...]}], "no_data":[...]}
        """
        toks = list(tokens or self.selected_tokens())
        if not toks:
            return {"total": 0, "apps": [], "no_data": []}
        r = self.api("post", "/api/apps_get", json={"tokens": toks})
        d = r.json()
        if not isinstance(d, dict) or not d.get("ok"):
            raise RuntimeError((d or {}).get("error") or "管理端服务未返回软件清单")
        return d

    def _launch_app_manual(self):
        """手动输入程序名/别名/路径（学生机没上报清单或清单里没有时的兜底）。"""
        name, ok = QInputDialog.getText(
            self, "批量打开软件",
            "手动输入程序名或路径（会在学生机上查找并启动）：\n"
            "如 /usr/bin/firefox、/opt/kingsoft/wps-office/office6/wps、wps、firefox")
        if not ok or not (name or "").strip():
            return
        self.push("launch_app", {"name": name.strip()}, action_name="批量打开软件")

    def launch_app(self):
        toks = self.selected_tokens()
        if not toks:
            return QMessageBox.warning(self, "提示", "请先勾选机器")
        try:
            info = self.fetch_installed_apps(toks)
        except Exception as e:
            return QMessageBox.warning(
                self, "获取软件清单失败",
                "无法从管理端服务获取学生机已安装软件清单：\n%s\n\n"
                "请确认管理端服务已启动、且已连接管理服务。" % e)
        apps = info.get("apps") or []
        no_data = info.get("no_data") or []
        if not apps:
            box = QMessageBox(self)
            box.setWindowTitle("批量打开软件")
            box.setIcon(QMessageBox.Information)
            box.setText("勾选的 %d 台学生机还没有上报“已安装软件清单”。" % len(toks))
            box.setInformativeText(
                "清单由学生机扫描本机系统里的桌面应用（.desktop）自动上报。\n"
                "· 可点“通知学生机上报”，约 2 秒后再点一次「打开软件」即可看到清单；\n"
                "· 若学生机客户端版本较旧，请先升级到 %s 客户端。" % APP_VER)
            b_ref = box.addButton("通知学生机上报", QMessageBox.AcceptRole)
            b_man = box.addButton("手动输入程序名…", QMessageBox.ActionRole)
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec_()
            if box.clickedButton() is b_ref:
                self.push("report_apps", {}, action_name="刷新软件清单")
            elif box.clickedButton() is b_man:
                self._launch_app_manual()
            return
        total = int(info.get("total") or len(toks))
        items, by_label = [], {}
        for a in apps:
            nm = a.get("name") or a.get("exec") or ""
            lab = "%s    （已装 %d/%d 台）" % (nm, int(a.get("have") or 0), total)
            if lab in by_label:      # 同名不同程序（如两个版本的浏览器）补可执行名区分
                lab = "%s  [%s]  （已装 %d/%d 台）" % (
                    nm, a.get("exec", ""), int(a.get("have") or 0), total)
            by_label[lab] = a
            items.append(lab)
        manual = "手动输入程序名或路径…"
        items.append(manual)
        hint = ""
        if no_data:
            hn = "、".join((x.get("hostname") or x.get("token") or "?") for x in no_data[:3])
            hint = "\n另有 %d 台未上报清单（%s 等，可能客户端较旧或刚上线）" % (len(no_data), hn)
        choice, ok = QInputDialog.getItem(
            self, "批量打开软件",
            "以下是从勾选学生机系统里读取到的已安装软件（自动扫描，非预设）：" + hint,
            items, 0, False)
        if not ok or not choice:
            return
        if choice == manual:
            return self._launch_app_manual()
        a = by_label.get(choice)
        if not a:
            return
        miss = a.get("missing") or []
        if miss:
            mn = "、".join((x.get("hostname") or x.get("token") or "?") for x in miss[:6])
            more = " 等 %d 台" % len(miss) if len(miss) > 6 else ""
            if QMessageBox.question(
                    self, "部分机器未安装",
                    "选中的机器里有 %d 台没有安装「%s」：\n%s%s\n\n"
                    "这些机器会回报“找不到程序”，其余 %d 台正常打开。\n仍要下发吗？"
                    % (len(miss), a.get("name", ""), mn, more,
                       int(a.get("have") or 0))) != QMessageBox.Yes:
                return
        # 旧版客户端不支持/不稳定支持“打开后自动铺满桌面”：提前提醒，免得老师以为功能坏了
        try:
            rows = {r.get("token"): r for r in (getattr(self, "_rows_cache", []) or [])
                    if isinstance(r, dict)}
            olds = []
            for tk in toks:
                r = rows.get(tk) or {}
                cv = str(r.get("client_ver") or "").strip()
                if not _client_ver_ge(cv, (3, 1, 96)):
                    olds.append("%s（%s）" % (r.get("hostname") or tk,
                                             cv or ("版本未知/低于 %s（旧版低于 3.1.90）" % APP_VER)))
            if olds:
                more = " 等 %d 台" % len(olds) if len(olds) > 5 else ""
                if QMessageBox.question(
                        self, "学生端版本较旧",
                        "以下 %d 台学生机的客户端版本较旧：\n%s%s\n\n"
                        "远程打开软件后窗口自动铺满桌面需要学生端 %s（或旧版 3.1.96）及以上；\n"
                        "低于该版本的机器可能不会最大化或铺不满屏幕。\n\n"
                        "仍要为它们打开「%s」吗？\n（建议先用 %s 客户端升级这些学生机）"
                        % (len(olds), "、".join(olds[:5]), more, APP_VER,
                           a.get("name") or a.get("exec") or "", APP_VER)) != QMessageBox.Yes:
                    return
        except Exception:
            pass
        self.push("launch_app",
                  {"name": a.get("exec", ""), "label": a.get("name", "")},
                  action_name="打开 %s" % (a.get("name") or a.get("exec")))

    def open_url(self, nonmodal=False):
        """批量打开网页：打开网址收藏窗口（可保存多条，选一条/多条后远程或本地打开）。"""
        try:
            d = UrlLibraryDialog(self)
            if nonmodal:
                d.setModal(False)
                d.setWindowModality(Qt.NonModal)
                d.setAttribute(Qt.WA_DeleteOnClose, True)
                d.show()
                d.raise_()
                try:
                    d.activateWindow()
                except Exception:
                    pass
                self._last_bar_dialog = d
                return d
            d.exec_()
        except Exception as e:
            QMessageBox.warning(self, "批量打开网页", "打开网址收藏窗口失败：%s" % e)
        return None

    def do_collect(self):
        """文件提交页的入口：跟菜单里的"收作业"是同一件事，走同一个对话框。"""
        return self.collect_homework()

    def collect_homework(self, nonmodal=False):
        """让选中的学生机弹出「老师要求提交文件」窗口，学生勾选后上传到教师机。

        nonmodal=True（顶部悬浮栏菜单调用）：用 show() 非模态打开并返回对话框，
        不锁住悬浮栏，误击「文件收集」后可直接改点「文件分发」等其它菜单。
        """
        if not self.selected_tokens():
            return QMessageBox.warning(self, "提示", "请先勾选要收作业的学生机")
        d = QDialog(self)
        d.setWindowTitle("收取学生作业")
        d.setMinimumWidth(460)
        form = QVBoxLayout(d)
        form.addWidget(QLabel("选填：学生机上作业所在的文件夹（留空则自动扫描默认作业目录）："))
        path = QLineEdit("", d)
        path.setPlaceholderText("如 /opt/labshare/homework 或 桌面\\作业")
        form.addWidget(path)
        form.addWidget(QLabel("只收指定类型（逗号分隔，留空收全部），如 doc,docx,pdf,xlsx："))
        exts = QLineEdit("", d)
        exts.setPlaceholderText("留空 = 收全部文件")
        form.addWidget(exts)
        form.addWidget(QLabel("学生最多提交文件数（0 = 不限）："))
        max_count = QLineEdit("", d)
        max_count.setPlaceholderText("如 10；留空或 0 表示不限")
        form.addWidget(max_count)
        form.addWidget(QLabel("学生提交总大小上限 MB（0 = 不限）："))
        max_mb = QLineEdit("", d)
        max_mb.setPlaceholderText("如 100；留空或 0 表示不限")
        form.addWidget(max_mb)
        tip = QLabel("提示：下发后学生机桌面会弹出「文件提交」窗口，学生可添加文件/文件夹、勾选提交，\n"
                     "也可以把文件/文件夹直接拖进窗口；\n"
                     "作业会自动存到教师机桌面的「课堂管理系统 / 学生提交」文件夹，按“功能室/机器名”分文件夹，不会互相覆盖。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#666;")
        form.addWidget(tip)
        hb = QHBoxLayout()
        okb = QPushButton("开始收取")
        ccb = QPushButton("取消")
        hb.addWidget(okb); hb.addWidget(ccb)
        form.addLayout(hb)

        def do_collect():
            try:
                mc = int(max_count.text().strip() or "0")
            except Exception:
                mc = 0
            try:
                mm = float(max_mb.text().strip() or "0")
            except Exception:
                mm = 0.0
            self.push("collect_file",
                      {"path": path.text().strip(), "exts": exts.text().strip(),
                       "max_count": max(0, mc), "max_mb": max(0.0, mm)},
                      action_name="收取作业")
            d.accept()

        okb.clicked.connect(do_collect)
        ccb.clicked.connect(d.reject)
        if nonmodal:
            d.setModal(False)
            d.setWindowModality(Qt.NonModal)
            d.setAttribute(Qt.WA_DeleteOnClose, True)
            d.show()
            d.raise_()
            try:
                d.activateWindow()
            except Exception:
                pass
            self._last_bar_dialog = d
            return d
        d.exec_()
        return None

    def view_homework(self):
        """查看/下载学生已上交的作业。"""
        try:
            rows = self.api("get", "/api/submissions").json()
        except Exception as e:
            return QMessageBox.warning(self, "提示", "读取作业列表失败: %s" % e)
        d = QDialog(self)
        d.setWindowTitle("学生作业（共 %d 份）" % len(rows))
        d.resize(720, 480)
        v = QVBoxLayout(d)
        table = QTableWidget(len(rows), 5, d)
        table.setHorizontalHeaderLabels(["机器", "功能室", "文件名", "大小", "上传时间"])
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        for i, r in enumerate(rows):
            import datetime as _dt
            try:
                tm = _dt.datetime.fromtimestamp(float(r["uploaded_at"])).strftime("%m-%d %H:%M")
            except Exception:
                tm = ""
            vals = [r.get("hostname", ""), r.get("room", ""), r.get("filename", ""),
                    "%d KB" % (int(r.get("size", 0)) // 1024), tm]
            for j, val in enumerate(vals):
                table.setItem(i, j, QTableWidgetItem(str(val)))
            table.item(i, 0).setData(Qt.UserRole, r["id"])
        v.addWidget(table)
        hb = QHBoxLayout()

        def download():
            cur = table.currentRow()
            if cur < 0:
                return QMessageBox.warning(self, "提示", "请先选中一份作业")
            sid = table.item(cur, 0).data(Qt.UserRole)
            fname = table.item(cur, 2).text()
            fp, _ = QFileDialog.getSaveFileName(
                self, "保存作业", os.path.join(export_dir(), fname))
            if not fp:
                return
            try:
                resp = self.api("get", "/api/download_submission", params={"id": sid})
                with open(fp, "wb") as f:
                    f.write(resp.content)
                QMessageBox.information(self, "完成", "已保存到:\n%s" % fp)
            except Exception as e:
                QMessageBox.warning(self, "失败", "下载失败: %s" % e)

        def clear_all():
            if not rows:
                return
            if QMessageBox.question(self, "确认", "确定清空全部 %d 份作业？此操作不可恢复。" % len(rows)) \
                    == QMessageBox.Yes:
                try:
                    r = self.api("post", "/api/submit_clear").json()
                    QMessageBox.information(self, "完成", "已清空 %s 份" % r.get("deleted", 0))
                    d.accept()
                except Exception as e:
                    QMessageBox.warning(self, "失败", "清空失败: %s" % e)

        db = QPushButton("下载选中")
        cb = QPushButton("清空全部")
        xb = QPushButton("关闭")
        db.clicked.connect(download); cb.clicked.connect(clear_all); xb.clicked.connect(d.reject)
        hb.addWidget(db); hb.addWidget(cb); hb.addWidget(xb)
        v.addLayout(hb)
        d.exec_()

    def monitor(self):
        if self._bc_guard():
            return
        toks = self.selected_tokens()
        if not toks:
            return QMessageBox.warning(self, "提示", "请先勾选机器")
        self.push("monitor_once", {})   # 触发学生机截屏
        QTimer.singleShot(2500, lambda: MonitorDialog(toks, self).exec_())

    def bc_start(self):
        # 1.0.4：只向勾选的学生机广播（按 token 定向），不再把整个功能室都拉进广播。
        toks = self.selected_tokens()
        if not toks:
            return QMessageBox.warning(self, "提示", "请先勾选要接收广播的学生机")
        rooms = self._sel_rooms()
        if not rooms:
            return QMessageBox.warning(self, "提示", "勾选的学生机还没有功能室，请先设置功能室")
        self._bc = getattr(self, "_bc", None)
        if self._bc and self._bc.isRunning():
            return QMessageBox.warning(self, "提示", "广播已在进行中")
        live = self._live_sources()
        if any(r in live for r in rooms):
            busy = "、".join(r for r in rooms if r in live)
            if QMessageBox.question(
                    self, "该房间正在转播学生画面",
                    f"{busy} 正在转播学生画面，学生端会优先显示被转播的那台机器。\n"
                    "屏幕广播与学生画面转播互斥，继续将自动停止该房间的转播。\n\n继续广播本机屏幕？"
            ) != QMessageBox.Yes:
                return
            # 互斥是硬约束：服务端收到广播帧也会自动停，这里先撤掉转播登记
            try:
                self.api("post", "/api/live_stop", json={"rooms": rooms})
            except Exception as e:
                self.log_event("停止学生画面转播失败：%s" % e)
        # 先试着抓一帧：抓不到就当场告诉老师原因，别让学生对着黑屏等
        probe, err = grab_screen_jpg()
        if not probe:
            return QMessageBox.critical(self, "无法开始广播", err)
        # 先把接收名单登记到服务端（按 token 放行），再开始推帧。
        # 顺序不能反：否则帧先到、名单还没到，同房间未勾选的机器会先闪一下广播窗口。
        try:
            r = self.api("post", "/api/broadcast_begin",
                         json={"rooms": rooms, "tokens": toks})
            j = r.json() if hasattr(r, "json") else {}
            if not j.get("ok"):
                raise RuntimeError(j.get("error") or "设置广播对象失败")
        except Exception as e:
            return QMessageBox.critical(self, "无法开始广播", "设置广播对象失败：%s" % e)
        self._bc = BroadcastThread(rooms, tokens=toks)
        self._bc.start()
        self._bc_frames = 0
        self._bc_ts = time.time()
        self._bc_fps = 0.0
        # 广播期间冻结实时画面：老师整屏抓屏里不能出现"学生屏幕里套着老师屏幕"
        try:
            self.wall.set_broadcast_paused(True, targets=toks)
        except Exception as e:
            self.log_event("暂停实时画面失败：%s" % e)
        self._update_bc_badge()
        QMessageBox.information(
            self, "广播教学",
            "正在向勾选的 %d 台学生机广播本机屏幕（%s，4 帧/秒）。\n\n"
            "· 只有勾选的学生机会收到，同功能室未勾选的机器不受影响；\n"
            "· 学生端会自动全屏显示，学生无法关闭；\n"
            "· 实时画面/实时监控已自动暂停（与广播互斥）；\n"
            "· 点「停止广播」结束，结束后实时画面自动恢复。" % (len(toks), "、".join(rooms)))

    def bc_stop(self):
        # 三重防御：没广播过 / 广播已停 / 属性压根没建，都必须能安全走到"通知学生端停止"，
        # 绝不能让这个清理动作抛异常——槽函数抛异常在 PyQt5 里会直接 abort 整个进程。
        thread = getattr(self, "_bc", None)
        rooms = []
        tokens = []
        if thread is not None:
            try:
                rooms = list(getattr(thread, "rooms", None) or [])
                tokens = list(getattr(thread, "tokens", None) or [])
            except Exception:
                rooms, tokens = [], []
            try:
                thread.stop()
            except Exception as e:
                self.log_event("停止广播线程失败：%s" % e)
            self._bc = None
        if not rooms:
            try:
                rooms = self._sel_rooms() or ["*"]
            except Exception:
                rooms = ["*"]
        try:
            self.api("post", "/api/broadcast_stop",
                     json={"rooms": rooms, "tokens": tokens})
        except Exception as e:
            self.log_event("通知服务器停止广播失败：%s" % e)
        # 无论服务端通知成功与否，本地都要解除画面墙冻结，否则老师会卡在"暂停"里
        try:
            self.wall.set_broadcast_paused(False)
        except Exception as e:
            self.log_event("恢复实时画面失败：%s" % e)
        self._update_bc_badge()
        QMessageBox.information(self, "广播教学", "广播已停止：%s" % "、".join(rooms))

    # ---------- 学生画面转播 ----------
    def _live_sources(self):
        """{房间: token}，后台缓存，避免每次点按钮都请求服务器"""
        try:
            d = self.api("get", "/api/live_state").json()
            out = {}
            for it in d.get("sources", []):
                out[it.get("room", "")] = it
            return out
        except Exception:
            return {}

    def live_start(self):
        if self._bc_guard():
            return
        toks = self.selected_tokens()
        if len(toks) != 1:
            return QMessageBox.warning(
                self, "提示",
                "请只勾选 1 台机器 —— 这台机器的画面会被播给同组其他学生。")
        row = self._row_of_token(toks[0])
        if row is None:
            return
        room = self.table.item(row, COL_ROOM).text() or "机房1"
        name = self.table.item(row, COL_NAME).text()
        r = requests.post(f"{BASE}/api/live_start",
                          json={"token": toks[0], "room": room},
                          headers=signed_headers("/api/live_start"), timeout=10).json()
        if not r.get("ok"):
            return QMessageBox.warning(self, "转播失败", str(r.get("error", "未知错误")))
        self._update_bc_badge()
        QMessageBox.information(
            self, "转播学生画面",
            f"正在把「{name}」的屏幕转播给「{room}」的其他学生（约 1 帧/秒）。\n\n"
            f"· 被转播的那台机器自己不会显示（避免自我镜像）；\n"
            f"· 其他学生会自动全屏看到「{name}」的操作过程；\n"
            f"· 点「预览画面」可以在本机确认画面，点「停止转播」结束。")

    def live_stop(self):
        live = self._live_sources()
        if not live:
            return QMessageBox.information(self, "转播", "当前没有正在转播的学生画面")
        rooms = self._sel_rooms()
        rooms = [r for r in rooms if r in live] or list(live.keys())
        if QMessageBox.question(self, "确认停止",
                                "停止转播：%s？" % "、".join(rooms)) != QMessageBox.Yes:
            return
        self.api("post", "/api/live_stop", json={"rooms": rooms})
        self._update_bc_badge()
        QMessageBox.information(self, "转播", "已停止转播：%s" % "、".join(rooms))

    def preview_shown(self):
        rooms = self._sel_rooms()
        if not rooms:
            live = self._live_sources()
            rooms = list(live.keys())
        if not rooms:
            return QMessageBox.warning(self, "提示", "请先勾选一个功能室里的机器")
        LivePreviewDialog(rooms[0], self).exec_()

    def _row_of_token(self, token):
        for i in range(self.table.rowCount()):
            it = self.table.item(i, 0)
            if it and it.data(Qt.UserRole) == token:
                return i
        return None

    def _update_bc_badge(self):
        """状态栏的「正在广播/转播」提示，随时看得见当前状态。"""
        parts = []
        bc = getattr(self, "_bc", None)
        if bc and bc.isRunning():
            now = time.time()
            dt = now - getattr(self, "_bc_ts", now)
            if dt >= 1.0:
                self._bc_fps = max(0.0, (bc.frames - getattr(self, "_bc_frames", 0)) / dt)
                self._bc_ts, self._bc_frames = now, bc.frames
            _n = len(getattr(bc, "tokens", None) or [])
            _who = ("%d 台 / %s" % (_n, "、".join(bc.rooms))) if _n else "、".join(bc.rooms)
            parts.append("广播本机屏幕（%s，%.1f 帧/秒）"
                         % (_who, getattr(self, "_bc_fps", 0.0)))
        _live = self._live_sources()
        self._live_on = bool(_live)
        for room, it in _live.items():
            parts.append("转播 %s → %s" % (it.get("hostname") or "某台机器", room))
        txt = ("● " + " ｜ ".join(parts)) if parts else ""
        self._pending_bc_text = txt
        if hasattr(self, "bc_badge"):
            if parts:
                self.bc_badge.setText(txt)
                self.bc_badge.setProperty("warn", "1")
                self.bc_badge.setVisible(True)
            else:
                self.bc_badge.clear()
                self.bc_badge.setVisible(False)
            try:
                self.bc_badge.style().unpolish(self.bc_badge)
                self.bc_badge.style().polish(self.bc_badge)
            except Exception:
                pass
        if hasattr(self, "sb_bc"):
            self.sb_bc.setText(txt)
            self.sb_bc.setStyleSheet("color:#CB2634; font-weight:600;" if parts else "")
        self._sync_topbar_state()
        self._refresh_active_ops()

    def _sel_rooms(self):
        """勾选机器所在的功能室列表。

        注意列下标：0选择 1机器名 2IP 3MAC 4功能室 —— 老代码取的是 3（MAC），
        于是广播被推到"以 MAC 命名的房间"，学生机永远收不到画面。
        """
        rooms = []
        toks = set(self.selected_tokens())
        for r in (getattr(self, "_rows_cache", []) or []):
            if r.get("token") in toks:
                rm = str(r.get("room") or "").strip()
                if rm and rm not in rooms:
                    rooms.append(rm)
        if not rooms:
            # 兜底：缓存缺失时按表格当前勾选行读取（列 0 选择 / 列 4 功能室）
            for i in range(self.table.rowCount()):
                it0 = self.table.item(i, 0)
                itr = self.table.item(i, ROOM_COL)
                if it0 is not None and it0.checkState() == Qt.Checked and itr is not None:
                    r = itr.text()
                    if r and r not in rooms:
                        rooms.append(r)
        return rooms


    def exam_on(self):
        self.push("exam_mode", {})

    def exam_off(self):
        self.push("exam_off", {})

    # ---------- 运维 ----------
    def assets_collect(self):
        self.push("report_assets", {})
        QMessageBox.information(self, "资产采集", "采集命令已下发，稍后在「资产管理」查看")

    def assets_view(self):
        AssetsDialog(self).exec_()

    def ip_cfg(self):
        IPDialog(self).exec_()

    def baselines(self):
        BaselinesDialog(self).exec_()

    def make_bp(self):
        """创建还原点：把当前状态另存为一个新的历史还原点（不改冻结状态）。"""
        if not self.selected_tokens():
            return QMessageBox.warning(self, "创建还原点",
                                       "请先勾选要创建还原点的学生机（勾选框在“选择”列）。")
        if QMessageBox.question(
                self, "创建还原点（操作说明）",
                "「创建还原点」= 把勾选学生机“当前这一刻”的系统与桌面另存为一个新的还原点。\n\n"
                "· 不改变学生机当前的冻结/解冻状态，也不会重启；\n"
                "· 每个还原点会占用一份磁盘空间（数量有上限，旧点会自动轮换清理）；\n"
                "· 之后可以在「还原点」里把学生机恢复到该点；\n"
                "· 如果只是想让以后的修改在重启后被清除，请直接用「一键冻结」，不必创建额外还原点。\n\n"
                "确定为勾选的学生机创建还原点吗？") != QMessageBox.Yes:
            return
        self.push("make_baseline", {}, action_name="创建还原点")

    def demo_mode(self):
        """安装模式：解冻以便教师装机，装完后重新冻结即可。"""
        if not self.selected_tokens():
            return QMessageBox.warning(self, "安装模式",
                                       "请先勾选要进入安装模式的学生机（勾选框在“选择”列）。")
        if QMessageBox.question(
                self, "安装模式（解冻 + 装软件）—— 操作说明",
                "安装模式用于给学生机装软件、驱动或批量装机：\n\n"
                "1. 进入安装模式 = 先「解冻」并重启勾选的学生机（暂时不再开机还原）；\n"
                "2. 重启后安装软件/做系统设置，这些改动会保留；\n"
                "3. 全部装好后，一定要重新勾选这些机器点「一键冻结」，"
                "把装好软件的状态保存为新的还原点并重新开启还原保护；\n"
                "4. 如果装坏了想回到安装前，可在「还原点」里恢复或重新解冻前状态。\n\n"
                "注意：进入安装模式会立即重启学生机，操作需要管理密码。\n\n"
                "确定进入安装模式（解冻）吗？") != QMessageBox.Yes:
            return
        self.push("unfreeze", {}, action_name="进入安装模式(解冻)")

    # ---------- 定时任务 ----------
    def refresh_combos(self):
        try:
            for combo, api in [(self.pkg_combo, "/api/packages"),
                               (self.sched_room, None)]:
                if combo is self.pkg_combo:
                    pkgs = self.api("get", api).json()
                    cur = combo.currentText()
                    combo.clear()
                    combo.addItems([p["filename"] for p in pkgs])
                    if cur in [p["filename"] for p in pkgs]:
                        combo.setCurrentText(cur)
            rooms = [self.room_filter.itemText(i) for i in range(1, self.room_filter.count())]
            cur = self.sched_room.currentText()
            self.sched_room.clear(); self.sched_room.addItem("*")
            self.sched_room.addItems(rooms)
            if cur:
                self.sched_room.setCurrentText(cur)
        except Exception:
            pass
        try:
            scheds = self.api("get", "/api/schedules").json()
        except Exception:
            return
        act_names = {"restore": "还原并重启", "shutdown": "关机", "lock_screen": "锁屏"}
        day_names = "一二三四五六日"
        self.sched_table.clearContents()
        self.sched_table.setRowCount(len(scheds))
        for i, s in enumerate(scheds):
            days = ",".join(day_names[int(x)] for x in str(s["weekdays"]).split(",") if x.isdigit())
            for j, val in enumerate([s["time"], days, s["room"],
                                     act_names.get(s["action"], s["action"])]):
                self.sched_table.setItem(i, j, QTableWidgetItem(str(val)))
            b = QPushButton("删除")
            sid = s["id"]
            b.clicked.connect(lambda _, sid=sid: self.del_schedule(sid))
            self.sched_table.setCellWidget(i, 4, b)
        self.sched_table.setColumnWidth(0, 90)
        self.sched_table.setColumnWidth(1, 150)
        self.sched_table.setColumnWidth(2, 150)
        self.sched_table.setColumnWidth(3, 130)
        self.sched_table.setColumnWidth(4, 90)

    def add_schedule(self):
        days = [i for i, c in enumerate(self.day_checks) if c.isChecked()]
        if not days:
            QMessageBox.warning(self, "提示", "请选择星期")
            return
        self.api("post", "/api/schedules", json={
            "time": self.sched_time.time().toString("HH:mm"),
            "weekdays": days,
            "room": self.sched_room.currentText(),
            "action": self.sched_action.currentData()})
        self.refresh_combos()

    def del_schedule(self, sid):
        self.api("post", "/api/schedules/delete", json={"id": sid})
        self.refresh_combos()

    def check_schedules(self):
        """每 20 秒检查定时任务并下发"""
        now = time.localtime()
        today_wd = now.tm_wday  # 0=周一
        cur = time.strftime("%H:%M", now)
        try:
            scheds = self.api("get", "/api/schedules").json()
        except Exception:
            return
        for s in scheds:
            if s["time"] != cur or today_wd not in [int(x) for x in s["weekdays"].split(",")]:
                continue
            key = f"{s['id']}@{time.strftime('%Y%m%d%H%M')}"
            if key in self._fired:
                continue
            self._fired[key] = True
            try:
                machines = self.api("get", "/api/machines").json()
                room = s["room"]
                tokens = [m["token"] for m in machines
                          if m["online"] and (room == "*" or m.get("room") == room)]
                if tokens:
                    self.api("post", "/api/enqueue", json={
                        "tokens": tokens, "action": s["action"], "payload": {}})
            except Exception:
                pass

    # ---------- 安全审计 ----------
    def refresh_audit(self):
        try:
            rows = self.api("get", "/api/audit").json()
        except Exception:
            return
        self.audit_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            # 管理端界面自己发的请求，源地址必然是回环。直接写 127.0.0.1
            # 会让人以为网络有问题，这里显示成「本机」并标灰。
            ip = str(r.get("ip") or "")
            local = (not ip) or ip.startswith("127.") or ip in ("::1", "0.0.0.0", "localhost")
            vals = [time.strftime("%m-%d %H:%M:%S", time.localtime(r["ts"])),
                    "本机" if local else ip, r["event"], r["detail"]]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if r.get("level") == "warn" and j == 2:
                    it.setForeground(Qt.red)
                elif local and j == 1:
                    it.setForeground(QBrush(QColor("#86909C")))
                    it.setToolTip("这条记录来自管理端界面自身（本机回环 127.0.0.1）。\n"
                                  "学生机、其他人的访问会显示真实 IP。")
                self.audit_table.setItem(i, j, it)

    # ---------- 设置 ----------
    def _cur_net_ip(self):
        """当前选中的本机局域网 IPv4（多网卡时取用户挑的那一个）。"""
        ips = getattr(self, "_net_ips", []) or []
        for ip in ips:
            if ip and not ip.startswith("127."):
                return ip
        return ""

    def _cur_net_url(self):
        """当前选中的学生机接入地址（带协议，内部拼接口用）。"""
        ip = self._cur_net_ip()
        return "http://%s:%d" % (ip, SERVER_PORT) if ip else ""

    def _cur_net_addr(self):
        """给学生看的地址：纯 IP:端口，不带 http://。

        老师是在学生机上填地址，多一个 http:// 只是多一个填错的机会，
        所以界面显示、复制、提示统一用这个格式。
        """
        ip = self._cur_net_ip()
        return "%s:%d" % (ip, SERVER_PORT) if ip else ""

    def pick_iface(self):
        """多网卡时手动指定学生机该连哪块网卡。"""
        ifaces = getattr(self, "_net_ifaces", []) or []
        if not ifaces:
            return
        menu = QMenu(self)
        cur = self._cur_net_ip()
        for d in ifaces:
            ip = d.get("ip", "")
            label = "%s  (%s)" % (ip, d.get("iface", "")) if d.get("iface") else ip
            act = menu.addAction(("● " if ip == cur else "○ ") + label)
            act.triggered.connect(lambda _c=False, i=ip: self._set_net_ip(i))
        menu.exec_(self.net_iface_btn.mapToGlobal(
            self.net_iface_btn.rect().bottomLeft()))

    def _set_net_ip(self, ip):
        ips = [d.get("ip") for d in (getattr(self, "_net_ifaces", []) or [])]
        # 把选中的地址挪到队首，_cur_net_ip() 与地址条随之更新
        if ip in ips:
            ips.remove(ip)
            self._net_ips = [ip] + ips
        self._update_net_url(self.room_default.text().strip() or "机房1")

    def _update_net_url(self, room=None):
        """同步「学生机连」地址与顶部地址条；无局域网地址时给出明确提示。"""
        url = self._cur_net_url()
        if hasattr(self, "net_url_lb"):
            self.net_url_lb.setText(self._cur_net_addr() or "未检测到局域网地址")
            self.net_url_lb.setStyleSheet("color:#1d1d1f;font-weight:600;" if url
                                          else "color:#a85400;font-weight:600;")
        if not hasattr(self, "addr_banner"):
            return
        if url:
            extra = ""
            if room:
                extra = "，功能室 %s" % room
            addr = self._cur_net_addr() or url
            if SERVER_PORT != 8600:
                # 端口被改过：学生机默认只探 8600，手动填错端口就永远连不上，
                # 这种情况下警告必须留在界面上，不能收进 tooltip。
                self.addr_banner.setText(
                    "管理端地址　%s　·　非默认端口 %d，学生机手动输入须带端口%s"
                    % (addr, SERVER_PORT, extra))
                self.addr_banner.setProperty("warn", "1")
            else:
                self.addr_banner.setText("管理端地址　%s%s" % (addr, extra))
                self.addr_banner.setProperty("warn", "0")
            self.addr_banner.setToolTip(
                "学生机填这个地址即可，不用加 http://\n"
                "留空则自动搜索；同一网段的机器通常 10 秒内自动上线。")
        else:
            self.addr_banner.setText(
                "管理端地址：未检测到局域网地址 —— 请先插好网线（或连上校内无线）再点「刷新」")
            self.addr_banner.setProperty("warn", "1")
        # Qt 的 QSS 属性选择器需要重新 polish 才会生效
        try:
            self.addr_banner.style().unpolish(self.addr_banner)
            self.addr_banner.style().polish(self.addr_banner)
        except Exception:
            pass

    def copy_addr(self):
        url = self._cur_net_addr()
        if not url:
            QMessageBox.warning(self, "暂无地址",
                                "没检测到局域网地址。\n请先接好网线或连上校内无线，再点设置页的「刷新」。")
            return
        QApplication.clipboard().setText(url)
        if hasattr(self, "sb_view"):
            self.sb_view.setText("已复制学生机连接地址：" + url)
            QTimer.singleShot(2500, lambda: self.sb_view.setText(""))
        QTimer.singleShot(2000, lambda: self._update_net_url(
            self.room_default.text().strip() or "机房1"))

    def load_net_info(self):
        """读取管理端地址与自动接入开关，供部署界面展示。"""
        try:
            r = self.api("get", "/api/net_info").json()
        except Exception:
            self._update_net_url()
            return
        if not r.get("ok"):
            return
        ifaces = r.get("ifaces") or []
        self._net_ifaces = ifaces
        prev = self._cur_net_ip()
        ips = [d.get("ip") for d in ifaces if d.get("ip")]
        if prev and prev in ips:            # 用户选过的网卡优先保留
            ips.remove(prev)
            ips.insert(0, prev)
        self._net_ips = ips
        self.net_addr.setText(ips[0] if ips else "未检测到局域网地址（请插网线或连校内无线）")
        self.net_iface_btn.setVisible(len(ips) > 1)
        self.room_default.setText(r.get("room_default", "机房1"))
        self.auto_install_cb.blockSignals(True)
        self.auto_install_cb.setChecked(bool(r.get("auto_install", True)))
        self.auto_install_cb.blockSignals(False)
        self._update_net_url(r.get("room_default", "机房1"))

    def save_auto_install(self):
        on = self.auto_install_cb.isChecked()
        if not on and QMessageBox.question(
                self, "确认关闭",
                "关闭后，学生机安装客户端时需要手动输入管理员密码才能接入。\n"
                "全部机器部署完成后再关闭最合适。确认关闭？") != QMessageBox.Yes:
            self.auto_install_cb.setChecked(True)
            return
        self.api("post", "/api/auto_install",
                 json={"on": on, "room_default": self.room_default.text().strip() or "机房1"})
        QMessageBox.information(self, "已保存",
                                "客户端自动接入已%s。\n学生机装完客户端包会自动找过来。"
                                % ("开启" if on else "关闭"))

    def copy_install_cmd(self):
        url = self._cur_net_addr()
        if not url:
            QMessageBox.warning(self, "暂无地址",
                                "没检测到局域网地址。\n请先接好网线或连上校内无线，再点「刷新」。")
            return
        cmd = (f"sudo dpkg -i 课堂客户端_{APP_VER}_双击安装.deb   # "
               "装完自动接入 %s（功能室 %s）" % (url, self.room_default.text().strip() or "机房1"))
        QApplication.clipboard().setText(cmd)
        QMessageBox.information(self, "已复制",
                                "已把部署命令复制到剪贴板：\n\n" + cmd +
                                "\n\n学生机双击客户端 deb 安装后，会自动发现本管理端（%s），"
                                "不需要再填地址和密码。" % url)

    def load_secret(self):
        r = self.api("get", "/api/client_secret").json()
        self.secret_edit.setText(r.get("secret", ""))

    def reset_secret(self):
        if QMessageBox.question(self, "确认", "重置后所有已装学生机需重新安装才能上线，确认？") \
                != QMessageBox.Yes:
            return
        r = self.api("post", "/api/client_secret/reset").json()
        self.secret_edit.setText(r.get("secret", ""))
        QMessageBox.information(self, "已重置", "新密钥已生成，请用新密钥重装学生机")

    def change_pw(self):
        if self.new_pw.text() != self.new_pw2.text():
            QMessageBox.warning(self, "提示", "两次新密码不一致")
            return
        r = self.api("post", "/api/set_password", json={
            "old": self.old_pw.text(), "new": self.new_pw.text()}).json()
        if r.get("ok"):
            SESSION["pw_hash"] = make_hash(self.new_pw.text())
            QMessageBox.information(self, "完成", "密码已修改，请重新启动管理端登录")
            self.force_quit(confirm=False)
        else:
            QMessageBox.warning(self, "错误", r.get("error", "失败"))


def _log_dir():
    d = os.environ.get("LABPROTECT_DATA", "").strip()
    if not d or not os.path.isdir(d):
        d = os.path.expanduser("~/.local/share/labprotect")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        d = "/tmp"
    return d


def _fatal(title, detail):
    """启动失败时尽最大努力让用户看到原因（写日志 + 图形弹窗），避免"双击没反应"。"""
    logf = os.path.join(_log_dir(), "labprotect-manager.log")
    try:
        with open(logf, "a", encoding="utf-8") as f:
            f.write("\n===== %s =====\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), detail))
    except Exception:
        pass
    msg = "%s\n\n详细信息已写入：\n%s" % (title, logf)
    try:
        app = QApplication.instance() or QApplication(sys.argv[:1])
        QMessageBox.critical(None, "课堂管理端 - 启动失败", msg)
        return
    except Exception:
        pass
    import subprocess
    # 依次尝试：zenity（中文正常）→ kdialog → notify-send（走 D-Bus，中文正常）
    # 注意不要用 xmessage：它基于 X11 核心字体，中文会变成一串乱码。
    for cmd in (["zenity", "--error", "--no-wrap", "--text", msg],
                ["kdialog", "--title", "启动失败", "--error", msg],
                ["notify-send", "-u", "critical", "课堂管理端 - 启动失败", msg]):
        try:
            if subprocess.run(cmd).returncode == 0:
                return
        except Exception:
            continue
    # 最后兜底只用英文，保证不会出现乱码提示
    try:
        subprocess.run(["xmessage", "-center",
                        "ClassProtect Manager failed to start.\nSee log: %s" % logf])
    except Exception:
        pass


def _record_exception(tag="界面异常", tb=None):
    """把未捕获异常写进日志并打到 stderr，不弹窗、不阻断。

    单次点击出错不该打断老师正在上课的操作，所以这里只记录。
    """
    import traceback
    if not tb:
        tb = traceback.format_exc()
    logf = os.path.join(_log_dir(), "labprotect-manager.log")
    try:
        with open(logf, "a", encoding="utf-8") as f:
            f.write("\n===== %s %s（已拦截，程序继续运行） =====\n%s\n"
                    % (time.strftime("%Y-%m-%d %H:%M:%S"), tag, tb))
    except Exception:
        pass
    try:
        sys.stderr.write("[%s] %s\n" % (tag, tb))
        sys.stderr.flush()
    except Exception:
        pass


def _install_excepthook():
    """接管未捕获异常：只记日志，不让 PyQt 把进程 abort 掉。

    PyQt5 在没有自定义 excepthook 时，槽函数里的异常会走到 qFatal，
    表现就是"点一个按钮，整个管理端消失"。装上自己的 hook 之后，
    PyQt 改为把异常交给它，进程继续跑。
    """
    import traceback

    def _hook(tp, val, tb):
        _record_exception("界面异常", "".join(traceback.format_exception(tp, val, tb)))

    sys.excepthook = _hook


class ManagerApp(QApplication):
    """带异常兜底的 QApplication。

    第二道防线：有些异常不经过 excepthook 而是在事件分发里冒出来，
    这里再包一层，保证一次点击出错不会中断整个事件循环。
    """

    def notify(self, receiver, event):
        try:
            return QApplication.notify(self, receiver, event)
        except Exception:
            _record_exception()
            return False


def _existing_manager_running(port=None):
    """检查本机端口上是否已经有管理端在运行（升级残留/重复双击时避免误弹“端口被占用”）。"""
    p = int(port or SERVER_PORT)
    try:
        r = requests.get("http://127.0.0.1:%d/api/health" % p, timeout=1.5)
        if getattr(r, "status_code", 0) == 200:
            d = r.json() or {}
            return isinstance(d, dict) and d.get("service") == "labprotect-manager"
    except Exception:
        pass
    return False


def _activate_existing_manager():
    """把已在运行的管理端窗口切到前台（窗口收在顶部悬浮条里时激活悬浮条）。"""
    import subprocess
    for title in ("课堂管理端", "机房"):
        try:
            subprocess.run(["wmctrl", "-a", title], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=2)
        except Exception:
            pass


def main():
    import traceback
    _install_excepthook()
    try:
        _ensure_desktop_env()
    except Exception:
        pass
    try:
        start_server(SERVER_PORT)
    except OSError as e:
        if _existing_manager_running(SERVER_PORT):
            # 端口上已经是管理端自己（上一次没退干净 / 重复双击 / 升级时旧进程还在）：
            # 把已有窗口切到前台即可，不再弹“通信端口 8600 被占用，管理端无法启动”吓老师。
            _activate_existing_manager()
            try:
                print("已有管理端实例在运行（端口 %d），已尝试切到前台，本次不重复启动。" % SERVER_PORT)
            except Exception:
                pass
            return 0
        _fatal("通信端口 %d 被占用，管理端无法启动" % SERVER_PORT,
               "上一次的管理端可能没有完全退出，或被其他程序占用。\n\n"
               "解决办法（任选其一）：\n"
               "1. 关掉这个提示后，重新双击桌面「课堂管理端」图标，\n"
               "   启动器会自动识别并清理残留进程；\n"
               "2. 在终端执行：pkill -f labprotect-manager 后重新打开；\n"
               "3. 重启电脑。\n\n"
               "如果反复出现，说明 8600 端口被别的软件占了，\n"
               "可在终端执行 ss -ltnp | grep %d 查看占用者。\n\n"
               "原始错误：%s" % (SERVER_PORT, SERVER_PORT, e))
        return 1
    except Exception:
        _fatal("管理服务启动失败", traceback.format_exc())
        return 1
    try:
        app = ManagerApp(sys.argv)
        # 关键：让任务栏认出这是"课堂管理端"，而不是 python3
        app.setApplicationName(APP_ID)
        app.setApplicationDisplayName("课堂管理端")
        app.setOrganizationName("ClassProtect")
        if hasattr(app, "setDesktopFileName"):
            app.setDesktopFileName(APP_ID)
        _icp = _window_icon_path()
        if os.path.isfile(_icp):
            app.setWindowIcon(QIcon(_icp))
        app.setStyle("Fusion")
        apply_style(app)
        app.setQuitOnLastWindowClosed(False)
        _install_session_handlers(app)
        # 3.1.123 首次安装初始化向导：软件使用许可及免责协议 → 管理员账号密码 → 创建班级 → 部署学生机。
        # 新装（或刚执行过 --reset-password）时直接进入向导，不再先弹登录框；
        # 老版本升级且已改过密码的库不进入向导，照常登录。
        setup_info = {}
        try:
            _r = requests.get(f"{BASE}/api/setup_state", timeout=4)
            if _r.status_code == 200:
                setup_info = _r.json() or {}
        except Exception as _e:
            setup_info = {}
        if not isinstance(setup_info, dict):
            setup_info = {}
        if setup_info.get("need_setup"):
            wz = SetupWizardDialog(setup_info)
            if wz.exec_() != QDialog.Accepted or not SESSION.get("token"):
                return 0
        else:
            dlg = LoginDialog(username=setup_info.get("admin_user") or "admin")
            if dlg.exec_() != QDialog.Accepted:
                return 0
            if SESSION.get("using_default_pw") and "need_setup" not in setup_info:
                QMessageBox.warning(
                    None, "请修改初始密码",
                    "当前使用的还是安装时的初始密码。\n\n"
                    "请立即修改：登录后进入「设置」页 → 修改管理员密码。")
        win = MainWindow()
        global _MAIN_WIN
        _MAIN_WIN = win
        # 启动即最大化铺满桌面：管理端页面顶部不留桌面空隙（悬浮条浮在最上层）
        win.showMaximized()
        return app.exec_()
    except Exception:
        _fatal("界面初始化失败", traceback.format_exc())
        return 1


if __name__ == "__main__":
    _rc = 1
    try:
        _rc = main() or 0
    except SystemExit as e:
        _rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        # 关键：后台 HTTP 服务线程、连接池可能让解释器迟迟不退出，
        # 表现为"关掉窗口后进程还在、8600 端口不释放、第二次打不开"。
        # 这里直接结束进程，确保端口立刻归还。
        os._exit(_rc)
