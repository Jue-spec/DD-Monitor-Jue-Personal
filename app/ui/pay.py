"""
赞助页弹窗
"""

import logging

from app.core import http_utils
from app.ui.title_bar import FluentDialog
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QTableWidgetItem,
)
from PySide6.QtCore import Qt, QThread, Signal
from qfluentwidgets_pro import BodyLabel, ImageLabel, TableWidget
from app.ui.common_widget import DownloadImage  # 公共图片下载线程


class thankToBoss(QThread):
    """获取感谢名单"""

    bossList = Signal(list)

    def __init__(self, parent=None):
        super(thankToBoss, self).__init__(parent)

    def run(self):
        try:
            response = http_utils.get(
                r"https://github.com/jiafangjun/DD_KaoRou2/blob/master/感谢石油王.csv", timeout=5
            )
            bossList = []
            html = response.text.split("\n")
            for cnt, line in enumerate(html):
                if "RMB<" in line:
                    boss = html[cnt - 1].split(">")[1].split("<")[0]
                    rmb = line.split(">")[1].split("<")[0]
                    bossList.append([boss, rmb])
            if bossList:
                self.bossList.emit(bossList)
            else:
                self.bossList.emit([["名单列表获取失败", ""]])
        except Exception as e:
            logging.error(str(e))


class pay(FluentDialog):
    """投喂弹窗"""

    def __init__(self):
        super().__init__(title="赞助和支持")
        self.resize(564, 500)
        layout = QGridLayout()
        self.setLayout(layout)
        txt = "DD监控室由B站up：神君Channel 业余时间独立开发制作。\n\
\n本魔改版由 BaoZi_Fly 维护：https://space.bilibili.com/34094740\n\
\n所有功能全部永久免费给广大DD使用\n\
\n有独立经济来源的老板们如觉得监控室好用的话，不妨小小支持亿下\n\
\n一元也是对我继续更新监控室的莫大鼓励。十分感谢！\n"
        label = BodyLabel(txt)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setAlignment(Qt.AlignCenter)
        layout.addWidget(label, 0, 0, 1, 2)

        self.QR = ImageLabel()
        layout.addWidget(self.QR, 1, 0, 1, 1)

        self.bossTable = TableWidget()
        self.bossTable.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.bossTable.setRowCount(3)
        self.bossTable.setColumnCount(2)
        for i in range(2):
            self.bossTable.setColumnWidth(i, 105)
        self.bossTable.setHorizontalHeaderLabels(["石油王", "投喂了"])
        self.bossTable.setItem(0, 0, QTableWidgetItem("石油王鸣谢名单"))
        self.bossTable.setItem(0, 1, QTableWidgetItem("正在获取..."))
        layout.addWidget(self.bossTable, 1, 1, 1, 1)

        self.getQR = DownloadImage()
        self.getQR.setUrl(r"https://i0.hdslb.com/bfs/album/a4d2644425634cb8568570b77f4ba45f2b84fe67.png")
        self.getQR.img_origin.connect(self.updateQR)  # 用原图展示，避免缩放失真
        self.getQR.start()

        self.thankToBoss = thankToBoss()
        self.thankToBoss.bossList.connect(self.updateBossList)
        self.thankToBoss.start()  # 启动获取感谢名单（此前被注释，名单永远停在"正在获取..."）

    def updateQR(self, img):
        self.QR.setImage(img.scaled(230, 230, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def updateBossList(self, bossList):
        self.bossTable.clear()
        self.bossTable.setColumnCount(2)
        self.bossTable.setRowCount(len(bossList))
        # 表头必须在 clear() 之后重设，且不依赖名单长度
        # （原实现只在 len>=3 分支重设表头，名单不足 3 人时表头被清空）
        self.bossTable.setHorizontalHeaderLabels(["石油王", "投喂了"])
        if len(bossList) >= 3:
            biggestBossList = []
            for _ in range(3):
                if not bossList:
                    break
                sc = -1.0
                bossNum = None
                for cnt, i in enumerate(bossList):
                    try:
                        money = float(str(i[1]).split(" ")[0])
                    except (ValueError, IndexError):
                        money = 0.0
                    if money > sc:
                        sc = money
                        bossNum = cnt
                if bossNum is not None:
                    biggestBossList.append(bossList.pop(bossNum))
            for y, i in enumerate(biggestBossList):
                self.bossTable.setItem(y, 0, QTableWidgetItem(i[0]))
                self.bossTable.setItem(y, 1, QTableWidgetItem(i[1]))
                self.bossTable.item(y, 0).setTextAlignment(Qt.AlignCenter)
                self.bossTable.item(y, 1).setTextAlignment(Qt.AlignCenter)
            for y, i in enumerate(bossList):
                self.bossTable.setItem(y + 3, 0, QTableWidgetItem(i[0]))
                self.bossTable.setItem(y + 3, 1, QTableWidgetItem(i[1]))
                self.bossTable.item(y + 3, 0).setTextAlignment(Qt.AlignCenter)
                self.bossTable.item(y + 3, 1).setTextAlignment(Qt.AlignCenter)

    def closeEvent(self, event):
        """关闭赞助窗时等待后台下载线程退出，避免运行中的 QThread 随对话框析构崩溃"""
        for thread in (getattr(self, "getQR", None), getattr(self, "thankToBoss", None)):
            if thread is not None and thread.isRunning():
                # 线程内请求已限制 timeout=5，6s 等待必然覆盖；
                # 正常网络下 1-2s 即可完成，不会阻塞关闭
                thread.wait(6000)
        super().closeEvent(event)
