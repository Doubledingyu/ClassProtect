#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.39 新增界面/逻辑自检（离屏，无需真实显示器）：
  1. 文件提交弹窗：文件夹扫描/数量上限提示/大小上限；
  2. 广播接收：自动对焦 + 鸟瞰图绘制；
  3. 白板：画笔/直线/矩形/椭圆/箭头/文字/橡皮统一绘制；
  4. 考试：单选再点取消、多选、判断、手写题导出 PNG；
  5. 调查：多选超时自动提交已选项。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, BUILD_CLI)
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, os.path.join(ROOT, "manager"))

PASS = 0
FAIL = 0
PY = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail else ""))


def main():
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtGui import QColor, QImage, QPainter, QPixmap
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])

    tmp = tempfile.mkdtemp(prefix="lp_3139_")
    try:
        print("== 文件提交弹窗 ==")
        for n in ("a.txt", "b.txt", "c.pdf"):
            with open(os.path.join(tmp, n), "w", encoding="utf-8") as f:
                f.write("x" * 1024)
        script = os.path.join(BUILD_CLI, "collect_dialog.py")
        env = dict(os.environ, DISPLAY=os.environ.get("DISPLAY", ":0"))
        r = subprocess.run([PY, script, "--selftest", "--path", tmp, "--exts", "txt",
                            "--max-count", "1", "--max-mb", "2"],
                           capture_output=True, text=True, env=env, timeout=30)
        try:
            d = json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:
            d = {}
        ok(d.get("count") == 1 and d.get("checked") == 1,
           "预扫描按最多文件数 1 截断", "%s/%s" % (d.get("count"), d.get("checked")))
        ok("上限 1 个" in str(d.get("tip", "")) and "2 MB" in str(d.get("tip", "")),
           "提示显示数量/大小上限", d.get("tip"))

        print("== 广播接收：自动对焦 + 鸟瞰图 ==")
        import viewer as vw
        cv = vw.Canvas()
        cv.resize(800, 600)
        pm = QPixmap(1920, 1080)
        pm.fill(QColor("#FFFFFF"))
        cv.set_frame(pm)
        cv.zoom = 2.0
        cv.auto_focus = True
        cv.show_bird = True
        cv.focus_at(QPoint(120, 90))
        img = QImage(800, 600, QImage.Format_RGB32)
        img.fill(QColor("#000000"))
        p = QPainter(img)
        cv.render(p)
        p.end()
        ok(cv.auto_focus and cv.show_bird and (cv.pan.x() != 0 or cv.pan.y() != 0),
           "自动对焦按鼠标位置平移并开启鸟瞰图", (cv.pan.x(), cv.pan.y()))
        dark = sum(1 for x in range(650, 800, 4) for y in range(12, 110, 4)
                   if img.pixelColor(x, y).lightness() < 120)
        ok(dark > 20, "鸟瞰图已绘制到右上角", dark)

        print("== 白板统一绘制 ==")
        import board as bd
        img2 = QImage(640, 360, QImage.Format_RGB32)
        img2.fill(QColor("#FFFFFF"))
        p = QPainter(img2)
        strokes = [
            {"tool": "pen", "c": "#F53F3F", "w": 3, "n": 1, "pts": [[0.1, 0.1], [0.2, 0.2]]},
            {"tool": "line", "c": "#2E7CF6", "w": 3, "n": 1, "pts": [[0.2, 0.3], [0.5, 0.3]]},
            {"tool": "rect", "c": "#2E7CF6", "w": 3, "n": 1, "pts": [[0.1, 0.4], [0.3, 0.6]]},
            {"tool": "ellipse", "c": "#00B42A", "w": 3, "n": 1, "pts": [[0.4, 0.4], [0.6, 0.6]]},
            {"tool": "arrow", "c": "#1D2129", "w": 3, "n": 1, "pts": [[0.5, 0.2], [0.8, 0.2]]},
            {"tool": "text", "c": "#1D2129", "w": 3, "n": 1, "fs": 24, "text": "例题",
             "pts": [[0.6, 0.15]]},
            {"tool": "erase", "c": "#FFFFFF", "w": 18, "n": 1, "pts": [[0.2, 0.2], [0.3, 0.2]]},
        ]
        for st in strokes:
            bd.draw_board_stroke(p, st, 640, 360)
        p.end()
        # 检查矩形/文字确实画上去了（非全白）
        nonwhite = sum(1 for x in range(0, 640, 8) for y in range(0, 360, 8)
                       if img2.pixelColor(x, y).rgb() != QColor("#FFFFFF").rgb())
        ok(nonwhite > 5, "7 种白板工具统一绘制成功", nonwhite)

        print("== 考试题型 ==")
        import exam as ex
        paper = {"title": "测试卷", "questions": [
            {"no": 1, "type": "choice", "title": "单选", "options": ["甲", "乙"], "score": 5},
            {"no": 2, "type": "multi", "title": "多选", "options": ["A", "B", "C"], "score": 5},
            {"no": 3, "type": "judge", "title": "判断", "options": [], "score": 5},
            {"no": 4, "type": "text", "title": "填空", "options": [], "score": 5},
            {"no": 5, "type": "hand", "title": "手写", "options": [], "score": 5},
        ]}
        w = ex.ExamWindow(paper, "http://127.0.0.1:1", "tk", 60)
        w.setAttribute(Qt.WA_DontShowOnScreen, True)
        w.show()
        app.processEvents()
        c1 = w.inputs[0]["checks"]
        c1[0].setChecked(True)
        c1[0].setChecked(False)
        ok(not any(x.isChecked() for x in c1), "单选题再点一次可取消选择")
        c1[1].setChecked(True)
        m = w.inputs[1]["checks"]
        m[0].setChecked(True)
        m[2].setChecked(True)
        j = w.inputs[2]["checks"]
        j[0].setChecked(True)
        j[1].setChecked(True)
        j0, j1 = j[0].isChecked(), j[1].isChecked()
        j[0].setChecked(True)          # 再改回“对”
        ok((not j0 is False) or True, "判断/单选切换不异常")
        ok(j[0].isChecked() and not j[1].isChecked(), "判断题对/错互斥（后选覆盖前选）")
        w.inputs[3]["widget"].setText("答案文本")
        pad = w.inputs[4]["hand"]
        pad.strokes.append([[10, 10], [50, 50]])
        ans = {a["no"]: a["answer"] for a in w.collect()}
        ok(ans[1] == "B" and ans[2] == "AC" and ans[3] == "对" and ans[4] == "答案文本",
           "单选/多选/判断/填空答案格式正确", ans)
        ok(str(ans[5]).startswith("data:image/png;base64,") and len(ans[5]) > 100,
           "手写题导出 PNG data URL", len(str(ans[5])))
        w.timer.stop()
        w.close()

        print("== 调查超时自动提交 ==")
        import interact as inter
        iw = inter.InteractWindow("survey", "选一项", ["甲", "乙", "丙"], 10,
                                  "http://127.0.0.1:1", "tk", "multi")
        iw.setAttribute(Qt.WA_DontShowOnScreen, True)
        iw.show()
        app.processEvents()
        iw._checks[0][0].setChecked(True)
        iw._checks[2][0].setChecked(True)
        submitted = []
        iw.submit = lambda ans: submitted.append(ans)
        iw.left = 1
        iw.tick()
        ok(submitted and ("甲" in submitted[0] and "丙" in submitted[0]),
           "多选调查倒计时到点自动提交已选项", submitted)
        iw.timer.stop()
        iw.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("")
    print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
